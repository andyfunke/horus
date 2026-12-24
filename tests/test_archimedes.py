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
        with self.assertRaisesRegex(Hold, 'Panoptic'):
            check('a')
        with self.assertRaisesRegex(Hold, 'Panoptic'):
            check('b', True)
        marks[1] = marks[0]
        with self.assertRaisesRegex(Hold, 'duplicate'):
            check('b')
