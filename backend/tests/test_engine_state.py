import sys
import time
import unittest

sys.path.insert(0, 'backend')

from engine import TestEngine  # noqa: E402


class EngineStateTests(unittest.TestCase):
    def test_stop_does_not_transition_to_finished(self):
        events = []

        def broadcast(event_type, payload):
            events.append((event_type, payload))

        engine = TestEngine(
            broadcast_func=broadcast,
            config={
                'simulation_mode': True,
                'axisA': {'port': 'COM3', 'slave_id': 1, 'home_direction': 0, 'home_timeout_s': 5},
                'axisB': {'port': 'COM4', 'slave_id': 1, 'home_direction': 0, 'home_timeout_s': 5},
            },
        )

        try:
            ok, _ = engine.start_sequence([
                {'id': '1', 'type': 'DELAY', 'time': 1.0}
            ], 3)
            self.assertTrue(ok)

            time.sleep(0.1)
            engine.stop()

            deadline = time.time() + 4.0
            while time.time() < deadline and engine.main_thread and engine.main_thread.is_alive():
                time.sleep(0.05)

            states = [
                payload.get('state')
                for event_type, payload in events
                if event_type == 'status' and isinstance(payload, dict)
            ]
            self.assertIn('STOPPED', states)
            self.assertNotIn('FINISHED', states)
        finally:
            engine.shutdown()


if __name__ == '__main__':
    unittest.main()
