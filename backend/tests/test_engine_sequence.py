import sys
import time
import unittest

sys.path.insert(0, 'backend')

from engine import TestEngine  # noqa: E402


class EngineSequenceTests(unittest.TestCase):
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

    def test_sequence_finishes_successfully(self):
        engine, events = self._make_engine()
        try:
            engine.manual_home('A')
            engine.manual_home('B')

            ok, msg = engine.start_sequence([
                {'id': '1', 'type': 'DELAY', 'time': 0.1},
            ], total_cycles=2)
            self.assertTrue(ok, msg)
            self.assertTrue(self._wait_done(engine))

            states = [
                p.get('state') for t, p in events if t == 'status' and isinstance(p, dict)
            ]
            self.assertIn('FINISHED', states)
        finally:
            engine.shutdown()

    def test_pause_resume_completes(self):
        engine, events = self._make_engine()
        try:
            engine.manual_home('A')
            engine.manual_home('B')

            ok, _ = engine.start_sequence([
                {'id': '1', 'type': 'DELAY', 'time': 0.5},
            ], total_cycles=3)
            self.assertTrue(ok)

            time.sleep(0.15)
            ok_p, _ = engine.pause()
            self.assertTrue(ok_p)
            self.assertEqual(engine.state, 'PAUSED')

            time.sleep(0.1)
            ok_r, _ = engine.resume()
            self.assertTrue(ok_r)
            self.assertEqual(engine.state, 'RUNNING')

            self.assertTrue(self._wait_done(engine))
            self.assertEqual(engine.state, 'FINISHED')
        finally:
            engine.shutdown()

    def test_move_sequence_with_simulation(self):
        engine, events = self._make_engine()
        try:
            engine.manual_home('A')
            engine.manual_home('B')

            ok, msg = engine.start_sequence([
                {'id': '1', 'type': 'MOVE_A', 'pos': 10.0, 'speed': 50.0, 'force': 50.0},
                {'id': '2', 'type': 'MOVE_B', 'pos': 15.0, 'speed': 50.0, 'force': 50.0},
            ], total_cycles=1)
            self.assertTrue(ok, msg)
            self.assertTrue(self._wait_done(engine))
            self.assertEqual(engine.state, 'FINISHED')
        finally:
            engine.shutdown()

    def test_cannot_start_while_running(self):
        engine, _ = self._make_engine()
        try:
            engine.manual_home('A')
            engine.manual_home('B')

            ok, _ = engine.start_sequence([
                {'id': '1', 'type': 'DELAY', 'time': 2.0},
            ], total_cycles=1)
            self.assertTrue(ok)

            ok2, msg2 = engine.start_sequence([
                {'id': '1', 'type': 'DELAY', 'time': 0.1},
            ], total_cycles=1)
            self.assertFalse(ok2)
            self.assertIn('already', msg2.lower())
        finally:
            engine.stop()
            engine.shutdown()

    def test_empty_sequence_rejected(self):
        engine, _ = self._make_engine()
        try:
            ok, msg = engine.start_sequence([], total_cycles=1)
            self.assertFalse(ok)
            self.assertIn('empty', msg.lower())
        finally:
            engine.shutdown()


class EngineHomingStateTests(unittest.TestCase):
    def test_auto_home_enters_homing_state(self):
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
        try:
            ok, msg = engine.start_sequence(
                [{'id': '1', 'type': 'DELAY', 'time': 0.1}],
                total_cycles=1,
                auto_home=True,
            )
            self.assertTrue(ok, msg)

            states = [
                p.get('state') for t, p in events if t == 'status' and isinstance(p, dict)
            ]
            self.assertIn('HOMING', states)

            deadline = time.time() + 10.0
            while time.time() < deadline:
                if engine.main_thread is None or not engine.main_thread.is_alive():
                    break
                time.sleep(0.05)

            self.assertEqual(engine.state, 'FINISHED')
        finally:
            engine.shutdown()

    def test_start_without_auto_home_skips_homing(self):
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
        try:
            engine.manual_home('A')
            engine.manual_home('B')

            ok, _ = engine.start_sequence(
                [{'id': '1', 'type': 'DELAY', 'time': 0.1}],
                total_cycles=1,
                auto_home=False,
            )
            self.assertTrue(ok)

            states_before_running = []
            for t, p in events:
                if t == 'status' and isinstance(p, dict):
                    states_before_running.append(p.get('state'))

            self.assertNotIn('HOMING', states_before_running)
        finally:
            engine.stop()
            engine.shutdown()


if __name__ == '__main__':
    unittest.main()
