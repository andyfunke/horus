"""Contract receipts: one per contract per exchange, and no effect on the run."""
import hashlib
import json
import re
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

from stub_host import Stub, manifest
import legis_host

SEND = ['IN.size', 'IN.tools', 'IN.budget', 'IN.pins', 'IN.told', 'R.run', 'R.bound', 'R.output',
        'R.readonce', 'R.current', 'R.revision']
NEVER_CHECKED = ('R.noenum', 'R.rules', 'C.frozen', 'audit.delivered', 'chiron.guards')


class Receipts(Stub):
    def report(self, op, f, r):
        """The central report a code-first run asks for."""
        if op == 'horus.run_suite' and f.get('report') and f['phase'] == 'execute':
            rows = [dict(feature=n, test='t', status='green') for n in ('a', 'b', 'c', 'ROOT')]
            rows.append(dict(feature='a-b', test='wiring', status='green'))
            raw = json.dumps(dict(rows=rows)).encode()
            ref = f'report-{len(self.records)}'
            self.records[ref] = dict(sha256=hashlib.sha256(raw).hexdigest(), bytes=raw)
            r.update(report=ref, value=ref)

    def lines(self):
        path = self.host.directory/'canary-box/receipts/records.jsonl'
        return [json.loads(line)['record'] for line in path.read_text().splitlines()]

    def exchanges(self):
        found = {}
        for r in self.lines():
            found.setdefault(r['exchange'], []).append(r)
        return found

    def verdicts(self, rows):
        return {r['name']: r['verdict'] for r in rows}

    def find(self, operator, phase, scope=None):
        return [rows for eid, rows in self.exchanges().items()
                if rows[0]['occurrence']['operator'] == operator
                and rows[0]['occurrence']['phase'] == phase
                and (scope is None or rows[0]['occurrence']['scope'] == scope)
                and not eid.endswith(('/key', '/canary', '/parallax', '/archimedes', '/battery'))]

    def complaints(self):
        return [n['note'] for n in self.host.state.get('notes', [])
                if n['note'].startswith('contract receipts:')]

    def check_shape(self):
        rows = self.lines()
        self.assertTrue(rows)
        self.assertEqual(self.complaints(), [])     # a swallowed error would hide a receipt
        twice = [k for k, n in Counter((r['exchange'], r['name']) for r in rows).items() if n > 1]
        self.assertEqual(twice, [])
        for eid, group in self.exchanges().items():
            occurrence, names = group[0]['occurrence'], [r['name'] for r in group]
            if eid.startswith(('start/', 'rule/', 'audit/')) or eid.endswith(
                    ('/key', '/canary', '/parallax', '/archimedes', '/battery', '/observer')):
                continue
            phase = occurrence['phase']
            want = self.host.receipts.book.names(occurrence['operator'], {}, phase)
            if any(r['name'] == 'R.run' and r.get('basis') == 'rule' for r in group):
                continue        # decided by rule: nothing was sent, so no IN receipts
            if phase == 'execute':
                self.assertEqual(names[:len(SEND) - 1], SEND[:-1], eid)
            self.assertFalse(set(want[:7]) - set(names), eid)
        for r in rows:
            if r['name'] in NEVER_CHECKED:
                self.assertEqual(r['verdict'], 'HOLD', r['exchange'])
            if r['name'] == 'R.run':
                self.assertIn('ran', r)
            else:
                self.assertNotIn('ran', r)
            self.assertEqual(r['reason'] is None, r['verdict'] == 'PASS', r)
        previous = None
        for line in (self.host.directory/'canary-box/receipts/records.jsonl').read_bytes().splitlines():
            self.assertEqual(json.loads(line)['prev'], previous)
            previous = hashlib.sha256(line).hexdigest()

    def test_every_contract_name_can_be_keyed(self):
        """Names such as R.bound are not Supergit slugs; a refused one would only leave a note."""
        self.start()
        book = self.host.receipts.book
        keys = [book.key(name) for name in book.contracts]
        self.assertEqual(len(set(keys)), len(book.contracts))
        self.assertTrue(all(k.startswith('contract:') and '@' in k for k in keys))
        with self.assertRaisesRegex(ValueError, 'Invalid slug'):
            book.hashing.mint('contract', 'limits', 'R.bound')

    def test_every_exchange_of_a_full_run_is_receipted_once(self):
        for code_first in (False, True):
            self.calls, self.fault = [], self.report
            self.start(settings=dict(code_first=code_first))
            self.assertEqual(self.attempt(), '', code_first)
            self.check_shape()
            ids = self.exchanges()
            sent = sum(1 for c in self.calls if c[2] == 'execute')
            self.assertEqual(sum(1 for e, g in ids.items() if e.endswith('/execute')), sent)
            self.assertFalse([r for r in self.lines() if r['verdict'] == 'FAIL'])
        self.assertTrue([e for e in ids if e.startswith('rule/')])

    def test_healing_reaper_grant_for_the_wrong_owner(self):
        def fault(op, f, r):
            if f['phase'] == 'review' and f['operator'] == 'megistus.code' and f['scope'] == 'card:a':
                r.update(decision='heal', owner='a', readers=['b'])
            if op == 'reaper.inquire' and 'child' in f:
                r['owner'] = 'c'
        self.fault = fault
        self.contested = {('megistus.code', 'card:a')}
        self.start()
        self.assertIn('missing finding or grant', self.attempt())
        [rows] = [g for g in self.find('reaper.inquire', 'execute')
                  if 'reaper.grant' in self.verdicts(g)]
        found = self.verdicts(rows)
        self.assertEqual(found['reaper.grant'], 'FAIL')
        self.assertEqual((found['R.bound'], found['R.output'], found['R.revision']), ('PASS',) * 3)
        self.assertIn(rows[0]['exchange'] + '/key', self.exchanges())

    def test_down_passed_by_rule(self):
        self.fault = self.report
        self.start(settings=dict(code_first=True))
        self.assertEqual(self.attempt(), '')
        groups = [g for e, g in self.exchanges().items() if e.startswith('rule/')
                  and g[0]['occurrence']['operator'] == 'megistus.down' and not e.endswith('/key')]
        self.assertTrue(groups)
        self.assertEqual([r['name'] for r in groups[0]],
                         ['R.run', 'R.bound', 'R.output', 'R.readonce', 'R.current',
                          'R.revision', 'R.noenum'])
        self.assertEqual({(r['verdict'], r['basis']) for r in groups[0]}, {('HOLD', 'rule')})
        self.assertFalse(groups[0][0]['ran']['ran'])

    def test_review_of_wiring_with_a_parallax_cast_inside_it(self):
        def reader(ticket, revision):
            spec = dict(children=[], recipient='reader', selected='A', alternatives=['A', 'B'],
                        bounds={'A': [70, 70], 'B': [60, 60]}, probability=[900, 900], floor=800,
                        tolerance=0, model=True)
            receipt = dict(node='x', revision=revision, recipient='reader', action='A', children=[],
                           hit=True, join=True, verified=True, locator='independent-read')
            return dict(ticket=ticket, revision=revision, operator='horus.wire', root='x',
                        plan={'x': spec}, receipts=[receipt], history=[[True] * 3] * 2)

        self.start(binding={'ada.checkpoint': dict(parallax=reader)})
        self.attempt()
        reviews = [g for g in self.find('horus.wire', 'review')
                   if self.verdicts(g)['R.run'] == 'PASS']
        self.assertTrue(reviews, [c for c in self.calls if c[2] == 'review'])
        eid = reviews[0][0]['exchange']
        self.assertEqual(self.verdicts(reviews[0])['L.decision'], 'PASS')
        self.assertEqual(self.verdicts(reviews[0])['L.disposition'], 'PASS')
        cast = self.exchanges()[eid + '/parallax']
        self.assertEqual(cast[0]['parent'], eid)
        self.assertEqual(self.verdicts(cast)['P.input'], 'PASS')
        self.assertEqual(self.verdicts(cast)['P.obligations'], 'PASS')
        # No observer is bound, so there is no journal: the causal join is not checked.
        self.assertEqual(self.verdicts(cast)['P.causal'], 'HOLD')

    def test_flash_that_changed_a_product_file(self):
        def fault(op, f, r):
            if f['phase'] == 'review' and f['operator'] == 'megistus.code' and f['scope'] == 'card:a':
                r.update(decision='heal', owner='a', readers=['b'])
            if op == 'horus.flash':
                path = self.workspace/'product'/'calc.py'
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('def add(a, b):\n    return a + b\n')
                r['files'] = [str(path)]
        self.fault = fault
        self.contested = {('megistus.code', 'card:a')}
        self.start()
        self.attempt()
        [rows] = self.find('horus.flash', 'execute')[:1]
        found = self.verdicts(rows)
        self.assertNotIn('R.revision', found)
        self.assertEqual((found['F.files'], found['F.canary'], found['flash.revision']),
                         ('PASS',) * 3, rows)
        self.assertEqual(found['C.frozen'], 'HOLD')
        self.assertIn(rows[0]['exchange'] + '/canary', self.exchanges())

    def test_blank_run_that_stays_green(self):
        def fault(op, f, r):
            if op == 'horus.run_suite' and f['scope'] == 'card:a':
                for case in r['cases']:
                    case['result'] = 'passed'
        self.fault = fault
        self.start()
        self.attempt()
        blank = self.find('horus.run_suite', 'blank', 'card:a')[0]
        self.assertEqual(self.verdicts(blank)['suite.blank_red'], 'FAIL')
        self.assertEqual(self.verdicts(blank)['suite.frozen'], 'PASS')
        self.assertNotIn('R.revision', self.verdicts(blank))
        ticket = blank[0]['occurrence']['ticket']
        self.assertNotIn(ticket + '/blank/key', self.exchanges())

    def outcome(self, fault=None, **options):
        self.calls, self.fault = [], fault
        self.start(**options)
        held = self.attempt()
        state = self.host.state
        same = lambda text: re.sub(r'[0-9a-f]{32}', 'T', text)
        return (Counter(self.calls), sorted(state['accepted']),
                Counter((h[1], h[3]) for h in state['history']), sorted(state['deferred']),
                same(held).replace(str(self.workspace), 'W'))

    def test_the_run_is_the_same_with_receipts_off(self):
        def failing(op, f, r):
            self.report(op, f, r)
            if op == 'megistus.code' and f.get('scope') == 'card:a' and f['phase'] == 'execute':
                r.update(G3='FAIL', notes='cannot fail')
        for code_first in (False, True):
            for fault in (self.report, failing):
                on = self.outcome(fault, settings=dict(code_first=code_first))
                off = self.outcome(fault, settings=dict(code_first=code_first, receipts=False))
                self.assertEqual(on, off)
                self.assertFalse((self.host.directory/'canary-box/receipts').exists())

    def test_a_write_that_fails_changes_nothing(self):
        clean = self.outcome()

        def broken(*args):
            raise OSError('disk full')
        with mock.patch.object(legis_host.RECEIPTS.Ledger, 'write', broken):
            failed = self.outcome()
        self.assertEqual(clean, failed)
        self.assertTrue([n for n in self.host.state['notes'] if 'disk full' in n['note']])

    def test_a_broken_reader_on_a_rule_review_does_not_hold(self):
        def reader(ticket, revision):
            last = [c for c in self.calls if c[2] == 'execute']
            if last and last[-1][1] == 'megistus.lower_code':     # passed by rule, no worker asked
                raise OSError('unreadable')
        self.start(binding={'ada.checkpoint': dict(parallax=reader)})
        self.assertEqual(self.attempt(), '')
        casts = [g for e, g in self.exchanges().items() if e.endswith('/parallax')]
        self.assertTrue(casts)
        self.assertEqual(self.verdicts(casts[0])['P.verdict'], 'HOLD')


if __name__ == '__main__':
    unittest.main()
