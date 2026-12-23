"""Run with PATRONS pointing to the verified dependency directory."""
import threading
import hashlib
import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'skills/horus/scripts'))
from legis_host import Run, Hold
from stub_host import born_reply

MANIFEST = dict(commission='example', authority='v1', execution='e1',
                cards=['a','b'], crossings=[dict(id='ab', **{'from':'a','to':'b'})])


def test_gate(host, scope):
    """The address of a scope's test gate, whatever positions the book puts before it."""
    return next(n['address'] for n in host.execution['nodes']
                if n['scope'] == scope and n.get('gate') == 'test')


class Routes(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.calls = []
        self.mode = None
        self.records = {}
        self.host = Run(os.environ['PATRONS'], MANIFEST, self.temp.name, self.act,
                        record=self.records.get, tools=lambda actor, op: [],
                        settings=dict(code_first=False))

    def record(self, kind, f, gate=None, actor='judge'):
        raw = json.dumps(dict(kind=kind, ticket=f['ticket'], revision=f['revision'], gate=gate,
                              verdict='PASS', actor=actor)).encode()
        ref = f'record-{len(self.records)}'
        self.records[ref] = dict(sha256=hashlib.sha256(raw).hexdigest(), bytes=raw)
        return ref

    def act(self, actor, op, f):
        if f['phase']=='execute' and not getattr(self,'skip',False):
            self.assertEqual(f['read_instruction']()['decision'],'dispatch')
        self.calls.append((actor,op,f['phase']))
        r = dict(ticket=f['ticket'], evidence='fixture', output=f['output'],
                 value=f['address'], consumed=True, decision='accept', imminent='local',
                 epochal='recipient', claim=f['address'], current=True, coverage='fixture',
                 revision=f['revision'], 
                 authorization='fixture', preservation=True, current_expansion=True,
                 search_exhausted=True, actor=actor, **dict.fromkeys(self.host.guards['megistus'],'PASS'))
        if 'report_files' in f:
            path = Path(self.temp.name)/('wrote-%d' % len(self.calls))
            path.write_text(f['address'])
            r['files'] = [str(path)] if op.startswith('megistus.') and 'repair' not in op else []
        born_reply(self.temp.name, self.records, self.host.book, op, f, r)
        if f['phase']=='select':
            r['decision']='dispatch'
        if f['phase']=='execute' and op=='hecate.enumerate':
            raw=json.dumps(dict(title=f['scope'],spec='L1')).encode()
            r['value']=f'cases-{len(self.records)}'
            self.records[r['value']]=dict(sha256=hashlib.sha256(raw).hexdigest(),bytes=raw)
        if f['phase']=='execute' and f.get('gate'):
            r['records']={g:self.record('gate',f,g) for g in self.host.guards['megistus']}
        if op=='examiner.independent':
            r.update(independent_witness=self.record('witness',f,actor='examiner'))
        if op=='horus.deliver' and f['phase']=='execute':
            r.update(recipient_effect=self.record('effect',f))
        if op=='canary.actual':
            r.update(reader='b',receipt='fixture')
        if op=='canary.settle':
            r.update(matrix='fixture',clear=True)
        if op=='reaper.inquire' and 'child' in f:
            r.update(owner='a',finding='gap',grant='fixture',original_revision='v1')
        elif op=='reaper.inquire':
            r.update(findings=[],no_material_defect=True)
        if op=='horus.flash':
            r.update(revision='v2')
        if op=='horus.reopen':
            r.update(readers=['b'])
        if op=='horus.run_suite':
            r.update(suite=f['suite']['sha256'],actor='runner',
                     cases=[dict(id='c',result='failed' if f['blank'] else 'passed')])
        if op=='ada.rejoin':
            r.update(caller_ticket=f['caller']['ticket'],healing_run=f['run'])
        if f['phase']=='execute' and f['address'] in (test_gate(self.host,'card:b'),test_gate(self.host,'ROOT')):
            r['counterexample']='contested'  # a disputed result is one Ada is asked about
        if self.mode:
            self.mode(op,f,r)
        return r

    def test_skip(self):
        self.skip=True
        with self.assertRaisesRegex(Hold,'skipped instruction'):
            self.host.run()

    def test_graph(self):
        self.host.run(capacity=2)
        self.assertTrue(self.host.canary.matrix())
        self.assertTrue(self.host.complete)
        # One enumeration for each feature and one for the root tests, nothing else.
        self.assertEqual([op for actor,op,phase in self.calls if actor=='triple-hecate'],
                         ['hecate.enumerate']*3)
        self.assertFalse([c for c in self.calls if c[0]=='jacquard'])
        self.assertIn(('trismegistus','megistus.up','execute'),self.calls)
        self.assertIn(('independent examiner','examiner.independent','execute'),self.calls)
        self.assertIn(('lovelace','ada.checkpoint','review'),self.calls)
        with self.assertRaises(Hold):
            Run(os.environ['PATRONS'], MANIFEST, self.temp.name, self.act)

    def test_stale(self):
        def corrupt(op,f,r):
            if op=='megistus.test_gate': r['G2']='STALE'
        self.mode=corrupt
        with self.assertRaises(Hold): self.host.run()
        self.assertFalse(self.host.complete)
        self.assertFalse(any(op=='megistus.lower_code' for _,op,_ in self.calls))

    def test_healing(self):
        calls=[]
        def repair(op,f,r):
            if f['phase']=='review' and f['address']==test_gate(self.host,'card:b'):
                calls.append((f['revision'],f.get('producers',{}).get('a')))
                if len(calls)==1:
                    r.update(decision='heal',owner='a',readers=['b'])
        self.mode=repair
        self.host.run()
        # The caller keeps its own revision and reads the owner's repaired one.
        self.assertEqual([r for r,_ in calls],['v1','v1'])
        self.assertEqual(calls[-1][1],'v2')
        self.assertEqual(self.host.state['current'],{'a':'v2'})
        self.assertIn(('horus','horus.flash','execute'),self.calls)

    def test_missing_ack(self):
        def corrupt(op,f,r):
            if f['phase']=='review': r['ticket']='swapped'
        self.mode=corrupt
        with self.assertRaises(Hold): self.host.run()
        self.assertFalse(self.host.complete)

    def test_rejected_rejoin(self):
        def swap(op,f,r):
            if f['phase']=='review' and f['address']==test_gate(self.host,'card:b'):
                r.update(decision='heal',owner='a',readers=['b'])
            if op=='ada.rejoin':
                r['caller_ticket']='other'
        self.mode=swap
        with self.assertRaisesRegex(Hold, 'wrong healing return'):
            self.host.run()
        self.assertFalse(self.host.complete)

    def test_changed_premise(self):
        def repeat(op,f,r):
            if f['phase']=='review' and f['address']==test_gate(self.host,'ROOT') and f['attempt']==1:
                r.update(decision='repeat',new_premise='delta',counterexample='witness')
        self.mode=repeat
        self.host.run()
        self.assertEqual(self.host.state['attempts']['e1/Testgen/ROOT/02'],2)
        self.assertEqual(self.host.state['attempts']['e1/Testgen/ROOT/01'],1, 'enumeration repeated')
        self.assertTrue(all(x['matched_count']==1 and not x['invalid_count']
                            for x in self.host.canary.matrix()))
