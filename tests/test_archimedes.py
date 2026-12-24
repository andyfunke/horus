"""Join the pinned Legis runner to actual Horus paths with local worker fixtures."""
import hashlib
import json
from stub_host import Stub, manifest, legis_host, Hold


class Archimedes(Stub):
    def test_duplicate_titles_and_cut_survive_both_root_passes(self):
        def change(op, f, r):
            if op == 'hecate.enumerate' and f['phase'] == 'execute':
                r['value'] = self.tree(f, dict(title='same', children=[
                    dict(title='same', spec='L1'), dict(title='same', spec='L1'),
                    dict(title='later', cut=True)]))
        self.fault = change
        self.start(manifest(['a'], []))
        self.assertEqual(self.attempt(), '')
        seen = set()
        for scope, row in self.host.state['born'].items():
            proof = self.host.read(row['archimedes'])
            self.assertEqual(proof['inventory']['cuts'], ['root/2'])
            self.assertTrue(proof['panoptic']['ascend'])
            self.assertEqual(len(proof['tests']), 2)
            self.assertTrue(seen.isdisjoint(proof['tests']))
            seen.update(proof['tests'])
            for tests in proof['tests'].values():
                self.assertEqual(len(tests), 2 if scope == 'ROOT' else 1)
        self.assertEqual(len(seen), 4)
        self.assertEqual(len(self.executed(op='hecate.enumerate')), 2)

    def test_wrong_report_population_holds(self):
        def mismatch(f):
            ref = self.make_report(f)
            body = json.loads(self.records[ref]['bytes'])
            body['cases'] = ['wrong']
            raw = json.dumps(body).encode()
            self.records[ref] = dict(bytes=raw, sha256=hashlib.sha256(raw).hexdigest())
            return ref
        self.bornreport = mismatch
        self.start(manifest(['a'], []))
        self.assertIn('enumerated case list', self.attempt())
        self.assertFalse(self.host.state['frozen'])

    def test_equal_counts_cannot_mask_a_missing_occurrence_or_integration(self):
        inventory = {'cases': {'a': [], 'b': []}}
        marks = [dict(test=t, test_sha=t, verdict='BORN_GREEN') for t in 'xy']
        writers = dict.fromkeys('xy', 'megistus.testgen')
        def check(second, integration=False):
            return legis_host.check_coverage(inventory, dict(marks=marks),
                {'x': {'case': 'a'}, 'y': {'case': second}}, writers, 'T', 'R', 'D', integration)
        self.assertTrue(check('b')['panoptic']['ascend'])
        with self.assertRaisesRegex(Hold, 'Parallax'):
            check('a')
        with self.assertRaisesRegex(Hold, 'Parallax'):
            check('b', True)
        marks[1] = marks[0]
        with self.assertRaisesRegex(Hold, 'duplicate'):
            check('b')


class Reduction(Stub):
    def setUp(self):
        super().setUp()
        self.inventory = dict(scope='ROOT', source='tree', cases={'a': [], 'b': []})
        self.contract = dict(source='tree', authority='rev', rows=[
            dict(case=case, input=x, signature='s', expected=False)
            for case in 'ab' for x in '01'])

    def plan(self):
        return legis_host.reduction_plan(self.inventory, self.contract, 'rev')

    def test_preserves_both_occurrences_and_all_inputs(self):
        plan = self.plan()
        self.assertEqual((plan['before'], plan['after']), (4, 2))
        self.assertEqual([g['inputs'] for g in plan['classes']], [['0','1']]*2)
        self.contract['rows'].reverse()
        self.assertEqual(plan, self.plan())

    def test_blind_pair_bool_not_integer(self):
        self.contract['rows'][1]['expected'] = 0
        with self.assertRaisesRegex(Hold, 'unsafe reduction'):
            self.plan()

    def test_stale_duplicate_and_missing(self):
        self.contract['source'] = 'wrong'
        with self.assertRaisesRegex(Hold, 'stale'):
            self.plan()
        self.contract['source'] = 'tree'
        self.contract['rows'] = self.contract['rows'][:2]
        with self.assertRaisesRegex(Hold, 'omits'):
            self.plan()
        self.contract['rows'] *= 2
        with self.assertRaisesRegex(Hold, 'duplicate'):
            self.plan()

    def test_forged_or_incomplete_writer(self):
        plan = dict(self.plan(), sha256='digest')
        inv = dict(self.inventory, reduction=plan)
        entries = {t: dict(case=t[1], inputs=['0','1'], plan='digest')
                   for t in ('xa','xb','ya','yb')}
        writers = {t: legis_host.TEST_WRITERS[int(t.startswith('y'))] for t in entries}
        legis_host.verify_reduction(inv, entries, writers, True)
        entries['ya']['inputs'] = ['0']
        with self.assertRaisesRegex(Hold, 'incomplete'):
            legis_host.verify_reduction(inv, entries, writers, True)
        entries['ya']['plan'] = 'stale'
        with self.assertRaisesRegex(Hold, 'wrong'):
            legis_host.verify_reduction(inv, entries, writers, True)

    def test_resume_rejects_contract_change(self):
        spec = manifest(['a'], [], testgen_reduction={'ROOT': self.contract})
        self.start(spec)
        self.contract['rows'][0]['signature'] = 'changed'
        with self.assertRaisesRegex(Hold, 'changed session identity'):
            self.start(spec, workspace=self.workspace, resume=True)
