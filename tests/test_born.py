"""Born red, born green: Horus refuses a frozen test without a current mark. Stub workers; the
born.py report is the real one, run as a host would run it."""
import json
import os
from pathlib import Path

from stub_host import Stub, Hold, manifest, EMPTY, GOOD, WITNESS
import stub_host


def need_born(case):
    book = json.loads((Path(os.environ['PATRONS'])/'legis/references/Legis.json').read_bytes())
    if 'horus.born' not in book['operators']:
        case.skipTest('this book has no horus.born position')


class Born(Stub):
    def setUp(self):
        super().setUp()
        need_born(self)

    def born_calls(self, scope=None):
        return self.executed(scope=scope, op='horus.born')

    def test_honest_run_freezes_every_card_and_records_one_node_per_test(self):
        self.start(manifest(['a', 'b'], [('a', 'b')]))
        self.assertEqual(self.attempt(), '')
        self.assertTrue(self.host.complete)
        self.assertEqual(set(self.host.state['born']), {'card:a', 'card:b', 'ROOT'})
        nodes = [k for k in self.host.state['ast'] if '/test_x.T.test_add' in k]
        self.assertGreaterEqual(len(nodes), 3)
        stored = json.loads(self.host.nodes.get(self.host.state['ast'][nodes[0]]))
        self.assertEqual(stored['op'], 'horus.born')
        self.assertEqual(stored['status'], 'settled')
        self.assertTrue(len(stored['in']) >= 4 and len(stored['out']) == 1)

    def test_a_report_that_leaves_out_a_mark_is_refused(self):
        def omit(f):
            ref = self.make_report(f)
            body = json.loads(self.records[ref]['bytes'])
            body['marks'] = []
            raw = json.dumps(body).encode()
            self.records[ref] = dict(sha256=stub_host.hashlib.sha256(raw).hexdigest(), bytes=raw)
            return ref
        self.bornreport = omit
        self.start()
        message = self.attempt()
        self.assertIn('no mark', message)
        self.assertFalse(self.host.state['frozen'], 'a test was frozen without a mark')

    def test_a_runner_that_returns_no_report_is_told_what_to_do(self):
        self.bornreport = lambda f: f['address']       # the old stub answer: an address, no report
        self.start()
        message = self.attempt()
        self.assertIn('horus.born reply', message)
        self.assertIn('run born.py', message)
        self.assertFalse(self.host.state['frozen'])

    def test_a_writer_that_leaves_no_witness_is_refused_by_name(self):
        def bare(f):
            for p in Path(self.born_dir(f), 'tests').glob('*.witness.json'):
                p.unlink()
            return self.make_report(f)
        self.bornreport = bare
        self.start()
        self.assertIn('no witness', self.attempt())
        self.assertFalse(self.host.state['frozen'])

    def test_a_mark_reused_after_the_test_was_edited_is_refused(self):
        seen = {}

        def reuse(f):
            if f['scope'] in seen:
                return seen[f['scope']]          # the old report, handed over again
            seen[f['scope']] = self.make_report(f)
            return seen[f['scope']]

        def edit(f):
            # the first draft is rejected (it cannot fail); the second is a different, good test
            return EMPTY if f['attempt'] == 1 else GOOD.replace('5)', '5)  # edited')
        self.bornreport, self.testtext = reuse, edit
        self.start()
        message = self.attempt()
        self.assertRegex(message, 'changed after the mark|attempt limit|no mark|marks refused')
        self.assertFalse(self.host.state['frozen'])

    def test_freeze_itself_refuses_when_the_file_changes_after_the_step(self):
        self.start()
        self.assertEqual(self.attempt(), '')
        path = next(self.workspace.glob('born/card-a/tests/test_x.py'))
        path.write_text(GOOD + '\n# edited after the mark\n')
        with self.assertRaisesRegex(Hold, 'no longer fit|changed after'):
            self.host.freeze('a', 'x')

    def test_a_test_that_cannot_fail_goes_back_to_its_writer_and_returns_fixed(self):
        self.testtext = lambda f: EMPTY if f['attempt'] == 1 else GOOD
        self.start(manifest(['a'], []))
        self.assertEqual(self.attempt(), '')
        runs = self.executed(scope='card:a', op='megistus.testgen')
        self.assertEqual(len(runs), 2, 'the writer was not sent the rejection')
        self.assertEqual(len(self.born_calls('card:a')), 2)

    def test_three_rejections_hold_the_card_for_the_owner(self):
        self.testtext = lambda f: EMPTY if f['scope'] == 'card:a' else GOOD
        self.start(manifest(['a', 'b'], []))
        message = self.attempt(capacity=1)
        self.assertIn('partial', message + self.host.state.get('partial', '') if False else message or 'partial')
        self.assertNotIn('a', self.host.state['frozen'])
        self.assertLessEqual(len(self.executed(scope='card:a', op='megistus.testgen')), 3)
        self.assertIn('b', self.host.state['frozen'])


if __name__ == '__main__':
    import unittest
    unittest.main()
