import sys
import tempfile
import unittest
import json
import os
from unittest.mock import patch

sys.path.insert(0, "backend")

from engine import MultiGroupEngine, TestEngine  # noqa: E402


class EngineConnectivityTests(unittest.TestCase):
    def setUp(self):
        self.engine = TestEngine(
            broadcast_func=lambda *_: None,
            config={
                "simulation_mode": True,
                "axisA": {"port": "COM3", "slave_id": 1, "home_direction": 0, "home_timeout_s": 5},
                "axisB": {"port": "COM4", "slave_id": 2, "home_direction": 0, "home_timeout_s": 5},
            },
            start_monitor=False,
        )

    def tearDown(self):
        self.engine.shutdown()

    def test_auto_connect_same_port_prefers_config_ids(self):
        preferred = {
            "simulation_mode": False,
            "axisA": {"port": "COM3", "slave_id": 2, "home_direction": 0, "home_timeout_s": 5},
            "axisB": {"port": "COM4", "slave_id": 1, "home_direction": 0, "home_timeout_s": 5},
        }
        captured = {}

        def fake_apply(cfg):
            captured["cfg"] = self.engine._normalize_config(cfg)
            self.engine.config = captured["cfg"]

        def fake_probe(port, slave_id, timeout_s=None):
            _ = timeout_s
            return (port, slave_id) in {("COM5", 1), ("COM5", 2)}

        with patch("engine.enumerate_serial_ports", return_value=[{"port": "COM5"}, {"port": "COM6"}]):
            with patch("engine.CylinderDriver.probe", side_effect=fake_probe):
                with patch.object(self.engine, "apply_config", side_effect=fake_apply):
                    result = self.engine.auto_connect(1, 8, preferred)

        self.assertTrue(result["connected"])
        self.assertEqual(captured["cfg"]["axisA"]["port"], "COM5")
        self.assertEqual(captured["cfg"]["axisB"]["port"], "COM5")
        self.assertEqual(captured["cfg"]["axisA"]["slave_id"], 2)
        self.assertEqual(captured["cfg"]["axisB"]["slave_id"], 1)

    def test_comm_loss_enters_error_in_active_state(self):
        self.engine.config["simulation_mode"] = False
        self.engine.state = "RUNNING"

        for _ in range(self.engine._comm_failure_threshold):
            self.engine._update_comm_health("A", {})

        self.assertEqual(self.engine.state, "ERROR")
        self.assertEqual(self.engine.error_reason, "ERROR_COMM_LOSS")

    def test_comm_loss_does_not_error_in_idle_state(self):
        self.engine.config["simulation_mode"] = False
        self.engine.state = "IDLE"

        for _ in range(self.engine._comm_failure_threshold + 2):
            self.engine._update_comm_health("A", {})

        self.assertEqual(self.engine.state, "IDLE")
        self.assertIsNone(self.engine.error_reason)

    def test_comm_loss_unused_axis_does_not_error_in_active_state(self):
        self.engine.config["simulation_mode"] = False
        self.engine.state = "RUNNING"
        self.engine._active_axes_required = {"B"}

        for _ in range(self.engine._comm_failure_threshold + 4):
            self.engine._update_comm_health("A", {})

        self.assertEqual(self.engine.state, "RUNNING")
        self.assertIsNone(self.engine.error_reason)

    def test_manual_move_requires_homing(self):
        ok, msg = self.engine.manual_move("A", 5.0, 10.0, 10.0)
        self.assertFalse(ok)
        self.assertIn("not homed", msg)

    def test_manual_home_allows_status_unavailable(self):
        with patch.object(self.engine, "_read_status_with_retries", return_value={}):
            with patch.object(self.engine.drv_a, "home", return_value=True) as home_mock:
                ok, msg = self.engine.manual_home("A")

        self.assertTrue(ok)
        self.assertEqual(msg, "ok")
        home_mock.assert_called_once()

    def test_home_all_axes_allows_status_unavailable(self):
        with patch.object(self.engine, "_read_status_with_retries", return_value={}):
            with patch.object(self.engine.drv_a, "home", return_value=True) as home_a:
                with patch.object(self.engine.drv_b, "home", return_value=True) as home_b:
                    ok = self.engine._home_all_axes()

        self.assertTrue(ok)
        home_a.assert_called_once()
        home_b.assert_called_once()

    def test_manual_disable_axis(self):
        ok, msg = self.engine.manual_disable("A")
        self.assertTrue(ok)
        self.assertEqual(msg, "ok")

    def test_manual_home_returns_driver_detail_when_failed(self):
        with patch.object(self.engine.drv_a, "home", return_value=False):
            with patch.object(self.engine.drv_a, "get_last_home_error", return_value="home timeout after 20.0s"):
                ok, msg = self.engine.manual_home("A")

        self.assertFalse(ok)
        self.assertIn("home timeout after 20.0s", msg)

    def test_manual_home_allows_alarm_recovery_flow(self):
        alarm_status = {"alarm_active": True, "alarm_code": 0x83, "ready": True, "homed": False}
        with patch.object(self.engine, "_read_status_with_retries", return_value=alarm_status):
            with patch.object(self.engine.drv_a, "home", return_value=True) as home_mock:
                ok, msg = self.engine.manual_home("A")

        self.assertTrue(ok)
        self.assertEqual(msg, "ok")
        home_mock.assert_called_once()

    def test_alarm_in_idle_does_not_force_error_state(self):
        self.engine.state = "IDLE"
        self.engine._check_axis_faults("A", self.engine.drv_a, {"alarm_code": 0x83, "alarm_active": True})
        self.assertEqual(self.engine.state, "IDLE")
        self.assertIsNone(self.engine.error_reason)

    def test_alarm_unused_axis_does_not_force_error_state(self):
        self.engine.state = "RUNNING"
        self.engine._active_axes_required = {"B"}
        self.engine._check_axis_faults("A", self.engine.drv_a, {"alarm_code": 0x83, "alarm_active": True})
        self.assertEqual(self.engine.state, "RUNNING")
        self.assertIsNone(self.engine.error_reason)

    def test_manual_init_runs_max_home_zero_sequence(self):
        calls: list[str] = []

        def fake_enable(_flag):
            calls.append("enable")
            return True

        def fake_move(pos_mm, *_args, **_kwargs):
            calls.append(f"move:{float(pos_mm):.2f}")
            return True

        preflight_ok = {"homed": True, "ready": True, "alarm_code": 0, "alarm_active": False, "pos_mm": 0.0}

        with patch.object(self.engine, "_validate_axis_motion_ready", return_value=(True, "ok")):
            with patch.object(self.engine, "_read_status_with_retries", return_value=preflight_ok):
                with patch.object(self.engine.drv_a, "enable_motor", side_effect=fake_enable):
                    with patch.object(self.engine.drv_a, "move", side_effect=fake_move):
                        with patch.object(self.engine, "_wait_manual_arrival", side_effect=[(True, "ok"), (True, "ok")]):
                            with patch.object(self.engine.drv_a, "home", side_effect=lambda **_kwargs: calls.append("home") or True):
                                ok, msg = self.engine.manual_init("A")

        self.assertTrue(ok)
        self.assertEqual(msg, "ok")
        self.assertEqual(calls, ["enable", "move:30.00", "home", "enable", "move:0.00"])

    def test_manual_init_returns_stage_error(self):
        with patch.object(self.engine, "_validate_axis_motion_ready", return_value=(True, "ok")):
            with patch.object(self.engine.drv_a, "enable_motor", return_value=True):
                with patch.object(self.engine.drv_a, "move", return_value=True):
                    with patch.object(self.engine, "_wait_manual_arrival", return_value=(True, "ok")):
                        with patch.object(self.engine.drv_a, "home", return_value=False):
                            with patch.object(self.engine.drv_a, "get_last_home_error", return_value="home timeout"):
                                ok, msg = self.engine.manual_init("A")

        self.assertFalse(ok)
        self.assertIn("stage 2", msg.lower())

    def test_manual_init_recovers_from_stage1_alarm_and_continues(self):
        preflight_ok = {"homed": True, "ready": True, "alarm_code": 0, "alarm_active": False, "pos_mm": 0.0}
        status_alarm = {"alarm_active": True, "alarm_code": 0x83, "reached": False, "pos_mm": 0.0}
        status_clear = {"alarm_active": False, "alarm_code": 0, "reached": True, "pos_mm": 0.0}

        with patch.object(self.engine, "_validate_axis_motion_ready", return_value=(True, "ok")):
            with patch.object(self.engine, "_read_status_with_retries", return_value=preflight_ok):
                with patch.object(self.engine.drv_a, "enable_motor", return_value=True):
                    with patch.object(self.engine.drv_a, "move", return_value=True):
                        with patch.object(self.engine, "_wait_manual_arrival", side_effect=[(False, "alarm=0x83"), (True, "ok")]):
                            with patch.object(self.engine.drv_a, "get_status", side_effect=[status_alarm, status_alarm, status_clear]):
                                with patch.object(self.engine.drv_a, "home", return_value=True):
                                    ok, msg = self.engine.manual_init("A")

        self.assertTrue(ok)
        self.assertEqual(msg, "ok")

    def test_manual_init_skips_stage1_when_axis_not_homed(self):
        calls: list[str] = []
        preflight_unhomed = {"homed": False, "ready": True, "alarm_code": 0, "alarm_active": False, "pos_mm": 1.5}

        def fake_enable(_flag):
            calls.append("enable")
            return True

        def fake_move(pos_mm, *_args, **_kwargs):
            calls.append(f"move:{float(pos_mm):.2f}")
            return True

        with patch.object(self.engine, "_validate_axis_motion_ready", return_value=(True, "ok")):
            with patch.object(self.engine, "_read_status_with_retries", return_value=preflight_unhomed):
                with patch.object(self.engine.drv_a, "enable_motor", side_effect=fake_enable):
                    with patch.object(self.engine.drv_a, "move", side_effect=fake_move):
                        with patch.object(self.engine.drv_a, "home", side_effect=lambda **_kwargs: calls.append("home") or True):
                            with patch.object(self.engine, "_wait_manual_arrival", return_value=(True, "ok")):
                                ok, msg = self.engine.manual_init("A")

        self.assertTrue(ok)
        self.assertEqual(msg, "ok")
        self.assertEqual(calls, ["home", "enable", "move:0.00"])

    def test_reset_alarm_retries_after_reconnect(self):
        self.engine.drv_a.simulation_mode = False
        self.engine.drv_a.connected = False
        self.engine.drv_a.instrument = None

        def fake_connect():
            self.engine.drv_a.connected = True
            self.engine.drv_a.instrument = object()
            return True

        with patch.object(self.engine.drv_a, "connect", side_effect=fake_connect) as connect_mock:
            with patch.object(self.engine.drv_a, "reset_alarm", side_effect=[False, True]) as reset_mock:
                with patch.object(self.engine.drv_a, "get_status", return_value={"alarm_active": False, "alarm_code": 0}):
                    ok, msg = self.engine.reset_alarm("A")

        self.assertTrue(ok)
        self.assertEqual(msg, "ok")
        self.assertGreaterEqual(connect_mock.call_count, 1)
        self.assertEqual(reset_mock.call_count, 2)

    def test_home_all_axes_retries_opposite_direction_on_timeout(self):
        calls: list[int] = []

        def fake_home(direction=0, timeout_s=20.0, **_kwargs):
            calls.append(int(direction))
            return int(direction) == 1

        with patch.object(self.engine, "_read_status_with_retries", return_value={"ready": True, "alarm_code": 0, "homed": False}):
            with patch.object(self.engine.drv_a, "home", side_effect=fake_home):
                with patch.object(self.engine.drv_a, "get_last_home_error", return_value="home timeout after 20.0s"):
                    with patch.object(self.engine.drv_b, "home", return_value=True):
                        ok = self.engine._home_all_axes({"A", "B"})

        self.assertTrue(ok)
        self.assertEqual(calls[:2], [0, 1])

    def test_manual_home_disables_driver_reconnect_retry_when_axes_share_port(self):
        self.engine.config["axisA"]["port"] = "COM4"
        self.engine.config["axisB"]["port"] = "COM4"
        self.engine.config["axisA"]["axis_mode"] = "hardware"
        self.engine.config["axisB"]["axis_mode"] = "hardware"

        with patch.object(self.engine, "_read_status_with_retries", return_value={"ready": True, "homed": False, "alarm_code": 0}):
            with patch.object(self.engine.drv_a, "home", return_value=True) as home_mock:
                ok, msg = self.engine.manual_home("A")

        self.assertTrue(ok)
        self.assertEqual(msg, "ok")
        self.assertEqual(home_mock.call_args.kwargs.get("allow_reconnect_retry"), False)

    def test_overcurrent_enters_error(self):
        self.engine.state = "RUNNING"
        self.engine._active_axes_required = {"A"}
        self.engine._active_safety_limits = {"A": 100.0, "B": None}
        self.engine._check_axis_faults("A", self.engine.drv_a, {"current_ma": 150.0, "alarm_code": 0})
        self.assertEqual(self.engine.state, "ERROR")
        self.assertEqual(self.engine.error_reason, "ERROR_OVERCURRENT")

    def test_run_recorder_writes_summary_and_steps(self):
        with tempfile.TemporaryDirectory() as td:
            self.engine._runs_root = td
            self.engine.progress_current = 1
            self.engine._prepare_run_record(
                sequence=[{"type": "MOVE_A", "pos": 5}],
                total_cycles=3,
                safety_limits={"A": 2000.0, "B": None},
                run_snapshot={"k": "v"},
            )
            self.assertIsNotNone(self.engine._active_run)
            self.engine._record_run_step(
                cycle=1,
                step_idx=0,
                row={
                    "axis": "A",
                    "target_mm": 5.0,
                    "actual_mm": 5.0,
                    "step_displacement_mm": 5.0,
                    "peak_current_ma": 123.0,
                    "peak_force_out": 44.0,
                },
            )
            self.engine._finalize_run_record(status="finished", reason="FINISHED")

            run_dirs = [d for d in os.listdir(td) if os.path.isdir(os.path.join(td, d))]
            self.assertGreaterEqual(len(run_dirs), 1)
            run_dir = os.path.join(td, run_dirs[0])
            with open(os.path.join(run_dir, "summary.json"), "r", encoding="utf-8") as f:
                summary = json.load(f)
            self.assertEqual(summary.get("status"), "finished")
            with open(os.path.join(run_dir, "steps.csv"), "r", encoding="utf-8") as f:
                content = f.read()
            self.assertIn("peak_current_ma", content)


class MultiGroupConnectivityTests(unittest.TestCase):
    def setUp(self):
        self.engine = MultiGroupEngine(
            broadcast_func=lambda *_: None,
            config={"simulation_mode": True},
            start_monitor=False,
        )

    def tearDown(self):
        self.engine.shutdown()

    def test_auto_connect_maps_four_axes(self):
        captured = {}

        def fake_apply(cfg):
            captured["cfg"] = self.engine._normalize_full_config(cfg)
            self.engine.config = captured["cfg"]

        def fake_probe(port, slave_id, timeout_s=None):
            _ = timeout_s
            return (port, slave_id) in {
                ("COM5", 1),
                ("COM5", 2),
                ("COM6", 3),
                ("COM6", 4),
            }

        preferred = {
            "simulation_mode": False,
            "axisA": {"port": "COM3", "slave_id": 1},
            "axisB": {"port": "COM4", "slave_id": 2},
            "axisC": {"port": "COM5", "slave_id": 3},
            "axisD": {"port": "COM6", "slave_id": 4},
        }

        with patch("engine.enumerate_serial_ports", return_value=[{"port": "COM5"}, {"port": "COM6"}]):
            with patch("engine.CylinderDriver.probe", side_effect=fake_probe):
                with patch.object(self.engine, "apply_config", side_effect=fake_apply):
                    result = self.engine.auto_connect(1, 8, preferred)

        self.assertTrue(result["connected"])
        self.assertEqual(captured["cfg"]["axisA"]["slave_id"], 1)
        self.assertEqual(captured["cfg"]["axisB"]["slave_id"], 2)
        self.assertEqual(captured["cfg"]["axisC"]["slave_id"], 3)
        self.assertEqual(captured["cfg"]["axisD"]["slave_id"], 4)

    def test_auto_connect_falls_back_to_ab_only(self):
        captured = {}

        def fake_apply_groups(new_g1, new_g2, normalized_full, log_message=""):
            captured["g1"] = new_g1
            captured["g2"] = new_g2
            captured["full"] = self.engine._normalize_full_config(normalized_full)
            self.engine.config = captured["full"]

        def fake_probe(port, slave_id, timeout_s=None):
            _ = timeout_s
            return (port, slave_id) in {
                ("COM4", 1),
                ("COM4", 2),
            }

        preferred = {
            "simulation_mode": False,
            "axisA": {"port": "COM3", "slave_id": 1},
            "axisB": {"port": "COM4", "slave_id": 2},
            "axisC": {"port": "COM5", "slave_id": 3},
            "axisD": {"port": "COM6", "slave_id": 4},
        }

        with patch("engine.enumerate_serial_ports", return_value=[{"port": "COM4"}]):
            with patch("engine.CylinderDriver.probe", side_effect=fake_probe):
                with patch.object(self.engine, "_apply_group_configs", side_effect=fake_apply_groups):
                    result = self.engine.auto_connect(1, 8, preferred)

        self.assertTrue(result["connected"])
        self.assertEqual(result.get("mode"), "ab_only")
        self.assertFalse(captured["g1"]["simulation_mode"])
        self.assertTrue(captured["g2"]["simulation_mode"])
        self.assertEqual(captured["full"]["axisA"]["slave_id"], 1)
        self.assertEqual(captured["full"]["axisB"]["slave_id"], 2)

    def test_auto_connect_falls_back_to_single_axis(self):
        captured = {}

        def fake_apply(cfg):
            captured["cfg"] = self.engine._normalize_full_config(cfg)
            self.engine.config = captured["cfg"]

        def fake_probe(port, slave_id, timeout_s=None):
            _ = timeout_s
            return (port, slave_id) == ("COM9", 7)

        preferred = {
            "simulation_mode": False,
            "axisA": {"port": "COM3", "slave_id": 7},
            "axisB": {"port": "COM4", "slave_id": 2},
            "axisC": {"port": "COM5", "slave_id": 3},
            "axisD": {"port": "COM6", "slave_id": 4},
        }

        with patch("engine.enumerate_serial_ports", return_value=[{"port": "COM9"}]):
            with patch("engine.CylinderDriver.probe", side_effect=fake_probe):
                with patch.object(self.engine, "apply_config", side_effect=fake_apply):
                    result = self.engine.auto_connect(1, 8, preferred)

        self.assertTrue(result["connected"])
        self.assertEqual(result.get("mode"), "single_axis")
        self.assertEqual(result.get("single_axis"), "A")
        self.assertEqual(captured["cfg"]["axisA"]["axis_mode"], "hardware")
        self.assertEqual(captured["cfg"]["axisB"]["axis_mode"], "simulation")

    def test_telemetry_snapshot_uses_cache_without_diagnostics_read(self):
        self.engine._handle_group_event("g1", "telemetry", {"state": "RUNNING", "cylA": {"pos_mm": 1.2}, "cylB": {"pos_mm": 2.3}})
        self.engine._handle_group_event("g2", "telemetry", {"state": "IDLE", "cylC": {"pos_mm": 3.4}, "cylD": {"pos_mm": 4.5}})

        with patch.object(self.engine, "get_diagnostics", side_effect=RuntimeError("should not be called")):
            snapshot = self.engine.get_telemetry_snapshot()

        self.assertEqual(snapshot["g1"]["state"], "RUNNING")
        self.assertAlmostEqual(snapshot["g1"]["cylA"]["pos_mm"], 1.2, places=2)
        self.assertAlmostEqual(snapshot["g2"]["cylD"]["pos_mm"], 4.5, places=2)


if __name__ == "__main__":
    unittest.main()
