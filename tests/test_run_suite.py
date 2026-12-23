"""The reference suite runner on real code, alone and behind the dispatcher."""
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from stub_host import Stub, legis_host

sys.path.insert(0, str(Path(os.environ['PATRONS'])/'legis/scripts'))
import run_suite

SOURCE = 'def double(x):\n    return x * 2\n'
HEAD = 'import unittest\nfrom feature import double\n\nclass T(unittest.TestCase):\n'
SUITES = {
    'good': HEAD + '    def test_double(self):\n        self.assertEqual(double(2), 4)\n',
    'empty': 'import unittest\n',
    'skipped': HEAD + '    @unittest.skip("later")\n    def test_double(self):\n        pass\n',
    'blind': HEAD + '    def test_nothing(self):\n        self.assertTrue(True)\n',
    'broken': HEAD + '    def test_double(self):\n        self.assertEqual(double(2), 5)\n',
}
EXPECTED = dict(good='PASS', empty='no test case ran', skipped='no test case passed',
                blind='suite still passes with its module blanked', broken='suite failed')


class Runner(Stub):
    def files(self, name):
        root = Path(self.temp.name)/name
        (root/'suite').mkdir(parents=True)
        (root/'source').mkdir()
        (root/'suite/test_feature.py').write_text(SUITES[name])
        (root/'source/feature.py').write_text(SOURCE)
        return root/'suite', root/'source'

    def test_verdicts(self):
        for name, expected in EXPECTED.items():
            suite, source = self.files(name)
            normal = run_suite.run(suite, source, ['feature.py'])
            blank = run_suite.run(suite, source, ['feature.py'], blank=True)
            self.assertEqual(run_suite.verdict(normal, blank), expected, name)
            self.assertEqual((source/'feature.py').read_text(), SOURCE, 'source was changed')

    def test_dispatcher_accepts_only_the_good_suite(self):
        for name in SUITES:
            suite, source = self.files(name)

            def real(op, f, r):
                if op == 'horus.run_suite':
                    r['cases'] = run_suite.run(suite, source, ['feature.py'], blank=f['blank'])
            self.fault = real
            self.start()
            message = self.attempt()
            self.assertEqual(message == '', name == 'good', f'{name}: {message}')

    def test_command_line(self):
        suite, source = self.files('good')
        script = Path(run_suite.__file__)
        done = subprocess.run([sys.executable, '-B', str(script), str(suite), str(source), 'feature.py'],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('"verdict": "PASS"', done.stdout)


if __name__ == '__main__':
    unittest.main()
