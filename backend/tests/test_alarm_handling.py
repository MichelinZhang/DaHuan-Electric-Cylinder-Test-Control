import sys
import unittest

sys.path.insert(0, 'backend')

from engine import (  # noqa: E402
    ALARM_DESCRIPTIONS,
    HARD_CLEAR_ALARMS,
    PREHOME_GUARD_ALARMS,
    SOFT_CLEAR_ALARMS,
    get_alarm_description,
)


class AlarmDescriptionTests(unittest.TestCase):
    def test_known_soft_alarms_have_descriptions(self):
        for code in SOFT_CLEAR_ALARMS:
            desc = get_alarm_description(code)
            self.assertNotIn('Unknown', desc, f"Alarm 0x{code:02X} should have a description")

    def test_known_hard_alarms_have_descriptions(self):
        for code in HARD_CLEAR_ALARMS:
            desc = get_alarm_description(code)
            self.assertNotIn('Unknown', desc, f"Alarm 0x{code:02X} should have a description")

    def test_prehome_guard_alarms_have_descriptions(self):
        for code in PREHOME_GUARD_ALARMS:
            desc = get_alarm_description(code)
            self.assertNotIn('Unknown', desc, f"Alarm 0x{code:02X} should have a description")

    def test_unknown_alarm_code_returns_hex(self):
        desc = get_alarm_description(0xFF)
        self.assertIn('0xff', desc.lower())

    def test_alarm_descriptions_dict_not_empty(self):
        self.assertTrue(len(ALARM_DESCRIPTIONS) > 0)


class AlarmClassificationTests(unittest.TestCase):
    def test_no_overlap_between_alarm_categories(self):
        self.assertEqual(
            len(SOFT_CLEAR_ALARMS & HARD_CLEAR_ALARMS), 0,
            "Soft and hard alarm sets must not overlap"
        )
        self.assertEqual(
            len(SOFT_CLEAR_ALARMS & PREHOME_GUARD_ALARMS), 0,
            "Soft and prehome alarm sets must not overlap"
        )
        self.assertEqual(
            len(HARD_CLEAR_ALARMS & PREHOME_GUARD_ALARMS), 0,
            "Hard and prehome alarm sets must not overlap"
        )

    def test_soft_alarms_are_valid_byte_codes(self):
        for code in SOFT_CLEAR_ALARMS:
            self.assertGreater(code, 0)
            self.assertLessEqual(code, 0xFF)

    def test_hard_alarms_are_valid_byte_codes(self):
        for code in HARD_CLEAR_ALARMS:
            self.assertGreater(code, 0)
            self.assertLessEqual(code, 0xFF)


if __name__ == '__main__':
    unittest.main()
