"""One check per rail. Run with PATRONS pointing at the verified dependency directory."""
import hashlib
import json
import os
from pathlib import Path
import threading
import time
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
        self.assertFalse(self.executed(op='horus.partial'))
        self.assertTrue(self.host.state['partial']['residuals'])
        self.assertIsNone(self.host.state['partial']['shipped'])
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
        # A review frame carries the result, so ask Ada about it.
        self.contested = {('megistus.code', 'card:a')}
        self.start()
        self.assertIn('oversize handoff', self.attempt())
        self.assertFalse(self.host.complete)


class Spend(Stub):
    def test_dispatch_stops_before_overspend_and_saves_partial(self):
        allowance = dict(calls=40, tokens=10_000)
        self.start(manifest(allowance=allowance), binding=declared())
        self.assertIn('allowance spent', self.attempt(capacity=3))
        self.assertLessEqual(len(self.calls), allowance['calls'])
        self.assertFalse(self.executed(op='horus.partial'))
        self.assertTrue(self.host.state['partial']['residuals'])
        self.assertIsNone(self.host.state['partial']['shipped'])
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
        self.contested = {('megistus.code', 'card:a')}
        self.start()
        return self.attempt()

    def test_unchanged_failure_with_new_wording_is_refused(self):
        self.assertIn('spent route', self.repeats(2, lambda n: 'same evidence'))

    def test_changed_evidence_is_allowed(self):
        self.assertEqual(self.repeats(2, lambda n: f'evidence {n}'), '')

    def test_fourth_attempt_is_set_aside(self):
        self.assertIn('attempt limit', self.repeats(3, lambda n: f'evidence {n}'))
        self.assertTrue(self.complete_lane('card:b'))

    def test_no_repair_while_an_audit_leaves_the_card_open(self):
        def heal(op, f, r):
            if (f['phase'] == 'review' and f['operator'] == 'megistus.code'
                    and f['scope'] == 'card:a'):
                r.update(decision='heal', owner='a', readers=['b'])
        self.fault = heal
        self.contested = {('megistus.code', 'card:a')}
        self.start()
        self.host.audit_ruling(dict(epoch='a', repair_allowed=False, open=['State'],
                                    hold=dict(lifts='a newer ruling')))
        self.assertIn('no repair: State', self.attempt())
        self.assertEqual(self.host.state['repairs'], {})

    def test_a_planted_stall_calls_ariadne_once_and_her_ruling_has_a_recipient(self):
        def held(op, f, r):
            if f.get('gate') and f['scope'] == 'card:b':
                r['G2'] = 'MISSING_EVIDENCE'
        asked = []
        self.fault = held
        self.start(auditor=lambda packet: asked.append(packet) or {})
        self.assertIn('partial', self.attempt())
        self.assertEqual(len(asked), 2, 'an empty reply gets one fresh worker')
        [mail] = self.host.state['mail']
        self.assertTrue(mail['to'])
        self.assertIn('card:b', mail['subject'])
        self.assertNotEqual(mail['action'], None)
        self.assertTrue(list((self.host.directory/'audits').glob('*.json')))

        self.start(workspace=self.workspace, resume=True,
                   auditor=lambda packet: asked.append(packet) or {})
        with self.assertRaisesRegex(Hold, 'partial'):
            self.host.resume()
        self.assertEqual(len(asked), 2, 'asked again about unchanged evidence')

    def test_gate_repair_asks_the_ruling_too(self):
        def held(op, f, r):
            if f.get('gate') and f['scope'] == 'card:b' and op != 'megistus.gate_repair':
                r['G2'] = 'MISSING_EVIDENCE'
        self.fault = held
        self.start()
        self.host.audit_ruling(dict(subject='Testgen/card:b', repair_allowed=False,
                                    open=['Class'], hold=dict(lifts='a newer ruling')))
        self.assertIn('no repair: Class', self.attempt())
        self.assertFalse(self.executed(op='megistus.gate_repair'))

    def test_a_ruling_on_no_live_stop_holds_nothing_and_a_hold_must_lift(self):
        self.start()
        self.host.state['frozen']['a'] = 'first'
        self.host.audit_ruling(dict(epoch=None, repair_allowed=False, open=['State'], hold=None))
        self.host.may_repair('a')
        with self.assertRaisesRegex(Hold, 'nothing that lifts it'):
            self.host.audit_ruling(dict(subject='Build/card:a', repair_allowed=False,
                                        hold=dict(lifts=None)))
        self.host.audit_ruling(dict(subject='Build/card:a', repair_allowed=False, open=['Class'],
                                    hold=dict(lifts='a newer ruling')))
        with self.assertRaisesRegex(Hold, 'no repair'):
            self.host.may_repair('a')
        self.host.state['frozen']['a'] = 'corrected'
        self.host.may_repair('a')

    def test_fourth_repair_of_one_feature_is_refused(self):
        heals = []

        def heal(op, f, r):
            if (f['phase'] == 'review' and f['operator'] == 'megistus.code'
                    and f['scope'] == 'card:a' and len(heals) < 4):
                heals.append(1)
                r.update(decision='heal', owner='a', readers=['b'])
        self.fault = heal
        self.contested = {('megistus.code', 'card:a')}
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


class RepairReturn(Stub):
    CARDS = manifest(('a', 'b', 'c', 'd'), [('a', 'b'), ('b', 'c')])

    def heal_at(self, addresses):
        """Ada orders a repair of feature a from the named review positions, once each."""
        pending, frames = list(addresses), []

        def heal(op, f, r):
            if f['phase'] == 'execute':
                frames.append(f)
            if (pending and f['phase'] == 'review' and not f['address'].startswith('Testgen/')
                    and (f['operator'], f['scope']) == pending[0]):
                pending.pop(0)
                r.update(decision='heal', owner='a', readers=['b', 'c'])
        self.fault = heal
        self.contested = set(addresses)
        return frames

    def test_every_later_reader_gets_the_repaired_revision(self):
        self.start(self.CARDS)
        self.assertEqual(self.attempt(), '')
        clean = {s: len(self.executed('card:' + s)) for s in 'abcd'}
        self.calls = []
        frames = self.heal_at([('megistus.code', 'card:c')])
        self.start(self.CARDS)
        self.assertEqual(self.attempt(), '')
        self.assertEqual(len(self.executed('card:d')), clean['d'], 'untouched card rerun')
        self.assertGreater(len(self.executed('card:b')), clean['b'], 'reader b not rerun')
        for f in frames:
            if f['address'].split('/')[0] in ('Examination', 'Delivery'):
                self.assertEqual(f.get('producers', {}).get('a'), 'v1.r', f['address'])
        for key, reads in self.host.state['reads'].items():
            self.assertNotEqual(reads.get('a'), 'v1', key + ' still stands on the old revision')
        handed = [f['admitted_inputs']['repair/a'] for f in frames
                  if 'repair/a' in f.get('admitted_inputs', {})
                  and f['address'].startswith(('Wiring/', 'Examination/'))]
        self.assertTrue(handed, 'no later step was handed the repair')
        self.assertEqual(frames[0]['read_reference'](handed[-1])['revision'], 'v1.r')

    def test_second_repair_starts_from_the_repaired_revision(self):
        self.heal_at([('megistus.code', 'card:b'), ('megistus.gates', 'ROOT')])
        self.start(self.CARDS)
        self.assertEqual(self.attempt(), '')
        children = list(self.host.state['children'].values())
        self.assertEqual(sorted(c['original_revision'] for c in children), ['v1', 'v1.r'])
        self.assertEqual(self.host.state['current'], {'a': 'v1.r.r'})

    def test_lane_still_running_on_the_old_revision_is_discarded_and_rerun(self):
        started, repaired, asked, held = (threading.Event(), threading.Event(), [], [])

        def race(op, f, r):
            if f['phase'] == 'execute' and op == 'megistus.code' and f['scope'] == 'card:b' \
                    and f['address'].startswith(f['job']) and not held:
                held.append(f.get('producers'))
                started.set()
                repaired.wait(30)
            if f['phase'] == 'review' and f['operator'] == 'megistus.code' \
                    and f['scope'] == 'card:x' and not asked:
                started.wait(30)
                asked.append(1)
                r.update(decision='heal', owner='a', readers=['b'])
            if f['phase'] == 'review' and op == 'ada.checkpoint' and f['operator'] == 'ada.rejoin':
                threading.Timer(0.5, repaired.set).start()
        self.fault = race
        self.contested = {('megistus.code', 'card:x')}
        self.start(manifest(('a', 'b', 'x'), [('a', 'b')]))
        self.assertEqual(self.attempt(capacity=3), '')
        builds = [c for c in self.executed('card:b', 'megistus.code')]
        self.assertEqual(len(builds), 2, 'stale lane was not rerun')
        self.assertEqual(self.host.state['reads'][builds[-1][3].rsplit('/', 1)[0]], {'a': 'v1.r'})


class WorkerBinding(Stub):
    def test_extra_tool_is_refused_before_dispatch(self):
        def tools(actor, op):
            return ['Read', 'Bash'] if op == 'megistus.code' else ['Read']
        self.start(binding=declared(tools=['Read']), tools=tools)
        self.assertIn('not allowed: Bash', self.attempt())
        self.assertFalse(self.executed(op='megistus.code'))

    def test_a_binding_cannot_widen_the_allow_list(self):
        self.start(binding=declared(tools=['Read', 'SendMessage']),
                   tools=lambda actor, op: ['Read', 'SendMessage'])
        self.assertIn('not allowed: SendMessage', self.attempt())
        self.assertFalse(self.executed())

    def test_third_tool_is_refused_with_nothing_declared(self):
        self.start(tools=lambda actor, op: ['Bash', 'Read', 'WebFetch'])
        self.assertIn('WebFetch', self.attempt())
        self.assertFalse(self.executed())

    def test_host_that_reports_nothing_is_refused(self):
        for tools in (None, lambda actor, op: None):
            self.start(tools=tools)
            self.assertIn('tools not reported', self.attempt())
            self.assertFalse(self.calls)

    def test_step_that_runs_nothing_gets_no_shell(self):
        self.start(tools=lambda actor, op: ['Bash', 'Read'] if op == 'megistus.testgen' else ['Read'])
        self.assertIn('not allowed: Bash', self.attempt())
        self.assertFalse(self.executed(op='megistus.testgen'))

    def test_shell_and_files_run_the_whole_rail(self):
        def tools(actor, op):
            shell = op in legis_host.SETTINGS['shell_operators']
            return ['Read', 'Write', 'Edit', 'SubagentHandback'] + (['Bash'] if shell else [])
        self.start(tools=tools)
        self.assertEqual(self.attempt(), '')

    def test_silent_worker_is_marked_stalled_and_not_resent(self):
        release = threading.Event()
        self.addCleanup(release.set)

        def silent(op, f, r):
            if op == 'megistus.code' and f['phase'] == 'execute' and f['scope'] == 'card:a':
                release.wait(3)
        self.fault = silent
        self.start(settings=dict(stall_seconds=0.3))
        self.assertIn('stalled', self.attempt(capacity=3))
        self.assertTrue(self.complete_lane('card:c'))
        sent = len(self.executed('card:a', 'megistus.code'))
        self.fault = None
        self.start(workspace=self.workspace, resume=True, settings=dict(stall_seconds=0.3))
        with self.assertRaisesRegex(Hold, 'stalled'):
            self.host.resume()
        self.assertEqual(len(self.executed('card:a', 'megistus.code')), sent, 'resent blindly')

    def test_token_activity_keeps_a_long_step_alive(self):
        def busy(op, f, r):
            if op == 'megistus.code' and f['phase'] == 'execute' and f['scope'] == 'card:a':
                for _ in range(8):
                    time.sleep(0.1)
                    f.get('activity', lambda: None)()
        self.fault = busy
        self.start(settings=dict(stall_seconds=0.4))
        self.assertEqual(self.attempt(), '')


class ProviderConnection(Stub):
    Limit = getattr(legis_host, 'RateLimit', type('RateLimit', (Exception,), {
        '__init__': lambda self, retry_after=0, sent=True: None}))

    def limited(self, times, sent=False):
        hits, seen = [], []

        def limit(op, f, r):
            seen.append(getattr(self.host, 'limit', None))
            if op == 'megistus.code' and f['phase'] == 'execute' and f['scope'] == 'card:a' \
                    and len(hits) < times:
                hits.append(f['ticket'])
                # The stub read the instruction already; a real host refuses before reading.
                raise self.Limit(0.01, sent)
        self.fault = limit
        self.start()
        return hits, seen

    def act(self, actor, op, f):
        if (op == 'megistus.code' and f['phase'] == 'execute' and self.fault
                and f.get('scope') == 'card:a'):
            probe = dict(f)
            probe.pop('read_instruction')
            self.fault(op, probe, {})
        return super().act(actor, op, f)

    def test_concurrency_drops_and_no_card_is_lost(self):
        hits, seen = self.limited(2)
        self.assertEqual(self.attempt(capacity=4), '')
        self.assertEqual(len(hits), 2)
        self.assertEqual(len(set(hits)), 1, 'retry took a new ticket')
        self.assertLessEqual(min(v for v in seen if v), 2, "concurrency did not drop")
        self.assertEqual(self.host.limit, 4, 'concurrency did not recover')

    def test_sent_request_is_not_resent(self):
        hits, _ = self.limited(1, sent=True)
        self.assertIn('provider limit after send', self.attempt())
        self.assertFalse(self.executed('card:a', 'megistus.code'))

    def test_sixth_limit_sets_the_card_aside(self):
        hits, _ = self.limited(99)
        self.assertIn('retries spent', self.attempt())
        self.assertEqual(len(hits), 6)
        self.assertTrue(self.complete_lane('card:c'))


def cases(*results):
    return [dict(id=f'case-{i}', result=r) for i, r in enumerate(results)]


class TestRunProof(Stub):
    def suite(self, normal=('passed',), blank=('failed',), **changes):
        def run(op, f, r):
            if op == 'horus.run_suite' and f['scope'] == 'card:a':
                r['cases'] = cases(*(blank if f['blank'] else normal))
                r.update(changes)
        self.fault = run
        self.start()
        return self.attempt()

    def refused(self, reason, **kwargs):
        self.assertIn(reason, self.suite(**kwargs))
        self.assertFalse(self.executed('card:a', 'horus.epoch_join'), 'card joined')

    def test_no_case(self):
        self.refused('no test case ran', normal=(), blank=())

    def test_all_skipped(self):
        self.refused('no test case passed', normal=('skipped',), blank=('failed',))

    def test_failed_case(self):
        self.refused('suite failed', normal=('passed', 'failed'), blank=('failed', 'failed'))

    def test_blank_module_passing(self):
        self.refused('still passes with its module blanked', blank=('passed',))

    def test_other_suite(self):
        self.refused('not the frozen tests', suite='something-else')

    def test_card_worker_cannot_run_its_own_suite(self):
        self.refused('not run by an independent runner', actor='worker:trismegistus')

    def test_normal_suite_passes_once_and_fails_on_the_blank(self):
        self.assertEqual(self.suite(), '')
        runs = [c for c in self.calls if c[1] == 'horus.run_suite' and c[4] == 'card:a'
                and c[2] in ('execute', 'blank')]
        self.assertEqual([c[2] for c in runs], ['execute', 'blank'])
        self.assertIn('card:a', self.host.state['suites'])
        self.assertIn('ROOT', self.host.state['suites'], 'root integration suite was not run')


class BuildOrder(Stub):
    def test_stalled_test_set_does_not_block_another_card(self):
        def stall(op, f, r):
            if op == 'megistus.test_gate' and f['scope'] == 'card:a':
                r['G2'] = 'MISSING_EVIDENCE'
        self.fault = stall
        self.start(manifest(('a', 'b'), []))
        self.attempt()
        self.assertTrue(self.executed('card:b', 'megistus.code'), 'card b never started its build')
        self.assertFalse(self.executed('card:a', 'megistus.code'))
        self.assertFalse(self.executed(op='horus.wire'))
        self.assertFalse(self.executed(op='megistus.trace_wire'), 'wiring started')


class Export(Stub):
    def test_ledger_and_canary_matrix_leave_the_session_unchanged(self):
        self.start()
        self.assertEqual(self.attempt(), '')
        script = legis_host.module(Path(os.environ['PATRONS'])/'legis/scripts/export.py')
        before = (self.workspace/'CanaryBox.json').read_bytes()
        out = Path(self.temp.name)/'export'
        summary = script['export'](os.environ['PATRONS'], self.workspace, out)
        ledger = json.loads((out/'ledger.json').read_text())
        self.assertTrue(summary['complete'])
        self.assertTrue(any(row['keys']['doctrine'] for row in ledger if row.get('keys')
                            and row['keys'].get('doctrine')))
        self.assertTrue(any((row.get('keys') or {}).get('script', '') and
                            row['keys']['script'].startswith('legis:') for row in ledger))
        self.assertTrue(json.loads((out/'canary.json').read_text()))
        self.assertEqual((self.workspace/'CanaryBox.json').read_bytes(), before)


class Width(Stub):
    """The swarm: four as standard, scaling up, single inference as the exception."""

    CARDS = [f'c{i}' for i in range(10)]

    def swarm(self, width=None, pause=0.02, **options):
        running, peak, first = [0], [0], []
        lock = threading.Lock()

        def watch(op, f, r):
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
                first.append(running[0])
            time.sleep(pause)
            with lock:
                running[0] -= 1
        self.fault = watch
        self.start(manifest(self.CARDS, []), **options)
        message = self.attempt(**({} if width is None else dict(capacity=width)))
        return message, peak[0]

    def notes(self):
        return [n['note'] for n in self.host.state.get('notes', [])]

    def test_with_no_width_it_starts_at_four_and_scales_up(self):
        message, peak = self.swarm(pause=0.15)
        self.assertEqual(message, '')
        self.assertGreater(peak, 4)
        self.assertLessEqual(peak, 28)
        self.assertEqual(self.notes(), [])
        rows = self.host.state['ledger']
        self.assertTrue(all(row['end'] >= row['start'] for row in rows))

    def test_every_width_accepts_the_same_steps(self):
        found = {}
        for width in (1, 3, 4, 28):
            message, peak = self.swarm(width)
            self.assertEqual(message, '', width)
            self.assertLessEqual(peak, width)
            self.assertGreaterEqual(peak, min(width, 4) if width < 28 else 4)
            found[width] = sorted(self.host.state['accepted'])
        self.assertEqual(found[1], found[3])
        self.assertEqual(found[1], found[4])
        self.assertEqual(found[1], found[28])

    def test_one_runner_holds_resumes_and_says_so_once(self):
        def held(op, f, r):
            if op == 'megistus.test_gate' and f['scope'] == 'card:c2':
                r['G2'] = 'MISSING_EVIDENCE'
        workspace = Path(self.temp.name)/'one'
        self.fault = held
        self.start(manifest(self.CARDS, [('c0', 'c1')]), workspace=workspace)
        self.assertIn('partial', self.attempt(capacity=1))
        self.assertEqual(sum(n.startswith('single runner') for n in self.notes()), 1)
        self.fault = None
        self.start(manifest(self.CARDS, [('c0', 'c1')]), workspace=workspace, resume=True)
        self.host.resume(1)
        self.assertTrue(self.host.complete)

    def test_a_slow_worker_does_not_hold_back_the_rest(self):
        ended = {}
        release = threading.Event()

        def slow(op, f, r):
            if op == 'megistus.lower_code':
                if f['scope'] == 'card:c0':
                    release.wait(20)
                    ended['others'] = len(ended.get('cards', ()))
                else:
                    ended.setdefault('cards', set()).add(f['scope'])
                    if len(ended['cards']) == len(self.CARDS) - 1:
                        release.set()
        self.fault = slow
        self.start(manifest(self.CARDS, []))
        self.assertEqual(self.attempt(capacity=4), '')
        self.assertEqual(ended['others'], len(self.CARDS) - 1)

    def test_a_host_that_cannot_take_a_second_settles_to_one_and_loses_nothing(self):
        busy = threading.Lock()
        self.start(manifest(self.CARDS, []))
        act = self.host.act

        def one_at_a_time(actor, op, f):
            if not busy.acquire(blocking=False):
                raise self.host.Busy()
            try:
                time.sleep(0.002)
                return act(actor, op, f)
            finally:
                busy.release()
        self.host.act = one_at_a_time
        self.assertEqual(self.attempt(), '')
        self.assertEqual(self.notes(), ['single runner: the host could not take a second request'])
        done = [(c[3], c[1]) for c in self.calls if c[2] == 'execute']
        self.assertEqual(len(done), len(set(done)))

    def test_a_host_that_drops_to_one_and_recovers_is_widened_again(self):
        lock, running, after = threading.Lock(), [0], []
        calls = []

        def op_(op, f, r):
            time.sleep(0.01)
        self.fault = op_
        self.start(manifest(self.CARDS, []))
        act = self.host.act

        def narrow_then_wide(actor, op, f):
            with lock:
                calls.append(op)
                if len(calls) < 20 and running[0]:
                    calls.pop()
                    raise self.host.Busy()
                running[0] += 1
                if len(calls) > 20:
                    after.append(running[0])
            try:
                return act(actor, op, f)
            finally:
                with lock:
                    running[0] -= 1
        self.host.act = narrow_then_wide
        self.assertEqual(self.attempt(), '')
        self.assertGreaterEqual(max(after), 4)
        self.assertEqual(sum(n.startswith('single runner') for n in self.notes()), 1)

    def test_resume_keeps_four_running_across_stages(self):
        workspace = Path(self.temp.name)/'mixed'
        cards = [f'c{i}' for i in range(10)]

        class Killed(Exception):
            pass

        def first(op, f, r):
            if op == 'megistus.code' and f['scope'] in [f'card:c{i}' for i in range(4, 8)]:
                r['G2'] = 'MISSING_EVIDENCE'      # tests frozen, feature held
            if op == 'megistus.test_gate' and f['scope'] == 'card:c0':
                r['G2'] = 'MISSING_EVIDENCE'      # tests still to be written
        self.fault = first
        self.start(manifest(cards, []), workspace=workspace)
        self.assertIn('partial', self.attempt(capacity=4))
        built, together_while_testing = threading.Event(), []
        together = threading.Barrier(3, action=built.set, timeout=10)

        def meet(op, f, r):
            if (op == 'megistus.code' and not built.is_set()
                    and f['scope'] in ('card:c4', 'card:c5', 'card:c6', 'card:c7')):
                together.wait()
            if op == 'megistus.test_gate' and f['scope'] == 'card:c0':
                # Four slots: c0's unfinished tests hold one, three frozen features build beside it.
                together_while_testing.append(built.wait(5))
        self.fault = meet
        self.start(manifest(cards, []), workspace=workspace, resume=True)
        self.host.resume(None)
        self.assertEqual(together_while_testing[:1], [True])
        self.assertTrue(self.host.complete)

    def test_three_ready_steps_all_run(self):
        together = threading.Barrier(3, timeout=10)

        def meet(op, f, r):
            if op == 'megistus.lower_code':
                together.wait()
        self.fault = meet
        self.start(manifest(['a', 'b', 'c'], []))
        self.assertEqual(self.attempt(), '')

    def test_a_silently_queuing_host_raises_no_stall_alarm(self):
        queue_ = threading.Lock()
        self.start(manifest(self.CARDS[:4], []), settings=dict(stall_seconds=0.2))
        act = self.host.act

        def queued(actor, op, f):
            with queue_:
                f.get('activity', lambda: None)()
                time.sleep(0.06)
                f.get('activity', lambda: None)()
                return act(actor, op, f)
        self.host.act = queued
        self.assertEqual(self.attempt(), '')
        self.assertIn('single runner: the host serves one request at a time', self.notes())

    def test_a_provider_limit_drops_below_four_records_it_and_climbs_back(self):
        limited = []

        def limit(op, f, r):
            if op == 'megistus.lower_code' and len(limited) < 3:
                limited.append(op)
                raise self.host.RateLimit(retry_after=0, sent=False)
        self.fault = limit
        self.start(manifest(self.CARDS, []))
        self.assertEqual(self.attempt(), '')
        self.assertTrue(any(n.startswith('provider limit: swarm below 4') for n in self.notes()))
        self.assertIn('swarm back to 4 after the provider limit', self.notes())


class GateRoute(Stub):
    """A failed gate: repair by another worker, a fresh report-only gate, then set aside."""

    GATES = {'megistus.test_gate': 'Testgen', 'megistus.plan': 'Build', 'megistus.code': 'Build'}

    def failing(self, op_name, times, card='a', **extra):
        left = [times]

        def fault(op, f, r):
            if op == op_name and f.get('scope') == 'card:' + card and f['phase'] == 'execute' and left[0]:
                left[0] -= 1
                r.update(G3='FAIL', notes='test_x line 4 cannot fail', **extra)
        self.fault = fault

    def ran(self, op, scope='card:a'):
        return self.executed(scope, op)

    def test_each_failed_gate_is_repaired_and_judged_afresh(self):
        for op in self.GATES:
            self.calls = []
            self.failing(op, 1)
            self.start()
            self.assertEqual(self.attempt(), '', op)
            self.assertTrue(self.host.complete, op)
            self.assertEqual(len(self.ran('megistus.gate_repair')), 1, op)
            self.assertEqual(len(self.ran(op)), 2, op)
            self.assertFalse([c for c in self.calls if c[1] == "ada.checkpoint" and c[4] == "card:a"], "no decision to take")

    def test_a_gate_that_keeps_failing_is_set_aside_and_the_rest_finish(self):
        self.failing('megistus.code', 99)
        self.start()
        message = self.attempt()
        self.assertIn('Build/card:a: set aside', message)
        self.assertIn('test_x line 4 cannot fail', message)
        self.assertIn('Wiring/edge:a-b waits for Build/card:a', message)
        self.assertEqual(len(self.ran('megistus.gate_repair')), 3)
        self.assertEqual(len(self.ran('megistus.code')), 4)
        self.assertFalse(self.accepted('Build/card:a/09'))
        self.assertTrue(self.complete_lane('card:b') and self.complete_lane('card:c'))
        self.assertEqual(sum(c[1] == "ada.checkpoint" and c[4] == "card:a" for c in self.calls), 1)

    def test_a_gate_that_edits_is_refused(self):
        edits = [True]
        files = {}

        def fault(op, f, r):
            if op == 'megistus.test_gate' and f.get('scope') == 'card:a' and f['phase'] == 'execute' and edits:
                edits.pop()
                files['card:a'] = 'changed by the judge'
        self.fault = fault
        self.start(snapshot=lambda f: files.get(f['scope'], 'as written'))
        self.assertEqual(self.attempt(), '')
        self.assertEqual(len(self.ran('megistus.test_gate')), 2, 'the editor was believed')
        self.assertFalse(self.ran('megistus.gate_repair'))
        self.assertIn(True, [f.get('edited') for f in self.host.state['gate_failures']])

    def test_a_specification_gap_is_kept_for_the_owner(self):
        self.failing('megistus.test_gate', 99, spec_gaps=[dict(judgment='G3', note='no name given')])
        self.start()
        self.assertIn('specification gap', self.attempt())
        self.assertFalse(self.ran('megistus.gate_repair'))
        self.assertEqual(self.host.state['spec_gaps'][0]['note'], 'no name given')

    def test_resume_enters_repair_from_the_stored_record(self):
        workspace = Path(self.temp.name)/'stored'

        class Killed(BaseException):
            pass

        def first(op, f, r):
            if op == 'megistus.test_gate' and f.get('scope') == 'card:a' and f['phase'] == 'execute':
                r.update(G2='FAIL', notes='missing case')
            if op == 'megistus.gate_repair':
                raise Killed
        self.fault = first
        self.start(workspace=workspace)
        with self.assertRaises(BaseException):
            self.host.run(4)
        before = dict(self.host.state['accepted'])
        self.fault, self.calls = None, []
        self.start(workspace=workspace, resume=True, reconcile=lambda t, row: True)
        self.host.resume(4)
        self.assertTrue(self.host.complete)
        order = [c[1] for c in self.executed('card:a') if c[3].startswith('Testgen/')]
        self.assertEqual(order[:2], ['megistus.gate_repair', 'megistus.test_gate'])
        for address, result in before.items():
            self.assertEqual(self.host.state['accepted'][address], result, address)

    def test_an_old_hold_takes_the_hosts_notes_and_a_bad_pass_is_withdrawn(self):
        workspace = Path(self.temp.name)/'old'

        def first(op, f, r):
            if op == 'megistus.test_gate' and f.get('scope') == 'card:a' and f['phase'] == 'execute':
                r['G2'] = 'FAIL'
        self.fault = first
        self.start(workspace=workspace, settings=dict(gate_repair_limit=0))
        self.assertIn('set aside', self.attempt())
        self.fault, self.calls = None, []
        self.start(workspace=workspace, resume=True)
        lane, = self.host.state['deferred']
        address = self.host.state['deferred'][lane]['address']
        self.host.gate_failed(address, 'the stored reply said: add the keychain case')
        self.assertRaises(Hold, self.host.gate_failed, next(
            n['address'] for n in self.host.execution['nodes']
            if n['scope'] == 'card:b' and n.get('gate') == 'test'), 'not held')
        passed = next(a for a in self.host.state['accepted']
                      if a.startswith('Testgen/card:b/') and a == next(
                          n['address'] for n in self.host.execution['nodes']
                          if n['scope'] == 'card:b' and n.get('gate') == 'test'))
        self.host.gate_void(passed, 'the judge edited its tests')
        self.host.resume(4)
        self.assertTrue(self.host.complete)
        self.assertEqual([c[1] for c in self.executed('card:a') if c[3].startswith('Testgen/')][:2],
                         ['megistus.gate_repair', 'megistus.test_gate'])
        self.assertEqual([c[1] for c in self.executed('card:b') if c[3].startswith('Testgen/')],
                         ['megistus.test_gate', 'horus.settle', 'canary.settle', 'reaper.inquire'][:1])


class NoOtherEnumeration(Stub):
    def test_every_other_step_is_told_not_to_enumerate(self):
        seen = []
        self.fault = lambda op, f, r: seen.append((op, f))
        self.start()
        self.assertEqual(self.attempt(), '')
        other = [f for op, f in seen if op != 'hecate.enumerate']
        self.assertTrue(any(f['operator'] == 'reaper.inquire' for f in other))
        self.assertTrue(all('Triple Hecate' in f['no_enumeration'] for f in other))
        self.assertFalse(any('no_enumeration' in f for op, f in seen if op == 'hecate.enumerate'))


def toy_spec(cards, edges, b_note='Let it rest.'):
    rows = ''.join(f'| {c} | none ~ in ~ make ~ P{c} |\n' for c in cards)
    ports = ''.join(f'| P{c} | {c} | `make(): void` |\n' for c in cards)
    use = ''.join(f'| {b} | {a} | P{a} |\n' for a, b in edges)
    own = ''.join(f'| {c} | src/{c}/ | R01 |\n' for c in cards)
    notes = ''.join(f'| note-{c} | {b_note if c == "b" else "Fine."} | {c} |\n' for c in cards)
    return ('# Toy\n\nR01 • Order • all epochs. Keep order.\n\n'
            '### Epoch table\n\n| Epoch | Contract |\n|---|---|\n' + rows +
            '\n### Typed ports\n\n| Port | Producer | Operations |\n|---|---|---|\n' + ports +
            '\n### Interface use\n\n| Consumer | Producer | Port |\n|---|---|---|\n' + use +
            '\n### Ownership\n\n| Epoch | Path | Rules |\n|---|---|---|\n' + own +
            '\n### Bounds\n\n| Quantity | Value | Epochs |\n|---|---|---|\n' + notes)


class Slices(Stub):
    def admit(self, name, **spec):
        folder = Path(self.temp.name)/name
        plan = manifest()
        edges = [(e['from'], e['to']) for e in plan['crossings']]
        text = toy_spec(plan['cards'], edges, **spec)
        slicer = legis_host.module(Path(os.environ['PATRONS'])/'legis/scripts/slices.py')
        self.assertEqual(slicer['admit'](text, folder, 'toy', required=plan['cards'])['gaps'], [])
        return folder, text

    def test_each_worker_holds_its_own_pieces_and_an_edit_reopens_only_their_users(self):
        frames = []
        self.fault = lambda op, f, r: frames.append(f) if f['phase'] == 'execute' else None
        first, text = self.admit('one')
        workspace = Path(self.temp.name)/'session'
        self.start(workspace=workspace, slices=first)
        self.assertEqual(self.attempt(), '')
        for f in frames:
            body = Path(f['slice']['path']).read_text()
            self.assertLess(len(body), len(text))
            self.assertTrue(all('@' in key for key in f['slice']['keys']))
            self.assertNotEqual(Path(f['procedure']).name, 'PROCEDURE.md')
            if f.get('scope') == 'card:a':
                self.assertIn('| a | src/a/', body)
                self.assertNotIn('src/c/', body)
        second, _ = self.admit('two', b_note='Let it rest twice.')
        self.calls.clear()
        self.start(workspace=workspace, slices=second, resume=True)
        self.host.resume(4)
        self.assertTrue(self.executed('card:b'))
        self.assertFalse(self.executed('card:a'))
        self.assertFalse(self.executed('card:c'))
        self.assertTrue(self.host.complete)


class Enumeration(Stub):
    def lines(self, scope='card:a'):
        return self.host.state['case_lists'][scope]

    def enumerate_with(self, tree, **options):
        def big(op, f, r):
            if op == 'hecate.enumerate' and f['scope'] == 'card:a':
                r['value'] = self.tree(f, tree)
        self.fault = big
        self.start(**options)
        return self.attempt()

    def kept(self):
        return self.host.read(self.lines())

    def test_oversized_leaf_count_is_cut_marked_and_not_retried(self):
        tree = dict(title='a', children=[dict(title=f'branch-{b}', children=[
            dict(title=f'case-{b}-{n}', spec=f'L{n}') for n in range(30)]) for b in range(3)])
        self.assertEqual(self.enumerate_with(tree), '')
        found = self.kept()
        self.assertEqual((found['leaves'], found['truncated']), (40, True))
        self.assertTrue(found['tree']['children'][1]['cut'])
        self.assertEqual(len(self.executed('card:a', 'hecate.enumerate')), 1)
        self.assertTrue(self.host.complete)

    def test_oversized_bytes_are_cut(self):
        tree = dict(title='a', children=[dict(title='x' * 400, spec='L1') for _ in range(39)])
        self.assertEqual(self.enumerate_with(tree), '')
        found = self.kept()
        self.assertTrue(found['truncated'] and found['tree']['cut'])
        self.assertLessEqual(len(json.dumps(found['tree'], sort_keys=True).encode()), 8_000)

    def test_branch_the_enumerator_cut_stays_marked(self):
        tree = dict(title='a', children=[dict(title='one', spec='L1'), dict(title='rest', cut=True)])
        self.assertEqual(self.enumerate_with(tree), '')
        self.assertEqual(self.kept()['tree']['children'][1], dict(title='rest', cut=True))

    def test_leaf_without_a_spec_line_holds_the_card(self):
        tree = dict(title='a', children=[dict(title='unsourced')])
        self.assertIn('names no spec line', self.enumerate_with(tree))
        self.assertFalse(self.executed('card:a', 'megistus.testgen'))
        self.assertTrue(self.complete_lane('card:c'))

    def test_enumerator_reads_only_its_own_entry_and_never_calls_ada(self):
        frames = []

        def watch(op, f, r):
            if op == 'hecate.enumerate' and f['scope'].startswith('card:'):
                frames.append(f)
                r.update(search_exhausted=False, coverage=None)
        self.fault = watch
        self.start()
        self.assertEqual(self.attempt(), '')
        for f in frames:
            for key in ('admitted_inputs', 'predecessors', 'producers'):
                self.assertNotIn(key, f)
            self.assertEqual(f['inputs'], {})
        addresses = {f['address'] for f in frames}
        self.assertFalse([c for c in self.calls if c[1] == 'ada.checkpoint' and c[3] in addresses])

    def test_a_slow_test_set_does_not_delay_another_card_build(self):
        built = threading.Event()
        waited = []

        def slow(op, f, r):
            if op == 'megistus.code' and f['scope'] == 'card:b':
                built.set()
            if op == 'megistus.testgen' and f['scope'] == 'card:a' and f['phase'] == 'execute':
                waited.append(built.wait(20))
        self.fault = slow
        self.start(manifest(('a', 'b'), []), settings=dict(stall_seconds=None))
        self.assertEqual(self.attempt(capacity=4), '')
        self.assertEqual(waited, [True], "card b waited for card a's tests")


class Settle(Stub):
    def findings(self, *found, heal=(), times=1):
        """The Build settle lane reports `found`; Ada heals the named ones."""
        reports, to_heal = [], list(heal)

        def settle(op, f, r):
            if f.get('operator') != 'reaper.inquire' or 'child' in f or f['job'] != 'Build':
                return
            if f['phase'] == 'execute' and len(reports) < times:
                reports.append(1)
                r.update(findings=[dict(id=i, owner=o) for i, o in found],
                         no_material_defect=False)
            if f['phase'] == 'review' and to_heal and reports:
                finding, owner = to_heal.pop(0)
                r.update(decision='heal', owner=owner, readers=['b'], finding=finding)
        self.fault = settle
        self.start()
        return self.attempt()

    def test_every_job_ends_with_settle_before_delivery(self):
        self.start()
        self.assertEqual(self.attempt(), '')
        jobs = [j for j in self.host.execution['after']]
        for op in ('horus.settle', 'canary.settle', 'reaper.inquire'):
            self.assertEqual([c[3].split('/')[0] for c in self.executed('CUT', op)], jobs, op)
        order = [c[1] for c in self.executed() if c[3].startswith('Delivery/')]
        self.assertEqual(order, ['horus.reduce', 'horus.settle', 'canary.settle',
                                 'reaper.inquire', 'horus.deliver'])

    def test_unanswered_finding_refuses_qualified_delivery_and_is_named(self):
        message = self.findings(('gap-1', 'a'))
        self.assertIn('unanswered finding: gap-1', message)
        self.assertFalse(self.executed(op='horus.deliver'))
        self.assertFalse(self.executed(op='horus.partial'))
        self.assertIsNone(self.host.state['partial']['shipped'])

    def test_unanswered_gate_failure_refuses_delivery_and_is_named(self):
        def fail(op, f, r):
            if op == 'megistus.code' and f['scope'] == 'card:a':
                r['G4'] = 'FAIL'
        self.fault = fail
        self.start()
        self.assertIn('G4', self.attempt())
        self.assertFalse(self.executed(op='horus.deliver'))
        self.assertTrue(self.executed('CUT', 'reaper.inquire'), 'held job was not settled')

    def test_healed_finding_is_delivered_qualified(self):
        self.assertEqual(self.findings(('gap-1', 'a'), heal=[('gap-1', 'a')]), '')
        self.assertEqual(self.host.state['findings']['gap-1']['status'], 'healed')
        self.assertTrue(self.host.state['findings']['gap-1']['receipt'])
        self.assertTrue(self.executed(op='horus.deliver'))

    def test_open_finding_survives_the_repair_that_voids_its_settle_receipt(self):
        message = self.findings(('gap-1', 'a'), ('gap-2', 'c'), heal=[('gap-1', 'a')])
        self.assertIn('unanswered finding: gap-2', message)
        self.assertNotIn('gap-1', message)
        self.assertFalse(self.executed(op='horus.deliver'))

    def test_silence_is_not_no_defect(self):
        def silent(op, f, r):
            if op == 'reaper.inquire' and 'child' not in f:
                r.pop('no_material_defect')
        self.fault = silent
        self.start()
        self.assertIn('no material defect', self.attempt())


class AdaCheckpoint(Stub):
    def ada(self):
        return [c for c in self.calls if c[1] == 'ada.checkpoint']

    def test_clean_run_calls_ada_only_for_admissions_wiring_settle_and_delivery(self):
        self.start()
        self.assertEqual(self.attempt(), '')
        operators = {n['address']: n['operator'] for n in self.host.execution['nodes']}
        for call in self.ada():
            if call[2] != 'admit':
                address = call[3]
                self.assertTrue(address.startswith(('Wiring/', 'Delivery/')) or operators[address]
                                in ('horus.settle', 'horus.root_join'), address)
        self.assertEqual(sum(c[2] == 'admit' for c in self.ada()),
                         len(self.host.execution['after']))
        self.assertFalse([c for c in self.ada() if c[4] and c[4].startswith('card:')])

    def test_injected_failure_still_reaches_ada(self):
        def fail(op, f, r):
            if op == 'megistus.code' and f['scope'] == 'card:a' and f['phase'] == 'execute':
                r['G1'] = 'FAIL'
        self.fault = fail
        self.start()
        self.assertIn('G1', self.attempt())
        self.assertTrue([c for c in self.ada() if c[2] == 'review' and c[4] == 'card:a'])


class CodeFirst(Stub):
    """Paper gates are advisory, one report judges the run, and only a red costs a model."""

    def setUp(self):
        super().setUp()
        self.reds = set()
        self.frames = []
        self.fault = self.report

    def report(self, op, f, r):
        self.frames.append((op, f.get('scope'), {k: v for k, v in f.items() if not callable(v)},
                            f['phase']))
        if op == 'horus.run_suite' and f.get('report') and f['phase'] == 'execute':
            names = ['a', 'b', 'c', 'ROOT']
            rows = [dict(feature=n, test='t', status='red' if n in self.reds else 'green')
                    for n in names] + [dict(feature='a-b', test='wiring', status='green')]
            raw = json.dumps(dict(rows=rows)).encode()
            ref = f'report-{len(self.records)}'
            self.records[ref] = dict(sha256=hashlib.sha256(raw).hexdigest(), bytes=raw)
            r.update(report=ref, value=ref)

    def go(self):
        self.start(settings=dict(code_first=True))
        return self.attempt()

    def modelled(self):
        """Executed positions a model would be spent on."""
        return [(op, scope) for op, scope, f, phase in self.frames
                if phase == 'execute' and not f.get('mechanical')]

    def test_nothing_is_modelled_between_the_last_code_write_and_the_final_judgment(self):
        self.assertEqual(self.go(), '')
        self.assertTrue(self.host.complete)
        calls = self.modelled()
        last = max(i for i, c in enumerate(calls)
                   if c[0] in ('megistus.lower_code', 'horus.wire'))
        self.assertEqual(calls[last + 1], ('megistus.gates', 'ROOT'))
        self.assertEqual([c for c in calls if c[0] == 'megistus.gates'], [('megistus.gates', 'ROOT')])
        self.assertEqual(calls[last + 2][0], 'examiner.independent')
        for op in ('megistus.up', 'megistus.down', 'megistus.test_gate', 'megistus.plan',
                   'megistus.code', 'reaper.inquire'):
            self.assertNotIn(op, [c[0] for c in calls])
        [final] = [f for op, _, f, phase in self.frames
                   if op == 'megistus.gates' and phase == 'execute']
        self.assertTrue(final['report'] and final['judge_from'])

    def test_a_red_report_holds_without_any_further_call(self):
        self.reds = {'b'}
        self.assertIn('1 rows not green: b t red', self.go())
        self.assertNotIn('megistus.gates', [c[0] for c in self.modelled()])
        self.assertNotIn('examiner.independent', [c[0] for c in self.modelled()])
        self.reds = set()
        self.host = None
        self.start(settings=dict(code_first=True), workspace=self.workspace, resume=True)
        before = len(self.modelled())
        self.host.resume()
        self.assertTrue(self.host.complete)
        self.assertNotIn('megistus.lower_code', [c[0] for c in self.modelled()[before:]])

    def test_a_session_held_at_a_judged_gate_switches_over_and_keeps_accepted_steps(self):
        def fail(op, f, r):
            if op == 'megistus.test_gate' and f.get('scope') == 'card:c':
                r.update(G1='FAIL', notes='weak')
        self.fault = fail
        self.start()                      # the judged order
        self.assertIn('set aside', self.attempt())
        kept = set(self.host.state['accepted'])
        self.fault = self.report
        self.start(settings=dict(code_first=True), workspace=self.workspace, resume=True)
        self.host.resume()
        self.assertTrue(self.host.complete)
        self.assertLessEqual(kept, set(self.host.state['accepted']))
        again = {a for _, _, f, phase in self.frames if phase == 'execute'
                 for a in [f.get('address')] if a in kept}
        self.assertEqual(again, set())
        self.assertEqual([x['judgments'] for x in self.host.state['advisories']], [['G1']])


if __name__ == '__main__':
    unittest.main()
