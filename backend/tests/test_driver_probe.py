import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, "backend")

from driver import CylinderDriver, enumerate_serial_ports  # noqa: E402


class _FakePort:
    def __init__(self, device: str, description: str, hwid: str) -> None:
        self.device = device
        self.description = description
        self.hwid = hwid


class DriverProbeTests(unittest.TestCase):
    def test_enumerate_serial_ports_sorted(self):
        with patch(
            "driver.list_ports.comports",
            return_value=[
                _FakePort("COM9", "USB B", "HWID_B"),
                _FakePort("COM3", "USB A", "HWID_A"),
            ],
        ):
            ports = enumerate_serial_ports()

        self.assertEqual(
            ports,
            [
                {"port": "COM3", "description": "USB A", "hwid": "HWID_A"},
                {"port": "COM9", "description": "USB B", "hwid": "HWID_B"},
            ],
        )

    def test_connect_requires_probe_success(self):
        inst = MagicMock()
        inst.serial = MagicMock()
        inst.read_register.return_value = 0x0400

        with patch("driver.minimalmodbus.Instrument", return_value=inst):
            drv = CylinderDriver(port="COM5", slave_id=1, simulation_mode=False)
            ok = drv.connect()

        self.assertTrue(ok)
        self.assertTrue(drv.connected)
        self.assertIs(drv.instrument, inst)
        inst.read_register.assert_called_once()

    def test_connect_fails_when_probe_fails(self):
        inst = MagicMock()
        inst.serial = MagicMock()
        inst.read_register.side_effect = RuntimeError("no response")

        with patch("driver.minimalmodbus.Instrument", return_value=inst):
            drv = CylinderDriver(port="COM5", slave_id=1, simulation_mode=False)
            ok = drv.connect()

        self.assertFalse(ok)
        self.assertFalse(drv.connected)
        self.assertIsNone(drv.instrument)
        inst.serial.close.assert_called_once()

    def test_class_probe_uses_register_read(self):
        inst = MagicMock()
        inst.serial = MagicMock()
        inst.read_register.return_value = 0x0000
        with patch("driver.minimalmodbus.Instrument", return_value=inst):
            ok = CylinderDriver.probe("COM7", 2)

        self.assertTrue(ok)
        inst.read_register.assert_called_once()

    def test_reset_alarm_disables_motor_before_reset_pulse(self):
        drv = CylinderDriver(port="COM5", slave_id=1, simulation_mode=True)
        drv._sim_alarm_code = 0x20
        calls: list[tuple] = []

        def fake_set(bit_index, value):
            calls.append(("set", bit_index, value))
            return True

        def fake_pulse(bit_index):
            calls.append(("pulse", bit_index))
            return True

        with patch.object(drv, "_set_control_bit", side_effect=fake_set):
            with patch.object(drv, "_pulse_control_bit", side_effect=fake_pulse):
                ok = drv.reset_alarm()

        self.assertTrue(ok)
        self.assertEqual(
            calls,
            [
                ("set", drv.BIT_ENABLE, 0),
                ("set", drv.BIT_RESET, 0),
                ("pulse", drv.BIT_RESET),
            ],
        )
        self.assertEqual(drv._sim_alarm_code, 0)

    def test_get_status_tolerates_optional_feedback_read_failures(self):
        drv = CylinderDriver(port="COM8", slave_id=1, simulation_mode=False)
        inst = MagicMock()
        inst.serial = MagicMock()

        status_word = (1 << drv.BIT_READY) | (1 << drv.BIT_HOME_DONE) | (1 << drv.BIT_REACHED)

        def fake_read(addr, _decimals, _func, signed=False):
            if addr == drv.REG_STATUS_WORD:
                return status_word
            if addr == drv.REG_ALARM_CODE:
                return 0
            if addr == drv.REG_POS_FB_0P01MM:
                return 1234
            if addr == drv.REG_SPEED_FB_0P01MM_S:
                raise RuntimeError("speed read transient failure")
            if addr == drv.REG_CURRENT_MA:
                raise RuntimeError("current read transient failure")
            return 0

        inst.read_register.side_effect = fake_read
        drv.instrument = inst
        drv.connected = True

        status = drv.get_status()

        self.assertIsNotNone(status)
        self.assertTrue(status["ready"])
        self.assertTrue(status["homed"])
        self.assertAlmostEqual(status["pos_mm"], 12.34, places=2)
        self.assertEqual(status["speed_mm_s"], 0.0)
        self.assertEqual(status["current_ma"], 0.0)
        self.assertTrue(drv.connected)

    def test_trigger_home_fallbacks_to_legacy_register(self):
        drv = CylinderDriver(port="COM5", slave_id=1, simulation_mode=False)
        drv.connected = True
        drv.instrument = MagicMock()
        drv.instrument.serial = MagicMock()

        with patch.object(drv, "_pulse_control_bit", return_value=False):
            with patch.object(drv, "_write_register", return_value=True) as write_reg:
                ok = drv.trigger_home()

        self.assertTrue(ok)
        write_reg.assert_called_with(drv.REG_HOME_TRIGGER_LEGACY, 1)


if __name__ == "__main__":
    unittest.main()
