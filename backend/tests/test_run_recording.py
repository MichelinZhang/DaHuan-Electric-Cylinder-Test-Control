import json
import os
import sys
import time
import unittest

sys.path.insert(0, 'backend')

from engine import TestEngine  # noqa: E402


class RunRecordingTests(unittest.TestCase):
    def _make_engine(self):
        events = []

        def broadcast(event_type, payload):
            events.append((event_type, payload))

        engine = TestEngine(
            broadcast_func=broadcast,
            config={
                'simulation_mode': True,
                'axisA': {'port': 'COM3', 'slave_id': 1, 'home_direction': 0, 'home_timeout_s': 5},
                'axisB': {'port': 'COM4', 'slave_id': 2, 'home_direction': 0, 'home_timeout_s': 5},
            },
        )
        return engine, events

    def _wait_done(self, engine, timeout_s=10.0):
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            if engine.main_thread is None or not engine.main_thread.is_alive():
                return True
            time.sleep(0.05)
        return False

    def test_run_creates_summary_json(self):
        engine, _ = self._make_engine()
        try:
            engine.manual_home('A')
            engine.manual_home('B')

            ok, _ = engine.start_sequence(
                [{'id': '1', 'type': 'DELAY', 'time': 0.05}],
                total_cycles=1,
            )
            self.assertTrue(ok)
            self.assertTrue(self._wait_done(engine))

            runs = engine.list_runs()
            self.assertTrue(len(runs) >= 1)

            latest_run = runs[0]
            self.assertEqual(latest_run['status'], 'finished')
            self.assertEqual(latest_run['cycles_completed'], 1)

            run_detail = engine.get_run(latest_run['run_id'])
            self.assertIsNotNone(run_detail)
            summary = run_detail['summary']
            self.assertEqual(summary['status'], 'finished')
            self.assertEqual(summary['cycles_total'], 1)
        finally:
            engine.shutdown()

    def test_run_creates_steps_csv(self):
        engine, _ = self._make_engine()
        try:
            engine.manual_home('A')
            engine.manual_home('B')

            ok, _ = engine.start_sequence(
                [
                    {'id': '1', 'type': 'MOVE_A', 'pos': 5.0, 'speed': 50.0, 'force': 50.0},
                    {'id': '2', 'type': 'DELAY', 'time': 0.05},
                ],
                total_cycles=1,
            )
            self.assertTrue(ok)
            self.assertTrue(self._wait_done(engine))

            runs = engine.list_runs()
            self.assertTrue(len(runs) >= 1)

            run_detail = engine.get_run(runs[0]['run_id'])
            steps_csv_path = run_detail['files'].get('steps_csv')
            self.assertIsNotNone(steps_csv_path)
            self.assertTrue(os.path.isfile(steps_csv_path))

            with open(steps_csv_path, 'r', encoding='utf-8') as f:
                lines = f.readlines()
            self.assertTrue(len(lines) >= 2, "Expected header + at least 1 data row")
            header = lines[0].strip()
            self.assertIn('timestamp', header)
            self.assertIn('peak_current_ma', header)
        finally:
            engine.shutdown()

    def test_stopped_run_records_stopped_status(self):
        engine, _ = self._make_engine()
        try:
            engine.manual_home('A')
            engine.manual_home('B')

            ok, _ = engine.start_sequence(
                [{'id': '1', 'type': 'DELAY', 'time': 5.0}],
                total_cycles=10,
            )
            self.assertTrue(ok)

            time.sleep(0.15)
            engine.stop()
            self.assertTrue(self._wait_done(engine))

            runs = engine.list_runs()
            self.assertTrue(len(runs) >= 1)
            latest = runs[0]
            self.assertEqual(latest['status'], 'stopped')
        finally:
            engine.shutdown()

    def test_run_id_contains_group_name(self):
        engine, _ = self._make_engine()
        try:
            engine.manual_home('A')
            engine.manual_home('B')

            ok, _ = engine.start_sequence(
                [{'id': '1', 'type': 'DELAY', 'time': 0.05}],
                total_cycles=1,
            )
            self.assertTrue(ok)
            self.assertTrue(self._wait_done(engine))

            runs = engine.list_runs()
            self.assertTrue(len(runs) >= 1)
            self.assertTrue(runs[0]['run_id'].startswith('g1_'))
        finally:
            engine.shutdown()


if __name__ == '__main__':
    unittest.main()
