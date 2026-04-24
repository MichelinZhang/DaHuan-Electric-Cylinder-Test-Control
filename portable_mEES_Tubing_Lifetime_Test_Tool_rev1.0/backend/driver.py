import os
import random
import threading
import time
from typing import Dict, Optional

import minimalmodbus
import serial
from serial.tools import list_ports


def _env_truthy(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def enumerate_serial_ports() -> list[dict]:
    ports: list[dict] = []
    try:
        for item in list_ports.comports():
            ports.append(
                {
                    "port": item.device,
                    "description": item.description or "",
                    "hwid": item.hwid or "",
                }
            )
    except Exception:
        return []

    ports.sort(key=lambda row: row["port"])
    return ports


class CylinderDriver:
    _PORT_LOCKS_GUARD = threading.Lock()
    _PORT_LOCKS: Dict[str, threading.RLock] = {}

    BAUDRATE = 115200
    CONNECT_TIMEOUT_S = 0.45
    PROBE_TIMEOUT_S = 0.18
    READ_RETRY_COUNT = 1
    READ_RETRY_DELAY_S = 0.01
    READ_FAIL_DISCONNECT_THRESHOLD = 8
    WRITE_RETRY_COUNT = 1
    WRITE_RETRY_DELAY_S = 0.01
    WRITE_FAIL_DISCONNECT_THRESHOLD = 4
    SERIAL_BYTESIZE = serial.EIGHTBITS
    SERIAL_STOPBITS = serial.STOPBITS_ONE
    SERIAL_PARITY = serial.PARITY_NONE

    # Modbus register map (0x1600 control block mode)
    REG_TARGET_POS_0P01MM = 0x1600
    REG_PUSH_STROKE_0P01MM = 0x1601
    REG_SPEED_0P01MM_S = 0x1602
    REG_SPEED_PCT_LEGACY = 0x0104
    REG_ACCEL_PCT = 0x1603
    REG_FORCE_PCT = 0x1604
    REG_CTRL_WORD = 0x1605

    REG_HOME_DIRECTION = 0x0301
    REG_HOME_STATE = 0x0200
    REG_HOME_TRIGGER_LEGACY = 0x0100

    REG_POS_FB_0P01MM = 0x160C
    REG_CURRENT_MA = 0x160D
    REG_SPEED_FB_0P01MM_S = 0x160E
    REG_ALARM_CODE = 0x160F
    REG_STATUS_WORD = 0x1611

    # Control/status bits
    BIT_LOCATE_TRIGGER = 0
    BIT_HOME_TRIGGER = 1
    BIT_RESET = 4
    BIT_ENABLE = 5
    BIT_REACHED = 5
    BIT_HOME_DONE = 6
    BIT_MOVING = 8
    BIT_ALARM = 9
    BIT_ENABLED = 10
    BIT_READY = 14
    BIT_ESTOP = 15
    BIT_RELATIVE_MODE = 14

    def __init__(
        self,
        port: str,
        slave_id: int = 1,
        simulation_mode: Optional[bool] = None,
        axis_name: str = "axis",
    ) -> None:
        self.port = port
        self.slave_id = slave_id
        self.axis_name = axis_name
        self.instrument: Optional[minimalmodbus.Instrument] = None
        self.connected = False
        self.lock = threading.Lock()
        self.simulation_mode = (
            _env_truthy("MCEA_SIMULATION_MODE", True)
            if simulation_mode is None
            else simulation_mode
        )

        self._control_word_cache = 0
        self._last_force_pct = 0.0
        self._last_speed_pct = 0.0
        self._last_target_mm = 0.0
        self._last_pos_mm = 0.0
        self._last_speed_mm_s = 0.0
        self._last_current_ma = 0.0
        self._last_alarm_code = 0
        self._last_status_word = 0
        self._consecutive_read_failures = 0
        self._consecutive_write_failures = 0
        self._last_home_error = ""

        # Simulation state
        self._sim_pos_mm = 0.0
        self._sim_target_mm = 0.0
        self._sim_speed_pct = 10.0
        self._sim_force_pct = 10.0
        self._sim_current_ma = 0.0
        self._sim_alarm_code = 0
        self._sim_homed = False
        self._sim_enabled = False
        self._sim_estop = False
        self._sim_ready = True
        self._sim_home_direction = 0
        self._sim_home_until = 0.0
        self._last_update_ts = time.time()

    def connect(self) -> bool:
        with self.lock:
            if self.simulation_mode:
                # Simulation should not be reported as a real hardware connection.
                self.connected = False
                return True

            with self._get_port_lock(self.port):
                if self.instrument is not None:
                    self._close_instrument(self.instrument)
                    self.instrument = None

                try:
                    inst = self._create_instrument(timeout_s=self.CONNECT_TIMEOUT_S)
                except Exception:
                    self.connected = False
                    self.instrument = None
                    return False

                if not self._probe_instrument(inst):
                    self.connected = False
                    self.instrument = None
                    self._close_instrument(inst)
                    return False

                self.instrument = inst
                self.connected = True
                self._consecutive_read_failures = 0
                self._consecutive_write_failures = 0
                return True

    def disconnect(self) -> None:
        with self.lock:
            self.connected = False
            self._consecutive_read_failures = 0
            self._consecutive_write_failures = 0
            if self.instrument is not None:
                with self._get_port_lock(self.port):
                    self._close_instrument(self.instrument)
            self.instrument = None

    @classmethod
    def probe(cls, port: str, slave_id: int, timeout_s: Optional[float] = None) -> bool:
        timeout = cls.PROBE_TIMEOUT_S if timeout_s is None else float(timeout_s)
        inst: Optional[minimalmodbus.Instrument] = None
        with cls._get_port_lock(port):
            try:
                inst = minimalmodbus.Instrument(port, int(slave_id))
                cls._configure_instrument(inst, timeout_s=timeout)
                return cls._probe_instrument(inst)
            except Exception:
                return False
            finally:
                if inst is not None:
                    cls._close_instrument(inst)

    def enable_motor(self, enable: bool) -> bool:
        return self._set_control_bit(self.BIT_ENABLE, 1 if enable else 0)

    def disable_motor(self) -> bool:
        return self.enable_motor(False)

    def reset_alarm(self) -> bool:
        # Follow the device workflow: reset should be done in disabled state.
        if not self.disable_motor():
            return False
        if not self._set_control_bit(self.BIT_RESET, 0):
            return False
        ok = self._pulse_control_bit(self.BIT_RESET)
        if self.simulation_mode:
            with self.lock:
                self._sim_alarm_code = 0
        return ok

    def set_homing_direction(self, direction: int) -> bool:
        direction = 0 if direction <= 0 else 1
        with self.lock:
            if self.simulation_mode:
                self._sim_home_direction = direction
                return True
            return self._write_register(self.REG_HOME_DIRECTION, direction)

    def trigger_home(self) -> bool:
        with self.lock:
            if self.simulation_mode:
                self._sim_homed = False
                self._sim_home_until = time.time() + 1.0
                return True
        # Primary trigger path per 0x1605 Bit1 rising-edge workflow.
        if self._pulse_control_bit(self.BIT_HOME_TRIGGER):
            # Legacy path compatibility: some firmware revisions still latch 0x0100.
            self._write_register_compat(self.REG_HOME_TRIGGER_LEGACY, 1)
            return True

        # Fallback to legacy direct home trigger register when bit trigger fails.
        if self._write_register(self.REG_HOME_TRIGGER_LEGACY, 1):
            return True
        self._last_home_error = "home trigger failed (both 0x1605 Bit1 and legacy 0x0100)."
        return False

    def read_home_status_code(self) -> int:
        with self.lock:
            return self._read_home_status_code_locked()

    def get_last_home_error(self) -> str:
        with self.lock:
            return self._last_home_error

    def home(self, direction: int = 0, timeout_s: float = 20.0, allow_reconnect_retry: bool = True) -> bool:
        with self.lock:
            self._last_home_error = ""

        if not self.simulation_mode and (not self.connected or self.instrument is None):
            if not self.connect():
                self._last_home_error = "driver not connected and reconnect failed before home."
                return False

        def _run_step(action, step_name: str, reconnect_reason: str) -> bool:
            if action():
                return True
            if self.simulation_mode:
                self._last_home_error = f"{step_name} failed."
                return False

            if not allow_reconnect_retry:
                self._last_home_error = f"{step_name} failed."
                return False

            # Re-open serial and retry once to survive transient USB-485 glitches.
            self.disconnect()
            if not self.connect():
                self._last_home_error = f"{step_name} failed; reconnect failed ({reconnect_reason})."
                return False
            if action():
                return True
            self._last_home_error = f"{step_name} failed after reconnect retry ({reconnect_reason})."
            return False

        if not _run_step(lambda: self.enable_motor(True), "enable motor before home", "enable failed"):
            return False
        if not _run_step(
            lambda: self._set_control_bit(self.BIT_HOME_TRIGGER, 0),
            "clear home trigger bit before pulse",
            "pre-trigger clear failed",
        ):
            return False
        if not _run_step(
            lambda: self.set_homing_direction(direction),
            f"set home direction={direction}",
            "direction write failed",
        ):
            return False
        if not _run_step(lambda: self.trigger_home(), "home trigger command", "trigger failed"):
            return False

        deadline = time.time() + timeout_s
        while time.time() < deadline:
            status = self.get_status() or {}
            if bool(status.get("homed", False)):
                with self.lock:
                    self._last_home_error = ""
                return True
            home_code = self.read_home_status_code()
            if home_code == 1:
                with self.lock:
                    self._last_home_error = ""
                return True
            time.sleep(0.05)
        alarm_code = self._read_register(self.REG_ALARM_CODE) or 0
        self._last_home_error = f"home timeout after {timeout_s:.1f}s (home_code={self.read_home_status_code()}, alarm=0x{int(alarm_code):02X})."
        return False

    def move(
        self,
        pos_mm: float,
        speed_pct: float,
        force_pct: float,
        max_speed_mm_s: float = 300.0,
        accel_pct: float = 50.0,
        push_stroke_mm: float = 0.0,
        relative: bool = False,
    ) -> bool:
        pos_mm = float(pos_mm)
        speed_pct = min(100.0, max(0.0, float(speed_pct)))
        force_pct = min(100.0, max(0.0, float(force_pct)))
        max_speed_mm_s = max(1.0, float(max_speed_mm_s))
        accel_pct = min(100.0, max(0.0, float(accel_pct)))
        push_stroke_mm = max(0.0, float(push_stroke_mm))

        with self.lock:
            self._last_target_mm = pos_mm
            self._last_speed_pct = speed_pct
            self._last_force_pct = force_pct

            if self.simulation_mode:
                self._sim_target_mm = pos_mm
                self._sim_speed_pct = speed_pct
                self._sim_force_pct = force_pct
                self._last_update_ts = time.time()
                return True

            pos_0p01 = int(round(pos_mm * 100.0))
            push_0p01 = int(round(push_stroke_mm * 100.0))
            speed_0p01 = int(round((max_speed_mm_s * speed_pct / 100.0) * 100.0))
            speed_pct_i = int(round(speed_pct))
            accel_i = int(round(accel_pct))
            force_i = int(round(force_pct))

            base_word = self._control_word_cache
            base_word |= 1 << self.BIT_ENABLE
            base_word &= ~(1 << self.BIT_LOCATE_TRIGGER)
            if relative:
                base_word |= 1 << self.BIT_RELATIVE_MODE
            else:
                base_word &= ~(1 << self.BIT_RELATIVE_MODE)

            # Ensure clear-trigger + enable state is latched before issuing a rising edge.
            if not self._write_control_word_locked(base_word):
                return False

            block_values = [
                self._to_uint16(pos_0p01),
                self._to_uint16(push_0p01),
                self._to_uint16(speed_0p01),
                self._to_uint16(accel_i),
                self._to_uint16(force_i),
                self._to_uint16(base_word),
            ]
            if not self._write_registers(self.REG_TARGET_POS_0P01MM, block_values):
                return False

            # Compatibility write for firmware variants that still use legacy speed register.
            self._write_register_compat(self.REG_SPEED_PCT_LEGACY, speed_pct_i)

            self._control_word_cache = base_word
            trigger_word = base_word | (1 << self.BIT_LOCATE_TRIGGER)
            if not self._write_control_word_locked(trigger_word):
                return False
            return self._write_control_word_locked(base_word)

    def get_status(self) -> Optional[dict]:
        with self.lock:
            if self.simulation_mode:
                return self._get_sim_status_locked()

            status_word = self._read_register(self.REG_STATUS_WORD)
            if status_word is None:
                return None

            status_word_i = int(status_word)
            alarm_code = self._read_register(self.REG_ALARM_CODE)
            pos_raw = self._read_register(self.REG_POS_FB_0P01MM, signed=True)
            speed_raw = self._read_register(self.REG_SPEED_FB_0P01MM_S, signed=True)
            current_ma = self._read_register(self.REG_CURRENT_MA)

            if pos_raw is not None:
                self._last_pos_mm = float(pos_raw) / 100.0
            if speed_raw is not None:
                self._last_speed_mm_s = float(speed_raw) / 100.0
            if current_ma is not None:
                self._last_current_ma = float(current_ma)

            if alarm_code is not None:
                self._last_alarm_code = int(alarm_code)
            elif not self._is_bit_set(status_word_i, self.BIT_ALARM):
                self._last_alarm_code = 0

            self._last_status_word = status_word_i
            return {
                "pos_mm": self._last_pos_mm,
                "target_mm": self._last_target_mm,
                "speed_mm_s": self._last_speed_mm_s,
                "current_ma": self._last_current_ma,
                "force_pct_out": self._last_force_pct,
                "reached": self._is_bit_set(status_word_i, self.BIT_REACHED),
                "homed": self._is_bit_set(status_word_i, self.BIT_HOME_DONE),
                "moving": self._is_bit_set(status_word_i, self.BIT_MOVING),
                "alarm_active": self._is_bit_set(status_word_i, self.BIT_ALARM),
                "enabled": self._is_bit_set(status_word_i, self.BIT_ENABLED),
                "ready": self._is_bit_set(status_word_i, self.BIT_READY),
                "estop": self._is_bit_set(status_word_i, self.BIT_ESTOP),
                "alarm_code": int(self._last_alarm_code),
                "status_word": status_word_i,
            }

    def _get_sim_status_locked(self) -> dict:
        now = time.time()
        dt = max(0.0, now - self._last_update_ts)
        self._last_update_ts = now

        home_code = self._read_home_status_code_locked()
        moving = False
        reached = abs(self._sim_target_mm - self._sim_pos_mm) <= 0.02

        if self._sim_enabled and self._sim_homed and not self._sim_estop:
            diff = self._sim_target_mm - self._sim_pos_mm
            speed_mm_s = max(0.0, self._sim_speed_pct)
            step_mm = speed_mm_s * dt
            if abs(diff) > 0.02:
                moving = True
                direction = 1.0 if diff > 0 else -1.0
                self._sim_pos_mm += direction * min(abs(diff), step_mm)
                reached = abs(self._sim_target_mm - self._sim_pos_mm) <= 0.02
            else:
                self._sim_pos_mm = self._sim_target_mm
                reached = True
            self._sim_current_ma = (self._sim_force_pct / 100.0) * 1200.0 + random.uniform(-50, 50)
        else:
            self._sim_current_ma = random.uniform(10, 40)
            if not self._sim_homed:
                reached = False

        status_word = 0
        if reached:
            status_word |= 1 << self.BIT_REACHED
        if self._sim_homed:
            status_word |= 1 << self.BIT_HOME_DONE
        if moving:
            status_word |= 1 << self.BIT_MOVING
        if self._sim_alarm_code != 0:
            status_word |= 1 << self.BIT_ALARM
        if self._sim_enabled:
            status_word |= 1 << self.BIT_ENABLED
        if self._sim_ready:
            status_word |= 1 << self.BIT_READY
        if self._sim_estop:
            status_word |= 1 << self.BIT_ESTOP

        return {
            "pos_mm": self._sim_pos_mm,
            "target_mm": self._sim_target_mm,
            "speed_mm_s": max(0.0, self._sim_speed_pct if moving else 0.0),
            "current_ma": max(0.0, self._sim_current_ma),
            "force_pct_out": self._sim_force_pct,
            "reached": reached,
            "homed": self._sim_homed,
            "moving": moving,
            "alarm_active": self._sim_alarm_code != 0,
            "enabled": self._sim_enabled,
            "ready": self._sim_ready,
            "estop": self._sim_estop,
            "alarm_code": self._sim_alarm_code,
            "status_word": status_word,
            "home_code": home_code,
        }

    def _set_control_bit(self, bit_index: int, value: int) -> bool:
        with self.lock:
            return self._set_control_bit_locked(bit_index, value)

    def _set_control_bit_locked(self, bit_index: int, value: int) -> bool:
        word = self._control_word_cache
        if value:
            word |= 1 << bit_index
        else:
            word &= ~(1 << bit_index)
        return self._write_control_word_locked(word)

    def _pulse_control_bit(self, bit_index: int) -> bool:
        with self.lock:
            return self._pulse_control_bit_locked(bit_index)

    def _pulse_control_bit_locked(self, bit_index: int) -> bool:
        if not self._set_control_bit_locked(bit_index, 1):
            return False
        return self._set_control_bit_locked(bit_index, 0)

    def _read_home_status_code_locked(self) -> int:
        if self.simulation_mode:
            now = time.time()
            if self._sim_home_until > now:
                return 2
            if self._sim_home_until > 0:
                self._sim_homed = True
                self._sim_home_until = 0.0
                return 1
            return 1 if self._sim_homed else 0

        value = self._read_register(self.REG_HOME_STATE)
        if value is not None:
            return value

        # Fallback: derive homed state from status word bit6 when 0x0200 is unreadable.
        status_word = self._read_register(self.REG_STATUS_WORD)
        if status_word is not None and self._is_bit_set(int(status_word), self.BIT_HOME_DONE):
            return 1
        return 0

    def _write_control_word_locked(self, word: int) -> bool:
        self._control_word_cache = word
        if self.simulation_mode:
            self._sim_enabled = self._is_bit_set(word, self.BIT_ENABLE)
            return True
        return self._write_register(self.REG_CTRL_WORD, word)

    def _write_registers(self, start_addr: int, values: list[int]) -> bool:
        if not self.connected or self.instrument is None:
            return False
        retries = max(0, int(self.WRITE_RETRY_COUNT))
        with self._get_port_lock(self.port):
            for attempt in range(retries + 1):
                try:
                    self.instrument.write_registers(start_addr, [int(v) & 0xFFFF for v in values])
                    self._consecutive_read_failures = 0
                    self._consecutive_write_failures = 0
                    return True
                except Exception:
                    self._consecutive_write_failures += 1
                    if attempt < retries:
                        time.sleep(self.WRITE_RETRY_DELAY_S)
                        continue
                    if self._consecutive_write_failures >= self.WRITE_FAIL_DISCONNECT_THRESHOLD:
                        self.connected = False
                    return False
        return False

    def _write_register(self, addr: int, value: int, signed: bool = False) -> bool:
        if not self.connected or self.instrument is None:
            return False
        retries = max(0, int(self.WRITE_RETRY_COUNT))
        with self._get_port_lock(self.port):
            for attempt in range(retries + 1):
                try:
                    self.instrument.write_register(addr, int(value), 0, 6, signed=signed)
                    self._consecutive_read_failures = 0
                    self._consecutive_write_failures = 0
                    return True
                except Exception:
                    self._consecutive_write_failures += 1
                    if attempt < retries:
                        time.sleep(self.WRITE_RETRY_DELAY_S)
                        continue
                    if self._consecutive_write_failures >= self.WRITE_FAIL_DISCONNECT_THRESHOLD:
                        self.connected = False
                    return False
        return False

    def _write_register_compat(self, addr: int, value: int) -> None:
        if not self.connected or self.instrument is None:
            return
        with self._get_port_lock(self.port):
            try:
                self.instrument.write_register(addr, int(value), 0, 6, signed=False)
                self._consecutive_write_failures = 0
            except Exception:
                # Best-effort compatibility path: do not alter connection state.
                pass

    def _read_register(self, addr: int, signed: bool = False, disconnect_on_fail: bool = False) -> Optional[int]:
        if not self.connected or self.instrument is None:
            return None
        retries = max(0, int(self.READ_RETRY_COUNT))
        with self._get_port_lock(self.port):
            for attempt in range(retries + 1):
                try:
                    value = int(self.instrument.read_register(addr, 0, 3, signed=signed))
                    self._consecutive_read_failures = 0
                    return value
                except Exception:
                    self._consecutive_read_failures += 1
                    if attempt < retries:
                        time.sleep(self.READ_RETRY_DELAY_S)
                        continue
                    if disconnect_on_fail or self._consecutive_read_failures >= self.READ_FAIL_DISCONNECT_THRESHOLD:
                        self.connected = False
                    return None
        return None

    @classmethod
    def _normalize_port_key(cls, port: str) -> str:
        return str(port or "").strip().upper()

    @classmethod
    def _get_port_lock(cls, port: str) -> threading.RLock:
        key = cls._normalize_port_key(port)
        with cls._PORT_LOCKS_GUARD:
            lock = cls._PORT_LOCKS.get(key)
            if lock is None:
                lock = threading.RLock()
                cls._PORT_LOCKS[key] = lock
            return lock

    def _create_instrument(self, timeout_s: float) -> minimalmodbus.Instrument:
        inst = minimalmodbus.Instrument(self.port, self.slave_id)
        self._configure_instrument(inst, timeout_s=timeout_s)
        return inst

    @classmethod
    def _probe_instrument(cls, inst: minimalmodbus.Instrument) -> bool:
        # Some firmware revisions are more responsive on one of these reads.
        for addr in (cls.REG_STATUS_WORD, cls.REG_HOME_STATE):
            try:
                value = inst.read_register(addr, 0, 3, signed=False)
                if value is not None:
                    return True
            except Exception:
                continue
        return False

    @classmethod
    def _configure_instrument(cls, inst: minimalmodbus.Instrument, timeout_s: float) -> None:
        inst.serial.baudrate = cls.BAUDRATE
        inst.serial.timeout = max(0.01, float(timeout_s))
        inst.serial.write_timeout = max(0.05, float(timeout_s))
        inst.serial.bytesize = cls.SERIAL_BYTESIZE
        inst.serial.stopbits = cls.SERIAL_STOPBITS
        inst.serial.parity = cls.SERIAL_PARITY
        inst.mode = minimalmodbus.MODE_RTU
        inst.clear_buffers_before_each_transaction = True
        inst.handle_local_echo = False

    @staticmethod
    def _to_uint16(value: int) -> int:
        return int(value) & 0xFFFF

    @staticmethod
    def _close_instrument(inst: minimalmodbus.Instrument) -> None:
        try:
            inst.serial.close()
        except Exception:
            pass

    @staticmethod
    def _is_bit_set(word: int, bit_index: int) -> bool:
        return bool(word & (1 << bit_index))
