"""Run with PATRONS pointing to the verified dependency directory."""
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from stub_host import Stub                                            # noqa: E402
import importlib.util                                                 # noqa: E402


def walker():
    path = Path(os.environ['PATRONS'])/'legis/scripts/walk.py'
    spec = importlib.util.spec_from_file_location('walk', path)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


class ReadOnlyGate(Stub):
    """No snapshot and no other host option: the rails hash what a gate judges themselves."""
    GATE = ('megistus.test_gate', 'card:c')

    def judge(self, edit=False, restore=False):
        kept = {}

        def fault(op, f, r):
            if (op, f.get('scope')) == self.GATE and f['phase'] == 'execute':
                written = sorted((self.workspace/'born/card-c/tests').glob('test_x.py')) or sorted(
                    (self.workspace/'files').glob('Testgen__card-c__*'))
                # A host that records nothing still has a file under judgment.
                path = written[-1] if written else Path(self.wrote(dict(
                    f, address='Testgen/card:c/00')))
                if edit and not kept:
                    kept[path] = path.read_bytes()
                    path.write_bytes(kept[path][:-1] + b'!')
            if restore and op == 'megistus.gate_repair':
                for path, raw in kept.items():
                    path.write_bytes(raw)
        self.fault = fault
        self.start()
        return self.attempt()

    def failures(self):
        return [f for f in self.host.state['gate_failures'] if f['edited']]

    def test_one_edited_byte_fails_the_gate_that_answered_pass(self):
        held = self.judge(edit=True)
        self.assertIn('set aside', held)
        self.assertTrue(self.failures())
        self.assertFalse(self.complete_lane('card:c'))

    def test_the_owner_restores_the_file_and_a_fresh_gate_passes(self):
        self.assertEqual(self.judge(edit=True, restore=True), '')
        self.assertEqual(len(self.failures()), 1)

    def test_an_honest_read_only_pass_passes(self):
        self.assertEqual(self.judge(), '')
        self.assertFalse(self.failures())


class Walk(Stub):
    def finished(self, **options):
        self.start(**options)
        self.assertEqual(self.attempt(), '')
        return walker()

    def test_every_output_walks_back_to_the_specification(self):
        walk = self.finished()
        store = walk.keys.Store(self.workspace/'ast')
        every = walk.nodes(store)
        self.assertGreater(len(every), 20)
        for node in every.values():
            for out in node['out']:
                reached, breaks = walk.walk(self.workspace, out)
                self.assertEqual(breaks, [], out)
                self.assertIn('spec', [n['op'] for n in reached])

    def test_parallel_workers_lose_no_node(self):
        walk = self.finished()
        steps = {n['step'] for n in walk.nodes(walk.keys.Store(self.workspace/'ast')).values()}
        self.assertLessEqual(set(self.host.state['ast']), steps)
        for address in self.host.state['accepted']:
            self.assertTrue([s for s in steps if s.startswith('e1/' + address + '#')], address)

    def test_a_missing_node_breaks_the_walk_and_names_the_step(self):
        walk = self.finished()
        delivered = [k for k in self.host.state['ast'] if k.startswith('e1/Delivery/DELIVER')][-1]
        store = walk.keys.Store(self.workspace/'ast')
        node = json.loads(store.get(self.host.state['ast'][delivered]))
        parent = node['from'][0]
        (store.root/'objects'/parent['node'].split('@')[1]).unlink()
        _, breaks = walk.walk(self.workspace, node['out'][0])
        self.assertTrue([b for b in breaks if parent['step'] in b], breaks)
        self.assertEqual(walk.main([str(self.workspace), node['out'][0]]), 1)

    def test_a_step_that_names_no_output_does_not_settle(self):
        def silent(op, f, r):
            if op == 'megistus.lower_code' and f.get('scope') == 'card:c':
                r.pop('files', None)
        self.fault = silent
        self.start()
        self.assertIn('cannot be recorded', self.attempt())
        self.assertFalse([a for a in self.accepted('card:c') if a.startswith('Build/')
                          and 'ast' in self.host.state and not [k for k in self.host.state['ast']
                          if k.startswith('e1/' + a + '#')]])


if __name__ == '__main__':
    unittest.main()
