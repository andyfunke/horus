"""Stub workers for the rail checks. No model is called; these show control flow only."""
import hashlib
import inspect
import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

SCRIPTS = os.environ.get('HORUS_SCRIPTS', str(Path(__file__).resolve().parents[1]/'skills/horus/scripts'))
sys.path.insert(0, SCRIPTS)
import legis_host
from legis_host import Run, Hold


def operators():
    book = json.loads((Path(os.environ['PATRONS'])/'legis/references/Legis.json').read_bytes())
    return list(book['operators'])


def declared(**extra):
    """A binding that declares the same maximum for every operator."""
    return {op: dict(input=10, output=10, **extra) for op in operators()}


def manifest(cards=('a', 'b', 'c'), edges=(('a', 'b'),), **extra):
    return dict(commission='example', authority='v1', execution='e1', cards=list(cards),
                crossings=[{'id': f'{x}-{y}', 'from': x, 'to': y} for x, y in edges], **extra)


GOOD = (
    "import unittest\nfrom pkg.calc import add\n\n\nclass T(unittest.TestCase):\n"
    "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n")
EMPTY = GOOD.replace("self.assertEqual(add(2, 3), 5)", "self.assertTrue(True)")
RIGHT = {'pkg/calc.py': 'def add(a, b):\n    return a + b\n'}
WRONG = [{'why': 'subtracts', 'files': {'pkg/calc.py': 'def add(a, b):\n    return a - b\n'}}]
WITNESS = {'tests': {'test_x.T.test_add': {'kind': 'new', 'right': RIGHT, 'wrong': WRONG}}}
INTEGRATION = GOOD.replace('class T', 'class I')
WITNESS_I = {'tests': {'test_int.I.test_add': {'kind': 'new', 'right': RIGHT, 'wrong': WRONG}}}


def born_dir(workspace, f):
    return Path(workspace)/'born'/f['scope'].replace(':', '-')


def write_tests(workspace, f, text=None):
    """A real test and its witness, so that horus.born has something to run."""
    folder = born_dir(workspace, f)
    (folder/'tests').mkdir(parents=True, exist_ok=True)
    (folder/'src').mkdir(exist_ok=True)
    name, default, witness = ('test_int', INTEGRATION, WITNESS_I) \
        if f['operator'] == 'megistus.root_integration_testgen' else ('test_x', GOOD, WITNESS)
    source = default if text is None else text.replace('class T', 'class I') if name == 'test_int' else text
    test, entry = next(iter(witness['tests'].items()))
    witness = {'tests': {}}
    for i, case in enumerate(f['archimedes']['cases']):
        suffix = f'_{i}' if i else ''
        witness['tests'][test + suffix] = dict(entry, case=case)
        if i:
            source += '    def test_add' + suffix + '(self):\n        self.assertEqual(add(2, 3), 5)\n'
    (folder/'tests'/(name + '.py')).write_text(source)
    (folder/'tests'/(name + '.witness.json')).write_text(json.dumps(witness))
    return [str(folder/'tests'/(name + '.py')), str(folder/'tests'/(name + '.witness.json'))]


BORN_CACHE = {}


def make_report(workspace, records, f):
    """Run born.py as the host would, and keep its report as a record. A folder whose files are
    byte for byte one already run gets the same report, so timing tests stay fast."""
    import subprocess
    folder = born_dir(workspace, f)
    key = tuple(sorted((str(p.relative_to(folder)), hashlib.sha256(p.read_bytes()).hexdigest())
                       for p in folder.rglob('*') if p.is_file() and 'out' not in p.relative_to(folder).parts
                       and p.name != 'feature.json'))
    ref = f"born-{f['ticket']}"
    if key in BORN_CACHE:
        records[ref] = BORN_CACHE[key]
        return ref
    feature = dict(name='stub', cases=f['born']['cases'], mode='new', tests=str(folder/'tests'), source=[str(folder/'src')],
                   modules=['pkg/calc.py'])
    (folder/'feature.json').write_text(json.dumps(feature))
    subprocess.run([sys.executable, '-B', str(Path(os.environ['PATRONS'])/'legis/scripts/born.py'),
                    str(folder/'feature.json'), '--out', str(folder/'out')],
                   capture_output=True, check=False)
    raw = (folder/'out'/'born-stub.json').read_bytes()
    records[ref] = BORN_CACHE[key] = dict(sha256=hashlib.sha256(raw).hexdigest(), bytes=raw)
    return ref


def born_reply(workspace, records, book, op, f, r, text=None, report=None):
    """What a host answers at the two positions a born book adds: real tests and a real report."""
    if 'horus.born' not in book['operators'] or f['phase'] != 'execute':
        return
    if op in ('megistus.testgen', 'megistus.root_integration_testgen') and 'report_files' in f:
        r['files'] = write_tests(workspace, f, text)
    if op == 'horus.born':
        r['value'] = (report or make_report)(workspace, records, f) if report is None \
            else report(f)


class Stub(unittest.TestCase):
    """One fresh session per test. Set self.fault(op, frame, reply) to inject a behaviour."""

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.calls = []
        self.records = {}
        self.fault = None
        self.sessions = 0
        # Positions whose result reports a counterexample, so that Ada is called there.
        self.contested = set()

    def start(self, plan=None, workspace=None, **options):
        # Only pass what this Run accepts, so the same checks can run against older code.
        known = inspect.signature(Run.__init__).parameters
        if workspace is None:
            self.sessions += 1
            workspace = Path(self.temp.name)/str(self.sessions)
        options.setdefault('record', self.records.get)
        options.setdefault('tools', lambda actor, op: [])
        # The checks of the judged order; code first has its own class.
        options['settings'] = dict({'code_first': False}, **options.get('settings') or {})
        self.workspace = workspace
        self.host = Run(os.environ['PATRONS'], plan or manifest(), workspace, self.act,
                        **{k: v for k, v in options.items() if k in known})
        return self.host

    def record(self, kind, f, gate=None, verdict='PASS', actor='judge-1', **changes):
        body = dict(kind=kind, ticket=f['ticket'], revision=f['revision'], gate=gate,
                    verdict=verdict, actor=actor, **changes)
        raw = json.dumps(body, sort_keys=True).encode()
        ref = f'record-{len(self.records)}'
        self.records[ref] = dict(sha256=hashlib.sha256(raw).hexdigest(), bytes=raw)
        return ref

    def wrote(self, f):
        """A real file for a position that writes one."""
        path = self.workspace/'files'/(f['address'].replace('/', '__').replace(':', '-') + '.txt')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f['address'] + ' ' + f['revision'])
        return str(path)

    def tree(self, f, tree):
        raw = json.dumps(tree).encode()
        ref = f'cases-{len(self.records)}'
        self.records[ref] = dict(sha256=hashlib.sha256(raw).hexdigest(), bytes=raw)
        return ref

    def born_dir(self, f):
        return born_dir(self.workspace, f)

    def write_tests(self, f, text=None):
        return write_tests(self.workspace, f, text)

    def make_report(self, f):
        return make_report(self.workspace, self.records, f)

    def act(self, actor, op, f):
        phase = f['phase']
        if phase == 'execute' and 'read_instruction' in f:
            f['read_instruction']()
        self.calls.append((actor, op, phase, f['address'], f.get('scope')))
        guards = self.host.guards
        r = dict(ticket=f['ticket'], evidence='fixture', output=f['output'], value=f['address'],
                 consumed=True, decision='accept', imminent='local', epochal='recipient',
                 claim=f['address'], current=True, coverage='fixture', revision=f['revision'],
                 authorization='fixture', preservation=True,
                 current_expansion=True, search_exhausted=True, actor=f'worker:{actor}',
                 **dict.fromkeys(guards['megistus'], 'PASS'))
        if 'report_files' in f:
            r['files'] = [] if op in ('horus.wire', 'megistus.gate_repair', 'horus.flash') \
                else [self.wrote(f)]
        born_reply(self.workspace, self.records, self.host.book, op, f, r,
                   text=getattr(self, 'testtext', lambda f: None)(f)
                   if op in ('megistus.testgen', 'megistus.root_integration_testgen') else None,
                   report=getattr(self, 'bornreport', None) and (lambda f: self.bornreport(f)))
        if op == 'megistus.gate_repair':
            r.update(actor='worker:repairer', value='repair ' + f['ticket'], changed=['one file'])
        if phase == 'select':
            r['decision'] = 'dispatch'
        if phase == 'execute' and op == 'hecate.enumerate':
            r['value'] = self.tree(f, dict(title=f['scope'], children=[dict(title='branch', children=[
                dict(title='case-1', spec='L1')])]))
        if phase == 'execute' and f.get('gate'):
            r['records'] = {g: self.record('gate', f, g) for g in guards['megistus']}
        if phase == 'execute' and op == 'examiner.independent':
            r['independent_witness'] = self.record('witness', f, actor='examiner-1')
        if phase == 'execute' and op == 'horus.deliver':
            r['recipient_effect'] = self.record('effect', f, actor='recipient-1')
        if op == 'canary.actual':
            r.update(reader=f['scope'][7:], receipt='fixture')
        if op == 'canary.settle':
            r.update(matrix='fixture', clear=True)
        if op == 'reaper.inquire':
            if 'child' in f:
                r.update(owner=f['child']['owner'], finding='gap', grant='fixture',
                         original_revision=f['revision'])
            else:
                r.update(findings=[], no_material_defect=True)
        if op == 'horus.flash':
            r['revision'] = f['revision'] + '.r'
        if op == 'horus.reopen':
            r['readers'] = f['child']['readers']
        if op == 'ada.rejoin':
            r.update(caller_ticket=f['caller']['ticket'], healing_run=f['run'])
        if op == 'horus.run_suite':
            r.update(suite=f['suite']['sha256'], actor='runner-1', cases=[
                dict(id='case-1', result='failed' if f.get('blank') else 'passed')])
        if phase == 'execute' and (op, f.get('scope')) in self.contested:
            r['counterexample'] = 'contested'
        if self.fault:
            self.fault(op, f, r)
        return r

    def born_in_book(self):
        return 'horus.born' in self.host.book['operators']

    # Reading the session.
    def accepted(self, scope):
        return {a for a in self.host.state['accepted'] if a.split('/')[1] == scope}

    def complete_lane(self, scope):
        nodes = [n['address'] for n in self.host.execution['nodes'] if n['scope'] == scope]
        return bool(nodes) and set(nodes) <= set(self.host.state['accepted'])

    def executed(self, scope=None, op=None):
        return [c for c in self.calls if c[2] == 'execute'
                and (scope is None or c[4] == scope) and (op is None or c[1] == op)]

    def attempt(self, **kwargs):
        """Run and return the hold message, or '' when the run completes."""
        try:
            self.host.run(**kwargs)
        except Hold as error:
            return str(error)
        return ''
