"""One check per rail. Run with PATRONS pointing at the verified dependency directory."""
import json
import unittest

from stub_host import Stub, Hold, legis_host, manifest, declared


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


class Spend(Stub):
    def test_dispatch_stops_before_overspend_and_ships_partial(self):
        allowance = dict(calls=40, tokens=10_000)
        self.start(manifest(allowance=allowance), binding=declared())
        self.assertIn('allowance spent', self.attempt(capacity=3))
        self.assertLessEqual(len(self.calls), allowance['calls'])
        self.assertTrue(self.executed(op='horus.partial'), 'no partial package')
        self.assertEqual(len(self.host.state['ledger']), len(self.calls))

    def test_unused_reservation_is_released_and_unknown_is_kept(self):
        def usage(op, f, r):
            if op != 'ada.checkpoint':
                r['usage'] = dict(input=1, output=2)
        self.fault = usage
        self.start(manifest(allowance=dict(calls=100_000, tokens=10_000_000)), binding=declared())
        self.assertEqual(self.attempt(), '')
        rows = self.host.state['ledger']
        self.assertEqual(len(rows), len(self.calls), 'an attempt has no usage line')
        self.assertEqual({r['charged'] for r in rows if r['operator'] != 'ada.checkpoint'}, {3})
        self.assertEqual({(r['usage'], r['charged']) for r in rows
                          if r['operator'] == 'ada.checkpoint'}, {('unknown', 20)})
        self.assertEqual(self.host.state['spend']['tokens'], sum(r['charged'] for r in rows))

    def test_operator_without_a_maximum_is_refused(self):
        self.start(manifest(allowance=dict(calls=100, tokens=1000)), binding={})
        self.assertIn('no declared maximum', self.attempt())
        self.assertFalse(self.calls)


class RetryCheck(Stub):
    def repeats(self, count, evidence):
        taken = []

        def repeat(op, f, r):
            if (f['phase'] == 'review' and f['operator'] == 'megistus.code'
                    and f['scope'] == 'card:a' and len(taken) < count):
                taken.append(1)
                r.update(decision='repeat', counterexample='same', new_premise=f'wording {len(taken)}')
            if (f['phase'] == 'execute' and op == 'megistus.code' and f['scope'] == 'card:a'):
                r['evidence'] = evidence(len(taken))
        self.fault = repeat
        self.start()
        return self.attempt()

    def test_unchanged_failure_with_new_wording_is_refused(self):
        self.assertIn('spent route', self.repeats(2, lambda n: 'same evidence'))

    def test_changed_evidence_is_allowed(self):
        self.assertEqual(self.repeats(2, lambda n: f'evidence {n}'), '')

    def test_fourth_attempt_is_set_aside(self):
        self.assertIn('attempt limit', self.repeats(3, lambda n: f'evidence {n}'))
        self.assertTrue(self.complete_lane('card:b'))

    def test_fourth_repair_of_one_feature_is_refused(self):
        heals = []

        def heal(op, f, r):
            if (f['phase'] == 'review' and f['operator'] == 'megistus.code'
                    and f['scope'] == 'card:a' and len(heals) < 4):
                heals.append(1)
                r.update(decision='heal', owner='a', readers=['b'])
        self.fault = heal
        self.start()
        self.assertIn('repair limit', self.attempt())
        self.assertEqual(len(self.host.state['children']), 3)


class ReceiptCheck(Stub):
    def submit(self, operator, field, change):
        def fault(op, f, r):
            if op == operator and f['phase'] == 'execute':
                r[field] = change(f, r)
        self.fault = fault
        self.start()
        return self.attempt()

    def test_bare_string_witness_is_refused(self):
        message = self.submit('examiner.independent', 'independent_witness', lambda f, r: 'x')
        self.assertIn('unresolved witness record', message)

    def test_bare_string_delivery_effect_is_refused(self):
        message = self.submit('horus.deliver', 'recipient_effect', lambda f, r: 'x')
        self.assertIn('unresolved effect record', message)

    def test_real_records_are_accepted(self):
        self.start()
        self.assertEqual(self.attempt(), '')

    def test_failed_record_cannot_back_a_pass(self):
        message = self.submit('megistus.code', 'records', lambda f, r: {
            g: self.record('gate', f, g, verdict='FAIL') for g in r['records']})
        self.assertIn('does not back', message)

    def test_one_record_cannot_back_six_gates(self):
        message = self.submit('megistus.code', 'records', lambda f, r: dict.fromkeys(
            r['records'], r['records']['G1']))
        self.assertIn('does not back this G2', message)

    def test_examiner_must_not_be_the_producer(self):
        message = self.submit('examiner.independent', 'independent_witness', lambda f, r:
                              self.record('witness', f, actor='worker:trismegistus'))
        self.assertIn('not independent', message)


if __name__ == '__main__':
    unittest.main()
