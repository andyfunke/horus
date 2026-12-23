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


if __name__ == '__main__':
    unittest.main()
