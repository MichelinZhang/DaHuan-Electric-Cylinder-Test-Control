import copy
import csv
import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from itertools import combinations
from typing import Any, Callable, Dict, Optional

from driver import CylinderDriver, enumerate_serial_ports


SOFT_CLEAR_ALARMS = {0x01, 0x14, 0x18, 0x20, 0x21, 0x2B, 0x2C}
HARD_CLEAR_ALARMS = {0x0F, 0x16, 0x19, 0x25}
PREHOME_GUARD_ALARMS = {0x82, 0x83, 0x84}
ACTIVE_STATES = {"HOMING", "RUNNING", "PAUSED"}
COMM_FAILURE_THRESHOLD = 5
COMM_RECONNECT_INTERVAL_S = 5.0

ALARM_DESCRIPTIONS: dict[int, str] = {
    0x01: "Motor overcurrent (soft-clearable)",
    0x0F: "Encoder error (hard fault)",
    0x14: "Following error (soft-clearable)",
    0x16: "Motor overheat (hard fault)",
    0x18: "Drive overload (soft-clearable)",
    0x19: "Power supply fault (hard fault)",
    0x20: "Position overflow (soft-clearable)",
    0x21: "Speed overflow (soft-clearable)",
    0x25: "Communication timeout (hard fault)",
    0x2B: "Encoder signal interference (soft-clearable)",
    0x2C: "Phase loss (soft-clearable)",
    0x82: "Pre-home guard: axis not homed",
    0x83: "Pre-home guard: move rejected before homing",
    0x84: "Pre-home guard: homing incomplete",
}


def get_alarm_description(alarm_code: int) -> str:
    return ALARM_DESCRIPTIONS.get(alarm_code, f"Unknown alarm 0x{alarm_code:02X}")


def _normalize_axis_cfg(axis_cfg: dict, default_port: str, default_slave_id: int) -> dict:
    axis_cfg = axis_cfg or {}
    axis_mode = str(axis_cfg.get("axis_mode", "auto")).strip().lower()
    if axis_mode not in {"auto", "hardware", "simulation"}:
        axis_mode = "auto"
    if "housing_max_mm" in axis_cfg:
        housing_max_mm = float(axis_cfg.get("housing_max_mm", 30.0))
    else:
        housing_max_mm = float(axis_cfg.get("stroke_max_mm", 30.0))
    return {
        "port": str(axis_cfg.get("port", default_port)),
        "slave_id": int(axis_cfg.get("slave_id", default_slave_id)),
        "home_direction": int(axis_cfg.get("home_direction", 0)),
        "home_timeout_s": float(axis_cfg.get("home_timeout_s", 20.0)),
        "stroke_max_mm": housing_max_mm,
        "housing_max_mm": housing_max_mm,
        "max_speed_mm_s": float(axis_cfg.get("max_speed_mm_s", 300.0)),
        "accel_pct": float(axis_cfg.get("accel_pct", 50.0)),
        "axis_mode": axis_mode,
    }


def _axis_position_limit_mm(axis_cfg: dict, fallback_mm: float = 30.0) -> float:
    if "housing_max_mm" in axis_cfg:
        return max(1.0, float(axis_cfg.get("housing_max_mm", fallback_mm)))
    if "stroke_max_mm" in axis_cfg:
        return max(1.0, float(axis_cfg.get("stroke_max_mm", fallback_mm)))
    return max(1.0, float(fallback_mm))


def _axis_uses_simulation(global_simulation_mode: bool, axis_cfg: dict) -> bool:
    if global_simulation_mode:
        return True
    mode = str(axis_cfg.get("axis_mode", "auto")).strip().lower()
    if mode == "simulation":
        return True
    if mode == "hardware":
        return False
    return False


class PairEngine:
    def __init__(
        self,
        broadcast_func: Callable[[str, object], None],
        config: Optional[dict] = None,
        start_monitor: bool = True,
        axis_labels: tuple[str, str] = ("A", "B"),
        group_name: str = "g1",
    ):
        self.broadcast = broadcast_func
        self.group_name = str(group_name).lower()
        self.axis_left = axis_labels[0].upper()
        self.axis_right = axis_labels[1].upper()

        self.state_lock = threading.Lock()
        self.driver_lock = threading.RLock()

        self.state = "IDLE"
        self.error_reason: Optional[str] = None
        self.progress_current = 0
        self.progress_total = 0
        self.current_step_idx = -1
        self._active_axes_required: set[str] = {self.axis_left, self.axis_right}

        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.fault_event = threading.Event()
        self.shutdown_event = threading.Event()

        self.main_thread: Optional[threading.Thread] = None
        self.monitor_thread: Optional[threading.Thread] = None

        self.config = self._normalize_config(config)
        self.drv_a = self._build_driver(self.config["axisA"], self.axis_left, self.config["simulation_mode"])
        self.drv_b = self._build_driver(self.config["axisB"], self.axis_right, self.config["simulation_mode"])
        self._last_alarm_codes: Dict[str, int] = {self.axis_left: 0, self.axis_right: 0}

        self._comm_failures: Dict[str, int] = {self.axis_left: 0, self.axis_right: 0}
        self._comm_last_ok_ts: Dict[str, Optional[float]] = {self.axis_left: None, self.axis_right: None}
        self._comm_failure_threshold = COMM_FAILURE_THRESHOLD
        self._active_safety_limits: Dict[str, Optional[float]] = {self.axis_left: None, self.axis_right: None}
        self._runs_root = os.path.join(os.path.dirname(__file__), "data", "runs")
        self._active_run: Optional[dict[str, Any]] = None
        self._reset_comm_health()

        if start_monitor:
            self.monitor_thread = threading.Thread(target=self._monitor_loop, daemon=True)
            self.monitor_thread.start()
        self._broadcast_status()

    def _normalize_config(self, config: Optional[dict]) -> dict:
        config = config or {}
        return {
            "simulation_mode": bool(config.get("simulation_mode", True)),
            "axisA": _normalize_axis_cfg(config.get("axisA", {}), "COM3", 1),
            "axisB": _normalize_axis_cfg(config.get("axisB", {}), "COM4", 2),
        }

    def _axes_share_port(self) -> bool:
        cfg_a = self.config.get("axisA", {})
        cfg_b = self.config.get("axisB", {})
        mode_a = str(cfg_a.get("axis_mode", "auto")).strip().lower()
        mode_b = str(cfg_b.get("axis_mode", "auto")).strip().lower()
        if mode_a == "simulation" or mode_b == "simulation":
            return False
        port_a = str(cfg_a.get("port", "")).strip().upper()
        port_b = str(cfg_b.get("port", "")).strip().upper()
        if not port_a or not port_b:
            return False
        return port_a == port_b

    def _build_driver(self, axis_cfg: dict, axis_name: str, simulation_mode: bool) -> CylinderDriver:
        axis_simulation_mode = _axis_uses_simulation(bool(simulation_mode), axis_cfg)
        driver = CylinderDriver(
            port=axis_cfg["port"],
            slave_id=axis_cfg["slave_id"],
            simulation_mode=axis_simulation_mode,
            axis_name=axis_name,
        )
        if not driver.connect():
            raise RuntimeError(
                f"Axis {axis_name} connection failed (port={axis_cfg['port']}, slave={axis_cfg['slave_id']})."
            )
        return driver

    def get_snapshot(self) -> dict:
        with self.state_lock:
            return {
                "group": self.group_name,
                "state": self.state,
                "reason": self.error_reason,
                "progress": {"current": self.progress_current, "total": self.progress_total},
                "step_idx": self.current_step_idx,
                "config": self.config,
            }

    def apply_config(self, new_config: dict) -> None:
        normalized = self._normalize_config(new_config)
        with self.state_lock:
            if self.state in ACTIVE_STATES:
                raise RuntimeError("Cannot reconfigure while test is active.")

        new_drv_a = self._build_driver(normalized["axisA"], self.axis_left, normalized["simulation_mode"])
        new_drv_b = self._build_driver(normalized["axisB"], self.axis_right, normalized["simulation_mode"])

        with self.driver_lock:
            old_a = self.drv_a
            old_b = self.drv_b
            self.drv_a = new_drv_a
            self.drv_b = new_drv_b
            self.config = normalized
            self._last_alarm_codes = {self.axis_left: 0, self.axis_right: 0}
            self._reset_comm_health()

        old_a.disconnect()
        old_b.disconnect()
        self._safe_broadcast("log", "Runtime configuration updated.")
        if self._axes_share_port():
            self._safe_broadcast(
                "log",
                f"[CONFIG] Axis {self.axis_left}/{self.axis_right} share one RS485 port ({self.config['axisA'].get('port')}); using serialized bus access.",
            )
        self._broadcast_status()

    def auto_connect(
        self,
        slave_id_start: int = 1,
        slave_id_end: int = 8,
        preferred_config: Optional[dict] = None,
    ) -> dict:
        logs: list[str] = []
        start = max(1, int(slave_id_start))
        end = min(247, int(slave_id_end))
        if start > end:
            return {"connected": False, "config": self.config, "logs": ["Invalid slave id scan range."]}

        with self.state_lock:
            if self.state in ACTIVE_STATES:
                return {
                    "connected": False,
                    "config": self.config,
                    "logs": [f"Cannot auto-connect while state={self.state}."],
                }

        port_rows = enumerate_serial_ports()
        port_names = [row.get("port", "") for row in port_rows if row.get("port")]
        if not port_names:
            return {"connected": False, "config": self.config, "logs": ["No serial ports discovered."]}

        logs.append(f"Discovered ports: {', '.join(port_names)}")
        alive_by_port: dict[str, list[int]] = {}
        for port in port_names:
            alive = []
            for slave_id in range(start, end + 1):
                if CylinderDriver.probe(port, slave_id):
                    alive.append(slave_id)
            if alive:
                alive_by_port[port] = sorted(set(alive))
                logs.append(f"Port {port} responded for slave(s): {alive_by_port[port]}")
            else:
                logs.append(f"Port {port} has no responding slave in range {start}-{end}.")

        if not alive_by_port:
            logs.append("No reachable device found on discovered ports.")
            return {"connected": False, "config": self.config, "logs": logs}

        preferred = self._normalize_config(preferred_config or self.config)
        pref_a = int(preferred["axisA"]["slave_id"])
        pref_b = int(preferred["axisB"]["slave_id"])
        candidate_configs = self._build_auto_connect_candidates(alive_by_port, pref_a, pref_b)

        if not candidate_configs:
            logs.append("No valid two-axis mapping candidate generated.")
            return {"connected": False, "config": self.config, "logs": logs}

        for score, reason, candidate in candidate_configs:
            logs.append(
                f"Trying {reason}: {self.axis_left}={candidate['axisA']['port']}/id{candidate['axisA']['slave_id']} "
                f"{self.axis_right}={candidate['axisB']['port']}/id{candidate['axisB']['slave_id']} score={score}"
            )
            try:
                self.apply_config(candidate)
                logs.append("Auto-connect succeeded.")
                return {"connected": True, "config": self.config, "logs": logs}
            except RuntimeError as exc:
                logs.append(f"Candidate failed: {exc}")

        logs.append("Auto-connect failed for all candidates.")
        return {"connected": False, "config": self.config, "logs": logs}

    def _build_auto_connect_candidates(
        self,
        alive_by_port: dict[str, list[int]],
        pref_a: int,
        pref_b: int,
    ) -> list[tuple[int, str, dict]]:
        candidates: list[tuple[int, str, dict]] = []
        dedup: set[tuple[str, int, str, int]] = set()
        ordered_ports = sorted(alive_by_port.keys())

        for port in ordered_ports:
            slaves = alive_by_port[port]
            selected = self._select_same_port_ids(slaves, pref_a, pref_b)
            if selected is None:
                continue
            axis_a_id, axis_b_id = selected
            candidate = self._make_config_candidate(port, axis_a_id, port, axis_b_id)
            key = (port, axis_a_id, port, axis_b_id)
            if key in dedup:
                continue
            dedup.add(key)
            score = self._score_candidate(axis_a_id, axis_b_id, pref_a, pref_b, same_port=True)
            candidates.append((score, "same-port", candidate))

        for port_1, port_2 in combinations(ordered_ports, 2):
            p1_slaves = alive_by_port[port_1]
            p2_slaves = alive_by_port[port_2]
            a_id_1 = self._pick_slave_id(p1_slaves, pref_a)
            b_id_1 = self._pick_slave_id(p2_slaves, pref_b)
            candidate_1 = self._make_config_candidate(port_1, a_id_1, port_2, b_id_1)
            key_1 = (port_1, a_id_1, port_2, b_id_1)
            if key_1 not in dedup:
                dedup.add(key_1)
                score_1 = self._score_candidate(a_id_1, b_id_1, pref_a, pref_b, same_port=False)
                candidates.append((score_1, "dual-port", candidate_1))

            a_id_2 = self._pick_slave_id(p2_slaves, pref_a)
            b_id_2 = self._pick_slave_id(p1_slaves, pref_b)
            candidate_2 = self._make_config_candidate(port_2, a_id_2, port_1, b_id_2)
            key_2 = (port_2, a_id_2, port_1, b_id_2)
            if key_2 not in dedup:
                dedup.add(key_2)
                score_2 = self._score_candidate(a_id_2, b_id_2, pref_a, pref_b, same_port=False)
                candidates.append((score_2, "dual-port", candidate_2))

        candidates.sort(
            key=lambda row: (
                -row[0],
                row[2]["axisA"]["port"],
                row[2]["axisA"]["slave_id"],
                row[2]["axisB"]["port"],
                row[2]["axisB"]["slave_id"],
            )
        )
        return candidates

    def _make_config_candidate(self, port_a: str, slave_a: int, port_b: str, slave_b: int) -> dict:
        return self._normalize_config(
            {
                "simulation_mode": False,
                "axisA": {**self.config["axisA"], "port": port_a, "slave_id": int(slave_a)},
                "axisB": {**self.config["axisB"], "port": port_b, "slave_id": int(slave_b)},
            }
        )

    @staticmethod
    def _pick_slave_id(slaves: list[int], preferred: int) -> int:
        unique = sorted(set(int(v) for v in slaves))
        return preferred if preferred in unique else unique[0]

    @staticmethod
    def _select_same_port_ids(slaves: list[int], pref_a: int, pref_b: int) -> Optional[tuple[int, int]]:
        unique = sorted(set(int(v) for v in slaves))
        if len(unique) < 2:
            return None
        if pref_a in unique and pref_b in unique and pref_a != pref_b:
            return pref_a, pref_b
        if pref_a in unique:
            return pref_a, next(v for v in unique if v != pref_a)
        if pref_b in unique:
            return next(v for v in unique if v != pref_b), pref_b
        return unique[0], unique[1]

    @staticmethod
    def _score_candidate(axis_a_id: int, axis_b_id: int, pref_a: int, pref_b: int, same_port: bool) -> int:
        score = (2 if axis_a_id == pref_a else 0) + (2 if axis_b_id == pref_b else 0)
        if same_port:
            score += 1
        return score

    def get_diagnostics(self) -> dict:
        with self.driver_lock:
            status_a = self.drv_a.get_status() or {}
            status_b = self.drv_b.get_status() or {}
            connected_a = bool(self.drv_a.connected)
            connected_b = bool(self.drv_b.connected)

        with self.state_lock:
            health_a = {
                "consecutive_failures": self._comm_failures[self.axis_left],
                "last_success_ts": self._comm_last_ok_ts[self.axis_left],
            }
            health_b = {
                "consecutive_failures": self._comm_failures[self.axis_right],
                "last_success_ts": self._comm_last_ok_ts[self.axis_right],
            }

        return {
            "state": self.get_snapshot()["state"],
            f"axis{self.axis_left}": {"connected": connected_a, "status": status_a, "health": health_a},
            f"axis{self.axis_right}": {"connected": connected_b, "status": status_b, "health": health_b},
            "simulation_mode": bool(self.config.get("simulation_mode", True)),
            "comm_health": {"failure_threshold": self._comm_failure_threshold},
        }

    def manual_move(
        self,
        axis: str,
        pos_mm: float,
        speed_pct: float,
        force_pct: float,
        accel_pct: Optional[float] = None,
        push_stroke_mm: float = 0.0,
    ) -> tuple[bool, str]:
        with self.state_lock:
            if self.state in ACTIVE_STATES:
                return False, f"Cannot manual move while state={self.state}."

        driver, axis_cfg = self._resolve_axis(axis)
        if driver is None:
            return False, f"Unknown axis: {axis}"

        axis_name = str(axis).upper()
        pos_limit = _axis_position_limit_mm(axis_cfg, 30.0)
        pos_value = float(pos_mm)
        if pos_value < 0.0 or pos_value > pos_limit:
            return False, f"Axis {axis_name} target position must be within 0..{pos_limit:.2f} mm."

        accel_value = float(axis_cfg.get("accel_pct", 50.0)) if accel_pct is None else float(accel_pct)
        accel_value = max(0.0, min(100.0, accel_value))
        push_value = max(0.0, float(push_stroke_mm))

        ok, reason = self._validate_axis_motion_ready(axis_name, driver, require_homed=True)
        if not ok:
            return False, reason

        if not driver.enable_motor(True):
            return False, f"Axis {axis_name} enable failed."
        if not driver.move(
            pos_mm,
            speed_pct,
            force_pct,
            max_speed_mm_s=float(axis_cfg.get("max_speed_mm_s", 300.0)),
            accel_pct=accel_value,
            push_stroke_mm=push_value,
        ):
            return False, f"Axis {axis_name} move command failed."

        self._safe_broadcast(
            "log",
            f"[MANUAL] Axis {axis_name} move to {pos_value:.2f}mm speed={float(speed_pct):.1f}% accel={accel_value:.1f}% push={push_value:.2f}mm force={float(force_pct):.1f}%.",
        )
        return True, "ok"

    def manual_home(self, axis: str, direction: Optional[int] = None) -> tuple[bool, str]:
        with self.state_lock:
            if self.state in ACTIVE_STATES:
                return False, f"Cannot manual home while state={self.state}."

        driver, axis_cfg = self._resolve_axis(axis)
        if driver is None:
            return False, f"Unknown axis: {axis}"

        axis_name = str(axis).upper()
        ok, reason = self._validate_axis_motion_ready(
            axis_name,
            driver,
            require_homed=False,
            require_ready=False,
            allow_status_unavailable=True,
            allow_alarm=True,
        )
        if not ok:
            return False, reason

        home_direction = int(axis_cfg.get("home_direction", 0)) if direction is None else int(direction)
        timeout_s = float(axis_cfg.get("home_timeout_s", 20.0))
        if not driver.home(
            direction=home_direction,
            timeout_s=timeout_s,
            allow_reconnect_retry=not self._axes_share_port(),
        ):
            detail = ""
            try:
                detail = str(driver.get_last_home_error() or "").strip()
            except Exception:
                detail = ""
            if detail:
                return False, f"Axis {axis_name} homing failed: {detail}"
            return False, f"Axis {axis_name} homing failed."

        self._safe_broadcast("log", f"[MANUAL] Axis {axis_name} homing done.")
        return True, "ok"

    def manual_init(self, axis: str, direction: Optional[int] = None) -> tuple[bool, str]:
        with self.state_lock:
            if self.state in ACTIVE_STATES:
                return False, f"Cannot manual init while state={self.state}."

        driver, axis_cfg = self._resolve_axis(axis)
        if driver is None:
            return False, f"Unknown axis: {axis}"

        axis_name = str(axis).upper()
        stroke_max_mm = _axis_position_limit_mm(axis_cfg, 30.0)
        max_speed_mm_s = float(axis_cfg.get("max_speed_mm_s", 300.0))
        accel_pct = max(0.0, min(100.0, float(axis_cfg.get("accel_pct", 50.0))))
        home_direction = int(axis_cfg.get("home_direction", 0)) if direction is None else int(direction)
        home_timeout_s = max(1.0, float(axis_cfg.get("home_timeout_s", 20.0)))
        move_timeout_s = max(8.0, min(90.0, home_timeout_s * 2.0))

        ready_ok, reason = self._validate_axis_motion_ready(
            axis_name,
            driver,
            require_homed=False,
            require_ready=False,
            allow_status_unavailable=True,
            allow_alarm=True,
        )
        if not ready_ok:
            return False, reason

        def _ensure_connected(stage_label: str) -> tuple[bool, str]:
            if driver.simulation_mode:
                return True, "ok"
            if driver.connected and driver.instrument is not None:
                return True, "ok"
            last_detail = "driver reconnect failed"
            for attempt in range(1, 4):
                self._safe_broadcast(
                    "log",
                    f"[MANUAL] Axis {axis_name} {stage_label}: reconnecting driver ({attempt}/3).",
                )
                try:
                    driver.disconnect()
                except Exception:
                    pass
                if driver.connect():
                    return True, "ok"
                time.sleep(0.08)
            return False, last_detail

        def _clear_alarm_if_needed(stage_label: str, allow_prehome_guard: bool = False) -> tuple[bool, str]:
            status = driver.get_status() or {}
            if not status:
                online_ok, online_detail = _ensure_connected(stage_label)
                if not online_ok:
                    return False, online_detail
                status = driver.get_status() or {}
                if not status:
                    # Continue cautiously; some firmware may temporarily reject status reads.
                    self._safe_broadcast(
                        "log",
                        f"[MANUAL] Axis {axis_name} {stage_label}: status unavailable, skip alarm clear and continue cautiously.",
                    )
                    return True, "status unavailable"
            alarm_active = bool(status.get("alarm_active", False))
            alarm_code = int(status.get("alarm_code", 0) or 0)
            if (not alarm_active) and alarm_code == 0:
                return True, "ok"
            if allow_prehome_guard and alarm_code in PREHOME_GUARD_ALARMS:
                self._safe_broadcast(
                    "log",
                    f"[MANUAL] Axis {axis_name} {stage_label}: pre-home guard alarm 0x{alarm_code:02X}, continue to homing stage.",
                )
                return True, f"pre-home guard alarm 0x{alarm_code:02X}"
            self._safe_broadcast(
                "log",
                f"[MANUAL] Axis {axis_name} {stage_label}: alarm detected (0x{alarm_code:02X}), attempting auto-reset.",
            )
            reset_ok, reset_detail = self._reset_alarm_with_retries(
                axis_name,
                driver,
                stage_label=stage_label,
                max_attempts=3,
            )
            if not reset_ok:
                if allow_prehome_guard and alarm_code in PREHOME_GUARD_ALARMS:
                    self._safe_broadcast(
                        "log",
                        f"[MANUAL] Axis {axis_name} {stage_label}: pre-home guard alarm reset failed ({reset_detail}), continue to homing.",
                    )
                    return True, reset_detail
                return False, reset_detail
            self._safe_broadcast("log", f"[MANUAL] Axis {axis_name} {stage_label}: alarm cleared.")
            return True, "ok"

        def _home_with_retry(home_dir: int, timeout_s: float) -> tuple[bool, str]:
            last_detail = "homing failed"
            allow_driver_reconnect = not self._axes_share_port()
            for attempt in range(1, 4):
                if driver.home(
                    direction=home_dir,
                    timeout_s=timeout_s,
                    allow_reconnect_retry=allow_driver_reconnect,
                ):
                    return True, "ok"
                try:
                    detail = str(driver.get_last_home_error() or "").strip()
                except Exception:
                    detail = ""
                detail_lower = detail.lower()
                last_detail = detail or "homing failed"
                if "timeout" in detail_lower:
                    opposite = 0 if int(home_dir) == 1 else 1
                    self._safe_broadcast(
                        "log",
                        f"[MANUAL] Axis {axis_name} stage 2/3 timeout, retry homing with opposite direction={opposite}.",
                    )
                    if driver.home(
                        direction=opposite,
                        timeout_s=timeout_s,
                        allow_reconnect_retry=allow_driver_reconnect,
                    ):
                        return True, "ok"
                    try:
                        retry_detail = str(driver.get_last_home_error() or "").strip()
                    except Exception:
                        retry_detail = ""
                    if retry_detail:
                        detail = f"{detail} | retry dir={opposite}: {retry_detail}"
                        last_detail = detail
                if attempt < 3 and any(token in detail_lower for token in ("enable", "reconnect", "connect", "communication")):
                    self._safe_broadcast(
                        "log",
                        f"[MANUAL] Axis {axis_name} stage 2/3 transient home failure, re-prepare and retry ({attempt + 1}/3).",
                    )
                    _ensure_connected("home retry")
                    _clear_alarm_if_needed("home retry prep", allow_prehome_guard=True)
                    time.sleep(0.10)
                    continue
                break
            return False, last_detail

        online_ok, online_detail = _ensure_connected("before stage 1/3")
        if not online_ok:
            return False, f"Axis {axis_name} init failed before stage 1: {online_detail}"

        preflight = self._read_status_with_retries(driver, retries=1)
        preflight_homed = bool(preflight.get("homed", False))
        preflight_ready = bool(preflight.get("ready", False))
        preflight_alarm = int(preflight.get("alarm_code", 0) or 0)
        preflight_pos = float(preflight.get("pos_mm", 0.0) or 0.0)
        preflight_state = "ok" if preflight else "unavailable"
        self._safe_broadcast(
            "log",
            (
                f"[MANUAL] Axis {axis_name} init preflight: port={axis_cfg.get('port')} slave={axis_cfg.get('slave_id')} "
                f"axis_mode={axis_cfg.get('axis_mode', 'auto')} home_dir={home_direction} connected={bool(driver.connected)} "
                f"status={preflight_state} homed={preflight_homed} ready={preflight_ready} "
                f"pos={preflight_pos:.2f}mm alarm=0x{preflight_alarm:02X}."
            ),
        )

        # Stage 1: full-stroke move to mechanically release/precondition before final homing.
        stage1_skipped = bool(preflight) and not preflight_homed
        stage1_alarm_code = 0
        stage1_ok = True
        stage1_detail = "ok"
        if stage1_skipped:
            self._safe_broadcast(
                "log",
                (
                    f"[MANUAL] Axis {axis_name} init stage 1/3 skipped: axis is not homed yet, "
                    f"firmware may reject pre-home move with 0x83. Continue to homing."
                ),
            )
        else:
            self._safe_broadcast("log", f"[MANUAL] Axis {axis_name} init stage 1/3: move to max stroke {stroke_max_mm:.2f}mm.")
            if not driver.enable_motor(True):
                stage1_ok = False
                stage1_detail = "enable before max stroke failed"
            else:
                move_ok = driver.move(
                    stroke_max_mm,
                    speed_pct=1.0,
                    force_pct=15.0,
                    max_speed_mm_s=max_speed_mm_s,
                    accel_pct=accel_pct,
                    push_stroke_mm=0.0,
                )
                if not move_ok:
                    stage1_ok = False
                    stage1_detail = "move to max stroke command failed"
                else:
                    ok, detail = self._wait_manual_arrival(driver, stroke_max_mm, move_timeout_s)
                    if not ok:
                        stage1_ok = False
                        stage1_detail = f"max stroke not reached: {detail}"
            if not stage1_ok:
                fail_status = driver.get_status() or {}
                stage1_alarm_code = int(fail_status.get("alarm_code", 0) or 0)

        if not stage1_ok:
            self._safe_broadcast(
                "log",
                f"[MANUAL] Axis {axis_name} init stage 1/3 warning: {stage1_detail}; continue to homing fallback.",
            )
            if stage1_alarm_code in PREHOME_GUARD_ALARMS:
                self._safe_broadcast(
                    "log",
                    f"[MANUAL] Axis {axis_name} init stage 1/3 warning is pre-home guard alarm 0x{stage1_alarm_code:02X}; continue to homing.",
                )
            else:
                clear_ok, clear_detail = _clear_alarm_if_needed("init stage 1/3 recovery")
                if not clear_ok:
                    return False, f"Axis {axis_name} init failed at stage 1 (recovery): {clear_detail}"

        # Always ensure alarm is clear before homing stage.
        clear_ok, clear_detail = _clear_alarm_if_needed("before stage 2/3", allow_prehome_guard=True)
        if not clear_ok:
            return False, f"Axis {axis_name} init failed before stage 2 (homing): {clear_detail}"

        # Stage 2: home for real zero reference.
        self._safe_broadcast("log", f"[MANUAL] Axis {axis_name} init stage 2/3: homing.")
        online_ok, online_detail = _ensure_connected("before stage 2/3")
        if not online_ok:
            return False, f"Axis {axis_name} init failed before stage 2: {online_detail}"
        home_ok, home_detail = _home_with_retry(home_direction, home_timeout_s)
        if not home_ok:
            return False, f"Axis {axis_name} init failed at stage 2 (homing): {home_detail}"

        clear_ok, clear_detail = _clear_alarm_if_needed("before stage 3/3")
        if not clear_ok:
            return False, f"Axis {axis_name} init failed before stage 3 (return zero): {clear_detail}"

        # Stage 3: command absolute zero position to align post-home target/state.
        self._safe_broadcast("log", f"[MANUAL] Axis {axis_name} init stage 3/3: return to 0.00mm.")
        online_ok, online_detail = _ensure_connected("before stage 3/3")
        if not online_ok:
            return False, f"Axis {axis_name} init failed before stage 3: {online_detail}"
        if not driver.enable_motor(True):
            return False, f"Axis {axis_name} init failed at stage 3 (enable before return zero)."
        if not driver.move(
            0.0,
            speed_pct=25.0,
            force_pct=20.0,
            max_speed_mm_s=max_speed_mm_s,
            accel_pct=accel_pct,
            push_stroke_mm=0.0,
        ):
            return False, f"Axis {axis_name} init failed at stage 3 (return zero command failed)."
        ok, detail = self._wait_manual_arrival(driver, 0.0, move_timeout_s)
        if not ok:
            return False, f"Axis {axis_name} init failed at stage 3 (zero not reached: {detail})."

        self._safe_broadcast("log", f"[MANUAL] Axis {axis_name} initialization done (max -> home -> zero).")
        return True, "ok"

    def _reset_alarm_with_retries(
        self,
        axis_name: str,
        driver: CylinderDriver,
        stage_label: str,
        max_attempts: int = 3,
    ) -> tuple[bool, str]:
        attempts = max(1, int(max_attempts))
        last_detail = "reset failed"

        for attempt in range(1, attempts + 1):
            if not driver.simulation_mode and (not driver.connected or driver.instrument is None):
                self._safe_broadcast(
                    "log",
                    f"[MANUAL] Axis {axis_name} {stage_label}: reconnect before alarm reset (attempt {attempt}/{attempts}).",
                )
                if not driver.connect():
                    last_detail = "driver reconnect failed"
                    continue

            if not driver.reset_alarm():
                last_detail = "alarm reset command failed"
                if not driver.simulation_mode and attempt < attempts:
                    driver.disconnect()
                    time.sleep(0.05)
                continue

            if driver.simulation_mode:
                return True, "ok"

            time.sleep(0.08)
            status_after = driver.get_status() or {}
            if not status_after:
                return True, "reset sent (status unavailable)"

            alarm_code_after = int(status_after.get("alarm_code", 0) or 0)
            alarm_active_after = bool(status_after.get("alarm_active", False))
            if (not alarm_active_after) and alarm_code_after == 0:
                return True, "ok"

            last_detail = f"alarm remains after reset (alarm=0x{alarm_code_after:02X})"
            if attempt < attempts:
                driver.disconnect()
                time.sleep(0.05)

        return False, last_detail

    def reset_alarm(self, axis: str = "ALL") -> tuple[bool, str]:
        axis_upper = str(axis).upper()
        if axis_upper == "ALL":
            with self.driver_lock:
                targets = [(self.axis_left, self.drv_a), (self.axis_right, self.drv_b)]
        else:
            driver, _ = self._resolve_axis(axis_upper)
            if driver is None:
                return False, f"Unknown axis: {axis}"
            targets = [(axis_upper, driver)]

        for axis_name, driver in targets:
            ok, detail = self._reset_alarm_with_retries(
                axis_name,
                driver,
                stage_label="operator alarm reset",
                max_attempts=3,
            )
            if not ok:
                return False, f"Axis {axis_name} reset alarm failed: {detail}"
            self._last_alarm_codes[axis_name] = 0

        self._safe_broadcast("log", f"[MANUAL] Alarm reset: {axis_upper}.")
        return True, "ok"

    def manual_disable(self, axis: str = "ALL") -> tuple[bool, str]:
        with self.state_lock:
            if self.state in ACTIVE_STATES:
                return False, f"Cannot disable axis while state={self.state}; stop test first."

        axis_upper = str(axis).upper()
        if axis_upper == "ALL":
            with self.driver_lock:
                targets = [(self.axis_left, self.drv_a), (self.axis_right, self.drv_b)]
        else:
            driver, _ = self._resolve_axis(axis_upper)
            if driver is None:
                return False, f"Unknown axis: {axis}"
            targets = [(axis_upper, driver)]

        for axis_name, driver in targets:
            if not driver.disable_motor():
                return False, f"Axis {axis_name} disable failed."

        self._safe_broadcast("log", f"[MANUAL] Motor disable: {axis_upper}.")
        return True, "ok"

    def _resolve_axis(self, axis: str) -> tuple[Optional[CylinderDriver], dict]:
        axis_upper = str(axis).upper()
        with self.driver_lock:
            if axis_upper == self.axis_left:
                return self.drv_a, self.config["axisA"]
            if axis_upper == self.axis_right:
                return self.drv_b, self.config["axisB"]
        return None, {}

    def _read_status_with_retries(self, driver: CylinderDriver, retries: int = 1, retry_delay_s: float = 0.03) -> dict:
        attempts = max(0, int(retries))
        for idx in range(attempts + 1):
            status = driver.get_status() or {}
            if status:
                return status
            if idx < attempts:
                time.sleep(max(0.0, float(retry_delay_s)))
        return {}

    def _validate_axis_motion_ready(
        self,
        axis_name: str,
        driver: CylinderDriver,
        require_homed: bool,
        require_ready: bool = True,
        allow_status_unavailable: bool = False,
        allow_alarm: bool = False,
    ) -> tuple[bool, str]:
        status = self._read_status_with_retries(driver, retries=1)
        if not status:
            if allow_status_unavailable:
                self._safe_broadcast("log", f"[{axis_name}] Status unavailable, continue with cautious homing flow.")
                return True, "ok"
            return False, f"Axis {axis_name} status unavailable (communication failed)."
        if bool(status.get("estop", False)):
            return False, f"Axis {axis_name} is in E-Stop state."
        if (not allow_alarm) and (bool(status.get("alarm_active", False)) or int(status.get("alarm_code", 0) or 0) != 0):
            return False, f"Axis {axis_name} has active alarm; clear alarm first."
        if require_ready and not bool(status.get("ready", False)):
            return False, f"Axis {axis_name} not ready (init incomplete, status bit14=0)."
        if require_homed and not bool(status.get("homed", False)):
            return False, f"Axis {axis_name} not homed; run initialization/home first."
        return True, "ok"

    def start_sequence(
        self,
        sequence: list,
        total_cycles: int,
        safety_limits: Optional[dict] = None,
        run_snapshot: Optional[dict] = None,
        auto_home: bool = False,
    ) -> tuple[bool, str]:
        if not sequence:
            return False, "Sequence is empty."
        required_axes = self._axes_required_by_sequence(sequence)
        normalized_limits = self._normalize_safety_limits(safety_limits)

        with self.state_lock:
            if self.state in ACTIVE_STATES:
                return False, "Engine is already running."
            self.stop_event.clear()
            self.pause_event.clear()
            self.fault_event.clear()
            self.error_reason = None
            self.state = "HOMING" if auto_home else "RUNNING"
            self.progress_current = 0
            self.progress_total = int(total_cycles)
            self.current_step_idx = -1
            self._active_axes_required = set(required_axes)
            self._active_safety_limits = normalized_limits

        self._prepare_run_record(sequence, int(total_cycles), normalized_limits, run_snapshot)
        self._broadcast_status()
        self.main_thread = threading.Thread(
            target=self._run_logic, args=(sequence, int(total_cycles), bool(auto_home)), daemon=True
        )
        self.main_thread.start()
        return True, "started"

    def pause(self) -> tuple[bool, str]:
        with self.state_lock:
            if self.state != "RUNNING":
                return False, f"Cannot pause when state={self.state}."
            self.pause_event.set()
            self.state = "PAUSED"
        self._broadcast_status()
        self._safe_broadcast("log", "Paused by operator.")
        return True, "paused"

    def resume(self) -> tuple[bool, str]:
        with self.state_lock:
            if self.state != "PAUSED":
                return False, f"Cannot resume when state={self.state}."
            self.pause_event.clear()
            self.state = "RUNNING"
        self._broadcast_status()
        self._safe_broadcast("log", "Resumed by operator.")
        return True, "resumed"

    def stop(self) -> tuple[bool, str]:
        self.stop_event.set()
        self.pause_event.clear()

        with self.state_lock:
            if self.state in {"IDLE", "STOPPED", "FINISHED"}:
                return False, f"Engine already {self.state}."
            self.state = "STOPPED"
            self.error_reason = None

        self._disable_all_motors()
        self._finalize_run_record(status="stopped", reason="STOPPED_BY_OPERATOR")
        self._broadcast_status()
        self._safe_broadcast("log", "Stopped by operator.")
        return True, "stopped"

    def shutdown(self) -> None:
        self.shutdown_event.set()
        self.stop_event.set()
        self.pause_event.clear()
        self._disable_all_motors()

    def _run_logic(self, sequence: list, total_cycles: int, auto_home: bool = False) -> None:
        if auto_home:
            self._safe_broadcast("log", f"Test starting. Target cycles: {total_cycles} (auto-homing enabled)")
            required_axes = self._axes_required_by_sequence(sequence)
            if not self._home_all_axes(required_axes):
                return
            with self.state_lock:
                if self.state == "HOMING":
                    self.state = "RUNNING"
            self._broadcast_status()
            self._safe_broadcast("log", "Auto-homing completed, entering RUNNING state.")
        else:
            self._safe_broadcast("log", f"Test starting. Target cycles: {total_cycles} (auto-homing skipped)")
        self._update_run_summary(status="running")
        left_move = f"MOVE_{self.axis_left}"
        right_move = f"MOVE_{self.axis_right}"

        for cycle in range(1, total_cycles + 1):
            if self.stop_event.is_set() or self.fault_event.is_set() or not self._wait_if_paused():
                break

            with self.state_lock:
                self.progress_current = cycle
            self._safe_broadcast("progress", {"current": cycle, "total": total_cycles})
            self._safe_broadcast("log", f"Cycle {cycle}/{total_cycles}")

            for idx, step in enumerate(sequence):
                if self.stop_event.is_set() or self.fault_event.is_set() or not self._wait_if_paused():
                    break

                with self.state_lock:
                    self.current_step_idx = idx
                self._safe_broadcast("step_update", {"step_idx": idx})

                step_type = step.get("type")
                if step_type == left_move:
                    ok, step_row = self._execute_move(self.drv_a, self.axis_left, self.config["axisA"], step)
                    if step_row:
                        self._record_run_step(cycle, idx, step_row)
                    if not ok:
                        return
                elif step_type == right_move:
                    ok, step_row = self._execute_move(self.drv_b, self.axis_right, self.config["axisB"], step)
                    if step_row:
                        self._record_run_step(cycle, idx, step_row)
                    if not ok:
                        return
                elif step_type == "DELAY":
                    delay_s = float(step.get("time", 0.0))
                    self._safe_broadcast("log", f"[Step {idx + 1}] Delay {delay_s:.3f}s")
                    if not self._wait_delay(delay_s):
                        return
                    self._record_run_step(
                        cycle,
                        idx,
                        {
                            "axis": "",
                            "target_mm": 0.0,
                            "actual_mm": 0.0,
                            "step_displacement_mm": 0.0,
                            "peak_current_ma": 0.0,
                            "peak_force_out": 0.0,
                        },
                    )
                else:
                    self._enter_error("ERROR_STEP_TYPE", f"Unknown step type: {step_type}", None, 0, "hard")
                    return

        if self.state == "ERROR":
            return
        if self.stop_event.is_set():
            self._set_state("STOPPED")
            self._finalize_run_record(status="stopped", reason="STOPPED")
            return

        self._set_state("FINISHED")
        self._finalize_run_record(status="finished", reason="FINISHED")
        self._safe_broadcast("log", "Test finished successfully.")

    def _axes_required_by_sequence(self, sequence: list) -> set[str]:
        required: set[str] = set()
        left_move = f"MOVE_{self.axis_left}"
        right_move = f"MOVE_{self.axis_right}"
        for step in sequence:
            step_type = str(step.get("type", "")).upper()
            if step_type == left_move:
                required.add(self.axis_left)
            elif step_type == right_move:
                required.add(self.axis_right)
        return required

    def _axis_is_required_in_active_run(self, axis_name: str) -> bool:
        with self.state_lock:
            if self.state not in ACTIVE_STATES:
                return True
            return str(axis_name).upper() in set(self._active_axes_required or set())

    def _execute_move(self, driver: CylinderDriver, axis_name: str, axis_cfg: dict, step: dict) -> tuple[bool, Optional[dict[str, float | str]]]:
        pos_mm = float(step["pos"])
        speed_pct = float(step["speed"])
        force_pct = float(step["force"])
        pos_limit = _axis_position_limit_mm(axis_cfg, 30.0)
        if pos_mm < 0.0 or pos_mm > pos_limit:
            self._enter_error(
                "ERROR_POSITION_LIMIT",
                f"Axis {axis_name} target={pos_mm:.2f}mm exceeds stroke limit 0..{pos_limit:.2f}mm.",
                axis_name,
                0,
                "hard",
            )
            return False, None

        accel_pct = float(step.get("accel_pct", axis_cfg.get("accel_pct", 50.0)))
        accel_pct = max(0.0, min(100.0, accel_pct))
        push_stroke_mm = max(0.0, float(step.get("push_stroke_mm", 0.0)))

        ready_ok, reason = self._validate_axis_motion_ready(axis_name, driver, require_homed=True)
        if not ready_ok:
            self._enter_error("ERROR_NOT_READY", reason, axis_name, 0, "hard")
            return False, None

        self._safe_broadcast("log", f"[{axis_name}] Move to {pos_mm:.2f}mm speed={speed_pct:.1f}% force={force_pct:.1f}%")

        status_before = driver.get_status() or {}
        start_pos_mm = float(status_before.get("pos_mm", 0.0))

        if not driver.enable_motor(True):
            self._enter_error("ERROR_ENABLE", f"Axis {axis_name} enable failed before move.", axis_name, 0, "hard")
            return False, None

        if not driver.move(
            pos_mm,
            speed_pct,
            force_pct,
            max_speed_mm_s=float(axis_cfg.get("max_speed_mm_s", 300.0)),
            accel_pct=accel_pct,
            push_stroke_mm=push_stroke_mm,
        ):
            self._enter_error("ERROR_MOVE_CMD", f"Axis {axis_name} move command failed.", axis_name, 0, "hard")
            return False, None

        move_ok, move_metrics = self._wait_arrival(driver, axis_name, pos_mm, timeout_s=30.0)
        if not move_ok:
            return False, move_metrics
        return True, {
            "axis": axis_name,
            "target_mm": pos_mm,
            "actual_mm": float(move_metrics.get("actual_mm", pos_mm)),
            "step_displacement_mm": abs(float(move_metrics.get("actual_mm", pos_mm)) - start_pos_mm),
            "peak_current_ma": float(move_metrics.get("peak_current_ma", 0.0)),
            "peak_force_out": float(move_metrics.get("peak_force_out", 0.0)),
        }

    def _wait_delay(self, delay_s: float) -> bool:
        deadline = time.time() + max(0.0, delay_s)
        while time.time() < deadline:
            if self.stop_event.is_set() or self.fault_event.is_set() or self.shutdown_event.is_set():
                return False
            if not self._wait_if_paused():
                return False
            time.sleep(min(0.1, deadline - time.time()))
        return True

    def _wait_arrival(self, driver: CylinderDriver, axis_name: str, target_mm: float, timeout_s: float) -> tuple[bool, dict]:
        deadline = time.time() + timeout_s
        peak_current_ma = 0.0
        peak_force_out = 0.0
        actual_mm = 0.0
        while time.time() < deadline:
            if self.stop_event.is_set() or self.fault_event.is_set() or self.shutdown_event.is_set():
                return False, {
                    "actual_mm": actual_mm,
                    "peak_current_ma": peak_current_ma,
                    "peak_force_out": peak_force_out,
                }
            if not self._wait_if_paused():
                return False, {
                    "actual_mm": actual_mm,
                    "peak_current_ma": peak_current_ma,
                    "peak_force_out": peak_force_out,
                }

            status = driver.get_status() or {}
            pos_mm = float(status.get("pos_mm", 0.0))
            actual_mm = pos_mm
            current_ma = max(0.0, float(status.get("current_ma", 0.0) or 0.0))
            force_out = max(0.0, float(status.get("force_pct_out", 0.0) or 0.0))
            peak_current_ma = max(peak_current_ma, current_ma)
            peak_force_out = max(peak_force_out, force_out)

            limit_ma = self._active_safety_limits.get(axis_name)
            if limit_ma is not None and current_ma > limit_ma:
                self._enter_error(
                    "ERROR_OVERCURRENT",
                    f"Axis {axis_name} overcurrent: {current_ma:.1f}mA exceeds limit {limit_ma:.1f}mA.",
                    axis_name,
                    0,
                    "hard",
                )
                return False, {
                    "actual_mm": actual_mm,
                    "peak_current_ma": peak_current_ma,
                    "peak_force_out": peak_force_out,
                }
            if bool(status.get("reached", False)) and abs(pos_mm - target_mm) <= 0.5:
                return True, {
                    "actual_mm": actual_mm,
                    "peak_current_ma": peak_current_ma,
                    "peak_force_out": peak_force_out,
                }
            time.sleep(0.05)

        self._enter_error("ERROR_TIMEOUT", f"Axis {axis_name} move timeout at target={target_mm:.2f}mm.", axis_name, 0, "hard")
        return False, {
            "actual_mm": actual_mm,
            "peak_current_ma": peak_current_ma,
            "peak_force_out": peak_force_out,
        }

    def _wait_manual_arrival(self, driver: CylinderDriver, target_mm: float, timeout_s: float) -> tuple[bool, str]:
        deadline = time.time() + max(0.1, float(timeout_s))
        last_pos = 0.0
        while time.time() < deadline:
            status = driver.get_status() or {}
            if not status:
                time.sleep(0.05)
                continue
            last_pos = float(status.get("pos_mm", 0.0))
            if bool(status.get("alarm_active", False)):
                alarm_code = int(status.get("alarm_code", 0) or 0)
                return False, f"alarm=0x{alarm_code:02X}"
            if bool(status.get("reached", False)) and abs(last_pos - target_mm) <= 0.6:
                return True, "ok"
            time.sleep(0.05)
        return False, f"timeout at pos={last_pos:.2f}mm target={target_mm:.2f}mm"

    def _normalize_safety_limits(self, safety_limits: Optional[dict]) -> Dict[str, Optional[float]]:
        limits: Dict[str, Optional[float]] = {self.axis_left: None, self.axis_right: None}
        if not isinstance(safety_limits, dict):
            return limits
        for axis_name in (self.axis_left, self.axis_right):
            raw = safety_limits.get(axis_name)
            if raw is None:
                raw = safety_limits.get(f"axis{axis_name}")
            if raw is None:
                continue
            try:
                value = float(raw)
            except (TypeError, ValueError):
                continue
            if value > 0:
                limits[axis_name] = value
        return limits

    def _prepare_run_record(
        self,
        sequence: list,
        total_cycles: int,
        safety_limits: Dict[str, Optional[float]],
        run_snapshot: Optional[dict],
    ) -> None:
        try:
            os.makedirs(self._runs_root, exist_ok=True)
            run_id = f"{self.group_name}_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:8]}"
            run_dir = os.path.join(self._runs_root, run_id)
            os.makedirs(run_dir, exist_ok=True)
            steps_path = os.path.join(run_dir, "steps.csv")
            summary_path = os.path.join(run_dir, "summary.json")
            with open(steps_path, "w", encoding="utf-8", newline="") as csv_file:
                writer = csv.writer(csv_file)
                writer.writerow(
                    [
                        "timestamp",
                        "group",
                        "cycle",
                        "step_idx",
                        "axis",
                        "target_mm",
                        "actual_mm",
                        "step_displacement_mm",
                        "peak_current_ma",
                        "peak_force_out",
                    ]
                )
            summary = {
                "run_id": run_id,
                "group": self.group_name,
                "status": "queued",
                "reason": None,
                "error_message": None,
                "started_at": datetime.now(timezone.utc).isoformat(),
                "finished_at": None,
                "cycles_total": int(total_cycles),
                "cycles_completed": 0,
                "sequence_length": len(sequence),
                "sequence": copy.deepcopy(sequence),
                "safety_limits_ma": {k: v for k, v in safety_limits.items() if v is not None},
                "run_snapshot": copy.deepcopy(run_snapshot) if isinstance(run_snapshot, dict) else {},
                "config": copy.deepcopy(self.config),
                "files": {"steps_csv": "steps.csv", "summary_json": "summary.json"},
            }
            with open(summary_path, "w", encoding="utf-8") as summary_file:
                json.dump(summary, summary_file, ensure_ascii=True, indent=2)
            self._active_run = {
                "run_id": run_id,
                "run_dir": run_dir,
                "steps_path": steps_path,
                "summary_path": summary_path,
                "summary": summary,
            }
        except Exception as exc:
            self._active_run = None
            self._safe_broadcast("log", f"[RUN] Recorder disabled due to init error: {exc}")

    def _record_run_step(self, cycle: int, step_idx: int, row: dict[str, float | str]) -> None:
        if not self._active_run:
            return
        try:
            with open(self._active_run["steps_path"], "a", encoding="utf-8", newline="") as csv_file:
                writer = csv.writer(csv_file)
                writer.writerow(
                    [
                        datetime.now(timezone.utc).isoformat(),
                        self.group_name,
                        int(cycle),
                        int(step_idx),
                        str(row.get("axis", "")),
                        float(row.get("target_mm", 0.0) or 0.0),
                        float(row.get("actual_mm", 0.0) or 0.0),
                        float(row.get("step_displacement_mm", 0.0) or 0.0),
                        float(row.get("peak_current_ma", 0.0) or 0.0),
                        float(row.get("peak_force_out", 0.0) or 0.0),
                    ]
                )
            if self._active_run.get("summary"):
                self._active_run["summary"]["cycles_completed"] = max(
                    int(self._active_run["summary"].get("cycles_completed", 0)),
                    int(cycle),
                )
                self._write_run_summary()
        except Exception as exc:
            self._safe_broadcast("log", f"[RUN] Failed to append step record: {exc}")

    def _update_run_summary(self, status: Optional[str] = None) -> None:
        if not self._active_run or not self._active_run.get("summary"):
            return
        if status:
            self._active_run["summary"]["status"] = str(status)
        self._active_run["summary"]["cycles_completed"] = int(self.progress_current)
        self._write_run_summary()

    def _finalize_run_record(self, status: str, reason: Optional[str] = None, error_message: Optional[str] = None) -> None:
        if not self._active_run or not self._active_run.get("summary"):
            return
        self._active_run["summary"]["status"] = str(status)
        self._active_run["summary"]["reason"] = reason
        self._active_run["summary"]["error_message"] = error_message
        self._active_run["summary"]["finished_at"] = datetime.now(timezone.utc).isoformat()
        self._active_run["summary"]["cycles_completed"] = int(self.progress_current)
        self._write_run_summary()
        self._active_run = None

    def _write_run_summary(self) -> None:
        if not self._active_run:
            return
        try:
            with open(self._active_run["summary_path"], "w", encoding="utf-8") as summary_file:
                json.dump(self._active_run["summary"], summary_file, ensure_ascii=True, indent=2)
        except Exception:
            pass

    def _wait_if_paused(self) -> bool:
        while self.pause_event.is_set():
            if self.stop_event.is_set() or self.fault_event.is_set() or self.shutdown_event.is_set():
                return False
            time.sleep(0.05)
        return True

    def _home_all_axes(self, required_axes: Optional[set[str]] = None) -> bool:
        required_axes = set(required_axes or {self.axis_left, self.axis_right})
        for axis_name, driver, axis_cfg in [
            (self.axis_left, self.drv_a, self.config["axisA"]),
            (self.axis_right, self.drv_b, self.config["axisB"]),
        ]:
            if axis_name not in required_axes:
                self._safe_broadcast("log", f"[{axis_name}] Homing skipped (axis not used in sequence).")
                continue
            if self.stop_event.is_set() or self.fault_event.is_set() or self.shutdown_event.is_set():
                return False

            ready_ok, reason = self._validate_axis_motion_ready(
                axis_name,
                driver,
                require_homed=False,
                require_ready=False,
                allow_status_unavailable=True,
            )
            if not ready_ok:
                self._enter_error("ERROR_NOT_READY", reason, axis_name, 0, "hard")
                return False

            direction = int(axis_cfg.get("home_direction", 0))
            timeout_s = float(axis_cfg.get("home_timeout_s", 20.0))
            self._safe_broadcast("log", f"[{axis_name}] Homing start (dir={direction}).")
            allow_driver_reconnect = not self._axes_share_port()

            if not driver.home(
                direction=direction,
                timeout_s=timeout_s,
                allow_reconnect_retry=allow_driver_reconnect,
            ):
                detail = ""
                try:
                    detail = str(driver.get_last_home_error() or "").strip()
                except Exception:
                    detail = ""

                detail_lower = detail.lower()
                # If timeout happens, retry once in opposite direction for misconfigured home direction.
                if "timeout" in detail_lower and not self.stop_event.is_set() and not self.fault_event.is_set():
                    opposite = 0 if direction == 1 else 1
                    self._safe_broadcast(
                        "log",
                        f"[{axis_name}] Homing retry with opposite direction (dir={opposite}) after timeout.",
                    )
                    if driver.home(
                        direction=opposite,
                        timeout_s=timeout_s,
                        allow_reconnect_retry=allow_driver_reconnect,
                    ):
                        self._safe_broadcast("log", f"[{axis_name}] Homing done after opposite-direction retry.")
                        continue
                    try:
                        retry_detail = str(driver.get_last_home_error() or "").strip()
                    except Exception:
                        retry_detail = ""
                    if retry_detail:
                        detail = f"{detail} | retry dir={opposite}: {retry_detail}"

                if detail:
                    self._enter_error(
                        "ERROR_HOME_TIMEOUT",
                        f"Axis {axis_name} homing failed or timed out. detail: {detail}",
                        axis_name,
                        0,
                        "hard",
                    )
                else:
                    self._enter_error("ERROR_HOME_TIMEOUT", f"Axis {axis_name} homing failed or timed out.", axis_name, 0, "hard")
                return False

            self._safe_broadcast("log", f"[{axis_name}] Homing done.")

        return True

    def _monitor_loop(self) -> None:
        last_reconnect_attempt: Dict[str, float] = {self.axis_left: 0.0, self.axis_right: 0.0}

        while not self.shutdown_event.is_set():
            try:
                with self.driver_lock:
                    status_a = self.drv_a.get_status() or {}
                    status_b = self.drv_b.get_status() or {}

                self._safe_broadcast(
                    "telemetry",
                    {"state": self.state, f"cyl{self.axis_left}": status_a, f"cyl{self.axis_right}": status_b},
                )

                self._update_comm_health(self.axis_left, status_a)
                self._update_comm_health(self.axis_right, status_b)

                self._check_axis_faults(self.axis_left, self.drv_a, status_a)
                self._check_axis_faults(self.axis_right, self.drv_b, status_b)

                if self.state not in ACTIVE_STATES:
                    self._try_reconnect_axis(
                        self.axis_left, self.drv_a, status_a, last_reconnect_attempt
                    )
                    self._try_reconnect_axis(
                        self.axis_right, self.drv_b, status_b, last_reconnect_attempt
                    )
            except Exception as exc:
                logging.error("Monitor loop error: %s", exc)
            time.sleep(0.1)

    def _try_reconnect_axis(
        self,
        axis_name: str,
        driver: CylinderDriver,
        status: dict,
        last_attempt: Dict[str, float],
    ) -> None:
        if driver.simulation_mode:
            return
        if status:
            return
        if driver.connected:
            return
        now = time.time()
        if now - last_attempt.get(axis_name, 0.0) < COMM_RECONNECT_INTERVAL_S:
            return
        last_attempt[axis_name] = now
        try:
            driver.disconnect()
            if driver.connect():
                self._safe_broadcast(
                    "log", f"[{axis_name}] Auto-reconnected after communication loss."
                )
                with self.state_lock:
                    self._comm_failures[axis_name] = 0
                    self._comm_last_ok_ts[axis_name] = now
        except Exception:
            pass

    def _update_comm_health(self, axis_name: str, status: dict) -> None:
        now = time.time()
        with self.state_lock:
            simulation_mode = bool(self.config.get("simulation_mode", True))
            state = self.state
            already_error = self.state == "ERROR"
            has_status = bool(status)
            axis_required = str(axis_name).upper() in set(self._active_axes_required or set())

            if state not in ACTIVE_STATES:
                self._comm_failures[axis_name] = 0
                if has_status or simulation_mode:
                    self._comm_last_ok_ts[axis_name] = now
                return

            if simulation_mode or has_status or (state in ACTIVE_STATES and not axis_required):
                self._comm_failures[axis_name] = 0
                self._comm_last_ok_ts[axis_name] = now
                return

            failures = int(self._comm_failures.get(axis_name, 0)) + 1
            self._comm_failures[axis_name] = failures

        if already_error:
            return
        if state in ACTIVE_STATES and failures >= self._comm_failure_threshold:
            self._enter_error(
                "ERROR_COMM_LOSS",
                f"Axis {axis_name} communication lost ({failures} consecutive read failures).",
                axis_name,
                0,
                "hard",
            )

    def _check_axis_faults(self, axis_name: str, driver: CylinderDriver, status: dict) -> None:
        if not status:
            return

        with self.state_lock:
            state = self.state
            axis_required = str(axis_name).upper() in set(self._active_axes_required or set())
            current_limit_ma = self._active_safety_limits.get(str(axis_name).upper())
        active_run = (state in ACTIVE_STATES) and axis_required

        current_ma = max(0.0, float(status.get("current_ma", 0.0) or 0.0))
        if active_run and current_limit_ma is not None and current_ma > current_limit_ma:
            self._enter_error(
                "ERROR_OVERCURRENT",
                f"Axis {axis_name} overcurrent: {current_ma:.1f}mA exceeds limit {current_limit_ma:.1f}mA.",
                axis_name,
                0,
                "hard",
            )
            return

        if status.get("estop"):
            if active_run:
                driver.disable_motor()
                self._enter_error("ERROR_ESTOP", f"Axis {axis_name} entered E-Stop state.", axis_name, int(status.get("alarm_code", 0)), "hard")
            else:
                self._safe_broadcast("log", f"[{axis_name}] E-Stop detected while state={state}; waiting for manual recovery.")
            return

        alarm_code = int(status.get("alarm_code", 0) or 0)
        if alarm_code == 0:
            self._last_alarm_codes[axis_name] = 0
            return

        if self._last_alarm_codes.get(axis_name) == alarm_code:
            return

        self._last_alarm_codes[axis_name] = alarm_code

        if alarm_code in SOFT_CLEAR_ALARMS:
            if active_run:
                driver.reset_alarm()
                self._enter_error("ERROR_ALARM_SOFT", f"Axis {axis_name} alarm 0x{alarm_code:02X} (soft-clear class).", axis_name, alarm_code, "soft")
            else:
                self._safe_broadcast("log", f"[{axis_name}] alarm 0x{alarm_code:02X} detected while state={state}; manual flow may auto-clear.")
            return
        if alarm_code in HARD_CLEAR_ALARMS:
            if active_run:
                self._enter_error("ERROR_HARD_FAULT", f"Axis {axis_name} alarm 0x{alarm_code:02X} (hard-clear class).", axis_name, alarm_code, "hard")
            else:
                self._safe_broadcast("log", f"[{axis_name}] hard alarm 0x{alarm_code:02X} detected while state={state}; manual intervention required.")
            return

        if active_run:
            self._enter_error("ERROR_ALARM_UNKNOWN", f"Axis {axis_name} alarm 0x{alarm_code:02X}.", axis_name, alarm_code, "hard")
        else:
            self._safe_broadcast("log", f"[{axis_name}] alarm 0x{alarm_code:02X} detected while state={state}.")

    def _enter_error(self, reason: str, message: str, axis: Optional[str], alarm_code: int, severity: str) -> None:
        with self.state_lock:
            if self.state == "ERROR":
                return
            self.error_reason = reason
            self.state = "ERROR"

        self.fault_event.set()
        self.stop_event.set()
        self.pause_event.clear()
        self._disable_all_motors()
        self._finalize_run_record(status="error", reason=reason, error_message=message)

        alarm_desc = get_alarm_description(alarm_code) if alarm_code else ""
        self._safe_broadcast(
            "alarm",
            {
                "axis": axis,
                "code": alarm_code,
                "severity": severity,
                "reason": reason,
                "message": message,
                "description": alarm_desc,
            },
        )
        self._safe_broadcast("log", message)
        self._broadcast_status()

    def _disable_all_motors(self) -> None:
        with self.driver_lock:
            drivers = (self.drv_a, self.drv_b)
        for driver in drivers:
            try:
                driver.disable_motor()
            except Exception:
                pass

    def _set_state(self, new_state: str, reason: Optional[str] = None) -> None:
        with self.state_lock:
            self.state = new_state
            if reason is not None:
                self.error_reason = reason
            if new_state in {"IDLE", "FINISHED", "STOPPED"}:
                self.current_step_idx = -1
                self._active_axes_required = {self.axis_left, self.axis_right}
                self._active_safety_limits = {self.axis_left: None, self.axis_right: None}
        self._broadcast_status()

    def _broadcast_status(self) -> None:
        with self.state_lock:
            payload = {
                "state": self.state,
                "reason": self.error_reason,
                "progress": {"current": self.progress_current, "total": self.progress_total},
                "step_idx": self.current_step_idx,
            }
        self._safe_broadcast("status", payload)

    def _safe_broadcast(self, type_: str, payload: object) -> None:
        try:
            self.broadcast(type_, payload)
        except Exception:
            pass

    def _reset_comm_health(self) -> None:
        now = time.time() if self.config.get("simulation_mode", True) else None
        with self.state_lock:
            self._comm_failures = {self.axis_left: 0, self.axis_right: 0}
            self._comm_last_ok_ts = {self.axis_left: now, self.axis_right: now}

    def list_runs(self, limit: int = 50) -> list[dict]:
        rows: list[dict] = []
        if not os.path.isdir(self._runs_root):
            return rows
        for run_id in os.listdir(self._runs_root):
            run_dir = os.path.join(self._runs_root, run_id)
            summary_path = os.path.join(run_dir, "summary.json")
            if not os.path.isfile(summary_path):
                continue
            try:
                with open(summary_path, "r", encoding="utf-8") as summary_file:
                    summary = json.load(summary_file)
                rows.append(
                    {
                        "run_id": summary.get("run_id", run_id),
                        "group": summary.get("group"),
                        "status": summary.get("status"),
                        "reason": summary.get("reason"),
                        "started_at": summary.get("started_at"),
                        "finished_at": summary.get("finished_at"),
                        "cycles_total": summary.get("cycles_total"),
                        "cycles_completed": summary.get("cycles_completed"),
                    }
                )
            except Exception:
                continue
        rows.sort(key=lambda row: str(row.get("started_at") or ""), reverse=True)
        return rows[: max(1, int(limit))]

    def get_run(self, run_id: str) -> Optional[dict]:
        normalized = str(run_id or "").strip()
        if not normalized:
            return None
        summary_path = os.path.join(self._runs_root, normalized, "summary.json")
        steps_path = os.path.join(self._runs_root, normalized, "steps.csv")
        if not os.path.isfile(summary_path):
            return None
        try:
            with open(summary_path, "r", encoding="utf-8") as summary_file:
                summary = json.load(summary_file)
        except Exception:
            return None
        return {
            "run_id": normalized,
            "summary": summary,
            "files": {
                "summary_json": summary_path,
                "steps_csv": steps_path if os.path.isfile(steps_path) else None,
            },
        }


class MultiGroupEngine:
    def __init__(
        self,
        broadcast_func: Callable[[str, object], None],
        config: Optional[dict] = None,
        start_monitor: bool = True,
    ):
        self.broadcast = broadcast_func
        self.state_lock = threading.Lock()

        self.config = self._normalize_full_config(config)
        self.groups: dict[str, PairEngine] = {}
        self._telemetry_cache: dict[str, dict] = {
            "g1": {"state": "IDLE", "cylA": {}, "cylB": {}},
            "g2": {"state": "IDLE", "cylC": {}, "cylD": {}},
        }
        self._build_groups(start_monitor=start_monitor)
        self._broadcast_groups_status()

    def _normalize_full_config(self, config: Optional[dict]) -> dict:
        config = config or {}
        return {
            "simulation_mode": bool(config.get("simulation_mode", True)),
            "axisA": _normalize_axis_cfg(config.get("axisA", {}), "COM3", 1),
            "axisB": _normalize_axis_cfg(config.get("axisB", {}), "COM4", 2),
            "axisC": _normalize_axis_cfg(config.get("axisC", {}), "COM5", 3),
            "axisD": _normalize_axis_cfg(config.get("axisD", {}), "COM6", 4),
        }

    def _build_groups(self, start_monitor: bool) -> None:
        g1 = PairEngine(
            broadcast_func=lambda t, p: self._handle_group_event("g1", t, p),
            config=self._pair_config_from_full("A", "B", self.config),
            start_monitor=start_monitor,
            axis_labels=("A", "B"),
            group_name="g1",
        )
        try:
            g2 = PairEngine(
                broadcast_func=lambda t, p: self._handle_group_event("g2", t, p),
                config=self._pair_config_from_full("C", "D", self.config),
                start_monitor=start_monitor,
                axis_labels=("C", "D"),
                group_name="g2",
            )
        except Exception:
            g1.shutdown()
            raise
        self.groups = {"g1": g1, "g2": g2}

    def _pair_config_from_full(self, axis_1: str, axis_2: str, cfg: dict) -> dict:
        return {
            "simulation_mode": bool(cfg.get("simulation_mode", True)),
            "axisA": copy.deepcopy(cfg[f"axis{axis_1}"]),
            "axisB": copy.deepcopy(cfg[f"axis{axis_2}"]),
        }

    def _handle_group_event(self, group: str, type_: str, payload: object) -> None:
        if type_ == "log":
            self._safe_broadcast("log", f"[{group.upper()}] {payload}")
        elif type_ == "alarm":
            if isinstance(payload, dict):
                self._safe_broadcast("alarm", {**payload, "group": group})
            else:
                self._safe_broadcast("alarm", {"group": group, "message": str(payload)})

        if group == "g1" and type_ in {"status", "progress", "step_update", "telemetry"}:
            self._safe_broadcast(type_, payload)

        if type_ in {"status", "progress", "step_update"}:
            group_payload = payload if not isinstance(payload, dict) else {**payload, "group": group}
            self._safe_broadcast(f"group_{type_}", group_payload)

        self._safe_broadcast("group_event", {"group": group, "type": type_, "payload": payload})

        if type_ == "status":
            self._broadcast_groups_status()
        elif type_ == "telemetry":
            if isinstance(payload, dict):
                cached = {"state": payload.get("state")}
                if group == "g1":
                    cached["cylA"] = payload.get("cylA", {})
                    cached["cylB"] = payload.get("cylB", {})
                else:
                    cached["cylC"] = payload.get("cylC", {})
                    cached["cylD"] = payload.get("cylD", {})
                self._telemetry_cache[group] = cached
            self._broadcast_telemetry_all()

    def _safe_broadcast(self, type_: str, payload: object) -> None:
        try:
            self.broadcast(type_, payload)
        except Exception:
            pass

    def _broadcast_groups_status(self) -> None:
        self._safe_broadcast("groups_status", self.get_groups_snapshot())

    def _broadcast_telemetry_all(self) -> None:
        self._safe_broadcast("telemetry_all", self.get_telemetry_snapshot())

    def _is_any_group_active(self) -> bool:
        return any(engine.get_snapshot()["state"] in ACTIVE_STATES for engine in self.groups.values())

    def get_snapshot(self, group: str = "g1") -> dict:
        group_key = self._normalize_group(group)
        return self.groups[group_key].get_snapshot()

    def get_groups_snapshot(self) -> dict:
        return {"g1": self.groups["g1"].get_snapshot(), "g2": self.groups["g2"].get_snapshot()}

    def get_telemetry_snapshot(self) -> dict:
        return {
            "g1": {
                "state": self._telemetry_cache.get("g1", {}).get("state", "IDLE"),
                "cylA": copy.deepcopy(self._telemetry_cache.get("g1", {}).get("cylA", {})),
                "cylB": copy.deepcopy(self._telemetry_cache.get("g1", {}).get("cylB", {})),
            },
            "g2": {
                "state": self._telemetry_cache.get("g2", {}).get("state", "IDLE"),
                "cylC": copy.deepcopy(self._telemetry_cache.get("g2", {}).get("cylC", {})),
                "cylD": copy.deepcopy(self._telemetry_cache.get("g2", {}).get("cylD", {})),
            },
        }

    def apply_config(self, new_config: dict) -> None:
        normalized = self._normalize_full_config(new_config)
        new_g1 = self._pair_config_from_full("A", "B", normalized)
        new_g2 = self._pair_config_from_full("C", "D", normalized)
        self._apply_group_configs(
            new_g1,
            new_g2,
            normalized,
            log_message="Runtime configuration updated for all groups.",
        )

    def _apply_group_configs(
        self,
        new_g1: dict,
        new_g2: dict,
        normalized_full: dict,
        log_message: str = "Runtime configuration updated for all groups.",
    ) -> None:
        normalized_full = self._normalize_full_config(normalized_full)

        with self.state_lock:
            if self._is_any_group_active():
                raise RuntimeError("Cannot reconfigure while any group is active.")

        old_config = copy.deepcopy(self.config)
        old_g1 = self._pair_config_from_full("A", "B", old_config)
        old_g2 = self._pair_config_from_full("C", "D", old_config)

        try:
            self.groups["g1"].apply_config(new_g1)
            self.groups["g2"].apply_config(new_g2)
        except RuntimeError as exc:
            try:
                self.groups["g1"].apply_config(old_g1)
                self.groups["g2"].apply_config(old_g2)
            except RuntimeError:
                pass
            raise RuntimeError(str(exc)) from exc

        with self.state_lock:
            self.config = normalized_full

        self._safe_broadcast("log", log_message)
        self._broadcast_groups_status()

    def auto_connect(self, slave_id_start: int = 1, slave_id_end: int = 8, preferred_config: Optional[dict] = None) -> dict:
        logs: list[str] = []
        start = max(1, int(slave_id_start))
        end = min(247, int(slave_id_end))
        if start > end:
            return {"connected": False, "config": self.config, "logs": ["Invalid slave id scan range."]}

        with self.state_lock:
            if self._is_any_group_active():
                return {
                    "connected": False,
                    "config": self.config,
                    "logs": ["Cannot auto-connect while any group is active."],
                }

        preferred = self._normalize_full_config(preferred_config or self.config)
        prefs = {k: int(preferred[f"axis{k}"]["slave_id"]) for k in ("A", "B", "C", "D")}

        port_rows = enumerate_serial_ports()
        port_names = sorted([row.get("port", "") for row in port_rows if row.get("port")])
        if not port_names:
            return {"connected": False, "config": self.config, "logs": ["No serial ports discovered."]}
        logs.append(f"Discovered ports: {', '.join(port_names)}")

        prioritized_ids = self._build_prioritized_probe_ids(start, end, prefs)
        logs.append(f"Probe phase 1 IDs: {prioritized_ids}")
        alive_by_port = self._scan_ports_for_alive(port_names, prioritized_ids, timeout_s=0.12)
        fast_result = self._try_auto_connect_candidates(alive_by_port, preferred, prefs, logs)
        if fast_result.get("connected"):
            return fast_result

        expanded_ids = [sid for sid in range(start, end + 1) if sid not in prioritized_ids]
        if expanded_ids:
            logs.append(f"Probe phase 2 IDs: {expanded_ids}")
            alive_by_port = self._scan_ports_for_alive(
                port_names,
                expanded_ids,
                timeout_s=0.18,
                base_alive_by_port=alive_by_port,
            )

        full_result = self._try_auto_connect_candidates(alive_by_port, preferred, prefs, logs)
        if full_result.get("connected"):
            return full_result

        logs.append("Auto-connect failed for all candidates.")
        return {
            "connected": False,
            "config": self.config,
            "logs": logs,
            "mode": "none",
            "axis_status": self._build_axis_status_from_config(),
        }

    @staticmethod
    def _build_prioritized_probe_ids(start: int, end: int, prefs: dict[str, int]) -> list[int]:
        ids: list[int] = []
        for axis in ("A", "B", "C", "D"):
            sid = int(prefs.get(axis, 0))
            if start <= sid <= end and sid not in ids:
                ids.append(sid)
        return ids

    def _scan_ports_for_alive(
        self,
        port_names: list[str],
        slave_ids: list[int],
        timeout_s: float,
        base_alive_by_port: Optional[dict[str, list[int]]] = None,
    ) -> dict[str, list[int]]:
        alive_by_port: dict[str, list[int]] = {}
        for port, values in (base_alive_by_port or {}).items():
            alive_by_port[port] = sorted(set(int(v) for v in values))

        for port in port_names:
            alive = set(alive_by_port.get(port, []))
            for slave_id in slave_ids:
                if CylinderDriver.probe(port, int(slave_id), timeout_s=timeout_s):
                    alive.add(int(slave_id))
            if alive:
                alive_by_port[port] = sorted(alive)
        return alive_by_port

    def _try_auto_connect_candidates(
        self,
        alive_by_port: dict[str, list[int]],
        preferred: dict,
        prefs: dict[str, int],
        logs: list[str],
    ) -> dict:
        if not alive_by_port:
            logs.append("No reachable device found on discovered ports.")
            return {"connected": False, "config": self.config, "logs": logs}

        for port in sorted(alive_by_port.keys()):
            logs.append(f"Port {port} responded for slave(s): {alive_by_port[port]}")

        candidate_configs = self._build_four_axis_candidates(alive_by_port, prefs, preferred)
        if candidate_configs:
            for score, reason, candidate in candidate_configs:
                logs.append(
                    f"Trying {reason}: A={candidate['axisA']['port']}/id{candidate['axisA']['slave_id']} "
                    f"B={candidate['axisB']['port']}/id{candidate['axisB']['slave_id']} "
                    f"C={candidate['axisC']['port']}/id{candidate['axisC']['slave_id']} "
                    f"D={candidate['axisD']['port']}/id{candidate['axisD']['slave_id']} score={score}"
                )
                try:
                    self.apply_config(candidate)
                    logs.append("Auto-connect succeeded (four-axis mode).")
                    return {
                        "connected": True,
                        "config": self.config,
                        "logs": logs,
                        "mode": "four_axis",
                        "axis_status": self._build_axis_status_from_config(),
                    }
                except RuntimeError as exc:
                    logs.append(f"Candidate failed: {exc}")
            logs.append("Four-axis auto-connect failed for all candidates.")
        else:
            logs.append("No valid four-axis mapping candidate generated.")

        logs.append("Trying AB-only fallback (g2 simulation).")
        fallback_result = self._auto_connect_ab_only(alive_by_port, preferred, prefs, logs)
        if fallback_result.get("connected"):
            return fallback_result

        logs.append("Trying single-axis fallback.")
        single_result = self._auto_connect_single_axis(alive_by_port, preferred, prefs, logs)
        if single_result.get("connected"):
            return single_result

        return {"connected": False, "config": self.config, "logs": logs}

    def _auto_connect_ab_only(
        self,
        alive_by_port: dict[str, list[int]],
        preferred: dict,
        prefs: dict[str, int],
        logs: list[str],
    ) -> dict:
        ab_candidates = self._build_pair_candidates(alive_by_port, "A", "B", prefs["A"], prefs["B"])
        if not ab_candidates:
            logs.append("No valid AB mapping candidate generated.")
            return {"connected": False, "config": self.config, "logs": logs}

        for score, reason, map_ab in ab_candidates:
            port_a, slave_a = map_ab["A"]
            port_b, slave_b = map_ab["B"]
            full_candidate = self._normalize_full_config(
                {
                    "simulation_mode": False,
                    "axisA": {**preferred["axisA"], "port": port_a, "slave_id": int(slave_a), "axis_mode": "hardware"},
                    "axisB": {**preferred["axisB"], "port": port_b, "slave_id": int(slave_b), "axis_mode": "hardware"},
                    "axisC": {**preferred["axisC"], "axis_mode": "simulation"},
                    "axisD": {**preferred["axisD"], "axis_mode": "simulation"},
                }
            )
            g1_cfg = {
                "simulation_mode": False,
                "axisA": copy.deepcopy(full_candidate["axisA"]),
                "axisB": copy.deepcopy(full_candidate["axisB"]),
            }
            g2_cfg = {
                "simulation_mode": True,
                "axisA": copy.deepcopy(full_candidate["axisC"]),
                "axisB": copy.deepcopy(full_candidate["axisD"]),
            }

            logs.append(
                f"Trying AB-only {reason}: A={port_a}/id{slave_a} B={port_b}/id{slave_b} score={score} "
                f"(g2 simulation)"
            )
            try:
                self._apply_group_configs(
                    g1_cfg,
                    g2_cfg,
                    full_candidate,
                    log_message="Runtime configuration updated: g1 hardware connected, g2 simulation mode.",
                )
                logs.append("Auto-connect succeeded (AB-only mode).")
                return {
                    "connected": True,
                    "config": self.config,
                    "logs": logs,
                    "mode": "ab_only",
                    "axis_status": self._build_axis_status_from_config(),
                }
            except RuntimeError as exc:
                logs.append(f"AB-only candidate failed: {exc}")

        logs.append("AB-only auto-connect failed.")
        return {"connected": False, "config": self.config, "logs": logs}

    def _auto_connect_single_axis(
        self,
        alive_by_port: dict[str, list[int]],
        preferred: dict,
        prefs: dict[str, int],
        logs: list[str],
    ) -> dict:
        axis_order = ["A", "B", "C", "D"]
        for axis in axis_order:
            pref_id = int(prefs[axis])
            candidates: list[tuple[str, int, int]] = []
            for port in sorted(alive_by_port.keys()):
                for sid in alive_by_port.get(port, []):
                    sid_i = int(sid)
                    score = 2 if sid_i == pref_id else 0
                    candidates.append((port, sid_i, score))
            if not candidates:
                continue
            candidates.sort(key=lambda row: (-row[2], row[0], row[1]))

            for port, sid, score in candidates:
                full_candidate = self._normalize_full_config(
                    {
                        "simulation_mode": False,
                        "axisA": {**preferred["axisA"], "axis_mode": "simulation"},
                        "axisB": {**preferred["axisB"], "axis_mode": "simulation"},
                        "axisC": {**preferred["axisC"], "axis_mode": "simulation"},
                        "axisD": {**preferred["axisD"], "axis_mode": "simulation"},
                    }
                )
                axis_key = f"axis{axis}"
                full_candidate[axis_key]["port"] = port
                full_candidate[axis_key]["slave_id"] = int(sid)
                full_candidate[axis_key]["axis_mode"] = "hardware"

                logs.append(f"Trying single-axis {axis}={port}/id{sid} score={score}")
                try:
                    self.apply_config(full_candidate)
                    logs.append(f"Auto-connect succeeded (single-axis mode: {axis}).")
                    return {
                        "connected": True,
                        "config": self.config,
                        "logs": logs,
                        "mode": "single_axis",
                        "single_axis": axis,
                        "axis_status": self._build_axis_status_from_config(),
                    }
                except RuntimeError as exc:
                    logs.append(f"Single-axis candidate failed: {exc}")

        logs.append("Single-axis auto-connect failed.")
        return {"connected": False, "config": self.config, "logs": logs}

    def _build_four_axis_candidates(self, alive_by_port: dict[str, list[int]], prefs: dict[str, int], base_cfg: dict) -> list[tuple[int, str, dict]]:
        ab_candidates = self._build_pair_candidates(alive_by_port, "A", "B", prefs["A"], prefs["B"])
        cd_candidates = self._build_pair_candidates(alive_by_port, "C", "D", prefs["C"], prefs["D"])

        combined: list[tuple[int, str, dict]] = []
        dedup: set[tuple[tuple[str, int], tuple[str, int], tuple[str, int], tuple[str, int]]] = set()
        for score_ab, reason_ab, map_ab in ab_candidates:
            for score_cd, reason_cd, map_cd in cd_candidates:
                used = {map_ab["A"], map_ab["B"], map_cd["C"], map_cd["D"]}
                if len(used) < 4:
                    continue
                key = (map_ab["A"], map_ab["B"], map_cd["C"], map_cd["D"])
                if key in dedup:
                    continue
                dedup.add(key)
                mapping = {"A": map_ab["A"], "B": map_ab["B"], "C": map_cd["C"], "D": map_cd["D"]}
                combined.append((score_ab + score_cd, f"AB:{reason_ab}+CD:{reason_cd}", self._make_full_candidate(mapping, base_cfg)))

        combined.sort(
            key=lambda row: (
                -row[0],
                row[2]["axisA"]["port"],
                row[2]["axisA"]["slave_id"],
                row[2]["axisB"]["port"],
                row[2]["axisB"]["slave_id"],
                row[2]["axisC"]["port"],
                row[2]["axisC"]["slave_id"],
                row[2]["axisD"]["port"],
                row[2]["axisD"]["slave_id"],
            )
        )
        return combined

    def _build_pair_candidates(
        self,
        alive_by_port: dict[str, list[int]],
        axis_1: str,
        axis_2: str,
        pref_1: int,
        pref_2: int,
    ) -> list[tuple[int, str, dict[str, tuple[str, int]]]]:
        candidates: list[tuple[int, str, dict[str, tuple[str, int]]]] = []
        dedup: set[tuple[str, int, str, int]] = set()
        ordered_ports = sorted(alive_by_port.keys())

        for port in ordered_ports:
            selected = self._select_same_port_ids(alive_by_port[port], pref_1, pref_2)
            if selected is None:
                continue
            id_1, id_2 = selected
            key = (port, id_1, port, id_2)
            if key in dedup:
                continue
            dedup.add(key)
            mapping = {axis_1: (port, id_1), axis_2: (port, id_2)}
            score = self._score_candidate(id_1, id_2, pref_1, pref_2, same_port=True)
            candidates.append((score, "same-port", mapping))

        for port_1, port_2 in combinations(ordered_ports, 2):
            p1 = alive_by_port[port_1]
            p2 = alive_by_port[port_2]

            id_1 = self._pick_slave_id(p1, pref_1)
            id_2 = self._pick_slave_id(p2, pref_2)
            key_1 = (port_1, id_1, port_2, id_2)
            if key_1 not in dedup:
                dedup.add(key_1)
                candidates.append((self._score_candidate(id_1, id_2, pref_1, pref_2, False), "dual-port", {axis_1: (port_1, id_1), axis_2: (port_2, id_2)}))

            id_1b = self._pick_slave_id(p2, pref_1)
            id_2b = self._pick_slave_id(p1, pref_2)
            key_2 = (port_2, id_1b, port_1, id_2b)
            if key_2 not in dedup:
                dedup.add(key_2)
                candidates.append((self._score_candidate(id_1b, id_2b, pref_1, pref_2, False), "dual-port", {axis_1: (port_2, id_1b), axis_2: (port_1, id_2b)}))

        candidates.sort(key=lambda row: (-row[0], row[2][axis_1][0], row[2][axis_1][1], row[2][axis_2][0], row[2][axis_2][1]))
        return candidates

    def _make_full_candidate(self, mapping: dict[str, tuple[str, int]], base_cfg: dict) -> dict:
        candidate = {
            "simulation_mode": False,
            "axisA": {**base_cfg["axisA"]},
            "axisB": {**base_cfg["axisB"]},
            "axisC": {**base_cfg["axisC"]},
            "axisD": {**base_cfg["axisD"]},
        }
        for axis_name in ("A", "B", "C", "D"):
            port, slave_id = mapping[axis_name]
            axis_key = f"axis{axis_name}"
            candidate[axis_key]["port"] = port
            candidate[axis_key]["slave_id"] = int(slave_id)
            candidate[axis_key]["axis_mode"] = "hardware"
        return self._normalize_full_config(candidate)

    @staticmethod
    def _pick_slave_id(slaves: list[int], preferred: int) -> int:
        unique = sorted(set(int(v) for v in slaves))
        return preferred if preferred in unique else unique[0]

    @staticmethod
    def _select_same_port_ids(slaves: list[int], pref_1: int, pref_2: int) -> Optional[tuple[int, int]]:
        unique = sorted(set(int(v) for v in slaves))
        if len(unique) < 2:
            return None
        if pref_1 in unique and pref_2 in unique and pref_1 != pref_2:
            return pref_1, pref_2
        if pref_1 in unique:
            return pref_1, next(v for v in unique if v != pref_1)
        if pref_2 in unique:
            return next(v for v in unique if v != pref_2), pref_2
        return unique[0], unique[1]

    @staticmethod
    def _score_candidate(id_1: int, id_2: int, pref_1: int, pref_2: int, same_port: bool) -> int:
        score = (2 if id_1 == pref_1 else 0) + (2 if id_2 == pref_2 else 0)
        if same_port:
            score += 1
        return score

    def _build_axis_status_from_config(self) -> dict:
        status: dict[str, dict] = {}
        for axis in ("A", "B", "C", "D"):
            axis_key = f"axis{axis}"
            cfg = self.config.get(axis_key, {})
            axis_mode = str(cfg.get("axis_mode", "auto"))
            status[axis] = {
                "axis_mode": axis_mode,
                "connected": axis_mode == "hardware",
                "port": cfg.get("port", ""),
                "slave_id": int(cfg.get("slave_id", 0) or 0),
            }
        return status

    def _normalize_group(self, group: str) -> str:
        group_key = str(group).lower()
        if group_key not in self.groups:
            raise RuntimeError(f"Unknown group: {group}")
        return group_key

    def _resolve_axis_group(self, axis: str) -> tuple[str, str]:
        axis_upper = str(axis).upper()
        if axis_upper in {"A", "B"}:
            return "g1", axis_upper
        if axis_upper in {"C", "D"}:
            return "g2", axis_upper
        raise RuntimeError(f"Unknown axis: {axis}")

    def manual_move(
        self,
        axis: str,
        pos_mm: float,
        speed_pct: float,
        force_pct: float,
        accel_pct: Optional[float] = None,
        push_stroke_mm: float = 0.0,
    ) -> tuple[bool, str]:
        try:
            group, axis_label = self._resolve_axis_group(axis)
        except RuntimeError as exc:
            return False, str(exc)
        return self.groups[group].manual_move(
            axis_label,
            pos_mm,
            speed_pct,
            force_pct,
            accel_pct=accel_pct,
            push_stroke_mm=push_stroke_mm,
        )

    def manual_home(self, axis: str, direction: Optional[int] = None) -> tuple[bool, str]:
        try:
            group, axis_label = self._resolve_axis_group(axis)
        except RuntimeError as exc:
            return False, str(exc)
        return self.groups[group].manual_home(axis_label, direction)

    def manual_init(self, axis: str, direction: Optional[int] = None) -> tuple[bool, str]:
        try:
            group, axis_label = self._resolve_axis_group(axis)
        except RuntimeError as exc:
            return False, str(exc)
        return self.groups[group].manual_init(axis_label, direction)

    def reset_alarm(self, axis: str = "ALL") -> tuple[bool, str]:
        axis_upper = str(axis).upper()
        if axis_upper == "ALL":
            ok1, msg1 = self.groups["g1"].reset_alarm("ALL")
            ok2, msg2 = self.groups["g2"].reset_alarm("ALL")
            if not ok1:
                return False, msg1
            if not ok2:
                return False, msg2
            return True, "ok"

        try:
            group, axis_label = self._resolve_axis_group(axis_upper)
        except RuntimeError as exc:
            return False, str(exc)
        return self.groups[group].reset_alarm(axis_label)

    def manual_disable(self, axis: str = "ALL") -> tuple[bool, str]:
        axis_upper = str(axis).upper()
        if axis_upper == "ALL":
            ok1, msg1 = self.groups["g1"].manual_disable("ALL")
            ok2, msg2 = self.groups["g2"].manual_disable("ALL")
            if not ok1:
                return False, msg1
            if not ok2:
                return False, msg2
            return True, "ok"

        try:
            group, axis_label = self._resolve_axis_group(axis_upper)
        except RuntimeError as exc:
            return False, str(exc)
        return self.groups[group].manual_disable(axis_label)

    def _normalize_sequence_for_group(self, sequence: list, group: str) -> list:
        normalized = []
        for step in sequence:
            row = dict(step)
            step_type = str(row.get("type", "")).upper()
            if group == "g2":
                if step_type == "MOVE_A":
                    row["type"] = "MOVE_C"
                elif step_type == "MOVE_B":
                    row["type"] = "MOVE_D"
            normalized.append(row)
        return normalized

    def start_sequence(
        self,
        sequence: list,
        total_cycles: int,
        group: str = "g1",
        safety_limits: Optional[dict] = None,
        run_snapshot: Optional[dict] = None,
        auto_home: bool = False,
    ) -> tuple[bool, str]:
        group_key = self._normalize_group(group)
        return self.groups[group_key].start_sequence(
            self._normalize_sequence_for_group(sequence, group_key),
            total_cycles,
            safety_limits=safety_limits,
            run_snapshot=run_snapshot,
            auto_home=auto_home,
        )

    def pause(self, group: str = "g1") -> tuple[bool, str]:
        return self.groups[self._normalize_group(group)].pause()

    def resume(self, group: str = "g1") -> tuple[bool, str]:
        return self.groups[self._normalize_group(group)].resume()

    def stop(self, group: str = "g1") -> tuple[bool, str]:
        return self.groups[self._normalize_group(group)].stop()

    def shutdown(self) -> None:
        for engine in self.groups.values():
            engine.shutdown()

    def get_diagnostics(self) -> dict:
        diag_g1 = self.groups["g1"].get_diagnostics()
        diag_g2 = self.groups["g2"].get_diagnostics()
        axis_status = self._build_axis_status_from_config()
        axis_status["A"]["connected"] = bool(diag_g1.get("axisA", {}).get("connected"))
        axis_status["B"]["connected"] = bool(diag_g1.get("axisB", {}).get("connected"))
        axis_status["C"]["connected"] = bool(diag_g2.get("axisC", {}).get("connected"))
        axis_status["D"]["connected"] = bool(diag_g2.get("axisD", {}).get("connected"))
        return {
            "groups": {"g1": diag_g1, "g2": diag_g2},
            "axisA": diag_g1.get("axisA", {}),
            "axisB": diag_g1.get("axisB", {}),
            "axisC": diag_g2.get("axisC", {}),
            "axisD": diag_g2.get("axisD", {}),
            "simulation_mode": bool(self.config.get("simulation_mode", True)),
            "comm_health": {"failure_threshold": COMM_FAILURE_THRESHOLD},
            "axis_status": axis_status,
        }

    def list_runs(self, limit: int = 50) -> list[dict]:
        all_runs: list[dict] = []
        for group_engine in self.groups.values():
            all_runs.extend(group_engine.list_runs(limit=limit))
        all_runs.sort(key=lambda row: str(row.get("started_at") or ""), reverse=True)
        return all_runs[: max(1, int(limit))]

    def get_run(self, run_id: str) -> Optional[dict]:
        for group_engine in self.groups.values():
            result = group_engine.get_run(run_id)
            if result is not None:
                return result
        return None


DualGroupEngine = MultiGroupEngine
TestEngine = PairEngine
