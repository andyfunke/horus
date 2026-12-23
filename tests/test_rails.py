"""One check per rail. Run with PATRONS pointing at the verified dependency directory."""
import json
import unittest

from stub_host import Stub, Hold, legis_host, manifest


class LaneControl(Stub):
    def test_one_held_card_leaves_the_rest_finished_and_resumable(self):
        cards = [f'c{i}' for i in range(6)]
        plan = manifest(cards, [('c0', 'c1'), ('c2', 'c3')])

        def held(op, f, r):
            if op == 'megistus.test_gate' and f['scope'] == 'card:c2':
                r['G2'] = 'MISSING_EVIDENCE'
        self.fault = held
        self.start(plan)
        self.assertIn('partial', self.attempt(capacity=4))
        for card in cards:
            if card != 'c2':
                self.assertTrue(self.complete_lane('card:' + card), card + ' did not finish')
        self.assertTrue(self.complete_lane('edge:c0-c1'))
        self.assertFalse(self.accepted('edge:c2-c3'), 'held card was wired')
        self.assertFalse(self.executed(op='horus.deliver'), 'delivered as qualified')
        self.assertTrue(self.executed(op='horus.partial'), 'no partial package')
        self.assertFalse(self.host.complete)
        before = dict(self.host.state['accepted'])

        self.fault, self.calls = None, []
        self.start(plan, workspace=self.workspace, resume=True)
        self.host.resume(capacity=4)
        self.assertTrue(self.host.complete)
        reran = {c[4] for c in self.executed() if c[4].startswith('card:')}
        self.assertEqual(reran, {'card:c2'})
        for address, result in before.items():
            self.assertEqual(self.host.state['accepted'][address], result, address + ' was lost')

    def test_interrupted_ticket_needs_reconciliation(self):
        def crash(op, f, r):
            if op == 'megistus.code' and f['phase'] == 'execute' and f['scope'] == 'card:b':
                raise KeyboardInterrupt
        self.fault = crash
        self.start()
        with self.assertRaises(KeyboardInterrupt):
            self.host.run()
        self.fault = None
        self.start(workspace=self.workspace, resume=True)
        with self.assertRaisesRegex(Hold, 'interrupted'):
            self.host.resume()
        self.start(workspace=self.workspace, resume=True, reconcile=lambda ticket, row: True)
        self.host.resume()
        self.assertTrue(self.host.complete)


class Handoff(Stub):
    def test_frames_stay_small_and_every_reference_resolves(self):
        seen = []

        def big(op, f, r):
            seen.append(f)
            if op == 'megistus.testgen':
                r['value'] = 'x' * 50_000
        self.fault = big
        self.start(manifest(('a', 'b', 'c'), [('a', 'b'), ('b', 'c')]))
        self.assertEqual(self.attempt(), '')
        sizes = [len(json.dumps({k: v for k, v in f.items() if not callable(v)})) for f in seen]
        self.assertLessEqual(max(sizes), 120_000)

        def resolve(value, read):
            if isinstance(value, dict) and set(value) == {'address', 'sha256'}:
                resolve(read(value), read)
            elif isinstance(value, dict):
                for item in value.values():
                    resolve(item, read)
        for f in seen:
            self.assertNotIn('manifest', f)
            resolve({k: f.get(k) for k in ('entry', 'inputs', 'admitted_inputs', 'results',
                                           'predecessors', 'accepted')}, f['read_reference'])
            for ref in f.get('admitted_inputs', {}):
                if f.get('scope') == 'card:a':
                    self.assertNotIn('card:c', ref, 'undeclared crossing handed over')

    def test_oversize_frame_is_refused_not_cut(self):
        def huge(op, f, r):
            if op == 'megistus.code' and f['scope'] == 'card:a':
                r['value'] = 'x' * 200_000
        self.fault = huge
        self.start()
        self.assertIn('oversize handoff', self.attempt())
        self.assertFalse(self.host.complete)


if __name__ == '__main__':
    unittest.main()
