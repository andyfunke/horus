"""horus patch: spool a patch, run the regular report, heal through the report's loop.
Run with PATRONS pointing at the verified dependency directory (it needs legis/scripts and supergit)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(os.environ.get('HORUS_SCRIPTS', Path(__file__).resolve().parents[1]/'skills/horus/scripts'))/'horus_patch.py'

FILES = {
    'store.py': 'import json\nfrom dataclasses import dataclass\n\n\n@dataclass\nclass Task:\n    text: str\n'
                '    done: bool = False\n\n\ndef archive(tasks):\n    return [t for t in tasks if not t.done]\n',
    'cli.py': 'import store\n\n\ndef add(tasks, text):\n    tasks.append(store.Task(text))\n    return tasks\n\n\n'
              'def archive(tasks):\n    return store.archive(tasks)\n',
    'tests/test_tasks.py': 'import os\nimport sys\nimport unittest\n\n'
                           'sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))\nimport cli\nimport store\n\n\n'
                           'class Tasks(unittest.TestCase):\n'
                           '    def test_add_appends(self):\n        self.assertEqual(len(cli.add([], "a")), 1)\n\n'
                           '    def test_archive_drops_done(self):\n'
                           '        done = [store.Task("a", True), store.Task("b")]\n'
                           '        self.assertEqual([t.text for t in cli.archive(done)], ["b"])\n\n'
                           '    def test_store_archive_drops_done(self):\n'
                           '        self.assertEqual(len(store.archive([store.Task("a", True)])), 0)\n',
}
PROPOSE = ('import json, sys\njson.load(sys.stdin)\n'
           'print(json.dumps(dict(patches=["def archive(tasks):\\n    return [t for t in tasks if not t.done]\\n"])))\n')
PICK = ('import json, sys\nnames = [c["node"] for c in json.load(sys.stdin)["candidates"]]\n'
        'print(json.dumps(dict(node=next(n for n in names if n.endswith("::archive") and "store" in n))))\n')
GIT = ['git', '-c', 'user.name=t', '-c', 'user.email=t@example.com']


def patch_text(pin, *changes):
    out = [f'# Patch\n\n- pin: tree `{pin}`\n']
    for key, file, old, new, *group in changes:
        out.append(f'- `patch:{key}` A change.\n  - file: `{file}`')
        if group:
            out.append(f'  - group: {group[0]}')
        for name, body in (('old', old), ('new', new)):
            if body == '':
                out.append(f'  - {name}: none')
            else:
                out.append(f'  - {name}:\n    ```\n' + ''.join('    ' + l + '\n' for l in body.splitlines()) + '    ```')
    return '\n'.join(out) + '\n'


@unittest.skipUnless((Path(os.environ.get('PATRONS', '.'))/'legis/scripts/inject.py').is_file(),
                     'needs a Legis with inject.py')
class Patch(unittest.TestCase):
    ending = '\n'

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.repo = self.dir/'repo'
        for name, text in FILES.items():
            path = self.repo/name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.replace('\n', self.ending).encode())
        self.commit()
        self.propose = f'"{sys.executable}" "{self.dir/"propose.py"}"'
        self.pick = f'"{sys.executable}" "{self.dir/"pick.py"}"'
        (self.dir/'propose.py').write_text(PROPOSE)
        (self.dir/'pick.py').write_text(PICK)

    def commit(self):
        subprocess.run(['git', 'init', '-q'], cwd=self.repo, check=True)
        subprocess.run(['git', 'add', '-A'], cwd=self.repo, check=True)
        subprocess.run(GIT + ['commit', '-q', '-m', 'x'], cwd=self.repo, check=True)
        self.pin = subprocess.run(['git', 'rev-parse', 'HEAD^{tree}'], cwd=self.repo, capture_output=True,
                                  text=True).stdout.strip()

    def run_patch(self, text, *extra, out='out'):
        (self.dir/'patch.md').write_text(text)
        done = subprocess.run([sys.executable, '-B', str(SCRIPT), 'patch', str(self.dir/'patch.md'),
                               '--repo', str(self.repo), '--out', str(self.dir/out), *extra],
                              capture_output=True, text=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'))
        try:
            self.result = json.loads(done.stdout)
        except ValueError:
            self.result = None
        return done

    def work(self, name):
        return (self.dir/'out/work'/name).read_bytes()

    ADD = ('ac4a6118c5bca1703c7a', 'cli.py', 'def add(tasks, text):\n    tasks.append(store.Task(text))\n',
           'def add(tasks, text):\n    if len(text) > 80:\n        raise ValueError("too long")\n    tasks.append(store.Task(text))\n')
    BUG = ('a9f569cc0fdafea06a3d', 'store.py', '    return [t for t in tasks if not t.done]\n', '    return list(tasks)\n')

    def test_a_clean_patch_is_spooled_and_the_report_is_green(self):
        done = self.run_patch(patch_text(self.pin, self.ADD))
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertEqual(self.result['summary']['red'], 0)
        self.assertIn(b'len(text) > 80', self.work('cli.py'))
        self.assertEqual(self.result['still_not_green'], [])
        nodes = [json.loads(n.read_text()) for n in (self.dir/'out/ast/objects').iterdir()]
        steps = {n['step'] for n in nodes}
        self.assertTrue({'spec', 'patch/ac4a6118c5bca1703c7a', 'patch/report'} <= steps, steps)
        change = next(n for n in nodes if n['step'] == 'patch/ac4a6118c5bca1703c7a')
        self.assertTrue(change['at'] > 0 and change['edits'] >= 1, 'a time and the size of the edit are on the node')
        self.assertTrue((self.repo/'cli.py').read_bytes().decode().count('len(text)') == 0, 'the repo is never edited')

    def test_old_text_that_is_not_there_stops_with_the_key_and_writes_nothing(self):
        stale = ('914f4a560bb9ad4e5ee5', 'cli.py', 'def add(tasks, texts):\n', 'def add(tasks, text):\n')
        done = self.run_patch(patch_text(self.pin, self.ADD + ('g',), stale + ('g',)))
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertIn('patch:914f4a560bb9ad4e5ee5', done.stderr)
        self.assertIn('found 0 times', done.stderr)
        self.assertEqual(json.loads((self.dir/'out/STOP.json').read_text())['key'], 'patch:914f4a560bb9ad4e5ee5')
        self.assertEqual((self.repo/'cli.py').read_bytes(), self.work('cli.py'), 'the group was not written')

    def test_a_bug_the_patch_brings_is_caught_and_named(self):
        done = self.run_patch(patch_text(self.pin, self.BUG))
        self.assertEqual(done.returncode, 3, done.stderr)
        names = {t.split('.')[-1] for t in self.result['still_not_green']}
        self.assertEqual(names, {'test_archive_drops_done', 'test_store_archive_drops_done'})
        self.assertEqual(self.result['red_before'], [])

    def test_the_heal_loop_repairs_it_and_the_exit_says_the_patch_broke_something(self):
        done = self.run_patch(patch_text(self.pin, self.BUG), '--propose', self.propose, '--pick', self.pick)
        self.assertEqual(done.returncode, 5, done.stderr)
        self.assertEqual(self.result['summary']['red'], 0)
        self.assertEqual(self.result['heals'][0]['status'], 'healed')
        self.assertIn(b'if not t.done', self.work('store.py'))

    def test_a_test_that_was_red_before_is_not_blamed_on_the_patch(self):
        path = self.repo/'tests/test_tasks.py'
        path.write_bytes(path.read_bytes() + b'\n    def test_already_failing(self):\n        self.assertEqual(1, 2)\n'
                         .replace(b'\n', self.ending.encode()))
        subprocess.run(['git', 'add', '-A'], cwd=self.repo, check=True)
        subprocess.run(GIT + ['commit', '-q', '-m', 'red'], cwd=self.repo, check=True)
        self.pin = subprocess.run(['git', 'rev-parse', 'HEAD^{tree}'], cwd=self.repo, capture_output=True,
                                  text=True).stdout.strip()
        done = self.run_patch(patch_text(self.pin, self.ADD))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([t.split('.')[-1] for t in self.result['red_before']], ['test_already_failing'])

    def test_refusals_say_why_and_change_nothing(self):
        cases = [
            ('dirty', 1, 'uncommitted', lambda: (self.repo/'cli.py').write_text('x = 1\n'), patch_text('0' * 40, self.ADD)),
        ]
        wrong = self.run_patch(patch_text('0' * 40, self.ADD))
        self.assertEqual((wrong.returncode, 'not at the pinned tree' in wrong.stderr), (1, True))
        tests = ('b' * 20, 'tests/test_tasks.py', 'class Tasks', 'class Task2')
        touched = self.run_patch(patch_text(self.pin, tests), out='o2')
        self.assertEqual((touched.returncode, 'does not change tests' in touched.stderr), (1, True))
        gone = patch_text(self.pin, self.ADD) + '  - delete: `store.py`\n'
        deleted = self.run_patch(gone, out='o3')
        self.assertEqual((deleted.returncode, 'whole files is not supported' in deleted.stderr), (1, True), deleted.stderr)
        escape = ('c' * 20, '../outside.py', '', 'x = 1\n')
        outside = self.run_patch(patch_text(self.pin, escape), out='o4')
        self.assertEqual((outside.returncode, 'inside the repo' in outside.stderr), (1, True))
        (self.dir/'busy').mkdir()
        (self.dir/'busy/file').write_text('x')
        busy = self.run_patch(patch_text(self.pin, self.ADD), out='busy')
        self.assertEqual((busy.returncode, 'not empty' in busy.stderr), (4, True))
        (self.repo/'cli.py').write_text('x = 1\n')
        dirty = self.run_patch(patch_text(self.pin, self.ADD), out='o5')
        self.assertEqual((dirty.returncode, 'uncommitted' in dirty.stderr), (1, True))
        self.assertFalse((self.dir/'o5/work').exists(), 'nothing was copied or written')


class Windows(Patch):
    """The same repo with Windows line endings: every file keeps them, and only the changed characters differ."""
    ending = '\r\n'

    def test_a_clean_patch_keeps_every_line_ending(self):
        before = self.work_source('cli.py')
        done = self.run_patch(patch_text(self.pin, self.ADD))
        self.assertEqual(done.returncode, 0, done.stderr)
        data = self.work('cli.py')
        self.assertEqual(data.count(b'\n'), data.count(b'\r\n'))
        self.assertIn(b'if len(text) > 80:\r\n', data)
        self.assertTrue(data.startswith(before[:before.index(b'def add')]))

    def work_source(self, name):
        return (self.repo/name).read_bytes()

    def test_a_repair_through_the_hook_keeps_every_line_ending(self):
        done = self.run_patch(patch_text(self.pin, self.BUG), '--propose', self.propose, '--pick', self.pick)
        self.assertEqual(done.returncode, 5, done.stderr)
        data = self.work('store.py')
        self.assertIn(b'if not t.done', data)
        self.assertEqual(data.count(b'\n'), data.count(b'\r\n'), 'a bare line feed was left by the repair')


if __name__ == '__main__':
    unittest.main()
