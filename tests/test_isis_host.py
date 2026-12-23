"""Horus host methods for the patch operator: nodes, mailbox, scratch, station commit, push, draft."""
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from stub_host import Stub                                            # noqa: E402


def git(path, *args):
    return subprocess.run(['git', '-C', str(path), *args], check=True, capture_output=True, text=True).stdout.strip()


class IsisHost(Stub):
    def setUp(self):
        super().setUp()
        self.host = self.start()
        self.remote = Path(self.temp.name)/'remote.git'
        subprocess.run(['git', 'init', '-q', '--bare', str(self.remote)], check=True)
        self.repo = Path(self.temp.name)/'repo'
        subprocess.run(['git', 'init', '-q', str(self.repo)], check=True)
        git(self.repo, 'config', 'user.name', 't')
        git(self.repo, 'config', 'user.email', 't@x')
        (self.repo/'a.py').write_text('def f():\n    return 1\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', 'base')
        git(self.repo, 'remote', 'add', 'origin', str(self.remote))
        self.base = git(self.repo, 'rev-parse', 'HEAD')
        self.host.isis_repo = str(self.repo)

    def ctx(self):
        work = self.host.scratch(self.base)
        pin = dict(parent=self.base, branch='isis/abc123', patch='abc123', files={}, request=None, spec=None)
        return SimpleNamespace(scratch=work, pin=pin, branch=None, tip=None)

    def test_nodes_supersede_and_keep_old_attempts(self):
        first = self.host.isis_node('isis/knot', 'p1', dict(rev=1))
        second = self.host.isis_node('isis/knot', 'p1', dict(rev=2), parents=[first])
        self.assertEqual((first['attempt'], second['attempt']), (1, 2))
        self.assertEqual(self.host.isis_latest('isis/knot', 'p1'), (dict(rev=2), 2))
        self.assertEqual(len(self.host.isis_history('isis/knot', 'p1')), 2)
        self.assertEqual(self.host.isis_node('claim/C1', 'p1', {})['attempt'], 1)
        with self.assertRaises(Exception) as caught:
            self.host.isis_node('isis/nonsense', 'p1', {})
        self.assertIn('unknown node kind', str(caught.exception))

    def test_mail_put_queues_one_pointer_with_the_six_keys(self):
        self.host.mail_put(dict(key='sg:isis.refuted', rev='0' * 64), dict(red=1, not_run=0), ['abandon it'])
        queue = self.host.state['mail']
        self.assertEqual(len(queue), 1)
        entry = queue[0]
        self.assertEqual((entry['to'], entry['kind']), ('owner', 'isis'))
        for key in ('also', 'action', 'missing', 'quoted', 'refused', 'reopen'):
            self.assertIn(key, entry)
        self.assertFalse(hasattr(type(self.host).__mro__[1], 'mail_get'), 'the mixin must not define mail_get')
        self.host.isis_mail_read(entry)
        self.assertEqual(len(self.host.isis_history('isis/mail', entry['name'])), 2)
        self.assertIn('read_at', self.host.isis_latest('isis/mail', entry['name'])[0])

    def test_tree_hash_changes_on_edit_and_ignores_git(self):
        work = self.host.scratch(self.base, readonly=True)
        before = self.host.tree_hash(work)
        self.assertEqual(before, self.host.tree_hash(work))
        self.assertFalse((work/'a.py').stat().st_mode & 0o222)
        self.host.release(work)
        work = self.host.scratch(self.base)
        (work/'a.py').write_text('def f():\n    return 2\n')
        self.assertNotEqual(self.host.tree_hash(work), before)

    def test_scratch_never_writes_the_repo(self):
        ctx = self.ctx()
        (ctx.scratch/'a.py').write_text('changed\n')
        self.assertEqual((self.repo/'a.py').read_text(), 'def f():\n    return 1\n')
        self.assertEqual(git(self.repo, 'status', '--porcelain'), '')

    def test_station_commits_chain_on_the_branch_and_push(self):
        ctx = self.ctx()
        (ctx.scratch/'a.py').write_text('def f():\n    return 2\n')
        first = self.host.commit_station(ctx, dict(id='ST1'))
        (ctx.scratch/'b.py').write_text('x = 1\n')
        second = self.host.commit_station(ctx, dict(id='ST2'))
        self.assertEqual(git(ctx.scratch, 'rev-parse', second + '^'), first)
        self.assertEqual(git(ctx.scratch, 'rev-parse', first + '^'), self.base)
        self.assertEqual(self.host.isis_latest('isis/label', 'abc123')[0]['label'], 'isis/unjudged')
        self.assertEqual(git(self.repo, 'branch', '--list', 'isis/*'), '')
        self.host.push_branch(ctx, 'isis/abc123')
        self.assertEqual(git(self.remote, 'rev-parse', 'isis/abc123'), second)
        with self.assertRaises(Exception):
            self.host.commit_station(ctx, dict(id='ST3'))      # nothing to commit

    def test_a_failed_push_is_refused_and_the_draft_needs_the_counts(self):
        ctx = self.ctx()
        (ctx.scratch/'a.py').write_text('def f():\n    return 3\n')
        self.host.commit_station(ctx, dict(id='ST1'))
        git(ctx.scratch, 'remote', 'set-url', 'origin', str(self.remote) + '-missing')
        with self.assertRaises(Exception) as caught:
            self.host.push_branch(ctx, 'isis/abc123')
        self.assertEqual(type(caught.exception).__name__, 'Refused')
        opened = []
        ctx.open_pr = lambda branch, body: opened.append((branch, body)) or 'pr-1'
        with self.assertRaises(Exception):
            self.host.draft_pr(ctx, 'no counts here')
        body = 'red 0\nnot_run 0\nchanged tests 0\ncanary missing 0\ncanary unexpected 0'
        self.assertEqual(self.host.draft_pr(ctx, body), 'pr-1')
        self.assertEqual(opened, [('isis/abc123', body)])


    def test_start_refuses_before_writing_anything(self):
        for args in ((None, self.base, 'x'), (str(self.repo), 'f' * 40, 'x'), (str(self.repo), self.base, '  ')):
            with self.assertRaises(Exception) as caught:
                self.host.start_isis(*args, workers=None)
            self.assertEqual(type(caught.exception).__name__, 'Refused')
        self.assertEqual(self.host.state.get('isis_nodes'), None)

    def test_coach_asks_lovelace_through_the_review_call_and_returns_her_decision(self):
        def fault(op, f, r):
            if op == 'ada.checkpoint' and f['phase'] == 'review' and 'isis' in f:
                r.update(decision='heal', choice=dict(kind='patch', operand='cli.py::add'))
        self.fault = fault
        ctx = SimpleNamespace(patch='abc123')
        frame = dict(caller='isis', occurrence='abc123:red:1', tries=1, cause='red', evidence=[], spent=[],
                     permitted=['patch'], limit=3, ruling=None, commission=None)
        answer = self.host.coach(ctx, frame)
        self.assertEqual(answer['decision'], 'heal')
        self.assertEqual(answer['choice']['operand'], 'cli.py::add')
        self.assertIn(('lovelace', 'ada.checkpoint', 'review'), [c[:3] for c in self.calls])


if __name__ == '__main__':
    unittest.main()
