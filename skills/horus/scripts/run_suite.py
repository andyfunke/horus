"""Reference suite runner for the bound runner position, for Python unittest suites.

It runs a suite against the feature's source, then again with the named modules blanked:
the same names, every function body returning None. It reports cases; Horus judges them.

usage: python3 -B run_suite.py SUITE_DIR SOURCE_DIR MODULE.py [MODULE.py ...]
MODULE paths are relative to SOURCE_DIR. Exit 0 only when Horus would accept the two runs.
The suite is executed as code, so run it where that is safe.
"""
import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

CHILD = r'''
import json, sys, unittest

class Cases(unittest.TextTestResult):
    rows = {}
    def mark(self, test, result):
        name = test.id()
        if self.rows.get(name) != 'failed':
            self.rows[name] = result
    def addSuccess(self, test): self.mark(test, 'passed')
    def addFailure(self, test, err): self.mark(test, 'failed')
    def addError(self, test, err): self.mark(test, 'failed')
    def addSkip(self, test, reason): self.mark(test, 'skipped')
    def addExpectedFailure(self, test, err): self.mark(test, 'skipped')
    def addUnexpectedSuccess(self, test): self.mark(test, 'failed')
    def addSubTest(self, test, subtest, err):
        if err: self.mark(test, 'failed')

suite_dir, source_dir, out = sys.argv[1:4]
sys.path.insert(0, source_dir)
tests = unittest.TestLoader().discover(suite_dir, top_level_dir=suite_dir)
runner = unittest.TextTestRunner(stream=sys.stderr, resultclass=Cases)
runner.run(tests)
with open(out, 'w') as handle:
    json.dump(Cases.rows, handle)
'''


class Blank(ast.NodeTransformer):
    def visit_FunctionDef(self, node):
        node.body = [ast.Return(value=ast.Constant(value=None))]
        return node

    visit_AsyncFunctionDef = visit_FunctionDef


def cases(suite_dir, source_dir, timeout=None):
    """One run in its own process. A crash or timeout reports no case."""
    with tempfile.TemporaryDirectory() as scratch:
        out = Path(scratch)/'cases.json'
        try:
            subprocess.run([sys.executable, '-B', '-c', CHILD, str(Path(suite_dir).resolve()),
                            str(source_dir), str(out)], cwd=scratch, timeout=timeout,
                           stdout=sys.stderr, check=False,
                           env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'))
        except subprocess.TimeoutExpired:
            return []
        if not out.exists():
            return []
        return [dict(id=k, result=v) for k, v in sorted(json.loads(out.read_text()).items())]


def run(suite_dir, source_dir, modules, blank=False, timeout=None):
    """The case list for one phase: the feature as written, or with its modules blanked."""
    with tempfile.TemporaryDirectory() as scratch:
        copy = Path(scratch)/'source'
        shutil.copytree(source_dir, copy, ignore=shutil.ignore_patterns('__pycache__'))
        if blank:
            if not modules:
                raise ValueError('no module to blank')
            for name in modules:
                path = (copy/name).resolve()
                if copy.resolve() not in path.parents:
                    raise ValueError('module outside the source: ' + name)
                tree = Blank().visit(ast.parse(path.read_text()))
                path.write_text(ast.unparse(ast.fix_missing_locations(tree)) + '\n')
        return cases(suite_dir, copy, timeout)


def verdict(normal, blank):
    """The same conditions Horus applies to a suite run."""
    first = {c['id']: c['result'] for c in normal}
    second = {c['id']: c['result'] for c in blank}
    if not first:
        return 'no test case ran'
    if 'failed' in first.values():
        return 'suite failed'
    if 'passed' not in first.values():
        return 'no test case passed'
    if first.keys() != second.keys():
        return 'blank run ran different cases'
    if 'failed' not in second.values():
        return 'suite still passes with its module blanked'
    return 'PASS'


if __name__ == '__main__':
    if len(sys.argv) < 4:
        sys.exit(__doc__)
    suite, source, names = sys.argv[1], sys.argv[2], sys.argv[3:]
    normal, blank = run(suite, source, names), run(suite, source, names, blank=True)
    result = verdict(normal, blank)
    print(json.dumps(dict(cases=normal, blank_cases=blank, verdict=result)))
    sys.exit(0 if result == 'PASS' else 1)
