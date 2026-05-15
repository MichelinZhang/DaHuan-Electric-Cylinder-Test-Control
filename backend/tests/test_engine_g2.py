import sys
import time
import unittest

sys.path.insert(0, 'backend')

from engine import MultiGroupEngine  # noqa: E402


class MultiGroupEngineG2Tests(unittest.TestCase):
    def _make_engine(self):
        events = []

        def broadcast(event_type, payload):
            events.append((event_type, payload))

        engine = MultiGroupEngine(
            broadcast_func=broadcast,
            config={
                'simulation_mode': True,
                'axisA': {'port': 'COM3', 'slave_id': 1},
                'axisB': {'port': 'COM4', 'slave_id': 2},
                'axisC': {'port': 'COM5', 'slave_id': 3},
                'axisD': {'port': 'COM6', 'slave_id': 4},
            },
        )
        return engine, events

    def _wait_group_done(self, engine, group='g2', timeout_s=10.0):
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            snapshot = engine.get_snapshot(group)
            if snapshot['state'] in {'FINISHED', 'STOPPED', 'ERROR', 'IDLE'}:
                return True
            time.sleep(0.05)
        return False

    def test_g2_sequence_normalization(self):
        engine, events = self._make_engine()
        try:
            engine.manual_home('C')
            engine.manual_home('D')

            sequence = [
                {'id': '1', 'type': 'MOVE_A', 'pos': 10.0, 'speed': 50.0, 'force': 50.0},
                {'id': '2', 'type': 'MOVE_B', 'pos': 5.0, 'speed': 50.0, 'force': 50.0},
            ]
            ok, msg = engine.start_sequence(sequence, total_cycles=1, group='g2')
            self.assertTrue(ok, msg)
            self.assertTrue(self._wait_group_done(engine, 'g2'))
            self.assertEqual(engine.get_snapshot('g2')['state'], 'FINISHED')
        finally:
            engine.shutdown()

    def test_g2_independent_of_g1(self):
        engine, events = self._make_engine()
        try:
            engine.manual_home('A')
            engine.manual_home('B')
            engine.manual_home('C')
            engine.manual_home('D')

            ok1, _ = engine.start_sequence(
                [{'id': '1', 'type': 'DELAY', 'time': 1.0}],
                total_cycles=1,
                group='g1',
            )
            self.assertTrue(ok1)

            ok2, _ = engine.start_sequence(
                [{'id': '1', 'type': 'DELAY', 'time': 0.1}],
                total_cycles=1,
                group='g2',
            )
            self.assertTrue(ok2)

            self.assertTrue(self._wait_group_done(engine, 'g2', timeout_s=5.0))
            self.assertEqual(engine.get_snapshot('g2')['state'], 'FINISHED')
            self.assertIn(engine.get_snapshot('g1')['state'], {'RUNNING', 'PAUSED'})
        finally:
            engine.stop('g1')
            engine.stop('g2')
            engine.shutdown()

    def test_groups_snapshot_includes_both(self):
        engine, _ = self._make_engine()
        try:
            snapshot = engine.get_groups_snapshot()
            self.assertIn('g1', snapshot)
            self.assertIn('g2', snapshot)
            self.assertIn('state', snapshot['g1'])
            self.assertIn('state', snapshot['g2'])
        finally:
            engine.shutdown()

    def test_list_runs_merges_both_groups(self):
        engine, _ = self._make_engine()
        try:
            engine.manual_home('A')
            engine.manual_home('B')
            engine.manual_home('C')
            engine.manual_home('D')

            engine.start_sequence(
                [{'id': '1', 'type': 'DELAY', 'time': 0.05}],
                total_cycles=1,
                group='g1',
            )
            self._wait_group_done(engine, 'g1')

            engine.start_sequence(
                [{'id': '1', 'type': 'DELAY', 'time': 0.05}],
                total_cycles=1,
                group='g2',
            )
            self._wait_group_done(engine, 'g2')

            runs = engine.list_runs(limit=50)
            groups_seen = set(r.get('group') for r in runs)
            self.assertIn('g1', groups_seen)
            self.assertIn('g2', groups_seen)
        finally:
            engine.shutdown()

    def test_group_event_broadcast_for_g2(self):
        engine, events = self._make_engine()
        try:
            engine.manual_home('C')
            engine.manual_home('D')

            engine.start_sequence(
                [{'id': '1', 'type': 'DELAY', 'time': 0.05}],
                total_cycles=1,
                group='g2',
            )
            self._wait_group_done(engine, 'g2')

            group_events = [
                (t, p) for t, p in events if t == 'group_event' and isinstance(p, dict) and p.get('group') == 'g2'
            ]
            self.assertTrue(len(group_events) > 0, "Expected group_event broadcasts for g2")

            g2_status_events = [
                p for t, p in events if t == 'group_status' and isinstance(p, dict) and p.get('group') == 'g2'
            ]
            self.assertTrue(len(g2_status_events) > 0, "Expected group_status broadcasts for g2")
        finally:
            engine.shutdown()


if __name__ == '__main__':
    unittest.main()
