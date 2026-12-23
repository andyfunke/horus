"""When a ruling is missing or wrong: each planted stall ends where the ladder says, within
three tries, and never counted as passing while it is still red."""
import unittest
from unittest import mock

from stub_host import Hold, Run, Stub

LANE = 'Build/card:b'


def ruling(label, repair):
    """A scripted record in the auditor's shape, for the cases where her answer is usable."""
    def audit(o, ask=None, hashing=None):
        lane = o['subject']
        return dict(subject=lane, also=o['also'], Class=dict(value=label), repair_allowed=repair,
                    open=[] if repair else ['Class'], next_action='repair' if repair else 'owner decides',
                    recipient='horus' if repair else 'owner', missing=[],
                    hold=None if repair else dict(lifts='an owner decision'),
                    dependent_claims_to_reopen=[lane + '/10'] if repair else [], live=False)
    return audit


class Backup(Stub):
    def setUp(self):
        super().setUp()
        self.red = {'b'}            # cards whose test run fails
        self.writers = {'06'}       # steps of card b's Build lane that write a file
        self.asks = 0

        def fault(op, f, r):
            scope = f.get('scope') or ''
            if op == 'horus.run_suite' and scope[5:] in self.red and not f.get('blank'):
                r['cases'] = [dict(id='case-1', result='failed')]
            if f['address'].startswith(LANE + '/') and 'report_files' in f \
                    and f['address'].split('/')[-1] not in self.writers:
                r['files'] = []
        self.fault = fault

    def go(self, auditor, script=None):
        """Run, then resume until nothing is left to retry. Returns the number of resumes."""
        def asked(packet):
            self.asks += 1
            return auditor(packet)
        if script:
            real = Run.auditor_script

            def patched(host):
                names = real(host)
                return dict(names, publish=lambda *a: None, audit=lambda o, ask=None, hashing=None:
                            (ask({}), script(o))[1])
            patch = mock.patch.object(Run, 'auditor_script', patched)
            patch.start()
            self.addCleanup(patch.stop)
        self.start(auditor=asked)
        self.assertIn('partial', self.attempt())
        return asked

    def again(self, asked):
        self.start(workspace=self.workspace, resume=True, auditor=asked)
        try:
            self.host.resume()
        except Hold as error:
            return str(error)
        return ''

    def book(self, lane=LANE):
        return self.host.state.get('backup', {}).get(lane)

    def runs(self, card='b'):
        return len([c for c in self.executed(f'card:{card}', 'horus.run_suite')
                    if c[3].startswith('Build/')])

    def ends_with_owner(self, asked, tries, lane=LANE):
        self.assertIsNotNone(self.book(lane)['aside'])
        self.assertEqual(self.book(lane)['tries'], tries)
        self.assertFalse(self.host.state['complete'])
        self.assertNotIn(lane + '/10', self.host.state['accepted'])
        self.assertIn(lane, self.host.state['deferred'])
        self.assertTrue([m for m in self.host.state['mail']
                         if m['subject'] == lane and m['to'] == 'owner'])
        before, calls = self.runs(lane[-1]), self.asks
        self.assertIn('partial', self.again(asked))          # a later resume leaves it alone
        self.assertEqual((self.runs(lane[-1]), self.asks), (before, calls))
        self.assertFalse(self.host.state['complete'])

    def crashes(self, packet):
        raise RuntimeError('worker died')

    def test_she_crashes_one_retry_then_the_record_names_the_step(self):
        asked = self.go(self.crashes)
        self.assertEqual(self.asks, 2)
        self.assertEqual(self.book()['ruled']['claim'], ['loom', f'e1/{LANE}/06#1'])
        self.assertIn('partial', self.again(asked))          # the rerun is still red
        self.assertEqual(self.asks, 2)
        self.ends_with_owner(asked, tries=2)

    def test_she_crashes_and_the_rerun_clears_it(self):
        asked = self.go(self.crashes)
        self.red = set()
        self.assertEqual(self.again(asked), '')
        self.assertTrue(self.complete_lane('card:b'))
        self.assertIsNone(self.book())

    def test_she_gives_garbage(self):
        asked = self.go(lambda packet: 'no idea')
        self.assertEqual(self.asks, 2)
        self.again(asked)
        self.ends_with_owner(asked, tries=2)

    def test_she_names_the_wrong_cause(self):
        asked = self.go(lambda packet: {}, ruling('Regression (Direct)', True))
        self.assertEqual(self.asks, 1)
        self.assertIn('partial', self.again(asked))          # try 1: what she allowed
        self.assertEqual(self.book()['refuted'], [['Regression (Direct)', LANE + '/10']])
        self.assertIn('partial', self.again(asked))          # try 2: what the record names
        self.assertEqual(self.asks, 1, 'she is not asked again about a refuted stall')
        self.assertLessEqual(self.runs(), 3)
        self.ends_with_owner(asked, tries=2)

    def test_she_is_right(self):
        asked = self.go(lambda packet: {}, ruling('Regression (Direct)', True))
        self.red = set()
        self.assertEqual(self.again(asked), '')
        self.assertTrue(self.host.state['complete'])
        self.assertEqual((self.runs(), self.book()), (2, None))

    def test_a_spec_gap_stays_with_the_owner(self):
        asked = self.go(lambda packet: {}, ruling('Spec Hole (Undisclosed)', False))
        for _ in range(2):
            self.assertIn('partial', self.again(asked))
        self.assertEqual((self.book()['tries'], self.book()['refuted'], self.asks), (0, [], 1))
        self.assertFalse(self.host.state['rulings'][LANE]['repair_allowed'])
        self.assertFalse(self.host.state['complete'])
        self.assertNotIn(LANE + '/10', self.host.state['accepted'])

    def test_no_step_failed_a_check_of_its_own_so_it_cannot_tell(self):
        self.red, self.writers = set(), set()    # the writer's reply names no file: held, unchecked
        asked = self.go(self.crashes)
        self.assertEqual(self.book()['aside']['why'],
                         'the loom check cannot tell: every recorded step passed its check or has none')
        self.assertEqual(self.book()['tries'], 1)
        self.assertNotIn(LANE + '/06', self.host.state['accepted'])
        calls = self.asks
        self.assertIn('partial', self.again(asked))
        self.assertEqual(self.asks, calls)
        self.assertFalse(self.host.state['complete'])

    def test_the_first_audit_crashing_does_not_skip_the_second(self):
        previous = self.fault

        def also(op, f, r):
            previous(op, f, r)
            if f.get('gate') and f.get('scope') == 'card:c':
                r['G2'] = 'MISSING_EVIDENCE'
        self.fault = also
        seen = []

        def first_dies(packet):
            seen.append(packet)
            if len(seen) <= 2:
                raise RuntimeError('worker died')
            return {}
        self.go(first_dies)
        self.assertEqual(len(seen), 4, 'two tries on the first stall, two on the second')
        self.assertEqual(len(self.host.state['audited']), 2)
        self.assertFalse(self.host.state['complete'])

    def test_a_silent_worker_is_given_up_on(self):
        import threading
        release = threading.Event()
        self.addCleanup(release.set)

        def silent(packet):
            release.wait(30)
            return {}
        self.start(auditor=silent, settings=dict(silent_seconds=0.2))
        self.assertIn('partial', self.attempt())
        self.assertTrue([n for n in self.host.state['notes']
                         if 'no answer within 0.2 seconds' in n['note']])


if __name__ == '__main__':
    unittest.main()
