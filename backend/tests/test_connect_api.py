import asyncio
import threading
import sys
import unittest
from unittest.mock import patch

from fastapi import HTTPException

sys.path.insert(0, "backend")

import main  # noqa: E402


class _FakeEngine:
    def __init__(self, auto_result=None, apply_error: str | None = None, auto_error: str | None = None):
        self._auto_result = auto_result or {"connected": False, "config": {}, "logs": []}
        self._apply_error = apply_error
        self._auto_error = auto_error
        self.applied_config = None
        self.g1_state = "IDLE"
        self.g2_state = "IDLE"
        self.auto_connect_calls = 0
        self._auto_connect_event: threading.Event | None = None

    def get_groups_snapshot(self):
        return {
            "g1": {"state": self.g1_state},
            "g2": {"state": self.g2_state},
        }

    def get_snapshot(self, group="g1"):
        return {"state": self.g1_state if group == "g1" else self.g2_state}

    def get_telemetry_snapshot(self):
        return {"g1": {}, "g2": {}}

    def auto_connect(self, slave_id_start, slave_id_end, preferred_config):
        self.auto_connect_calls += 1
        if self._auto_connect_event is not None:
            self._auto_connect_event.wait(timeout=2.0)
        if self._auto_error:
            raise RuntimeError(self._auto_error)
        return self._auto_result

    def apply_config(self, cfg):
        if self._apply_error:
            raise RuntimeError(self._apply_error)
        self.applied_config = cfg

    def get_diagnostics(self):
        return {"axis_status": {"A": {"connected": True}, "B": {"connected": True}, "C": {"connected": False}, "D": {"connected": False}}}

    def list_runs(self, limit=50):
        _ = limit
        return [{"run_id": "g1_abc", "status": "finished"}]

    def get_run(self, run_id):
        if run_id != "g1_abc":
            return None
        return {"run_id": run_id, "summary": {"run_id": run_id, "status": "finished"}, "files": {"summary_json": "x", "steps_csv": "y"}}

    def manual_home(self, axis, direction=None):
        _ = (axis, direction)
        return True, "ok"

    def manual_init(self, axis, direction=None):
        _ = (axis, direction)
        return True, "ok"


class ConnectApiTests(unittest.TestCase):
    def setUp(self):
        self.old_engine = main.engine
        self.old_runtime = main.runtime_config
        self.old_connect_lock = main.connect_lock
        main.runtime_config = main.EngineConfig()
        main.connect_lock = asyncio.Lock()

    def tearDown(self):
        main.engine = self.old_engine
        main.runtime_config = self.old_runtime
        main.connect_lock = self.old_connect_lock

    def test_auto_connect_updates_runtime_config(self):
        fake_engine = _FakeEngine(
            auto_result={
                "connected": True,
                "config": {
                    "simulation_mode": False,
                    "axisA": {"port": "COM5", "slave_id": 1, "home_direction": 0, "home_timeout_s": 5, "max_speed_mm_s": 300.0, "accel_pct": 50.0},
                    "axisB": {"port": "COM5", "slave_id": 2, "home_direction": 0, "home_timeout_s": 5, "max_speed_mm_s": 300.0, "accel_pct": 50.0},
                    "axisC": {"port": "COM6", "slave_id": 3, "home_direction": 0, "home_timeout_s": 5, "max_speed_mm_s": 300.0, "accel_pct": 50.0},
                    "axisD": {"port": "COM6", "slave_id": 4, "home_direction": 0, "home_timeout_s": 5, "max_speed_mm_s": 300.0, "accel_pct": 50.0},
                },
                "logs": ["ok"],
            }
        )
        main.engine = fake_engine

        result = asyncio.run(main.connect_device(main.ConnectRequest(mode="auto")))

        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["connected"])
        self.assertFalse(main.runtime_config.simulation_mode)
        self.assertEqual(main.runtime_config.axisA.port, "COM5")
        self.assertEqual(main.runtime_config.axisD.slave_id, 4)
        self.assertIn("axis_binding", result)
        self.assertEqual(result["axis_binding"]["A"]["slave_id"], 1)

    def test_manual_connect_calls_apply_config(self):
        fake_engine = _FakeEngine()
        main.engine = fake_engine

        req = main.ConnectRequest(
            mode="manual",
            axisA=main.AxisConfig(port="COM7", slave_id=1),
            axisB=main.AxisConfig(port="COM8", slave_id=2),
            axisC=main.AxisConfig(port="COM9", slave_id=3),
            axisD=main.AxisConfig(port="COM10", slave_id=4),
        )
        result = asyncio.run(main.connect_device(req))

        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["connected"])
        self.assertIsNotNone(fake_engine.applied_config)
        self.assertEqual(fake_engine.applied_config["axisA"]["port"], "COM7")
        self.assertEqual(fake_engine.applied_config["axisD"]["slave_id"], 4)
        self.assertFalse(main.runtime_config.simulation_mode)
        self.assertIn("axis_binding", result)

    def test_manual_connect_returns_http_400_on_failure(self):
        fake_engine = _FakeEngine(apply_error="connect failed")
        main.engine = fake_engine

        req = main.ConnectRequest(
            mode="manual",
            axisA=main.AxisConfig(port="COM7", slave_id=1),
            axisB=main.AxisConfig(port="COM8", slave_id=2),
            axisC=main.AxisConfig(port="COM9", slave_id=3),
            axisD=main.AxisConfig(port="COM10", slave_id=4),
        )
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(main.connect_device(req))

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("connect failed", str(ctx.exception.detail))

    def test_get_ports_endpoint_uses_enumerator(self):
        with patch("main.enumerate_serial_ports", return_value=[{"port": "COM3", "description": "", "hwid": ""}]):
            result = asyncio.run(main.get_ports())

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["ports"][0]["port"], "COM3")

    def test_auto_connect_exception_is_downgraded_to_connected_false(self):
        fake_engine = _FakeEngine(auto_error="serial stack broken")
        main.engine = fake_engine

        result = asyncio.run(main.connect_device(main.ConnectRequest(mode="auto")))

        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["connected"])
        self.assertIn("exception", " ".join(result.get("logs", [])).lower())

    def test_connect_single_flight_rejects_second_request(self):
        fake_engine = _FakeEngine(auto_result={"connected": False, "config": main.EngineConfig().model_dump(), "logs": []})
        fake_engine._auto_connect_event = threading.Event()
        main.engine = fake_engine

        async def _run():
            t1 = asyncio.create_task(main.connect_device(main.ConnectRequest(mode="auto")))
            await asyncio.sleep(0.05)
            with self.assertRaises(HTTPException) as ctx:
                await main.connect_device(main.ConnectRequest(mode="auto"))
            self.assertEqual(ctx.exception.status_code, 409)
            self.assertIn("already in progress", str(ctx.exception.detail).lower())
            fake_engine._auto_connect_event.set()
            await t1

        asyncio.run(_run())
        self.assertEqual(fake_engine.auto_connect_calls, 1)

    def test_manual_init_endpoint_uses_manual_init_handler(self):
        class _ManualEngine(_FakeEngine):
            def __init__(self):
                super().__init__()
                self.home_called = 0
                self.init_called = 0

            def manual_home(self, axis, direction=None):
                _ = (axis, direction)
                self.home_called += 1
                return True, "ok"

            def manual_init(self, axis, direction=None):
                _ = (axis, direction)
                self.init_called += 1
                return True, "ok"

        fake_engine = _ManualEngine()
        main.engine = fake_engine

        result = asyncio.run(main.manual_init(main.ManualHomeRequest(axis="A")))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(fake_engine.init_called, 1)
        self.assertEqual(fake_engine.home_called, 0)

    def test_list_runs_endpoint(self):
        fake_engine = _FakeEngine()
        main.engine = fake_engine
        result = asyncio.run(main.list_runs())
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["runs"][0]["run_id"], "g1_abc")

    def test_get_run_endpoint(self):
        fake_engine = _FakeEngine()
        main.engine = fake_engine
        result = asyncio.run(main.get_run("g1_abc"))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["run_id"], "g1_abc")


if __name__ == "__main__":
    unittest.main()
