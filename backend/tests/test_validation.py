import sys
import unittest

from pydantic import ValidationError

sys.path.insert(0, 'backend')

from main import AxisConfig, ConnectRequest, ManualMoveRequest, RunRequest, SafetyLimits, StepItem  # noqa: E402


class ValidationTests(unittest.TestCase):
    def test_valid_move_step(self):
        step = StepItem(type='MOVE_A', pos=30, speed=100, force=1)
        self.assertEqual(step.type, 'MOVE_A')

    def test_valid_move_c_step(self):
        step = StepItem(type='MOVE_C', pos=10, speed=50, force=50)
        self.assertEqual(step.type, 'MOVE_C')

    def test_valid_move_force_zero(self):
        step = StepItem(type='MOVE_A', pos=10, speed=20, force=0)
        self.assertEqual(step.force, 0)

    def test_valid_manual_move_force_zero(self):
        req = ManualMoveRequest(axis='A', pos=5, speed=0, force=0, accel_pct=0, push_stroke_mm=0)
        self.assertEqual(req.force, 0)
        self.assertEqual(req.speed, 0)
        self.assertEqual(req.accel_pct, 0)

    def test_invalid_position_out_of_range(self):
        with self.assertRaises(ValidationError):
            StepItem(type='MOVE_A', pos=1001, speed=50, force=50)

    def test_invalid_delay_out_of_range(self):
        with self.assertRaises(ValidationError):
            StepItem(type='DELAY', time=601)

    def test_run_request_cycles_limit(self):
        with self.assertRaises(ValidationError):
            RunRequest(
                cycles=100001,
                sequence=[StepItem(type='DELAY', time=1)],
            )

    def test_axis_config_housing_max_back_compat(self):
        cfg = AxisConfig(port='COM3', slave_id=1, stroke_max_mm=42.5)
        self.assertAlmostEqual(cfg.housing_max_mm, 42.5, places=3)
        self.assertAlmostEqual(cfg.stroke_max_mm, 42.5, places=3)

    def test_manual_connect_duplicate_port_id_rejected(self):
        with self.assertRaises(ValidationError):
            ConnectRequest(
                mode='manual',
                axisA=AxisConfig(port='COM3', slave_id=1),
                axisB=AxisConfig(port='COM3', slave_id=1),
                axisC=AxisConfig(port='COM5', slave_id=3),
                axisD=AxisConfig(port='COM6', slave_id=4),
            )

    def test_run_request_safety_limits(self):
        req = RunRequest(
            cycles=10,
            sequence=[StepItem(type='DELAY', time=1)],
            safety_limits=SafetyLimits(axisA=2500, axisB=0),
        )
        self.assertEqual(req.safety_limits.axisA, 2500)


if __name__ == '__main__':
    unittest.main()
