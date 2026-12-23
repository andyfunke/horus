"""Run with PATRONS pointing to the verified dependency directory."""
import json
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from stub_host import Stub, operators                                 # noqa: E402

LIMIT = 0.6


class Liveness(Stub):
    def watched(self, capacity):
        """Two workers on one operator: one keeps reporting, one says nothing."""
        seen = {}

        def slow(op, f, r):
            if op != 'megistus.lower_code' or f['phase'] != 'execute':
                return
            scope = f['scope']
            if scope not in ('card:a', 'card:c'):
                return
            until = time.time() + 2.5 * LIMIT
            while time.time() < until:
                if scope == 'card:a':
                    f['activity']('token')
                time.sleep(0.05)
            seen[scope] = json.loads(json.dumps(self.host.state['active'][f['ticket']]))
        self.fault = slow
        self.start(binding={op: dict(input=10, output=10, deadline=LIMIT) for op in operators()},
                   settings=dict(stall_seconds=None))
        self.assertEqual(self.attempt(capacity=capacity), '')
        return seen

    def check(self, capacity):
        seen = self.watched(capacity)
        live, silent = seen['card:a'], seen['card:c']
        self.assertNotIn('silent', live)
        self.assertGreater(live['heard'], live['sent'])
        self.assertNotIn('heard', silent)
        self.assertAlmostEqual(silent['silent'] - silent['sent'], LIMIT, delta=0.4)
        self.assertEqual(silent['limit'], LIMIT)

    def test_only_the_silent_worker_is_marked_in_parallel(self):
        self.check(8)

    def test_a_single_runner_marks_it_too(self):
        self.check(1)

    def test_every_dispatched_operator_has_a_send_time_and_a_limit(self):
        rows = []

        def look(op, f, r):
            row = self.host.state['active'].get(f['ticket'])
            rows.append((op, f['phase'], dict(row or {}), time.time()))
        self.fault = look
        # No deadline anywhere and tokens unobservable: the fallback bound applies.
        self.start(settings=dict(stall_seconds=None))
        self.assertEqual(self.attempt(), '')
        self.assertIn('ada.checkpoint', {op for op, *_ in rows})
        for op, phase, row, now in rows:
            self.assertEqual(row.get('phase'), phase, op)
            self.assertTrue(0 <= now - row['sent'] < 60, (op, row))
            self.assertEqual(row['limit'], 900, op)


if __name__ == '__main__':
    unittest.main()
