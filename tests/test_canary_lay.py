"""Canaries are laid at a code return, by the rail. Stub workers; no model."""
import json
import os
import unittest
from pathlib import Path

from stub_host import Stub
import legis_host

CODE = ('def total(items):\n    if not items:\n        return 0\n    result = 0\n'
        '    for price in items:\n        result += price\n    return result\n')


@unittest.skipUnless((Path(os.environ.get('PATRONS', ''))/'legis/scripts/flow.py').is_file(),
                     'the pinned Legis has no flow.py')
class CanaryLay(Stub):
    def setUp(self):
        super().setUp()
        self.fault = self.write_product

    def write_product(self, op, f, r):
        if op == 'megistus.lower_code' and f['phase'] == 'execute' and f['scope'] == 'card:a':
            source, tests = self.workspace/'product/src', self.workspace/'product/tests'
            source.mkdir(parents=True, exist_ok=True)
            tests.mkdir(exist_ok=True)
            (source/'cart.py').write_text(CODE)
            (tests/'test_cart.py').write_text(CODE)
            r['files'] = [str(source/'cart.py'), str(tests/'test_cart.py')]

    def nodes(self):
        return {name.split('/', 1)[1]: json.loads(self.host.nodes.get(ref))
                for name, ref in self.host.state['ast'].items() if name.startswith('canary/')}

    def test_a_code_return_is_marked_and_recorded(self):
        self.start()
        self.assertEqual(self.attempt(), '')
        path = self.workspace/'product/src/cart.py'
        self.assertIn('_rha_f("', path.read_text())
        self.assertEqual((self.workspace/'product/tests/test_cart.py').read_text(), CODE)
        nodes = self.nodes()
        self.assertEqual(sorted((n['function'], n['kind']) for n in nodes.values()),
                         [('total', 'arm'), ('total', 'enter'), ('total', 'loop')])
        self.assertTrue(all(n['ms'] > 10**12 and n['scope'] == 'card:a' for n in nodes.values()))
        self.assertEqual(self.host.state['owned'][str(path)]['sha'], self.host.file_sha(path))
        self.assertEqual(self.host.flow['strip'](path.read_text(), '.py'), CODE)

        # A later return that edits one branch keeps the keys, and nothing else is rewritten.
        path.write_text(path.read_text().replace('return 0', 'return 0  # empty'))
        refs = {k: v for k, v in self.host.state['ast'].items() if k.startswith('canary/')}
        self.host.lay_canaries(dict(scope='card:a'), dict(files=[str(path)]), 'x#1')
        self.assertEqual(set(self.nodes()), set(nodes))
        self.assertEqual(len(refs), 3)

        # The session resumes and exports with these nodes in it.
        workspace = self.workspace
        self.start(workspace=workspace, resume=True)
        export = legis_host.module(Path(os.environ['PATRONS'])/'legis/scripts/export.py')
        export['export'](os.environ['PATRONS'], workspace, Path(self.temp.name)/'export')

    def test_a_broken_layer_does_not_hold_the_run(self):
        host = self.start()

        def broken(path):
            raise RuntimeError('broken on purpose')
        host.flow = dict(host.flow, relay=broken)
        self.assertEqual(self.attempt(), '')
        self.assertEqual((self.workspace/'product/src/cart.py').read_text(), CODE)
        self.assertIn('broken on purpose', json.dumps(host.state['notes']))

    def test_a_step_can_follow_a_report_that_healed(self):
        host = self.start()
        self.assertEqual(self.attempt(), '')
        path = self.workspace/'product/src/cart.py'
        before = host.file_sha(path)
        frame = dict(run='e1', address='Examination/ROOT/horus.run_suite', attempt=2)
        host.record_report(frame, dict(edits=[dict(file=str(path), before=before, after=before,
                                                  op='horus.flash', by='spot heal')]))
        self.assertTrue(host.parents('e1', ['Examination/ROOT/horus.run_suite']))

    def test_the_central_report_is_told_where_the_box_is(self):
        frames = []

        def seen(op, f, r):
            frames.append(f)
            self.write_product(op, f, r)
        self.fault = seen
        self.start(settings=dict(code_first=True))
        self.attempt()
        central = [f for f in frames if f.get('report') and f.get('canary_box')]
        self.assertTrue(central)
        self.assertEqual(central[0]['canary_box'], str(self.workspace/'canary-box'))


if __name__ == '__main__':
    unittest.main()
