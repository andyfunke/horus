"""Horus host bridge. The host executes the bound procedures and owns their evidence."""
import copy
import hashlib
import json
import os
import re
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]

# What a host may set with Run(settings={...}). Nothing here limits how much a run may think, write or
# repair: every stop is read from the run itself.
SETTINGS = dict(
    receipts=True,              # one contract receipt per contract per exchange; records only
    # Code first, run tests: paper gates are advisory, one report judges, only reds cost a model.
    code_first=True,
    # A scope whose specification has rows goes to the mechanical Testgen first. False: the English one alone.
    mechanical=True,
    # The engines that work beside the rail, by name; None for every one in the package. Off with `mechanical`.
    engines=None,
    stall_seconds=None,         # for a host that cannot tell whether its worker is alive: silence that means it is not
    silent_seconds=900,         # silence after which a ticket is marked silent for the reader; stops nothing
    # A worker may hold these tools and no others, under whichever names its host uses.
    shell_tools=('shell', 'Bash'),
    file_tools=('filesystem', 'Read', 'Write', 'Edit'),
    return_tools=('SubagentHandback',),   # the host's own channel for handing a reply back
    # Steps that run something. Every other step gets files only.
    shell_operators=('chiron.install', 'megistus.code', 'megistus.lower_code', 'megistus.trace_wire',
                     'horus.run_suite', 'horus.epoch_qualify', 'horus.wire',
                     'horus.root_join', 'horus.flash', 'horus.deliver', 'horus.reproduce',
                     'examiner.independent'),
)
# Calls held back from a spent allowance so the partial package can still ship.
CLOSING = ('ada.checkpoint', 'horus.partial', 'ada.checkpoint')
# Operators whose actor counts as a producer of the artifact the examiner judges.
PRODUCERS = ('megistus.code', 'horus.flash', 'horus.wire')
# Ada still decides wiring, delivery and settle positions, and anything carrying a fault.
ADA_OPERATORS = ('horus.wire', 'horus.swarm_collect', 'horus.root_join', 'horus.deliver',
                 'horus.partial', 'horus.settle')
# Code first: after the last code write nothing waits on a decision until the final judgment.
AFTER_JUDGMENT = ('horus.root_join', 'horus.deliver', 'horus.partial')
# Positions code first passes by rule, with no dispatch at all.
ADVISORY = ('megistus.up', 'megistus.down', 'megistus.trace_wire', 'megistus.root',
            'ariadne.audit')
# Positions a host does with a script. A frame says so, so no worker is spent on them.
MECHANICAL = ('chiron.install', 'horus.admit', 'horus.port_contract', 'horus.epochs',
              'horus.swarm_dispatch', 'horus.swarm_collect', 'horus.epoch_join',
              'horus.epoch_qualify', 'horus.run_suite', 'horus.settle')
FILES = 'Reply `files`: the absolute path of every file you wrote or changed. They are hashed.'
# Positions that change files: the reply names them in `files`, or the step does not settle.
WRITERS = ('megistus.testgen', 'megistus.root_integration_testgen',
           'megistus.lower_code')
# These name what they changed, which may be nothing.
EDITORS = ('horus.wire', 'horus.flash')
# Four tiers of jobs. An agent takes a job from the queue and does every step of it that makes files:
# the tests of an epoch, its plan and code, the wire of a handoff, or a heal.
TIERS = dict(Testgen='testgen', Build='featuregen', Wiring='wiring', Healing='healing')
OWNED = ('megistus.testgen', 'megistus.root_integration_testgen', 'megistus.lower_plan',
         'megistus.lower_code', 'horus.wire', 'horus.flash', 'oracle.choose', 'oracle.node')
# The sentences come from one single call, and so does each half of a row. It has the tools of the test writer and
# shares its opening.
SEATED_TOOLS = (*OWNED, 'hecate.enumerate', 'hecate.sentences', 'megistus.rules', 'megistus.cases', 'megistus.screens',
                'megistus.answers')
JUDGE_FROM = ('Judge once, from the report and the hash keys. Open a test or a file only for a row '
              'the report leaves in doubt. Do not reread every test.')
FAULTS = ('branch', 'counterexample')
# Context that carries worker results travels by reference.
BY_REFERENCE = ('operand', 'counterexample', 'branch', 'branch_result', 'residuals', 'suites',
                'gate_failures', 'findings', 'offenders', 'attempts', 'ruling', 'survivor')


class Hold(RuntimeError):
    """Keep this occurrence open for evidence or reconciliation."""


class Uncertain(Hold):
    """The effect of a send is unknown: reconcile its ticket before any resend."""


class RateLimit(Exception):
    """Raised by the host on a provider limit. sent=False states that nothing was sent."""

    def __init__(self, retry_after=0, sent=True):
        super().__init__('provider limit')
        self.retry_after, self.sent = retry_after, sent


class Busy(Exception):
    """The host serves one request at a time and could not take this one. Nothing was sent."""


class Fault(Hold):
    """Something built is wrong. The lane hands over the offenders, Healing takes them, and what was
    judged is judged again. An offender is a row of the central report, or one like it: `feature`,
    `test`, `status`, `error` and `offender` {key, epoch, edge}. One no test can show is `seen`."""

    def __init__(self, reason, offenders):
        super().__init__(reason)
        self.offenders = offenders


def named(row):
    return f"{row['feature']}/{row['test']}"


def require(test, reason):
    if not test:
        raise Hold(reason)


# Byte-identical to andyfunke/parallax at bb21150b66adde9da99857d5bbfa6dabb76c70ed.
def _load_parallax():
    path = ROOT / 'scripts' / 'parallax.py'
    source = path.read_bytes()
    require(hashlib.sha256(source).hexdigest() ==
            'd8fe8abfec5ff7ff7781c3f64a15a80677dd2d308bcd9b294d44ffcc26115c4f',
            'Parallax source differs from the host pin')
    scope = {'__name__': 'horus_parallax'}
    exec(compile(source, str(path), 'exec'), scope)
    return SimpleNamespace(**scope)


PARALLAX = _load_parallax()


def _load_receipts():
    return SimpleNamespace(**module(ROOT / 'scripts' / 'receipts.py'))


def _load_archimedes():
    # andyfunke/archimedes f93c20009e78e2adc157d9d31f9cc9bd6f954840
    path = ROOT / 'scripts' / 'archimedes.py'
    source = path.read_bytes()
    require(hashlib.sha256(source).hexdigest() ==
            '2cbaa4361a8ec5b7ef45353c1a59695d5ff042b6fa4ea9ddfd0cbd2435e77ac3',
            'Archimedes source differs from the host pin')
    scope = {'__name__': 'horus_archimedes'}
    exec(compile(source, str(path), 'exec'), scope)
    return SimpleNamespace(**scope)


ARCHIMEDES = _load_archimedes()

# Byte-identical release adapter from andyfunke/false-battery.
BATTERY_VERSION = 'ebd4517d3a52f4e4c5e541ab685dbad9e8211f58'


def _load_battery():
    path = ROOT/'scripts'/'false_battery.py'
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == '1c580f54a5d7c8cfed2748713b44a15b69c4aa55a0086a8691972077f51c60f5',
            'changed false-battery adapter')
    scope = {'__name__':'horus_false_battery'}
    exec(compile(raw, str(path), 'exec'), scope)
    return SimpleNamespace(**scope)


FALSE_BATTERY = _load_battery()
TEST_WRITERS = ('megistus.testgen', 'megistus.root_integration_testgen')
BORN = 'horus.born'           # Horus reads two booleans here itself; nothing is dispatched


def coverage(english, marks, writer, ticket, revision, digest):
    """Tie every admitted test to its one sentence, and confirm whether the list is complete.

    A sentence with no admitted test stays in `tests` with nothing under it, so the release check
    refuses the scope until it is closed."""
    sentences = english['sentences']
    good = [dict(m, test=name) for name, m in marks.items() if m['born_red'] and not m['born_green']]
    decoded = ARCHIMEDES.decoder(good, lambda m: (m['test'], m['sha']),
                                 lambda m: sentences[m['sentence']]['case'])
    observed = {case: [] for case in english['cases']}
    for (name, _), case in decoded.items():
        observed[case].append(name)
    epoch = PARALLAX.Epoch(ticket, revision, {case: (None, BORN) for case in observed})
    # These tickets record local verification work only. No remote read is inferred.
    for case in observed:
        epoch.observe(ticket, revision, case, BORN, 'send')
    epoch.seal()
    for case, tests in observed.items():
        args = ticket, revision, case, BORN
        epoch.observe(*args, 'start')
        epoch.observe(*args, 'finish', passed=bool(tests), evidence=digest)
        epoch.observe(*args, 'ack')
    return dict(inventory={k: english[k] for k in ('scope', 'source', 'cases', 'cuts')},
                tests=observed, writers={m['test']: writer for m in good}, report=digest,
                parallax=epoch.report(), events=epoch.events)


class _Tunnel:
    """One execute ticket. Worker deltas are advisory. The host owns observation."""
    def __init__(self, policy, frame):
        ticket, revision = frame['ticket'], frame['revision']
        try:
            rules, initial, plan, self.read = policy(ticket, revision)
            self.circuit = PARALLAX.Circuit(rules, initial)
            self.epoch = PARALLAX.Epoch(ticket, revision, plan)
            require(callable(self.read), 'missing Parallax observer')
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            raise Hold('invalid Parallax binding') from error

    def check(self):
        try:
            self.journal = dict(plan=dict(self.epoch._plan), events=[])
            for event in self.read():
                self.journal['events'].append(copy.deepcopy(event))
                if event == 'seal':
                    self.epoch.seal()
                elif event == 'invalidate':
                    self.epoch.invalidate()
                else:
                    self.epoch.observe(**event)
        except (TypeError, KeyError, ValueError) as error:
            raise Hold('conflicting Parallax evidence') from error
        report = self.epoch.report()
        require(report['ascend'], 'Parallax hold: ' + repr(report['facts']))


def timeless(value):
    """Drop ticket ids and times so a retried effect compares by substance."""
    if isinstance(value, dict):
        return {k: timeless(v) for k, v in value.items()
                if k not in ('ticket', 'caller_ticket', 'time', 'timestamp')}
    if isinstance(value, list):
        return [timeless(v) for v in value]
    return value


def load(path):
    return json.loads(path.read_bytes())


NO_ENUMERATION = ('Do not call Triple Hecate or expand a set of cases or causes, even where your '
                  'procedure says to. Work only on what this step names.')


READ_ONLY = ('Report only. Change no file. A gate that edits what it judges is refused. Reply '
             'notes: what failed, naming the test, file and line, for each judgment that is not PASS; '
             'and spec_gaps: [{judgment, note}] where only the specification can settle it.')
# Books a session may have started on and resume here: the compiled order is the same. None is
# listed: a session from before the English-suite Testgen has other positions and starts afresh.
SAME_ORDER_BOOKS = ()


def installed(directory):
    """Use only pinned bytes. Chiron packages rename SKILL.md to PROCEDURE.md."""
    entries = {}
    for name, module in load(ROOT / 'pin-lock.json')['skills'].items():
        for relative, item in module['files'].items():
            path = Path(directory) / name / relative
            if relative == 'SKILL.md':
                if not path.exists():
                    path = path.with_name('PROCEDURE.md')
                entries[name] = str(path)
            require(hashlib.sha256(path.read_bytes()).hexdigest() == item['sha256'],
                    'changed procedure: ' + str(path))
    return entries


def module(path):
    scope = {'__file__': str(path), '__name__': 'horus_bound_operator'}
    exec(compile(path.read_bytes(), str(path), 'exec'), scope)
    return scope


RECEIPTS = _load_receipts()
SCHEDULER = SimpleNamespace(**module(ROOT / 'scripts' / 'scheduler.py'))
TWO = SimpleNamespace(**module(ROOT / 'scripts' / 'two_testgens.py'))
ENGINES = SimpleNamespace(**module(ROOT / 'scripts' / 'engines.py'))


def receipting(host, step, *args):
    """Every receipt call goes through here: it records, and never raises into the run."""
    ledger = getattr(host, 'receipts', None)
    if ledger is None:
        return None
    try:
        return step(ledger, *args)
    except Exception as error:
        ledger.complain(error)
        return None


class Run(TWO.TwoTestgens, ENGINES.Engines):
    need = staticmethod(require)
    RateLimit = RateLimit
    Busy = Busy

    def __init__(self, directory, manifest, workspace, act, *, resume=False, reconcile=None,
                 settings=None, binding=None, record=None, tools=None, snapshot=None,
                 auditor=None, standing_rules=None):
        self.entries = installed(directory)
        # Compile the very bytes checked against the Lovelace pin.
        spell = 'scripts/parallax.py'
        pin = load(ROOT/'pin-lock.json')['skills']['lovelace']['files'][spell]
        source = Path(directory)/'lovelace'/spell
        raw = source.read_bytes()
        require(hashlib.sha256(raw).hexdigest() == pin['sha256'], 'changed Parallax')
        namespace = {'__name__': 'ada_parallax'}
        exec(compile(raw, str(source), 'exec'), namespace)
        require(raw == (ROOT/'scripts/parallax.py').read_bytes(), 'Parallax version mismatch')
        self.parallax = namespace['runner_review']
        self.ada_receipt = namespace['decision_receipt']
        self.entries['horus'] = str(ROOT / ('SKILL.md' if (ROOT/'SKILL.md').exists() else 'PROCEDURE.md'))
        root = self.root = Path(directory)
        self.compile = module(root/'legis/scripts/legis.py')['compile_rail']
        self.book = load(root/'legis/references/Legis.json')
        self.guards = self.book['guards']
        self.manifest = copy.deepcopy(manifest)
        self.execution = self.compile(self.manifest)
        # Never inherit accepted delivery positions from a pre-gate session.
        self.execution['identity']['false_battery'] = BATTERY_VERSION
        self.act = act
        # One read-only worker for Ariadne: auditor(packet) -> reply. Binding it has Horus call
        # her on a stall; a ruling handed to audit_ruling applies either way.
        self.auditor = auditor
        self.auditing = root/'ariadne/PROCEDURE.md'
        self.reconcile = reconcile
        self.binding = binding or {}
        self.record = record
        self.tools = tools
        self.snapshot = snapshot      # host callable: a digest of the files a gate judges
        self.settings = dict(SETTINGS, **(settings or {}))
        self.local = threading.local()
        self.code_first = bool(self.settings['code_first'])
        if self.code_first:
            self.judge_before_examiner()
        # Concurrency halves on a provider limit and recovers one slot per clean window.
        self.capacity = self.limit = 1
        self.busy = self.clean = self.waiting = 0
        self.limited = False          # a provider limit changes how the swarm grows back
        self.calls_in_flight = []     # stall clocks, to tell a queued worker from a silent one
        self.parallel = False         # two workers have been seen producing at once
        self.landing = threading.Lock()     # heals are tried one at a time
        self.queue, self.reading = None, threading.Lock()
        self.alone, self.probe_after = False, 0   # dropped to one mid-run; when to try two again
        self.slots = threading.Condition()
        self.lock = threading.RLock()
        self.directory = Path(workspace)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory/'run.json'
        self.store = self.directory/'refs'
        self.store.mkdir(exist_ok=True)
        self.scripts = root/'legis/scripts'
        self.keys = module(self.scripts/'keys.py')
        self.standing_rules = self.load_standing_rules(standing_rules)
        self.receipts = None
        if self.settings['receipts']:
            contracts = root/'legis/references/contracts.json'
            self.receipts = RECEIPTS.Ledger(
                self.directory/'receipts',
                RECEIPTS.Book(contracts, self.keys['supergit']()), self.note)
        # Keyed spec and doctrine pieces. A worker is handed its own pieces and no whole file.
        self.slicer = module(root/'legis/scripts/slices.py')
        # Genesis filled the AST before the run: a node for every piece, epoch and handoff.
        self.nodes = self.slicer['Store'](self.directory/'ast')
        self.genesis = self.slicer['genesis'](self.directory/'ast')
        self.packets = {}
        if self.genesis:
            self.namespace = self.nodes.hashing.position(self.genesis)['namespace']
            for name in ['ROOT', *self.manifest['cards'],
                         *(f"{e['from']}:{e['to']}" for e in self.manifest['crossings'])]:
                self.packets[name] = self.slicer['packet'](self.nodes, name, self.genesis)
        else:
            self.namespace = 'sg'
        if resume:
            require(self.path.exists() and self.path.stat().st_size, 'no session to resume')
            self.state = load(self.path)
            saved, now = self.state['identity'], self.execution['identity']
            if saved.get('book') in SAME_ORDER_BOOKS:
                saved = dict(saved, book=now['book'])
            require(saved == now, 'changed session identity')
            self.state['identity'] = now
        else:
            try:
                self.path.touch(exist_ok=False)
            except FileExistsError:
                raise Hold('existing session: reconcile before restarting') from None
            self.state = dict(identity=self.execution['identity'], active={}, accepted={},
                              attempts={}, jobs={}, history=[], deferred={},
                              saved={}, partial=None, complete=False,
                              spend=dict(calls=0, tokens=0), ledger=[],
                              retry={}, producers=[], frozen={}, suites={}, findings={},
                              gate_failures=[], case_lists={}, cut={}, second_pass=[], agents={},
                              seats=0, changes=[],
                              healing=dict(tried=[], attempts={}, ruled=[], held={}))
            self.save()
        self.state.setdefault('advisories', [])
        self.state.setdefault('ast', {})
        self.state.setdefault('owned', {})     # path -> who last wrote it, and the bytes it left
        if self.genesis:
            self.state['ast']['spec'] = self.genesis
        elif 'spec' not in self.state['ast']:
            self.state['ast']['spec'] = self.node_put(dict(
                op='spec', step='spec', to=None, scope=None, status='settled',
                out=[self.value_key('spec', None, 'manifest', self.manifest)],
                **{'in': [], 'from': []}))
        if resume:
            self.reopen_changed()
        self.state['slices'] = {name: ref for name, (ref, _) in self.packets.items()}
        self.save()
        if not resume:
            receipting(self, self._receipt_start)

    # Contract receipts. These methods only read the run; receipts.py writes.

    def _receipt_start(self, ledger):
        where = RECEIPTS.occurrence(dict(revision=self.manifest['authority'],
                                         run=self.manifest['execution']))
        for name, patron, names in (
                ('chiron', 'chiron-constellation', ['R.run', 'IN.pins', 'chiron.guards']),
                ('legis', 'legis', ['R.run', 'IN.pins'])):
            x = ledger.open('start/' + name, names, where, patron, mode='library')
            ledger.judge(x, 'R.run', 'PASS')
            ledger.judge(x, 'IN.pins', 'PASS')
            ledger.close(x)

    def _receipt_open(self, ledger, actor, op, frame, phase, rules):
        eid = f"{frame['ticket']}/{phase}"
        x = ledger.open(eid, ledger.book.names(op, frame, phase, rules),
                        RECEIPTS.occurrence(frame, phase), actor,
                        mode='script' if frame.get('mechanical') else 'worker',
                        key=(frame['ticket'], phase))
        x.spec_line = (frame.get('slice') or {}).get('key')
        step = f"{frame.get('run')}/{frame.get('address')}#{frame.get('attempt', 0)}"
        x.node = lambda: self.state.get('ast', {}).get(step)
        return x

    def _receipt_rule(self, ledger, eid, names, frame, phase, patron, ticket=None):
        where = RECEIPTS.occurrence(dict(frame, ticket=ticket), phase)
        x = ledger.open(eid, names, where, patron, mode='rule',
                        key=(ticket or eid, phase))
        step = f"{frame.get('run')}/{frame.get('address')}#{frame.get('attempt', 0)}"
        x.node = lambda: self.state.get('ast', {}).get(step)
        return x

    def _receipt_refs(self, ledger, x, name, value):
        if x is not None:
            clean = {k: v for k, v in value.items() if not callable(v)} \
                if isinstance(value, dict) else value
            x.refs[name] = self.put('receipt.' + name, clean)['sha256']

    # The AST: one node per step that transforms something, keyed through Supergit and held in
    # Legis's store. History is read by walking these hashes; nothing else repeats them.

    def scope_key(self, scope):
        """The node a lane works under: an epoch, a handoff, or a gate that belongs to neither."""
        kind, _, name = (scope or 'ROOT').partition(':')
        place, top = self.nodes.place, self.nodes.top(self.namespace)
        if kind == 'edge':
            return place(top, 'handoff', name)
        if kind == 'ROOT' or name or kind in self.manifest['cards']:
            return place(top, 'epoch', name or kind)
        return place(top, 'gate', kind)

    def step_key(self, step, scope):
        """RUN/JOB/SCOPE/POSITION[/TEST]#ATTEMPT[/EDIT], read into its place under the scope."""
        if step == 'spec':
            return self.nodes.top(self.namespace)
        body, _, attempt = step.rpartition('#')
        attempt, _, edit = attempt.partition('/')
        run, job, _, position, *test = body.split('/', 4)
        place = self.nodes.place
        key = place(self.scope_key(scope), 'step', f'{run}/{job}/{position}')
        if test:
            key = place(key, 'test', test[0])
        key = place(key, 'attempt', attempt)
        return place(key, 'edit', edit) if edit else key

    def value_key(self, step, scope, name, value):
        """A value under the attempt that returned it; the manifest stands as a piece at the top."""
        raw = json.dumps(value, sort_keys=True, default=str).encode()
        kind = 'piece' if step == 'spec' else 'value'
        return self.nodes.place(self.step_key(step, scope), kind, name) + '@' + \
            hashlib.sha256(raw).hexdigest()

    def file_key(self, path, sha, scope):
        """A file stands under the scope that first wrote it, whoever writes it later."""
        with self.lock:
            key = self.state.setdefault('files', {}).get(path)
            if not key:
                key = self.state['files'][path] = self.nodes.place(
                    self.scope_key(scope), 'file', path)
        return key + '@' + (sha or '0' * 64)

    def node_put(self, node):
        try:
            return self.nodes.put(self.step_key(node['step'], node['scope']),
                                  json.dumps(dict(node, sg='node'), sort_keys=True))
        except (OSError, ValueError, LookupError) as error:
            raise Hold(f"cannot record {node['step']}: {error}") from None

    @staticmethod
    def file_sha(path):
        try:
            return hashlib.sha256(Path(path).read_bytes()).hexdigest()
        except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
            return None

    def named_files(self, op, result):
        """path -> sha of the files a reply says it wrote, hashed here."""
        files = result.get('files')
        if op in WRITERS or op in EDITORS:
            require(isinstance(files, list) and (files or op in EDITORS or result.get('overflow')),
                    f'{op}: the reply names no files, so its output cannot be recorded')
        if not isinstance(files, (list, dict)):
            return {}
        found = {}
        for path in files:
            require(isinstance(path, str) and os.path.isabs(path), f'{op}: not a file path: {path}')
            found[path] = self.file_sha(path)
            require(found[path], f'{op}: cannot record missing file {path}')
        return found

    def parents(self, run, steps):
        latest = {}
        for key, ref in self.state['ast'].items():
            step, _, attempt = key.rpartition('#')
            if not attempt.isdigit():
                continue
            if step and (step not in latest or int(attempt) > latest[step][0]):
                latest[step] = (int(attempt), key, ref)
        latest = {step: found[1:] for step, found in latest.items()}
        found = []
        for address in steps:
            match = None
            for root in (run, self.manifest['execution']):
                wanted = root + '/' + address
                within = sorted(k for k in latest if k.startswith(wanted + '/'))
                match = latest.get(wanted) or (latest[within[-1]] if within else None)
                if match:
                    break
            key, ref = match or (run + '/' + address, None)
            found.append(dict(step=key, node=ref))
        return found or [dict(step='spec', node=self.state['ast']['spec'])]

    def record_step(self, frame, result, status='settled', edits=(), judged=None):
        """One node for a step that settled or failed. Raises Hold when it cannot be recorded."""
        step = f"{frame['run']}/{frame['address']}#{frame.get('attempt', 0)}"
        steps = list(frame.get('requires') or ())
        steps += [a for a in frame.get('admitted_inputs') or {} if a not in steps]
        slices = [frame['slice']['key']] if frame.get('slice') else []
        ledger = getattr(self, 'receipts', None)
        x = ledger and ledger.of(frame.get('exchange') or frame.get('ticket'), 'execute')
        try:
            self._record_node(frame, result, status, edits, judged, step, steps, slices)
        except Hold as error:
            receipting(self, lambda ledger: ledger.nested(x, 'key', [
                ('R.run', 'PASS', None, None), ('supergit.keyed', 'FAIL', str(error), None)],
                'supergit', 'library'))
            raise
        receipting(self, lambda ledger: ledger.nested(x, 'key', [
            ('R.run', 'PASS', None, None), ('supergit.keyed', 'PASS', None, None)],
            'supergit', 'library'))

    def _record_node(self, frame, result, status, edits, judged, step, steps, slices):
        with self.lock:
            node = dict(op=frame['operator'], step=step, to=frame.get('recipient'),
                        scope=frame.get('scope'), status=status, **{'from': self.parents(
                            frame['run'], steps)})
            inputs = list(slices) + list(frame.get('standing_rules_keys') or ())
            outputs, paths, tampered = [], {}, []
            if 'value' in result:
                outputs.append(self.value_key(step, frame.get('scope'), 'reply', result['value']))
            held = self.state.get('born', {}).get(frame.get('scope')) or {}
            if frame['operator'] == BORN and held.get('ticket') == frame['ticket']:
                outputs.append(self.value_key(step, frame.get('scope'), 'archimedes',
                                              held['archimedes']))
            if judged:
                before, after = judged
                for path in sorted(before):
                    name = self.file_key(path, before[path], frame.get('scope'))
                    inputs.append(name)
                    outputs.append(self.file_key(path, after.get(path), frame.get('scope')))
                    paths[name.split('@')[0]] = path
                    owner = self.state['owned'].get(path, {})
                    if after.get(path) != before[path] or owner.get('sha') != before[path]:
                        tampered.append(dict(key=name.split('@')[0], path=path,
                                             owner_step=owner.get('step')))
                node['tampered'] = tampered
            written = {} if judged or status == 'failed' and not result.get('files') else \
                self.named_files(frame['operator'], result)
            for path, sha in list(written.items()):
                old = self.state['owned'].get(path)
                if old and (old.get('testgen') or old.get('engine')) and not frame.get('tool'):     # not an agent's to change
                    if sha != old['sha']:
                        Path(path).write_bytes((self.store/old['sha']).read_bytes())
                        self.note(('a mechanical test file' if old.get('testgen') else 'a file an engine wrote') + ' was changed, put back: ' + path)
                    del written[path]
                    continue
                if old:
                    inputs.append(self.file_key(path, old['sha'], frame.get('scope')))
                    if not any(p['step'] == old['step'] for p in node['from']) \
                            and old['step'] != step:
                        node['from'].append(dict(step=old['step'], node=self.state['ast'].get(
                            old['step'])))
                name = self.file_key(path, sha, frame.get('scope'))
                outputs.append(name)
                paths[name.split('@')[0]] = path
            node.update({'in': inputs}, out=outputs, paths=paths)
            ref = self.node_put(node)
            self.state['ast'][step] = ref
            olds = {path: self.state['owned'].get(path) for path in written}
            for path, sha in written.items():
                self.state['owned'][path] = dict(sha=sha, step=step, scope=frame.get('scope'),
                                                 operator=frame['operator'])
                if frame.get('tool') == 'mechanical':
                    self.state['owned'][path]['testgen'] = frame['tool']
                elif (old := olds.get(path) or {}).get('engine'):            # a repair by an engine keeps the owner
                    self.state['owned'][path]['engine'] = old['engine']
            self.save()

    def record_refusal(self, frame, result):
        """A step whose own check refused it. Failing to record it never hides the refusal."""
        try:
            self.record_step(frame, result, status='failed', judged=frame.get('judged_files'))
        except Exception as error:
            self.note(f"not recorded: {frame['address']}: {type(error).__name__}: {error}")

    def record_report(self, frame, body):
        """The files the report ran and nobody had recorded yet."""
        step = f"{frame['run']}/{frame['address']}#{frame.get('attempt', 0)}"
        with self.lock:
            for path in body.get('files') or []:
                if path not in self.state['owned'] and self.file_sha(path):
                    self.state['owned'][path] = dict(sha=self.file_sha(path), step=step,
                                                     scope='ROOT')
            self.save()

    def judged_files(self, frame):
        """The recorded files a gate judges, hashed now. The final gate judges them all."""
        scope, every = frame.get('scope', ''), frame.get('gate') == 'root'
        kind, _, name = scope.partition(':')
        scopes = {scope}
        if kind == 'edge':
            edge = next(e for e in self.manifest['crossings'] if e['id'] == name)
            scopes |= {'card:' + edge['from'], 'card:' + edge['to']}
        with self.lock:
            paths = [p for p, o in self.state['owned'].items() if every or o['scope'] in scopes]
        return {p: self.file_sha(p) for p in paths}

    def judge_before_examiner(self):
        """Code first: the final judgment comes first, so nothing sits between it and the code.
        Addresses are unchanged, so a running session keeps what it accepted."""
        nodes = self.execution['nodes']
        lane = [n for n in nodes if n['job'] == 'Examination' and n['scope'] == 'ROOT']
        order = [n for n in lane if n['operator'] != 'examiner.independent']
        final = next(i for i, n in enumerate(order) if n.get('gate') == 'root')
        order[final + 1:final + 1] = [n for n in lane if n not in order]
        requires = lane[0]['requires']
        for n in order:
            n['requires'], requires = requires, [n['address']]
        start = nodes.index(lane[0])
        nodes[start:start + len(lane)] = order

    def by_rule(self, node, context):
        """Code first: this position is passed without a worker."""
        if not self.code_first or node['job'] not in self.execution['after'] \
                or 'branch' in context:
            return False
        if node.get('gate'):
            return node['gate'] != 'root'
        if node['operator'] == 'horus.run_suite':
            return node['scope'] != 'ROOT'        # every suite runs once, in the central report
        return node['operator'] in ADVISORY

    def pass_by_rule(self, node, run, revision, outputs):
        first = outputs.get(node.get('restart')) or self.state['accepted'].get(node.get('restart'))
        value = first['value'] if node.get('gate') and first else node['address']
        return dict(by_rule='code first', evidence='rule: code first', current=True,
                    output=node['output'], value=value, revision=revision, **self.engine_wrote(node))

    def report_body(self, result):
        reference = result.get('report')
        row = self.record(reference) if self.record and isinstance(reference, str) else None
        require(isinstance(row, dict) and isinstance(row.get('bytes'), bytes)
                and hashlib.sha256(row['bytes']).hexdigest() == row.get('sha256'),
                'unresolved report record')
        body = json.loads(row['bytes'])
        require(isinstance(body.get('rows'), list) and body['rows'], 'the report lists no test')
        return body

    def judge_report(self, frame, result):
        """The central report: every feature and crossing listed, and every row green."""
        body = self.report_body(result)
        rows = body['rows']
        with self.lock:
            self.state['audit_report'] = body          # a red one too: Ariadne reads it
            # Raised whether or not the report is green; the session keeps them for the owner.
            self.state['faults'] = body.get('faults') or []
            self.save()
        self.record_report(frame, body)
        tested = {r['feature'] for r in rows if r['test'] != 'wiring'}
        wired = {r['feature'] for r in rows if r['test'] == 'wiring'}
        missing = sorted(set(self.manifest['cards'] + ['ROOT']) - tested) + sorted(
            {f"{e['from']}-{e['to']}" for e in self.manifest['crossings']} - wired)
        require(not missing, 'the report leaves out: ' + ', '.join(missing))
        require(result.get('actor') and result['actor'] not in self.state['producers'],
                'the report was not run by an independent runner')
        bad = [r for r in rows if r['status'] != 'green'] + [
            dict(feature=found['owner'], test='finding ' + name, status='seen', error=found['said'],
                 offender=dict(key=None, epoch=found['owner'], edge=None))
            for name, found in self.state['findings'].items() if found['status'] == 'open']
        if bad:
            raise Fault(f'central report: {len(bad)} rows not green: ' + '; '.join(
                f"{r['feature']} {r['test']} {r['status']}" for r in bad[:8]), bad)
        with self.lock:
            self.state['report'] = self.put('report', body)

    def text(self, text):
        """Store exact text for a worker to read; returns the file's path."""
        raw = text.encode()
        path = self.store/hashlib.sha256(raw).hexdigest()
        with self.lock:
            if not path.exists():
                path.write_bytes(raw)
        return str(path)

    def slice_of(self, scope):
        """The name of the node that holds this scope's slice."""
        kind, _, name = scope.partition(':')
        if kind == 'edge':
            edge = next(e for e in self.manifest['crossings'] if e['id'] == name)
            return f"{edge['from']}:{edge['to']}"
        return name if kind in ('card', 'owner', 'reader') else 'ROOT'

    def slice_for(self, scope):
        """The node's key, its text in one file, and the key of every rule and row in it."""
        reference, pieces = self.packets[self.slice_of(scope)]
        return dict(key=reference, path=self.text(self.slicer['joined'](pieces)),
                    lines=[[p['name'], p['key']] for p in pieces
                           if p['kind'] in ('rule', 'row') and p['name']])

    def reopen_changed(self):
        """After a specification edit, only lanes whose own node changed run again."""
        before = self.state.get('slices', {})
        changed = {n for n, (ref, _) in self.packets.items() if n in before and before[n] != ref}
        if not changed:
            return
        scopes = {'card:' + n for n in changed} | {'ROOT'} | {
            'edge:' + e['id'] for e in self.manifest['crossings']
            if changed & {e['from'], e['to'], f"{e['from']}:{e['to']}"}}
        lanes = {a.rsplit('/', 1)[0] for a in self.state['accepted']} | set(self.state['deferred'])
        stale = [k for k in lanes if k.split('/', 1)[-1] in scopes]
        for key in stale + list({k.split('/')[0] + '/CUT' for k in stale}):
            self.discard(key)
            self.state['jobs'].pop(key.split('/')[0], None)
            self.state['deferred'].pop(key, None)
        self.state.update(partial=None, complete=False,
                          healing=dict(tried=[], attempts={}, ruled=[], held={}))

    def save(self):
        tmp = self.path.with_suffix('.tmp')
        tmp.write_text(json.dumps(self.state, sort_keys=True))
        os.replace(tmp, self.path)

    def put(self, address, value):
        """Keep a value in the session and return the reference that stands for it."""
        raw = json.dumps(value, sort_keys=True).encode()
        digest = hashlib.sha256(raw).hexdigest()
        path = self.store/digest
        with self.lock:
            if not path.exists():
                path.with_suffix('.tmp').write_bytes(raw)
                os.replace(path.with_suffix('.tmp'), path)
        return dict(address=address, sha256=digest)

    def read(self, reference):
        """Host callable: resolve one reference, verifying its bytes."""
        raw = (self.store/reference['sha256']).read_bytes()
        require(hashlib.sha256(raw).hexdigest() == reference['sha256'], 'changed reference')
        return json.loads(raw)

    def entry(self, scope):
        """This lane's own entry; only whole-population positions get the manifest."""
        kind, _, name = scope.partition(':')
        crossings = self.manifest['crossings']
        if kind in ('card', 'owner', 'reader'):
            return dict(card=name, crossings=[e for e in crossings if name in (e['from'], e['to'])])
        if kind == 'edge':
            return dict(crossing=next(e for e in crossings if e['id'] == name))
        return dict(population=self.put('manifest', self.manifest))

    def bundle(self, addresses):
        """One reference per lane, each listing that lane's result references."""
        grouped = {}
        for a in addresses:
            grouped.setdefault(a.rsplit('/', 1)[0], {})[a] = self.put(a, self.state['accepted'][a])
        return {lane: self.put(lane, refs) for lane, refs in grouped.items()}

    @property
    def complete(self):
        return self.state['complete']

    def maximum(self, op):
        row = self.binding.get(op, {})
        if type(row.get('input')) is int and type(row.get('output')) is int:
            return row['input'] + row['output']
        return None

    def reserve(self, actor, op, frame, phase):
        """One ledger row per invocation; reserve its declared maximum before it runs."""
        ledger, spend = self.state['ledger'], self.state['spend']
        for row in ledger:
            if (row['ticket'], row['phase']) == (frame['ticket'], phase):
                return row
        allowance, amount = self.manifest.get('allowance'), 0
        if allowance:
            amount = self.maximum(op)
            require(amount is not None, 'no declared maximum for ' + op)
            closing = () if getattr(self.local, 'closing', False) else CLOSING
            require(spend['calls'] + 1 + len(closing) <= allowance['calls']
                    and spend['tokens'] + amount + sum(self.maximum(o) or 0 for o in closing)
                    <= allowance['tokens'], 'allowance spent')
        row = dict(ticket=frame['ticket'], operator=op, actor=actor, phase=phase,
                   reserved=amount, usage='unknown', charged=amount)
        ledger.append(row)
        spend['calls'] += 1
        spend['tokens'] += amount
        return row

    def settle_usage(self, row, reply):
        """Release what was not used. An unknown usage keeps the full reservation."""
        usage = reply.get('usage') if isinstance(reply, dict) else None
        if isinstance(usage, dict) and all(type(usage.get(k)) is int and usage[k] >= 0
                                           for k in ('input', 'output')):
            with self.lock:
                used = usage['input'] + usage['output']
                self.state['spend']['tokens'] += used - row['charged']
                row.update(usage={k: usage[k] for k in ('input', 'output')}, charged=used)

    # Every step that makes files is done by an agent the queue gives. It has not touched the epoch
    # before in another job, so nobody checks their own work. It keeps the job until the lane's last
    # such step, and starts the next one with a clean context.

    @staticmethod
    def owned(node):
        return node.get('job') in TIERS and node['operator'] in OWNED

    def touched(self, scope):
        """The epochs a scope is about, and the folder it writes in."""
        kind, _, name = scope.partition(':')
        if kind == 'edge':
            edge = next(e for e in self.manifest['crossings'] if e['id'] == name)
            return {edge['from'], edge['to']}, {edge['to']}
        return ({name}, {name}) if kind == 'card' else (set(self.manifest['cards']), {'ROOT'})

    def fill_queue(self):
        """Every job the compiled rail holds, with what it waits for."""
        rule, cards = self.book['swarm'], self.manifest['cards']
        self.queue = SCHEDULER.Queue(SCHEDULER.size(len(cards), rule, self.capacity), rule,
                                     first=self.state['seats'])
        lanes = {}
        for n in self.execution['nodes']:
            if self.owned(n):
                lanes.setdefault((n['job'], n['scope']), []).append(n)
        chain = self.execution['follows']
        for (job, scope), nodes in lanes.items():
            nodes_, writes = self.touched(scope)
            needs = [f"{TIERS[chain[job]]}/{'card:' + c if scope != 'ROOT' else scope}"
                     for c in nodes_] if job in chain else []
            self.queue.add(f'{TIERS[job]}/{scope}', nodes_, needs,
                           writes if job != 'Testgen' else ())
            if self.done(nodes):
                self.queue.finish(f'{TIERS[job]}/{scope}')

    def sit(self, node, job=None):
        """The agent for this step: the one this lane holds, or the one the queue gives now."""
        tier = TIERS[node['job']]
        job = job or f"{tier}/{node['scope']}"
        held = getattr(self.local, 'seat', None)
        if held is None:
            seat = self.queue.wait(job)
            held = self.local.seat = dict(id=seat, job=job, turn=0)
            with self.lock:
                self.state['seats'] = max(self.state['seats'], int(seat.rpartition('-')[2]))
        held['turn'] += 1
        return dict(id=held['id'], tier=tier, epoch=node['scope'], job=job, turn=held['turn'],
                    fresh=held['turn'] == 1, effort=self.book['swarm']['effort'][tier])

    def stand(self, done=True):
        """The agent is free for another job. One whose job is not done never gets it back."""
        held, self.local.seat = getattr(self.local, 'seat', None), None
        if held:
            self.queue.give(held['job'], held['id'], done)

    def same_agent(self, frame, reply, row):
        """The host ran this step with the agent it was given; one whose process died started anew."""
        agent, name = frame['agent'], reply.get('agent')
        require(name == agent['id'], f"{frame['address']} was given to {agent['id']}, and the host says "
                f"{name or 'nobody'} did it")
        why = reply.get('agent_lost')
        if why:
            self.queue.lose(name, str(why))
            self.note(f"{agent['job']}: {name} started again: {why}"[:300])
        with self.lock:
            taken = self.state['agents'].setdefault(agent['job'], [])
            if name not in taken:
                taken.append(name)
            row.update({k: agent[k] for k in ('tier', 'epoch', 'job')}, agent=name)
            self.save()

    def unfinished(self, address, pieces):
        """After a cut: whether a fresh agent takes the rest. Yes the first time, and then while each
        one leaves more finished pieces than the last."""
        with self.lock:
            before = self.state['cut'].get(address)
            self.state['cut'][address] = pieces
            self.save()
        return before is None or pieces > before

    def permit(self, actor, op):
        """Refuse, before dispatch, a worker holding any tool its step does not allow.

        Shell and files is the whole allow-list. A binding can narrow it, never widen it.
        A host that does not report the worker's tools is refused.
        """
        held = self.tools(actor, op) if self.tools else None
        require(isinstance(held, (list, tuple, set, frozenset)), 'tools not reported for ' + op)
        allowed = set(self.settings['file_tools'])
        # An agent keeps one set of tools from its first step to its last.
        if op in self.settings['shell_operators'] or op in SEATED_TOOLS:
            allowed |= set(self.settings['shell_tools'])
        declared = self.binding.get(op, {}).get('tools')
        if declared is not None:
            allowed &= set(declared)
        extra = sorted(set(held) - allowed - set(self.settings['return_tools']))
        require(not extra, f'worker for {op} has tools that are not allowed: ' + ', '.join(extra))

    @staticmethod
    def window(tool, stall, deadline, default):
        """Seconds a worker may go without activity: in a tool run the declared deadline,
        otherwise the stall limit; the fallback where the one that applies is not set."""
        return (deadline or default) if tool else (stall or deadline or default)

    @classmethod
    def queued_behind(cls, ahead, now, stall, default):
        """Whether a call that has said nothing may still be queued: something ahead of it
        is at work, has not returned and is not silent. Where tokens cannot be observed,
        none is."""
        return stall is not None and any(
            o['first'] is not None and o['end'] is None and now - (o['last'] if o['tool'] is None else o['tool'])
            <= cls.window(o['tool'] is not None, stall, o['deadline'], default) for o in ahead)

    def release_subject(self, request):
        """Bind the actual release occurrence and replay every current TestGen join."""
        require(not self.open_findings(), 'unqualified release')
        require(not self.state['deferred'], 'unresolved release lanes')
        names = list(self.manifest['cards']) + ['ROOT']
        require(set(self.state['frozen']) == set(names), 'missing frozen TestGen scope')
        proofs = {}
        for name in names:
            scope = 'ROOT' if name == 'ROOT' else 'card:' + name
            self.testgen_current(scope)
            mark = self.state['born'][scope]
            require(not mark['open'], f"open sentences in {scope}: {', '.join(mark['open'])}")
            proof = self.read(mark['archimedes'])
            FALSE_BATTERY.check_scope(scope, proof, mark['ticket'], mark['revision'])
            proofs[scope] = mark['archimedes']
        if self.code_first:
            require(self.state.get('report'), 'missing central TestGen report')
            self.read(self.state['report'])
        else:
            require('ROOT' in self.state['suites'], 'missing root suite')
        for ref in self.state['suites'].values():
            self.read(ref)
        owned = self.judged_files({'gate':'root'})
        require(owned and all(sha == self.state['owned'][path]['sha'] for path, sha in owned.items()),
                'changed release files')
        for ref in request['inputs'].values():
            self.read(ref)
        subject = dict(ticket=request['ticket'], revision=request['revision'],
                       operator=request['operator'], address=request['address'],
                       identity=self.execution['identity'], manifest=self.manifest,
                       inputs=request['inputs'], proofs=proofs, files=owned,
                       host_snapshot=self.judged(dict(request, gate='root', scope='ROOT')),
                       frozen=self.state['frozen'], report=self.state.get('report'),
                       suites=self.state['suites'], accepted=self.state['accepted'])
        return self.put('release-subject', subject)

    def qualify_release(self, request):
        ticket = request['ticket']
        with self.lock:
            row = self.state.setdefault('false_battery', {})[ticket] = dict(verdict='HOLD')
            self.save()
        ledger = getattr(self, 'receipts', None)
        x = ledger and ledger.of(ticket, 'execute')

        def battery(verdict, reason=None):
            def write(ledger):
                ledger.judge(x, 'IN.battery', verdict, reason)
                ledger.nested(x, 'battery', [('R.run', 'PASS', None, None)], 'horus')
            receipting(self, write)
        try:
            subject = self.release_subject(request)
            report = FALSE_BATTERY.run()
            require(report['verdict'] == 'PASS', 'battery did not pass')
            ref = self.put('false-battery', dict(subject=subject, report=report,
                                                 adapter=BATTERY_VERSION))
            require(subject == self.release_subject(request), 'candidate changed during battery')
        except Exception as exc:
            with self.lock:
                row['reason'] = str(exc)[:500]
                self.save()
            battery('FAIL', row['reason'])
            raise Hold('false-battery: ' + row['reason']) from exc
        battery('PASS')
        with self.lock:
            row.update(verdict='PASS', subject=subject, reference=ref, run=report['run'])
            self.save()
        request['false_battery'] = copy.deepcopy(row)

    def dispatch(self, actor, op, request):
        """Run the worker where it can be abandoned. A late reply is ignored.

        Silence for stall_seconds during inference marks a stall. A worker that reports
        request['activity']('tool') is running a tool or test, bounded by the
        operator's declared deadline instead.

        The ticket carries, in epoch seconds, when it was sent, when the worker was last heard,
        the limit in force (seconds) and, once that passes with nothing heard, when it went
        silent. Nothing is recorded as heard unless the host reported it.
        """
        if op in ('horus.deliver', 'horus.partial') and request['phase'] == 'execute':
            self.qualify_release(request)
        limit = self.settings['stall_seconds']
        deadline = self.binding.get(op, {}).get('deadline')
        default = self.settings['silent_seconds']
        with self.lock:
            row = self.state['active'].get(request.get('ticket'), {})
            for key in ('heard', 'silent', 'returned'):
                row.pop(key, None)
            tool = op == 'horus.run_suite'
            row.update(sent=time.time(), tool=tool,
                       limit=self.window(tool, limit, deadline, default))
            self.save()
        saved = dict(at=time.monotonic(), heard=None)
        state = dict(last=time.monotonic(), tool=None, held=False, ahead=[], first=None, end=None,
                     deadline=deadline, ticket=request.get('ticket'))
        if op == 'horus.run_suite':
            state['tool'] = state['last']
        done, outcome = threading.Event(), {}

        def activity(kind='token'):
            now = time.monotonic()
            if state['first'] is None:
                state['first'] = now
            elif any(o['end'] is None and o['first'] is not None and o['last'] > state['first']
                     for o in state['ahead']):
                self.parallel = True      # both went on producing side by side
            state['last'] = time.monotonic()
            state['tool'] = (state['tool'] or state['last']) if kind == 'tool' else None
            state['heard'] = time.time()

        def run():
            try:
                outcome['reply'] = self.act(actor, op, request)
            except BaseException as error:
                outcome['error'] = error
            state['end'] = time.monotonic()
            done.set()

        request['activity'] = activity
        with self.slots:
            state['ahead'] = list(self.calls_in_flight)
            self.calls_in_flight.append(state)
        if limit is not None:
            with self.lock:                   # what it may be waiting behind, for a later reader
                row['ahead'] = [o['ticket'] for o in state['ahead'] if o['ticket']]
                self.save()
        threading.Thread(target=run, daemon=True).start()
        try:
            step = min(v for v in (limit, deadline, default, 1) if v is not None) / 10
            while not done.wait(step):
                now = time.monotonic()
                if state['first'] is None and self.queued_behind(state['ahead'], now, limit, default):
                    # Nothing from this call yet while an earlier one is at work: it may be queued.
                    state['last'], state['held'] = now, True
                    if state['tool'] is not None and not self.parallel:
                        state['tool'] = now    # nor does a queued test run use up its deadline
                self.watch(row, state, saved, limit, deadline)
                if state['tool'] is not None:
                    if deadline is not None and now - state['tool'] > deadline:
                        raise Uncertain('stalled: deadline passed in ' + op)
                elif limit is not None and now - state['last'] > limit:
                    raise Uncertain('stalled: no tokens from ' + op)
            if 'error' in outcome:
                raise outcome['error']
            return outcome['reply']
        finally:
            # Silent until every call ahead of it had returned: the host runs one at a time.
            if state['held'] and not self.parallel and state['first'] is not None and all(
                    o['end'] is not None and o['end'] <= state['first'] + step
                    for o in state['ahead']):
                self.single('the host serves one request at a time')
            state['end'] = state['end'] or time.monotonic()
            with self.slots:
                self.calls_in_flight.remove(state)
            with self.lock:
                if state.get('heard'):
                    row['heard'] = state['heard']
                if done.is_set():
                    row['returned'] = time.time()
                self.save()

    def watch(self, row, state, saved, limit, deadline):
        """Put on the ticket what is known of its worker: last heard, the bound, silence."""
        now = time.monotonic()
        tool = state['tool'] is not None
        since = state['tool'] if tool else state['last']
        bound = self.window(tool, limit, deadline, self.settings['silent_seconds'])
        quiet = now - since > bound
        with self.lock:
            changed = row.get('limit') != bound or quiet != ('silent' in row)
            row.update(limit=bound, tool=tool)
            if quiet:
                row.setdefault('silent', time.time())
            else:
                row.pop('silent', None)
            # A beat alone is written to disk at intervals, not on every token.
            if state.get('heard') != saved['heard'] and (changed or now - saved['at'] >= min(bound / 4, 5)):
                changed = True
            if state.get('heard'):
                row['heard'] = state['heard']
            if changed:
                saved.update(at=now, heard=state.get('heard'))
                self.save()

    def note(self, text):
        """A plain line in the run record."""
        with self.lock:
            self.state.setdefault('notes', []).append(dict(at=time.time(), note=text))

    def single(self, why):
        """Carry on with one worker. Said once; a wider host is tried again later."""
        with self.slots:
            self.limit, self.clean = 1, 0
            if not self.alone:
                self.alone = True
                # Each new drop waits twice as long before trying two again.
                self.probe_after = max(4, self.probe_after * 2)
            self.slots.notify_all()
        self.say_single(why)

    def say_single(self, why):
        if not any(n['note'].startswith('single runner') for n in self.state.get('notes', [])):
            self.note('single runner: ' + why)

    @staticmethod
    def refused(request):
        """Nothing was sent, so the next try of this ticket may read its instruction again."""
        read = request.get('read_instruction')
        if read:
            read.again = True

    def grow(self):
        """One more slot after a clean return: at once while steps wait for one, until a
        provider limit; after that, only after a clean return for every slot in use."""
        with self.slots:
            self.clean += 1
            if self.alone:
                due = self.waiting and self.clean >= self.probe_after
            else:
                due = (self.waiting and not self.limited) or (self.limited and self.clean >= self.limit)
            if not due or self.limit >= self.capacity:
                return
            self.alone = False
            self.limit, self.clean = self.limit + 1, 0
            back = self.limited and self.limit == self.capacity
            self.slots.notify_all()
        self.queue.narrow(self.limit)
        if back:
            self.note('the whole swarm is back after the provider limit')

    def shrink(self):
        with self.slots:
            self.limit, self.clean, self.limited = max(1, self.limit // 2), 0, True
            width = self.limit
        self.queue.narrow(width)
        self.note(f'provider limit: {width} at once')

    def send(self, actor, op, request, row):
        """Queue for a slot; retry the same ticket only when nothing was sent."""
        pause = 1
        if request.get('tool') == 'mechanical':      # the runner's idle processors, no agent's place
            row['start'] = time.time()
            try:
                return self.dispatch(actor, op, {k: v if callable(v) else copy.deepcopy(v) for k, v in request.items()})
            finally:
                row['end'] = time.time()
        while True:
            with self.slots:
                self.waiting += 1
                self.slots.wait_for(lambda: self.busy < self.limit)
                self.waiting -= 1
                self.busy += 1
            row['start'] = time.time()
            delay = 0
            try:
                reply = self.dispatch(actor, op, {k: v if callable(v) else copy.deepcopy(v)
                                                  for k, v in request.items()})
            except Busy:
                self.refused(request)
                # Not a fault and not a retry spent: take the step again when the slot is free.
                self.single('the host could not take a second request')
                delay = 0.05
            except RateLimit as error:
                self.shrink()
                if error.sent:
                    raise Uncertain('provider limit after send: ' + op) from None
                self.refused(request)
                # The provider says when; where it does not, wait twice as long each time.
                delay = error.retry_after or pause
                pause *= 2
            else:
                self.grow()
                return reply
            finally:
                row['end'] = time.time()
                with self.slots:
                    self.busy -= 1
                    self.slots.notify_all()
            time.sleep(delay)

    def load_standing_rules(self, given):
        """The host's rule files: each checked by hash and keyed once."""
        if not given:
            return None
        # Keyed once, here: rewriting a piece while a worker reads it would break its key.
        store = self.keys['Store'](self.directory/'standing-rules')
        texts, keys = {}, {}
        for name, item in given['files'].items():
            path = Path(item['path'])
            raw = path.read_bytes() if path.is_file() else None
            require(raw is not None and hashlib.sha256(raw).hexdigest() == item['sha256'],
                    'missing or changed standing rules: ' + name)
            texts[name] = raw.decode('utf-8')
            keys[name] = store.put(store.place(store.top('host'), 'piece', name), texts[name])
        default, by_operator = list(given['default']), dict(given['operators'])
        used = set(default).union(*by_operator.values())
        require(used == set(texts), 'standing rules and their table differ: '
                + ', '.join(sorted(used ^ set(texts))))
        return dict(texts=texts, keys=keys, default=default, by_operator=by_operator)

    def standing_rules_for(self, op):
        """This operator's rules: a file to read and one Supergit key per rule file.

        Not `doctrine`, which is the operator's own part of its Patron's procedure."""
        rules = self.standing_rules
        if not rules:
            return {}
        names = rules['by_operator'].get(op, rules['default'])
        return dict(standing_rules=self.text('\n'.join(rules['texts'][n] for n in names)),
                    standing_rules_keys=[rules['keys'][n] for n in names],
                    read_standing_rules='Read the file named in `standing_rules` before anything '
                                        'else. It binds this step.')

    def review_parallax(self, frame):
        ticket, revision = frame['ticket'], frame['revision']
        reader = self.binding.get('ada.checkpoint', {}).get('parallax')
        try:
            data = reader(ticket, revision) if reader is not None else None
            with self.lock:
                execution = next((row.get('execution') for row in reversed(self.state['ledger'])
                                  if row['ticket'] == ticket and row['phase'] == 'execute'), None)
            journal = self.read(execution) if execution else None
            result = self.parallax(ticket, revision, frame.get('operator'), data, journal)
            ref = self.put('parallax', dict(ticket=ticket, revision=revision,
                                            evidence=data, execution=execution, result=result))
            self.local.cast = (data, result, ref)
        except (OSError, ValueError, TypeError, LookupError) as exc:
            raise Hold('unreadable Parallax evidence') from exc
        return dict(verdict=result['verdict'], causal=result['causal'], trajectory=result['trajectory'], reference=ref)

    def _receipt_parallax(self, ledger, parent, frame):
        cast, self.local.cast = getattr(self.local, 'cast', None), None
        if parent is None:
            return
        if cast is None:
            data, result, ref = None, dict(reason='unreadable evidence'), None
        else:
            data, result, ref = cast
            parent.refs['evidence'].append(ref['sha256'])
        ledger.nested(parent, 'parallax', [('R.run', 'PASS' if cast else 'FAIL', None if cast
                                            else 'the cast did not finish', None)]
                      + RECEIPTS.parallax_verdicts(frame, data, result), 'lovelace')

    def _record_disposition(self, frame, decision, advice, row, x):
        """record_ada with its own receipt."""
        try:
            self.record_ada(frame, decision, advice, row)
        except Hold as error:
            receipting(self, RECEIPTS.Ledger.judge, x, 'L.disposition', 'FAIL', str(error))
            raise

        def judged(ledger):
            ledger.judge(x, 'L.disposition', 'PASS')
            if x is not None:
                x.refs['evidence'].append(row['ada_receipt']['sha256'])
        receipting(self, judged)

    def record_ada(self, frame, decision, advice, row):
        try:
            receipt = self.ada_receipt(frame, decision, advice)
            receipt['phase'] = row['phase']
            for part in ('effect', 'disposition'):       # linked by reference, not copied
                if receipt.get(part) is not None:
                    receipt[part] = self.put('ada.' + part, receipt[part])
            ref = self.put('ada.receipt', receipt)
        except (TypeError, ValueError, OSError) as exc:
            raise Hold('cannot bind Ada receipt') from exc
        with self.lock:
            if advice is not None:
                row['parallax'] = copy.deepcopy(advice)
            row['ada_receipt'] = ref
            self.save()

    def invoke(self, actor, op, frame, phase):
        procedure, doctrine = self.entries.get(actor, actor), {}
        if actor in self.entries:
            # Only this operator's part of the pinned Patron, by key.
            refs, body = self.slicer['doctrine'](procedure, actor, op, self.directory/'doctrine')
            procedure, doctrine = self.text(body), dict(doctrine=refs)
        rules = self.standing_rules_for(op)
        if phase == 'execute':
            frame['standing_rules_keys'] = rules.get('standing_rules_keys', [])    # for the node
        request = dict({k: v for k, v in frame.items() if k != 'standing_rules_keys'},
                       phase=phase, procedure=procedure, **doctrine, **rules,
                       read_reference=lambda reference: self.read(reference))
        ada_review = (actor, op, phase) == ('lovelace', 'ada.checkpoint', 'review')
        x = receipting(self, lambda ledger: self._receipt_open(
            ledger, actor, op, frame, phase, bool(rules)))
        stage = None        # the contract being judged, should this handoff be held

        def judge(name, verdict, reason=None):
            receipting(self, RECEIPTS.Ledger.judge, x, name, verdict, reason)
        try:
            return self._handoff(actor, op, frame, phase, request, rules, doctrine, ada_review,
                                 binding=self.binding.get(op, {}), x=x, judge=judge)
        finally:
            # A step closes when it retires; a decision, or a send that failed, closes here.
            failed = x is not None and x.verdicts.get('R.run', ('', ))[0] != 'PASS'
            if phase in RECEIPTS.LOVELACE or failed:
                receipting(self, RECEIPTS.Ledger.close, x)

    def _handoff(self, actor, op, frame, phase, request, rules, doctrine, ada_review, binding,
                 x, judge):
        if ada_review:
            self.local.cast = None
            try:
                request['parallax'] = self.review_parallax(frame)
            finally:
                receipting(self, self._receipt_parallax, x, frame)
        try:
            self.permit(actor, op)
        except Hold as error:
            judge('IN.tools', 'FAIL', str(error))
            raise
        judge('IN.tools', 'PASS')
        tunnel = None
        # A binding saved under the observer's earlier name ('panoptic') is still read; the request carries only the new key.
        if phase == 'execute' and ('parallax_observer' in binding or 'panoptic' in binding):
            require(not ('parallax_observer' in binding and 'panoptic' in binding),
                    'ambiguous observer')
            tunnel = _Tunnel(binding.get('parallax_observer', binding.get('panoptic')), frame)
            request['parallax_delta'] = tunnel.circuit.update
        with self.lock:
            try:
                row = self.reserve(actor, op, frame, phase)
            except Hold as error:
                judge('IN.budget', 'FAIL', str(error))
                raise
            if getattr(self, 'manifest', {}).get('allowance'):
                judge('IN.budget', 'PASS')
            else:
                judge('IN.budget', 'HOLD', 'no allowance is declared')
            if ada_review:
                row['parallax'] = dict(request['parallax'], reference=dict(request['parallax']['reference']))
            # Which keys this call held, so a record can be traced to exact bytes.
            row['keys'] = self.put('keys', dict(
                script=frame.get('script', {}).get('key'),
                slice=frame.get('slice', {}).get('key'),
                standing_rules=rules.get('standing_rules_keys'), **doctrine))['sha256']
            self.state['active'][frame['ticket']] = dict(
                address=frame['address'], run=frame['run'], attempt=frame['attempt'],
                recipient=actor, operator=op, phase=phase, revision=frame['revision'],
                lane=getattr(self.local, 'lane', None))
            self.save()
        judge('IN.pins', 'PASS')      # verified when the run was bound, scripts by key since
        told = receipting(self, lambda ledger: ledger.book.reply_contract(op, frame, phase))
        if told:
            request['reply_contract'] = told
            judge('IN.told', 'PASS')
        receipting(self, self._receipt_refs, x, 'request', request)
        try:
            reply = self.send(actor, op, request, row)
        except BaseException as error:
            battery = x is not None and x.verdicts.get('IN.battery', ('', ))[0] == 'FAIL'
            judge('R.run', 'HOLD' if battery else 'FAIL', f'{type(error).__name__}: {error}')
            raise
        judge('R.run', 'PASS')
        receipting(self, self._receipt_refs, x, 'reply', reply)
        receipting(self, RECEIPTS.judge_reply, x, self, frame, reply, phase)
        if op in ('megistus.code',) and isinstance(reply, dict) and reply.get('files'):
            receipting(self, RECEIPTS.Ledger.add, x, 'F.files')
            receipting(self, lambda ledger: ledger.judge(
                x, 'F.files', *RECEIPTS.files(ledger, self, frame, reply)))
        self.settle_usage(row, reply)
        require(isinstance(reply, dict) and reply.get('ticket') == frame['ticket']
                and reply.get('evidence') and reply.get('consumed') is True,
                f'{op}: missing evidence, unconsumed or wrong ticket')
        if phase == 'execute' and frame.get('agent'):
            self.same_agent(frame, reply, row)
        if tunnel is not None:
            def observed(verdict, reason=None):
                receipting(self, lambda ledger: ledger.nested(x, 'observer', [
                    ('R.run', 'PASS', None, None), ('observer.complete', verdict, reason, None)],
                    'horus'))
            try:
                tunnel.check()
            except Hold as error:
                observed('FAIL', str(error))
                raise
            observed('PASS')
            with self.lock:
                row['execution'] = self.put('parallax.execution', tunnel.journal)
                self.save()
        if (actor, op) == ('lovelace', 'ada.checkpoint'):
            self._record_disposition(frame, reply, row['parallax'] if ada_review else None, row, x)
        return copy.deepcopy(reply)

    def testgen(self):
        """Legis's testgen.py, by key; a changed file is refused here."""
        _, path = self.keys['script']('testgen.py', self.scripts)
        return module(path)

    def spec_lines(self, scope):
        """The names a sentence may cite: the rules and rows of this scope's own slice."""
        if not self.packets:
            return []
        return list(dict.fromkeys(name for name, _ in self.slice_for(scope)['lines'])) + self.extra_names(scope)

    def cases(self, node, result):
        """Load the English suite and hand on a reference. On the second pass only the sentences that were turned back are replaced."""
        row = self.record(result['value']) if self.record and isinstance(result['value'], str) else None
        require(isinstance(row, dict) and isinstance(row.get('bytes'), bytes)
                and hashlib.sha256(row['bytes']).hexdigest() == row.get('sha256'),
                'unresolved case list')
        scope, tool = node['scope'], self.testgen()
        try:
            tree = json.loads(row['bytes'])
            if self.turned(node['address']):
                before = self.read(self.state['case_lists'][scope])
                tree = tool['second'](before['tree'], tree, self.turned(node['address']))
            elif self.by_rows(scope):
                tree = self.with_rows(scope, tree)
            found = tool['checked'](tree)
            require(any(True for _ in tool['leaves'](found)), 'no sentence in the suite')
        except (ValueError, TypeError, AttributeError) as error:
            raise Hold(f'unreadable case list: {error}') from error
        reference = self.put(node['address'] + '/cases', dict(tree=found))
        with self.lock:
            self.state['case_lists'][scope] = reference
        return reference

    def english(self, scope):
        """The numbered sentences of a scope, from the exact suite its last writer returned."""
        with self.lock:
            ref = self.state['case_lists'].get(scope)
        require(ref, 'missing English suite for ' + scope)
        return self.testgen()['suite'](self.read(ref)['tree'], scope, ref['sha256'],
                                       self.spec_lines(scope))

    def turned(self, address):
        """What a writer's first pass had turned back; empty on that first pass."""
        with self.lock:
            return dict(self.state.setdefault('turned_back', {}).get(address) or {})

    def perform(self, node, run, revision, context, inputs):
        node = dict(node)
        key = run + '/' + node['address']
        with self.lock:
            attempt = self.state['attempts'].get(key, 0) + 1
            self.state['attempts'][key] = attempt
        enumerating = node['operator'] == 'hecate.enumerate'
        if enumerating:
            # The enumerator reads this entry's own specification slice and nothing else.
            context, inputs = {}, {}
        frame = dict(node, ticket=uuid4().hex, run=run, attempt=attempt, revision=revision,
                     identity=self.execution['identity'], entry=self.entry(node['scope']),
                     inputs={p: self.put(p, v) for p, v in inputs.items()},
                     **{k: self.put(node['address'] + '/' + k, v) if k in BY_REFERENCE else v
                        for k, v in context.items()})
        if self.packets:
            frame['slice'] = self.slice_for(node['scope'])
        script = None if node.get('tool') else self.book['operators'].get(node['operator'], {}).get('script')
        frame.update(self.engine_frame(node))
        if node.get('tool'):
            frame['script'] = dict(path=str(self.tool_script(node)))
        again = node.pop('mend', None) or self.turned(node['address'])
        if again:
            frame['turned_back'] = again
        central = self.code_first and node['operator'] == 'horus.run_suite' \
            and node['scope'] == 'ROOT'
        if central:
            script = 'report.py'
            if not node.get('only'):
                self.compile_changed()
        if self.code_first and node['operator'] in MECHANICAL:
            frame['mechanical'] = True
        if node['operator'] in WRITERS + EDITORS:
            frame['report_files'] = FILES
        if script:
            # By key, from the pinned Legis copy; a changed file is refused here.
            reference, path = self.keys['script'](script, self.scripts)
            frame['script'] = dict(key=reference, path=str(path))
        self.local.address = node['address']
        if enumerating:
            frame['spec_lines'] = self.spec_lines(node['scope'])
            if not again and self.owed(node['scope']):
                frame['open_rows'] = self.owed(node['scope'])
        if node.get('gate'):
            frame['read_only'] = READ_ONLY
        if not enumerating:
            # Some pinned procedures (Ada, Janus) still call Hecate themselves.
            frame['no_enumeration'] = NO_ENUMERATION
        if node['operator'] in TEST_WRITERS and not node.get('tool'):
            tool, english = self.testgen(), self.english(node['scope'])
            marks, kept = self.words(english), self.kept_numbers(node['scope'])
            frame['sentences'] = [dict({k: s[k] for k in tool['FIELDS'] if s.get(k)}, number=number)
                                  for number, s in english['sentences'].items()
                                  if tool['admitted'](marks[number]) and number not in kept
                                  and (not node.get('part') or number in {m['number'] for m in again.values()})]
        if node['operator'] == 'horus.run_suite':
            tested = self.tested(node['scope'])
            self.testgen_current('ROOT' if tested == 'ROOT' else 'card:' + tested)
            with self.lock:
                require(tested in self.state['frozen'], 'no frozen tests for ' + tested)
                tests = self.state['frozen'][tested]
            frame.update(suite=self.put(tested + '/frozen_tests', tests), blank=False,
                         blank_scope=self.manifest['cards'] if tested == 'ROOT' else [tested])
        if central:
            names = self.manifest['cards'] + ['ROOT']
            for name in names:
                self.testgen_current('ROOT' if name == 'ROOT' else 'card:' + name)
            with self.lock:
                missing = [n for n in names if n not in self.state['frozen']]
                require(not missing, 'no frozen tests for ' + ', '.join(missing))
                suites = {n: self.state['frozen'][n] for n in names}
                advisories = list(self.state['advisories'])
            frame.update(report=True,
                         suites={n: self.put(n + '/frozen_tests', t) for n, t in suites.items()},
                         changes=copy.deepcopy(self.state['changes']),
                         born={n: self.state['born']['ROOT' if n == 'ROOT' else 'card:' + n]['path']
                               for n in names},      # report.py's plan names it for each feature
                         advisories=self.put(node['address'] + '/advisories', advisories))
        if self.code_first and node.get('gate') == 'root':
            require(self.state.get('report'), 'no central report to judge from')
            frame.update(report=self.state['report'], judge_from=JUDGE_FROM)
        clean = ((self.code_first or node.get('job') != 'Wiring')
                 and node['operator'] not in (AFTER_JUDGMENT if self.code_first else ADA_OPERATORS)
                 and not any(k in context for k in FAULTS))
        if clean:
            selection = dict(ticket=frame['ticket'], decision='dispatch', imminent=node['output'],
                             epochal=node.get('job') or 'healing', evidence='rule: clean step')
            receipting(self, lambda ledger: ledger.close(self._receipt_rule(
                ledger, frame['ticket'] + '/select', ['R.run', 'R.bound', 'L.select', 'L.disposition'],
                frame, 'select', 'lovelace', frame['ticket'])))
        else:
            selection = self.invoke('lovelace','ada.checkpoint',frame,'select')
        require(selection.get('decision') == 'dispatch' and selection.get('imminent')
                and selection.get('epochal'), 'Ada withheld dispatch')
        # Observe the actual handoff to the receiving adapter. Internal product
        # reads and independent effect judgments still belong to the recipient.
        raw = json.dumps(selection, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                         allow_nan=False).encode()
        observed = []

        def read_instruction():
            if observed and read_instruction.again:
                read_instruction.again = False
                return json.loads(raw)
            require(not observed, 'duplicate instruction read')
            read_instruction.again = False
            observed.append(hashlib.sha256(raw).hexdigest())
            return json.loads(raw)

        frame['read_instruction'] = read_instruction
        if self.owned(node) and not node.get('tool'):
            agent = frame['agent'] = self.sit(node, node.get('task'))
            frame['overflow'] = lambda written, landed=False: self.queue.overflows(agent['job'], written, landed)
        self.local.ticket = frame['ticket']
        judged = self.judged(frame) if node.get('gate') else None
        before = self.judged_files(frame) if node.get('gate') else None
        kept = {p: Path(p).read_bytes() for p, sha in (before or {}).items() if sha}
        result = self.by_runner(node, frame) if node.get('tool') else \
            self.invoke(node['recipient'], node['operator'], frame, 'execute')
        ledger = getattr(self, 'receipts', None)
        x = ledger and ledger.of(frame['ticket'], 'execute')

        def judge(name, verdict, reason=None, exchange=x):
            receipting(self, RECEIPTS.Ledger.judge, exchange, name, verdict, reason)
        judge('R.readonce', 'PASS' if len(observed) == 1 else 'FAIL',
              'the instruction was not read exactly once')
        if node.get('gate'):
            # Hashed here, whatever the host passes and whatever the judge answered.
            after = {p: self.file_sha(p) for p in before}
            with self.lock:
                owners = {p: dict(self.state['owned'][p]) for p in before}
            tampered = [dict(path=p, owner_step=owners[p]['step']) for p in sorted(before)
                        if after[p] != before[p] or before[p] != owners[p]['sha']]
            result = dict(result, edited=bool(result.get('edited') or result.get('changed'))
                          or bool(tampered) or self.judged(frame) != judged, tampered=tampered)
            frame['judged_files'] = (before, after)
            for p in kept:                      # a judge changes nothing: its edits are put back
                if after[p] != before[p]:
                    Path(p).write_bytes(kept[p])
            if result['edited']:
                judge('G.readonly', 'FAIL', 'the judged files changed')
            else:
                judge('G.readonly', 'PASS')
        require(result.get('output') == node['output'] and 'value' in result, 'wrong output')
        del frame['read_instruction']
        frame.pop('overflow', None)
        require(len(observed)==1, 'recipient skipped instruction')
        if enumerating and not node.get('tool'):
            result = dict(result, value=self.cases(node, result))
        if node['operator'] == 'horus.run_suite' and not central:
            # The same suite again with the public entry blanked; it has to notice.
            blank = self.invoke(node['recipient'], node['operator'], dict(frame, blank=True), 'blank')
            blanked = ledger and ledger.of(frame['ticket'], 'blank')
            ran, emptied = RECEIPTS.read_cases(result.get('cases')), \
                RECEIPTS.read_cases(blank.get('cases'))
            red = bool(ran and emptied) and ran.keys() == emptied.keys() \
                and 'failed' in emptied.values()
            judge('suite.blank_red', 'PASS' if red else 'FAIL',
                  None if red else 'the suite did not fail with its entry blanked', blanked)
            receipting(self, RECEIPTS.Ledger.close, blanked)
            require(blank.get('output') == node['output'] and blank.get('suite') == result.get('suite'),
                    'blank run of a different suite')
            result = dict(result, value=result.get('cases'), blank_cases=blank.get('cases'))
        ticket = frame['ticket']
        frame.update(selection=selection, observation=observed[0])
        frame['result'] = result
        if central:
            if not node.get('only'):
                self.check_built_again(node)
                try:
                    self.judge_report(frame, result)  # a red report goes to Healing: no decision to take
                except Hold as error:
                    self.record_refusal(frame, result)
                    if isinstance(error, Fault):
                        self.retire(frame, result, 'to healing')
                    raise
        if (node.get('job') == 'Healing' or node.get('only') or result.get('overflow')
                or node.get('gate') and (result.get('edited') or self.failed(frame, result))):
            # A failed gate and a heal have one route, and the next test run judges both.
            review = dict(ticket=ticket, decision='accept', by_rule=True, evidence='rule: tried by the next run')
        elif clean and self.passes(frame, result):
            review = dict(ticket=ticket, decision='accept', by_rule=True,
                          evidence='rule: guards passed')
        else:
            review = self.invoke('lovelace','ada.checkpoint',frame,'review')
            return frame, result, review
        with self.lock:
            row = next(r for r in reversed(self.state['ledger'])
                       if r['ticket'] == ticket and r['phase'] == 'execute')
        decided = receipting(self, lambda ledger: self._receipt_rule(
            ledger, ticket + '/review', ['R.run', 'R.bound', 'L.decision', 'L.disposition'],
            frame, 'review', 'lovelace', ticket))
        self.local.cast = None
        try:
            advice = self.review_parallax(frame)
        except Hold as error:
            # No worker was asked anything here, so a broken reader is recorded, not fatal.
            self.note(f"{node['address']}: {error}")
            advice = dict(verdict='HOLD', causal='HOLD', trajectory='OBSERVE', reference=None)
        receipting(self, self._receipt_parallax, decided, frame)
        try:
            self._record_disposition(frame, review, advice, row, decided)
        finally:
            receipting(self, RECEIPTS.Ledger.close, decided)
        return frame, result, review

    def judged(self, frame):
        """The host's digest of the files under judgment, or None when it cannot give one."""
        if not self.snapshot:
            self.state['gate_edit_check'] = 'off: the host gave no snapshot'
            return None
        return self.snapshot({k: v for k, v in frame.items() if not callable(v)})

    def failed(self, frame, result):
        """Judgments not passed."""
        return [k for k in self.guards['megistus'] if result.get(k) != 'PASS']

    def passes(self, frame, result):
        """A current passing expected return: no counterexample, stall or finding."""
        if result.get('counterexample') or result.get('stall'):
            return False
        if frame['operator'] == 'ariadne.audit' and result.get('findings'):
            return False
        try:
            self.accept(frame, result)
        except Hold:
            return False
        return True

    def receipt(self, reference, frame, kind, gate=None):
        """Load a stored record, hash its bytes and bind it to this ticket and revision."""
        row = self.record(reference) if self.record and isinstance(reference, str) else None
        require(isinstance(row, dict) and isinstance(row.get('bytes'), bytes)
                and hashlib.sha256(row['bytes']).hexdigest() == row.get('sha256'),
                f'unresolved {kind} record')
        body = json.loads(row['bytes'])
        require(isinstance(body, dict), f'invalid {kind} record')
        facts = dict(kind=body.get('kind') == kind, ticket=body.get('ticket') == frame['ticket'],
                     revision=body.get('revision') == frame['revision'], gate=body.get('gate') == gate,
                     passed=body.get('verdict') == 'PASS', actor=bool(body.get('actor')))
        circuit = PARALLAX.Circuit({'bound': PARALLAX.conjunction(facts)}, facts)
        require(circuit.update({})[0]['bound'],
                f'{kind} record does not back this {gate or "claim"}')
        return body

    def discard(self, key):
        with self.lock:
            dropped = [a for a in self.state['accepted'] if a.rsplit('/', 1)[0] == key]
            for address in dropped:
                del self.state['accepted'][address]
            if dropped:
                self.state['jobs'].pop(key.split('/')[0], None)
            self.state['saved'].pop(key, None)
            if key.startswith('Testgen/'):
                for held in ('route', 'mechanical', 'switched', 'built'):
                    self.state.get(held, {}).pop(key.split('/', 1)[1], None)
            for held in ('turned_back', 'cut'):             # a lane run afresh has both passes again
                for address in [a for a in self.state.get(held, {}) if a.rsplit('/', 1)[0] == key]:
                    del self.state[held][address]
            self.state['second_pass'] = [a for a in self.state['second_pass'] if a.rsplit('/', 1)[0] != key]

    def tested(self, scope):
        kind, _, name = scope.partition(':')
        return name if kind in ('card', 'owner') else 'ROOT'

    # Testgen's gate. Two booleans read off the text decide what is admitted: born red, it should
    # fail while nothing is built, and born green, it would pass while nothing is built. They throw
    # out what is obviously wrong and claim nothing more. Nothing is run and no feature is made up.

    def testgen_gate(self, node, before, run, revision, outputs):
        """horus.born, done by Horus itself. After Hecate it reads the sentences, after Megistus the
        tests. Returns (result, again): `again` sends the lane back to the writer, once for what was
        turned back, and after a cut for what is missing."""
        if outputs[before['address']].get('tool'):
            return self.rows_gate(node, before, run, revision, outputs)
        scope, tool = node['scope'], self.testgen()
        writer, english = before['operator'], self.english(scope)
        words = self.words(english)
        frame = dict(node, run=run, revision=revision, ticket=uuid4().hex)
        with self.lock:
            key = run + '/' + node['address']
            frame['attempt'] = self.state['attempts'][key] = self.state['attempts'].get(key, 0) + 1
        first = before['address'] not in self.state['second_pass']
        cut = outputs[before['address']].get('overflow')
        x = receipting(self, lambda ledger: self._receipt_rule(
            ledger, f"{frame['ticket']}/execute", ['R.run', 'born.marks'], frame, 'execute', 'horus',
            frame['ticket']))
        if x is not None:
            x.mode = 'script'
        receipting(self, RECEIPTS.Ledger.judge, x, 'R.run', 'PASS')
        try:
            if writer == 'hecate.enumerate':
                back = {n: dict({k: s[k] for k in tool['FIELDS'] if s.get(k)}, number=n,
                                why=words[n]['why'])
                        for n, s in english['sentences'].items() if not tool['admitted'](words[n])}
                again = bool(back) and first
                require(again or len(back) < len(words), 'no sentence was admitted for ' + scope)
                body = dict(kind='sentences', scope=scope, suite=english['source'], marks=words)
            else:
                self.close_rows(node, scope, writer, english)
                body, back = self.read_tests(scope, writer, english, words, frame)
                again = bool(back) and (self.unfinished(before['address'], sum(
                    m['verdict'] == 'ADMITTED' for m in body['marks'])) if cut else first)
                require(again or any(m['verdict'] == 'ADMITTED' for m in body['marks']),
                        'no test was admitted for ' + scope)
        except Hold as error:
            receipting(self, RECEIPTS.Ledger.judge, x, 'born.marks', 'FAIL', str(error))
            receipting(self, RECEIPTS.Ledger.close, x)
            raise
        # What a cut agent did not come to is work left over, not a second pass.
        if cut:
            self.stand(done=False)
        with self.lock:
            if again and not cut:
                self.state['second_pass'].append(before['address'])
            if again:
                self.state['turned_back'][before['address']] = back
            else:
                self.state['turned_back'].pop(before['address'], None)
        reference = self.put(node['address'], body)
        result = dict(output=node['output'], value=reference, current=True, revision=revision,
                      evidence='rule: born red, born green', by_rule=BORN, turned_back=sorted(back))
        if writer in TEST_WRITERS and not again:
            self.keep_tests(scope, writer, body, frame, outputs[before['address']]['value'])
        why = f"{len(back)} turned back: {', '.join(sorted(back)[:6])}" if back else None
        receipting(self, RECEIPTS.Ledger.judge, x, 'born.marks', 'FAIL' if back else 'PASS', why)
        self.record_step(frame, result, status='unfinished' if again and cut else 'rejected' if again else 'settled')
        receipting(self, RECEIPTS.Ledger.close, x)
        with self.lock:
            self.state['history'].append([run, node['address'], frame['ticket'],
                                          'turned back' if again else 'rule', result['evidence']])
            self.save()
        return result, again

    def gate_frame(self, node, run, revision, attempt):
        """(frame, settle) of a gate step Horus does itself: settle(result, why) closes its receipt and records it."""
        frame = dict(node, run=run, revision=revision, ticket=uuid4().hex, attempt=attempt)
        x = receipting(self, lambda ledger: self._receipt_rule(
            ledger, f"{frame['ticket']}/execute", ['R.run', 'born.marks'], frame, 'execute', 'horus', frame['ticket']))
        if x is not None:
            x.mode = 'script'

        def settle(result, why):
            receipting(self, RECEIPTS.Ledger.judge, x, 'R.run', 'PASS')
            receipting(self, RECEIPTS.Ledger.judge, x, 'born.marks', 'FAIL' if why else 'PASS', why)
            self.record_step(frame, result, status='rejected' if why else 'settled')
            receipting(self, RECEIPTS.Ledger.close, x)
            with self.lock:
                self.state['history'].append([run, node['address'], frame['ticket'],
                                              'to English' if why else 'rule', result['evidence']])
                self.save()
        return frame, settle

    def read_tests(self, scope, writer, english, words, frame, files=None):
        """(the gate record, what is turned back) for the tests on disk now."""
        tool = self.testgen()
        with self.lock:
            if files is None:
                files = sorted(p for p, o in self.state['owned'].items()
                               if o.get('scope') == scope and o.get('operator') == writer)
                for gone in [p for p in files if self.file_sha(p) is None]:
                    files.remove(gone)                  # the writer dropped it on its second pass
                    del self.state['owned'][gone]
            owners = {p: dict(self.state['owned'][p]) for p in files}
        require(all(self.file_sha(p) == o['sha'] for p, o in owners.items()),
                'TestGen file changed after the writer returned')
        try:
            rows = [p for p in files if owners[p].get('testgen')]
            marks = tool['code'](english, [p for p in files if p not in rows])
            if rows:
                marks.update(self.rows_marks(scope, rows))
        except (OSError, UnicodeError) as error:
            raise Hold(f'unreadable test file in {scope}: {error}') from error
        good = {m['sentence'] for m in marks.values() if tool['admitted'](m)}
        # A test on a sentence that was itself turned back proves nothing the suite asked for.
        for m in marks.values():
            if m['sentence'] and not tool['admitted'](words[m['sentence']]):
                m.update(born_red=False, why=m['why'] + ['its sentence was turned back'])
                good.discard(m['sentence'])
        missing = [n for n in english['sentences'] if n not in good]
        back = {name: dict(test=name, number=m['sentence'], why=m['why'])
                for name, m in marks.items() if not tool['admitted'](m)}
        named = {m['number'] for m in back.values()}
        back.update({n: dict({k: v for k, v in english['sentences'][n].items()
                              if k in tool['FIELDS'] and v}, number=n, why=['no test carries its number'])
                     for n in missing if n not in named and tool['admitted'](words[n])})
        said = {n: [w for m in marks.values() if m['sentence'] == n for w in m['why']]
                or words[n]['why'] or ['no test carries its number'] for n in missing}
        body = dict(
            kind='tests', scope=scope, suite=english['source'], writer=writer, files={
                p: o['sha'] for p, o in owners.items()},
            marks=[dict(m, test=name, verdict='ADMITTED' if tool['admitted'](m) else 'TURNED_BACK')
                   for name, m in sorted(marks.items())],
            open=[dict(number=n, title=english['sentences'][n]['title'],
                       case=english['sentences'][n]['case'], why=said[n]) for n in missing])
        if rows:
            through, left = self.rows_open(scope, english, words, marks)
            back.update({t: r for t, r in through.items() if t not in back})
            body['open'] += left
            body['testgens'] = {t: 'mechanical' if m['sentence'] in self.kept_numbers(scope) else 'english'
                                for t, m in sorted(marks.items())}
        return body, back

    def keep_tests(self, scope, writer, body, frame, value):
        """Freeze the suite with its record and its proof. Open sentences stay listed by name."""
        reference = self.put(frame['address'] + '/born', body)
        proof = coverage(self.english(scope), {m['test']: m for m in body['marks']}, writer,
                         frame['ticket'], frame['revision'], reference['sha256'])
        with self.lock:
            self.state.setdefault('born', {})[scope] = dict(
                value=reference, path=str(self.store/reference['sha256']), writer=writer,
                files=sorted(body['files']), ticket=frame['ticket'], revision=frame['revision'],
                open=[s['number'] for s in body['open']],
                archimedes=self.put(frame['address'] + '/archimedes', proof))
            if body['open']:
                self.note(f"{scope}: open sentences: " + ', '.join(
                    f"{s['number']} {s['title']}" for s in body['open'])[:600])
            if value is not None:
                self.freeze('ROOT' if scope == 'ROOT' else scope[5:], value)
            self.save()

    def testgen_current(self, scope):
        """Read the booleans again from the files on disk. A file Horus did not see change holds;
        a correction the report recorded is read afresh and may not lose an admitted test."""
        with self.lock:
            held = self.state.get('born', {}).get(scope)
        require(held and held.get('archimedes'), 'no gate record for ' + scope)
        english = self.english(scope)
        frame = dict(address=held['value']['address'].removesuffix('/born'), ticket=held['ticket'],
                     revision=held['revision'])
        body, _ = self.read_tests(scope, held['writer'], english, self.words(english),
                                  frame, held['files'])
        try:
            old, stored = self.read(held['value']), self.read(held['archimedes'])
        except OSError as error:
            raise Hold('missing gate evidence for ' + scope) from error
        fresh = json.loads(json.dumps(body))
        if fresh != old:
            require(fresh['files'] != old['files'], 'changed gate record for ' + scope)
            kept = lambda b: {m['test'] for m in b['marks'] if m['verdict'] == 'ADMITTED'}
            require(kept(old) <= kept(fresh), 'a changed test no longer passes the born filters in '
                    + scope + ': ' + ', '.join(sorted(kept(old) - kept(fresh))[:6]))
            self.keep_tests(scope, held['writer'], body, frame, None)
            return
        proof = coverage(english, {m['test']: m for m in body['marks']}, held['writer'],
                         held['ticket'], held['revision'], held['value']['sha256'])
        require(stored == json.loads(json.dumps(proof)), 'changed Archimedes evidence for ' + scope)

    def judge_suite(self, frame, result):
        """At least one case passed, none failed, and the blanked module made it fail."""
        def outcomes(cases):
            require(isinstance(cases, list) and cases, 'no test case ran')
            require(all(isinstance(c, dict) and isinstance(c.get('id'), str)
                        and c.get('result') in ('passed', 'failed', 'skipped') for c in cases)
                    and len({c['id'] for c in cases}) == len(cases), 'malformed suite run')
            return {c['id']: c['result'] for c in cases}
        normal, blank = outcomes(result.get('cases')), outcomes(result.get('blank_cases'))
        require(result.get('suite') == frame['suite']['sha256'], 'suite is not the frozen tests')
        require('failed' not in normal.values(), 'suite failed')
        require('passed' in normal.values(), 'no test case passed')
        require(blank.keys() == normal.keys(), 'blank run ran different cases')
        require('failed' in blank.values(), 'suite still passes with its module blanked')
        require(result.get('actor') and result['actor'] not in self.state['producers'],
                'suite was not run by an independent runner')

    def reported(self, result):
        """A settle finding list, or an explicit statement that there is none."""
        found = result.get('findings')
        require(isinstance(found, list) and all(
            isinstance(f, dict) and isinstance(f.get('id'), str)
            and f.get('owner') in self.manifest['cards'] for f in found),
            'settle needs a findings list')
        require(found or result.get('no_material_defect') is True,
                'no findings and no explicit "no material defect"')
        return found

    def find(self, name, owner, said):
        """Keep a finding open until Healing has taken it."""
        with self.lock:
            self.state['findings'][name] = dict(owner=owner, status='open', said=said)

    def ruling(self, result):
        """Ariadne's answer on what no test or healer settled: a cause, an owner and why."""
        causes = self.auditor_script()['CLASSES']
        require(result.get('cause') in causes, 'the ruling names no known cause: ' + str(result.get('cause')))
        owner = str(result.get('owner'))
        scope = next((k for k in ('card:' + owner, 'edge:' + owner)
                      if owner in (self.manifest['cards'] if k[0] == 'c' else
                                   [e['id'] for e in self.manifest['crossings']])), None)
        require(scope or owner == 'ROOT' and result['cause'] == 'Evidence Defect'
                or result['cause'].startswith('Spec Hole'),
                'the ruling names no epoch or handoff of this run: ' + owner)
        require(result.get('why'), 'the ruling says no reason')
        return dict({k: result.get(k) for k in ('cause', 'owner', 'why', 'gap', 'test')},
                    node=self.function_named(result.get('node'), scope), scope=scope)

    def function_named(self, node, scope):
        """`file::function` if that epoch has it, so that the same cause always reads the same."""
        file, _, name = str(node or '').partition('::')
        name = re.match(r'[\w$.]*', name)[0].rpartition('.')[2]
        if scope and name:
            with self.lock:
                paths = [p for p, o in self.state['owned'].items()
                         if o['scope'] and self.touched(o['scope'])[1] == self.touched(scope)[1]]
            for p in paths:
                if p.endswith('/' + file.lstrip('/')) and re.search(
                        rf'(?<![\w$]){re.escape(name)}(?![\w$])', Path(p).read_text(errors='replace')):
                    return f'{Path(p).name}::{name}'
        return None

    def open_findings(self):
        return sorted(k for k, v in self.state['findings'].items() if v['status'] == 'open')

    def accept(self, frame, result):
        op = frame['operator']
        require(result.get('current') is True, 'stale receipt')
        if frame.get('gate'):
            require(result.get('claim') == frame['address'] and
                    not self.failed(frame, result) and not result.get('edited'),
                    'unqualified crossing: ' + (', '.join(self.failed(frame, result)) or 'wrong claim'))
            records = result.get('records') or {}
            for k in self.guards['megistus']:
                if result.get(k) == 'PASS':
                    self.receipt(records.get(k), frame, 'gate', k)
        if self.produces(op):
            require(result.get('actor'), 'unnamed producer')
        if op == 'horus.run_suite' and not (self.code_first and frame.get('scope') == 'ROOT'):
            self.judge_suite(frame, result)
        if op == 'examiner.independent':
            require(result.get('independent_witness'), 'missing independent examiner')
            witness = self.receipt(result['independent_witness'], frame, 'witness')
            require(self.state['producers'] and witness['actor'] not in self.state['producers'],
                    'examiner is not independent of the producer')
        if op == 'ariadne.audit':
            self.ruling(result) if frame.get('survivor') else self.reported(result)
        if op == 'horus.deliver':
            require(not self.open_findings(),
                    'unanswered finding: ' + ', '.join(self.open_findings()))
            require(result.get('recipient_effect'), 'missing delivery effect')
            self.receipt(result['recipient_effect'], frame, 'effect')
        require(result.get('revision') == frame['revision'], 'stale effect')

    def produces(self, op):
        """Who wrote the product; a judge, runner or examiner must be someone else."""
        return op in PRODUCERS or (self.code_first and op == 'megistus.lower_code')

    def retire(self, frame, result, action):
        receipting(self, RECEIPTS.Ledger.close_ticket, frame['ticket'])
        with self.lock:
            self.state['active'].pop(frame['ticket'], None)
            self.state['history'].append([frame['run'],frame['address'],frame['ticket'],
                                          action,result['evidence']])
            self.save()

    def retry(self, node, run):
        """A position is asked again on the same files once: an answer that cannot be used says
        nothing about them. After that something it reads has to change first."""
        key = run + '/' + node['address']
        with self.lock:
            read = sorted((p, o['sha']) for p, o in self.state['owned'].items()
                          if not o['step'].startswith(key + '#'))
            digest = hashlib.sha256(json.dumps(read).encode()).hexdigest()
            tried = self.state['retry'].setdefault(key, [])
            require(digest not in tried, 'spent route: nothing it reads has changed since it was last asked')
            tried.append(digest)
            self.save()

    def auditor_script(self):
        path = self.scripts/'audit.py'
        return module(path) if path.exists() else None

    def audit_ruling(self, record):
        """Carry one ruling out: who gets it, what it bars, what it reopens. It covers the lane
        it ruled on and every lane stopped for the same cause."""
        hold = record.get('hold')
        require(not hold or hold.get('lifts'), 'ruling refused: its hold names nothing that lifts it')
        with self.lock:
            lanes = [record.get('subject') or record.get('epoch') or ''] + list(
                record.get('also') or [])
            kept = {k: record.get(k) for k in (
                'repair_allowed', 'open', 'next_action', 'recipient', 'missing', 'quoted',
                'refused', 'dependent_claims_to_reopen', 'hold', 'live')}
            self.record_ruling(lanes, record)
            for lane in lanes:
                name = lane.rpartition(':')[2]
                self.state.setdefault('rulings', {})[lane] = dict(
                    kept, marks=self.marks(name))
            if record.get('recipient'):
                self.state.setdefault('mail', []).append(dict(
                    to=record['recipient'], subject=lanes[0], also=lanes[1:],
                    action=record['next_action'], missing=record.get('missing', []),
                    quoted=record.get('quoted'), refused=record.get('refused', []),
                    reopen=record.get('dependent_claims_to_reopen', [])))
                self.note(f"ariadne: {lanes[0]} to {record['recipient']}: {record['next_action']}")
            if record.get('repair_allowed') is True:
                for lane in {a.rsplit('/', 1)[0]
                             for a in record.get('dependent_claims_to_reopen') or []}:
                    self.discard(lane)
            self.save()

    def record_ruling(self, lanes, record):
        """Her ruling is a node like any step, read from the stopped step it rules on."""
        held = (self.state['deferred'].get(lanes[0]) or {}).get('address')
        number = len(self.state.get('mail', []))
        self.record_step(dict(
            run=self.manifest['execution'], address=f'Audit/{lanes[0]}', attempt=number + 1,
            operator='ariadne.rule', recipient=record.get('recipient'), scope=lanes[0],
            requires=[held] if held else []), dict(value=record))

    def decide(self, lane, repair, why):
        """The owner's answer to a ruling that is still open."""
        audit = self.auditor_script()
        with self.lock:
            ruling = self.state['rulings'][lane]
            ruling.update(repair_allowed=bool(repair), open=[] if repair else ruling['open'],
                          hold=None if repair else ruling.get('hold'), live=False,
                          decided=str(why))
            book = self.state.get('backup', {}).get(lane)
            if repair:
                self.state['healing'].update(tried=[], ruled=[], held={})
                if book:
                    book['aside'] = None
            self.note(f"owner: {lane}: repair {'allowed' if repair else 'refused'}: {why}")
            self.save()
        if audit:
            folder = self.directory/'audits'
            folder.mkdir(exist_ok=True)
            (folder/f"{len(list(folder.glob('*.json'))) + 1:03d}-owner.json").write_text(
                json.dumps(dict(subject=lane, repair_allowed=bool(repair), decided=str(why),
                                hold=ruling.get('hold'))))

    def marks(self, card):
        """What the owner of a stop can change to move it: the slice and the frozen tests."""
        return [(self.state.get('slices') or {}).get(card), (self.state.get('frozen') or {}).get(card)]

    def may_repair(self, card):
        """Every repair path asks here first. An edited specification or a corrected test is the
        ruled action done, and lifts the hold."""
        rulings = self.state.get('rulings') or {}
        for lane, ruling in list(rulings.items()):
            marks = ruling.get('marks')
            # Only something that existed at the ruling and then changed counts.
            if marks and any(was is not None and was != now for was, now in
                             zip(marks, self.marks(lane.rpartition(':')[2]))):
                del rulings[lane]
                self.note(f'ariadne: hold on {lane} lifted: its specification or tests changed')
        if rulings:
            why = self.auditor_script()['barred'](rulings, card)
            require(not why, why)

    def backup_script(self):
        return SimpleNamespace(**module(self.scripts/'backup.py'))

    def book_of(self, lane):
        return self.state.setdefault('backup', {}).setdefault(lane, self.backup_script().new())

    def carried_out(self):
        """Mark each ruling whose action, a repair or an edit, is what reruns its lane."""
        for lane, book in (self.state.get('backup') or {}).items():
            name = lane.rpartition(':')[2]
            moved = lambda was: any(a is not None and a != b
                                    for a, b in zip(was or [], self.marks(name)))
            if book['aside'] and moved(book['aside']['marks']):
                book.update(aside=None, ruled=None)
                self.state.get('rulings', {}).pop(lane, None)
            ruled, ruling = book['ruled'], (self.state.get('rulings') or {}).get(lane)
            if not ruled or ruled['acted'] or lane not in self.state['deferred']:
                continue
            if moved(ruled['marks']) or (ruling or {}).get('repair_allowed') is True:
                ruled['acted'] = True

    def red_again(self, lane):
        """The flash check: the lane stopped again after the retry that was meant to clear it."""
        ruled = self.book_of(lane)['ruled']
        held = self.state['deferred'].get(lane)
        return bool(ruled and ruled['acted'] and held and held['reason'] != 'interrupted'
                    and held.get('seq', 0) > ruled['seq'])

    def refute(self, lane):
        book = self.book_of(lane)
        claim, book['ruled'] = book['ruled']['claim'], None
        book['refuted'].append(claim)
        self.state.get('rulings', {}).pop(lane, None)
        self.record_step(dict(
            run=self.manifest['execution'], address=f'Audit/{lane}', attempt=len(book['refuted']),
            operator='ariadne.refuted', recipient=None, scope=lane,
            requires=[self.state['deferred'][lane]['address']]), dict(value=claim))
        self.note(f'flash check: {lane} is still red; refuted: {claim}')

    def set_aside(self, lane, why, found=None):
        """Held for the owner: not rerun, its dependents blocked, never counted as passing."""
        book, name = self.book_of(lane), lane.rpartition(':')[2]
        address = self.state['deferred'][lane]['address']
        book.update(ruled=None, aside=dict(why=why, address=address, found=found,
                                           marks=self.marks(name)))
        self.state.setdefault('rulings', {})[lane] = dict(
            repair_allowed=False, open=['Class'], next_action='owner decides', recipient='owner',
            missing=[why], quoted=None, refused=[], dependent_claims_to_reopen=[], live=False,
            hold=dict(reason=why, lifts='an owner decision, or an edited specification or test'),
            marks=self.marks(name))
        self.state.setdefault('mail', []).append(dict(
            to='owner', subject=lane, also=[], action='owner decides', missing=[why], quoted=None,
            refused=book['refuted'], reopen=[]))
        self.note(f'set aside: {lane}: {why}')
        self.save()

    def loom_rung(self, lane, audit, spec_gaps):
        """Code only. Rerun from the one step the record names, or hand the lane to the owner."""
        backup, book = self.backup_script(), self.book_of(lane)
        if lane not in self.state['deferred']:
            return
        address = self.state['deferred'][lane]['address']
        path, gaps = audit['walk'](audit['read_nodes'](self.directory, self.state), address)
        found = backup.loom(path, gaps, {a for a, _ in audit['admitted_gates'](self.state)})
        claim = ['loom', found['node']]
        if found['verdict'] != 'located':
            why = 'the loom check cannot tell: ' + found['why']
        elif not backup.repairable(found, spec_gaps):
            why = 'code may not repair this failure: ' + found['node']
        elif claim in book['refuted']:
            why = 'this step was already rerun and the lane stayed red: ' + found['node']
        elif not self.rerun_from(lane, audit['address_of'](found['node']), audit):
            why = 'the named step is not one of this lane\'s own: ' + found['node']
        else:
            self.state.get('rulings', {}).pop(lane, None)
            book['ruled'] = dict(claim=claim, marks=self.marks(lane.rpartition(':')[2]),
                                 seq=self.state['deferred'][lane].get('seq', 0), acted=True)
            self.note(f"loom check: {lane}: rerun from {found['node']} on the next resume")
            self.save()
            return
        self.set_aside(lane, why, found)

    def rerun_from(self, lane, address, audit):
        """Forget this step and everything after it, here and in every lane downstream."""
        order = [n['address'] for n in self.execution['nodes']
                 if n['job'] + '/' + n['scope'] == lane]
        if address not in order:
            return False
        for later in order[order.index(address):]:
            self.state['accepted'].pop(later, None)
            self.state['saved'].get(lane, {}).pop(later, None)
            self.state.get('turned_back', {}).pop(later, None)
        stale, _ = audit['reopened']([lane.rpartition(':')[2]], self.manifest['cards'],
                                     self.manifest['crossings'], self.state['accepted'])
        job = lane.split('/')[0]
        for other in {a.rsplit('/', 1)[0] for a in stale} - {lane}:
            theirs = other.split('/')[0]    # this job and later ones; never what fed it
            if theirs == job or job in self.execution['after'][theirs]:
                self.discard(other)
        return True

    def audit_stalls(self):
        """Call Ariadne once for each distinct stall, which includes a red that healing did not
        clear and an edited gate. Unchanged evidence is not asked about again. One stall that
        fails never stops the others."""
        # Only a host that binds her worker has her on the run; without one nothing changes.
        audit = self.auditor and self.auditor_script()
        if not audit:
            return
        operators = {n['address']: n['operator'] for n in self.execution['nodes']}
        try:
            hashing = self.keys['supergit']()
        except LookupError:
            hashing = None
        for name, lanes in audit['stalls'](self.state, operators).items():
            try:
                self.one_stall(name, lanes, audit, hashing)
            except Exception as error:
                self.note(f'ariadne could not audit {lanes[0]}: {type(error).__name__}: {error}')

    def one_stall(self, name, lanes, audit, hashing):
        lanes = [a for a in lanes if not self.book_of(a)['aside']]
        if not lanes:
            return
        red = [a for a in lanes if self.red_again(a)]
        for lane in red:
            self.refute(lane)
        for lane in [a for a in lanes if self.book_of(a)['refuted']]:
            self.loom_rung(lane, audit, self.state.get('spec_gaps') or [])
        lanes = [a for a in lanes if not self.book_of(a)['refuted']]
        if not lanes:
            return
        evidence = hashlib.sha256(json.dumps([[
            lane, self.state['deferred'].get(lane, {}).get('address'),
            self.state['deferred'].get(lane, {}).get('reason'),
            sorted(a for a in self.state['accepted'] if a.startswith(lane + '/')),
            sorted({json.dumps([f['address'], f.get('gates'), f.get('edited')])
                    for f in self.state['gate_failures']
                    if f['address'].startswith(lane + '/')}),
            [r for r in (self.state.get('audit_report') or {}).get('rows', [])
             if lane.endswith(':' + r['feature'])]] for lane in lanes],
            sort_keys=True, default=str).encode()).hexdigest()
        last = self.state.setdefault('audited', {}).get(name)
        if last and last['evidence'] == evidence:
            return
        asked = dict(
            state=json.loads(json.dumps(self.state, default=str)), manifest=self.manifest,
            report=self.state.get('audit_report'), previous=None, subject=lanes[0],
            also=lanes[1:], beats={}, now=time.time(), budget=30, returned=[],
            unconsumed=[], env=None, spec=None,
            session=self.directory, nodes=audit['read_nodes'](self.directory, self.state),
            doctrine=str(self.auditing) if self.auditing.exists() else None, asked=None,
            reply=None, changed=None, modules=None, gate_notes={},
            asked_before=bool(last and last['open']))
        asks = []

        def heard(packet):
            if self.receipts is None:
                return self.auditor(packet)
            ticket = uuid4().hex
            x = receipting(self, lambda ledger: ledger.open(
                f'audit/{lanes[0]}', ['R.run', 'R.bound', 'audit.usable', 'audit.delivered'],
                RECEIPTS.occurrence(dict(ticket=ticket, address=lanes[0])), 'ariadne'))
            asks.append(x)
            try:
                reply = self.auditor(dict(packet, ticket=ticket))
            except BaseException as error:
                receipting(self, RECEIPTS.Ledger.judge, x, 'R.run', 'FAIL', str(error))
                raise
            receipting(self, RECEIPTS.Ledger.judge, x, 'R.run', 'PASS')
            bound = isinstance(reply, dict) and reply.get('ticket') == ticket and 'value' in reply
            receipting(self, RECEIPTS.Ledger.judge, x, 'R.bound', 'PASS' if bound else 'FAIL',
                       None if bound else 'the answer is not in the reply envelope')
            return reply['value'] if bound else reply
        record, failed, said = None, None, set()
        while True:                         # an answer that cannot be used, until the reason repeats
            try:
                record = audit['audit'](dict(asked), heard, hashing)
                failed = record and record.get('unusable')
            except Exception as error:
                failed = f'{type(error).__name__}: {error}'
            if asks:
                receipting(self, RECEIPTS.Ledger.judge, asks[-1], 'audit.usable',
                           'FAIL' if failed else 'PASS' if record else 'HOLD', failed)
                receipting(self, RECEIPTS.Ledger.close, asks[-1])
            if not failed:
                break
            self.note(f'ariadne gave no usable answer on {lanes[0]}: {failed}')
            if str(failed) in said:
                break
            said.add(str(failed))
        if failed:
            if record:
                audit['publish'](record, self.directory)    # kept as the trail, never acted on
            for lane in lanes:
                self.loom_rung(lane, audit, self.state.get('spec_gaps') or [])
            self.state['audited'][name] = dict(evidence=evidence, open=True)
            return
        if record is None:
            return
        audit['publish'](record, self.directory)
        self.state['audited'][name] = dict(evidence=evidence, open=bool(record['open']))
        self.audit_ruling(record)
        for lane in lanes:
            held = self.state['deferred'].get(lane)
            if held:
                self.book_of(lane)['ruled'] = dict(
                    claim=[record['Class']['value'], held['address']], acted=False,
                    marks=self.marks(lane.rpartition(':')[2]), seq=held.get('seq', 0))
        self.save()

    def spec_gaps(self, node, found):
        """Keep what only the specification can settle, for the owner. Returns its judgments."""
        named = set()
        with self.lock:
            gaps = self.state.setdefault('spec_gaps', [])
            for gap in found:
                if isinstance(gap, dict) and gap.get('note'):
                    row = dict(address=node['address'], judgment=gap.get('judgment'), note=gap['note'])
                    named.add(row['judgment'])
                    if row not in gaps:
                        gaps.append(row)
        return named

    def freeze(self, card, tests):
        with self.lock:
            before = self.state['frozen'].get(card)
            self.state['frozen'][card] = tests
            if before is not None and before != tests:
                edges = ['edge:' + e['id'] for e in self.manifest['crossings']
                         if card in (e['from'], e['to'])]
                for job in self.execution['follows']:
                    for scope in ['card:' + card, *edges]:
                        self.discard(f'{job}/{scope}')     # made against tests that changed

    def lane(self, nodes, run, revision, context, saved=None):
        outputs, seen = {}, set()
        indexes = {n['address']: i for i, n in enumerate(nodes)}
        pos = 0

        def keep():
            if saved is not None:
                with self.lock:
                    self.state['saved'][saved] = dict(outputs)
                    self.save()
        if saved is not None:
            # A resumed lane continues at its saved position with its saved outputs.
            outputs = dict(self.state['saved'].get(saved, {}))
            while pos < len(nodes) and nodes[pos]['address'] in outputs:
                pos += 1
        while pos < len(nodes):
            n = nodes[pos]
            op = n['operator']
            with self.lock:
                inputs = {p: outputs[p] if p in outputs else self.state['accepted'][p]
                          for p in n['requires']
                          if n['scope'] != 'CUT' or p in outputs or p in self.state['accepted']}
            if op == BORN:
                self.local.address = n['address']
                result, again = self.testgen_gate(n, nodes[pos - 1], run, revision, outputs)
                outputs[n['address']] = result
                pos += 1
                if again:                       # the writer mends or finishes what is named
                    pos = next(i for i, n in enumerate(nodes) if n['operator'] == 'hecate.enumerate') \
                        if result.get('to_english') else pos - 2
                    for old in nodes[pos:]:
                        outputs.pop(old['address'], None)
                keep()
                continue
            if self.by_rule(n, context) or self.nobody_needed(n):
                outputs[n['address']] = self.pass_by_rule(n, run, revision, outputs)
                ruled = dict(n, run=run, attempt=0, operator=n['operator'], revision=revision)
                eid = f"rule/{run}/{n['address']}"
                x = receipting(self, lambda ledger: self._receipt_rule(
                    ledger, eid, ledger.book.names(n['operator'], ruled, 'execute')[len(RECEIPTS.IN):]
                    + (['F.files'] if n['operator'] == 'megistus.code' else []),
                    ruled, 'execute', n['recipient']))
                self.record_step(dict(ruled, exchange=eid),
                                 {'files': []} | outputs[n['address']])
                receipting(self, RECEIPTS.Ledger.close, x)
                pos += 1
                keep()
                continue
            if op == 'horus.epoch_join' and n['job'] == 'Build':
                self.compile_feature(n['scope'])
            n = self.mechanical_node(n)
            frame, result, review = self.perform(n, run, revision, context, inputs)
            if n.get('tool') and result.get('error'):       # the deadman's switch: English takes the whole scope
                self.record_step(frame, dict(result, files=[]), status='failed')
                self.retire(frame, result, 'to English')
                self.to_english(n['scope'], 'mechanical Testgen failed: ' + result['error'])
                pos = next(i for i, m in enumerate(nodes) if m['operator'] == 'hecate.enumerate')
                for old in nodes[pos:]:
                    outputs.pop(old['address'], None)
                keep()
                continue
            cut = bool(result.get('overflow')) and op not in TEST_WRITERS
            if cut:                             # the finished pieces stay, a fresh agent takes the rest
                again = op != 'megistus.lower_plan' and self.unfinished(
                    n['address'], result.get('pieces') or 0)
                self.stand(done=False)
                self.note(f"{n['address']}: cut off, {result.get('pieces') or 0} pieces kept, "
                          + ('the rest goes to a fresh agent' if again else 'the run goes on with them'))
                if again:
                    self.record_step(frame, result, status='unfinished')
                    self.retire(frame, result, 'cut off')
                    continue
            if n.get('gate') and (result.get('edited') or self.failed(frame, result)):
                self.judgment_failed(n, run, frame, result)
                continue                        # only a void verdict comes back: a fresh judge is asked
            if result.get('unsatisfied'):
                self.record_step(frame, result, status='failed')
                self.retire(frame, result, 'to healing')
                raise Fault(f"{n['address']}: {len(result['unsatisfied'])} not satisfied", [dict(
                    feature='ROOT', test='examiner: ' + str(u['name']), status='seen', error=u.get('why'),
                    offender=dict(key=None, edge=None, epoch=u.get('epoch')
                                  if u.get('epoch') in self.manifest['cards'] else None))
                    for u in result['unsatisfied']])
            action = review['decision']
            if op == 'ariadne.audit':
                for found in self.reported(result):
                    self.find(found['id'], found['owner'], found)
            if action in self.book['branches']:
                require('branch' not in context, 'recursive conditional branch')
                code = self.book['branches'][action]
                require(action != 'released' or review.get('release_condition'), 'no release')
                require(review.get('new_premise') and (n['address'], action, review['new_premise']) not in seen,
                        'unchanged branch')
                seen.add((n['address'], action, review['new_premise']))
                sub = dict(address=n['address'] + '/' + action, operator=code, job=n['job'],
                           scope=n['scope'], requires=[], **self.book['operators'][code])
                effects = self.lane([sub], run, revision, dict(context, branch=review, operand=result))
                require(action not in ('blocked', 'terminal_hold'), 'saved continuation')
                context['branch_result'] = effects[sub['address']]
            elif action == 'repeat':
                require(review.get('counterexample'), 'missing counterexample')
                self.retry(n, run)
                pos = indexes.get(n.get('restart'), pos)    # a position outside any loop repeats itself
                context['counterexample'] = review
                for old in nodes[pos:]:
                    outputs.pop(old['address'], None)
            elif action in ('accept', 'heal'):
                if action == 'heal':
                    require(review.get('owner') in self.manifest['cards'], 'heal names no epoch of this run')
                    self.find(n['address'], review['owner'], review.get('counterexample') or review.get('reason'))
                    if n['job'] in self.late():
                        self.record_step(frame, result, status='failed', judged=frame.get('judged_files'))
                        self.retire(frame, result, 'to healing')
                        raise Fault(f"{n['address']}: {review['owner']} is at fault", [])
                try:
                    self.accept(frame, result)
                except Hold:
                    self.record_refusal(frame, result)
                    raise
                self.record_step(frame, result, judged=frame.get('judged_files'))
                if op == 'horus.run_suite' and not (self.code_first and n['scope'] == 'ROOT'):
                    # The run's own output is the record.
                    record = dict(kind='suite', ticket=frame['ticket'], revision=frame['revision'],
                                  actor=result['actor'], suite=result['suite'],
                                  cases=result['cases'], blank=result['blank_cases'])
                    with self.lock:
                        self.state['suites'][n['scope']] = self.put(n['address'] + '/suite', record)
                if self.produces(op):
                    self.produced_by(result)
                self.picked(n, result)
                outputs[n['address']] = result
                pos += 1
                keep()
                # Its tests' writer may still get one back; every other agent is free after its last step.
                if self.owned(n) and op not in TEST_WRITERS and not any(map(self.owned, nodes[pos:])):
                    self.stand()
            else:
                raise Hold('unresolved Ada decision: ' + str(action))
            self.retire(frame, result, 'rule' if review.get('by_rule') else action)
        return outputs

    def produced_by(self, result):
        with self.lock:
            if result['actor'] not in self.state['producers']:
                self.state['producers'].append(result['actor'])

    def judgment_failed(self, node, run, frame, result):
        """A judge that changed what it judged proves nothing: the files are back, a fresh one is
        asked. A judgment that failed goes to Healing."""
        failed = self.failed(frame, result)
        self.record_step(frame, result, status='failed', judged=frame['judged_files'])
        with self.lock:
            self.state['gate_failures'].append(dict(address=node['address'], gates=failed,
                                                    edited=bool(result.get('edited'))))
        self.retire(frame, result, 'judgment failed')
        if result.get('edited'):
            self.note(f"{node['address']}: the judge changed files; they are back and a fresh judge is asked")
            self.retry(node, run)
            return
        notes = result.get('notes')
        self.spec_gaps(node, result.get('spec_gaps') or [])
        raise Fault(f"{node['address']}: not passed: {', '.join(failed)}", [dict(
            feature='ROOT', test='judgment ' + k, status='seen',
            error=notes.get(k) if isinstance(notes, dict) and notes.get(k) else notes,
            offender=dict(key=None, epoch=None, edge=None)) for k in failed])

    # Healing. Every offender goes one way: first a healer for each epoch or handoff that owns some,
    # all at once; then, for what is left or has no owner, Ariadne's ruling and a healer that knows it
    # and every earlier try. Horus lays each result in and runs the tests it can reach. It stays when
    # something red turned green and nothing green turned red. So it ends by itself: each repair that
    # stays leaves fewer reds, an offender is tried once at each place, and a cause is tried once.

    MENDS = ('Never-Built', 'Regression (Direct)', 'Regression (Collateral)')

    def late(self):
        """The jobs that judge the finished product; they run again after a repair."""
        chain = {*self.execution['follows'], *self.execution['follows'].values()}
        return [j for j, after in self.execution['after'].items() if chain & set(after) and j not in chain]

    def place(self, row):
        """The scope that owns an offender, or None."""
        found = row.get('offender') or {}
        if found.get('edge'):
            return next(('edge:' + e['id'] for e in self.manifest['crossings']
                         if [e['from'], e['to']] == list(found['edge'])), None)
        return 'card:' + found['epoch'] if found.get('epoch') in self.manifest['cards'] else None

    def heal(self, key, fault):
        """True when a repair stayed, so there is something new to judge."""
        with self.lock:
            rows = {named(r): r for r in (self.state.get('audit_report') or {}).get('rows', [])}
            left = {named(r): r for r in fault.offenders}
            for name, found in self.state['findings'].items():
                if found['status'] == 'open':
                    left.setdefault(f"{found['owner']}/finding {name}", dict(
                        feature=found['owner'], test='finding ' + name, status='seen', error=found['said'],
                        offender=dict(key=None, epoch=found['owner'], edge=None)))
        changed = False
        while left:
            jobs = self.swarm(left) or self.flash(key, left)
            if not jobs:
                break
            self.note(f"healing: {len(jobs)} at once: " + ', '.join(
                f"{j['scope']} ({len(j['rows'])})" for j in jobs))
            with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
                stayed = list(pool.map(lambda job: self.mend(key, job, rows), jobs))
            for job, good in zip(jobs, stayed):
                changed = changed or good
                for row in job['rows'] if good else ():
                    if row['status'] == 'seen':           # no test shows it: the next judge does
                        left.pop(named(row), None)
                        if row['test'].startswith('finding '):
                            with self.lock:
                                self.state['findings'][row['test'][8:]]['status'] = 'healed'
            left = {n: rows.get(n, r) for n, r in left.items() if rows.get(n, r)['status'] != 'green'}
        with self.lock:
            self.state['survivors'] = [dict(feature=r['feature'], test=r['test'],
                                            why=self.state['healing']['held'].get(n)) for n, r in left.items()]
            self.save()
        return changed

    def swarm(self, left):
        """Stage one: a job for every epoch or handoff that owns an offender nobody tried there."""
        book, groups = self.state['healing'], {}
        for name, row in left.items():
            scope = self.place(row)
            if scope and name not in book['held'] and row.get('born') != 'open':
                groups.setdefault(scope, []).append(row)
        mark = lambda scope, row: [named(row), row['offender'].get('key') or scope]
        new = {scope: rows for scope, rows in groups.items()
               if any(mark(scope, r) not in book['tried'] for r in rows)}
        # A handoff waits while one of its ends is being mended: that may be its fault too.
        jobs = [dict(scope=scope, rows=rows) for scope, rows in new.items() if not (
            scope.startswith('edge:') and {'card:' + c for c in self.touched(scope)[0]} & set(new))]
        with self.lock:
            for job in jobs:
                book['tried'] += [m for m in (mark(job['scope'], r) for r in job['rows'])
                                  if m not in book['tried']]
            self.save()
        return jobs

    def flash(self, key, left):
        """Stage two: Ariadne names the cause of what is left; each cause is tried once."""
        book, groups = self.state['healing'], {}
        for name, row in left.items():
            if name in book['held'] or row.get('born') == 'open':
                continue
            group = name if row['status'] == 'seen' else self.place(row) or f"{row['feature']} {row['status']}"
            groups.setdefault(group, []).append(row)
        if not groups:
            return []
        with ThreadPoolExecutor(max_workers=len(groups)) as pool:
            said = list(pool.map(lambda rows: self.rule_on(key, rows), groups.values()))
        jobs = []
        with self.lock:
            for rows, (ruling, why) in zip(groups.values(), said):
                marks = [[named(r), ruling['owner'], ruling['cause'], ruling['node']] for r in rows] if ruling else []
                if not ruling:
                    pass
                elif ruling['cause'] not in (*self.MENDS, 'Evidence Defect'):
                    why = f"{ruling['cause']}: {ruling['gap'] or ruling['why']}"
                    self.state.setdefault('spec_gaps', []).append(dict(
                        address=key, judgment=ruling['cause'], note=ruling['gap'] or ruling['why']))
                elif all(m in book['ruled'] for m in marks):
                    why = f"the same cause again: {ruling['cause']} in {ruling['node'] or ruling['owner']}: {ruling['why']}"
                else:
                    book['ruled'] += [m for m in marks if m not in book['ruled']]
                    jobs.append(dict(scope=ruling['scope'], rows=rows, ruling=ruling))
                    continue
                book['held'].update({named(r): why for r in rows})
            self.save()
        return jobs

    def tries(self, rows):
        with self.lock:
            return [t for r in rows for t in self.state['healing']['attempts'].get(named(r), [])]

    def outside(self, operator, scope, job, **more):
        """A step beside the compiled rail: a ruling, a heal, or a try of one."""
        with self.lock:
            count = self.state['healing'].setdefault('count', {})
            count[scope] = count.get(scope, 0) + 1
            return dict(self.book['operators'][operator], operator=operator, scope=scope, job=job,
                        requires=[], address=f'Healing/{scope}/{count[scope]:02}', **more), count[scope]

    def step(self, node, context):
        """Perform one step beside the rail; a step that is lost leaves no open ticket."""
        run, revision = self.manifest['execution'], self.manifest['authority']
        self.local.ticket, self.local.address = None, node['address']
        try:
            return self.perform(node, run, revision, context, {})[:2]
        except Exception:
            with self.lock:
                self.state['active'].pop(self.local.ticket, None)
                self.save()
            raise

    def rule_on(self, key, rows):
        """(Ariadne's ruling, None) or (None, why there is none)."""
        self.local.lane, why = key, set()
        scope = self.place(rows[0]) or 'ROOT'
        try:
            while True:
                node, _ = self.outside('ariadne.audit', scope, 'Healing')
                try:
                    frame, result = self.step(node, dict(survivor=dict(
                        rows=rows, attempts=self.tries(rows), epochs=self.manifest['cards'],
                        handoffs=[e['id'] for e in self.manifest['crossings']])))
                    try:
                        ruling = self.ruling(result)
                    finally:
                        self.record_step(frame, result)
                        self.retire(frame, result, 'ruling')
                    return ruling, None
                except Exception as error:
                    if str(error) in why:           # the same again: nothing new to ask
                        return None, f'no usable ruling: {error}'
                    why.add(str(error))
        finally:
            self.local.lane = None

    def mend(self, key, job, rows):
        """One healer, or a test's new author. True when what it made stays."""
        self.local.lane, scope, ruling = key, job['scope'], job.get('ruling')
        tests = bool(ruling) and ruling['cause'] == 'Evidence Defect'
        frame, result, stayed, seat = None, {}, False, None
        try:
            if tests:
                node, context = self.new_author(job)
            else:
                self.may_repair(scope.partition(':')[2])
                self.open_to_healing(scope, job['rows'])
                node, number = self.outside('horus.flash', scope, 'Healing')
                node['task'] = f'healing/{scope}' + (f'#{number}' if number > 1 else '')
                context = dict(offenders=job['rows'], attempts=self.tries(job['rows']),
                               **(dict(ruling=ruling) if ruling else {}))
            nodes, writes = self.touched(node['scope'])
            self.queue.add(node['task'], nodes, (), writes)
            frame, result = self.step(node, context)
            seat = frame['agent']['id']
            why = 'cut off: it wrote more without a finished change than any other healer' \
                if result.get('overflow') and not result.get('files') else None
            if not why:
                require(tests or result.get('actor'), 'unnamed healer')
                why = self.land(frame, result, job, rows, tests)
                stayed = why is None
        except Exception as error:              # a healer that is lost is a try that brought nothing
            why = str(error) if isinstance(error, Hold) else f'{type(error).__name__}: {error}'
        finally:
            self.stand()
            with self.lock:
                if frame:
                    self.record_step(frame, dict(result, files=sorted(result.get('files') or {}) if stayed else []),
                                     status='settled' if stayed else 'failed')
                    self.retire(frame, result, 'healed' if stayed else 'put back')
                for row in job['rows']:
                    self.state['healing']['attempts'].setdefault(named(row), []).append(dict(
                        agent=seat, at=scope or 'its test', files=sorted(result.get('files') or {}),
                        said=result.get('notes') or result.get('value'), stayed=stayed, why=why,
                        **(dict(ruling=ruling) if ruling else {})))
                self.save()
            self.local.lane = None
        return stayed

    def new_author(self, job):
        """Ariadne finds the test itself wrong: someone who did not write the code writes that one anew."""
        ruling = job['ruling']
        row = next((r for r in job['rows'] if ruling['test'] in (r['test'], named(r))), None) or (
            job['rows'][0] if len(job['rows']) == 1 else None)
        require(row and row['status'] != 'seen', 'the ruling names no test of these: ' + str(ruling['test']))
        scope = 'ROOT' if row['feature'] == 'ROOT' else 'card:' + row['feature']
        held = self.state['born'].get(scope)
        require(held, 'no frozen tests for ' + scope)
        mark = next((m for m in self.read(held['value'])['marks'] if m['test'] == row['test']), None)
        require(mark and mark['sentence'], 'its test lowers no sentence: ' + row['test'])
        require(mark['sentence'] not in self.kept_numbers(scope),
                'its test came from a row by rule, so the row would have to change: ' + row['test'])
        node, number = self.outside(held['writer'], scope, 'Testgen', part=True, mend={row['test']: dict(
            test=row['test'], number=mark['sentence'], why=[ruling['why']])})
        job.update(test=row['test'], feature=row['feature'], born=scope)
        return dict(node, task=f'testgen/{scope}#{number}'), dict(ruling=ruling)

    def reach(self, scope):
        """The features whose tests a change there can turn: itself, all that build on it, the whole app."""
        found, todo = {'ROOT'}, list(self.touched(scope)[1])
        while todo:
            name = todo.pop()
            if name not in found:
                found.add(name)
                todo += [e['to'] for e in self.manifest['crossings'] if e['from'] == name]
        return sorted(found)

    def land(self, frame, result, job, rows, tests):
        """Lay the files in and run what they reach. None when they stay, else why they were put back."""
        files = result.get('files')
        require(isinstance(files, dict) and files, 'no file came back')
        scope = job['born'] if tests else frame['scope']
        with self.landing:
            self.put_back()
            self.may_write(files, scope, tests)
            fresh = {p: Path(c).read_bytes() for p, c in files.items()}
            old = {p: Path(p).read_bytes() if Path(p).is_file() else None for p in files}
            with self.lock:
                owned, born = ({p: copy.deepcopy(self.state['owned'].get(p)) for p in files},
                               copy.deepcopy(self.state['born'].get(scope)))
            why = 'the test run did not finish'
            try:
                for p, raw in fresh.items():
                    Path(p).parent.mkdir(parents=True, exist_ok=True)
                    Path(p).write_bytes(raw)
                if tests:
                    self.one_test_only(files, job)
                new = {named(r): r for r in self.part(self.reach(scope))}
                green = lambda r: bool(r) and r['status'] == 'green'
                lost = [n for n, r in new.items() if not green(r) and green(rows.get(n))]
                won = [n for n, r in new.items() if green(r) and n in rows and not green(rows[n])]
                still = [r for r in job['rows'] if not green(new.get(named(r), r)) and r['status'] != 'seen']
                if lost:
                    why = 'it turned red: ' + '; '.join(f"{n}: {new[n].get('error')}" for n in lost)
                elif still and not won:
                    why = 'still red: ' + '; '.join(
                        f"{named(r)}: {new.get(named(r), r).get('error')}" for r in still)
                else:
                    why = None
            finally:
                if why is not None:
                    for p, raw in old.items():
                        if raw is None:
                            Path(p).unlink(missing_ok=True)
                        else:
                            Path(p).write_bytes(raw)
                    with self.lock:
                        for p, row in owned.items():
                            if row:
                                self.state['owned'][p] = row
                        if born:
                            self.state['born'][scope] = born
            if why is None:
                with self.lock:
                    rows.update(new)
                    if tests:
                        self.state['changes'].append(dict(feature=job['feature'], test=job['test'], file=sorted(files),
                                                          author=frame['agent']['id'], reason=job['ruling']['why']))
                    else:
                        self.own(files, frame)
                        self.produced_by(result)
                    self.save()
        return why

    def own(self, files, frame):
        """Whose files these are now, so that the next run and judge take them as they stand."""
        step = f"{frame['run']}/{frame['address']}#{frame['attempt']}"
        for p in files:
            self.state['owned'][p] = dict(sha=self.file_sha(p), step=step, scope=frame['scope'],
                                          operator=frame['operator'])
            self.hold_bytes(p)

    def hold_bytes(self, path):
        raw = Path(path).read_bytes()
        kept = self.store/hashlib.sha256(raw).hexdigest()
        if not kept.exists():
            kept.write_bytes(raw)

    def put_back(self):
        """A healer works on a copy. What it changed in the product or the tests itself goes back."""
        with self.lock:
            owned = {p: o['sha'] for p, o in self.state['owned'].items()}
        for p, sha in owned.items():
            if self.file_sha(p) == sha:
                self.hold_bytes(p)
            elif (self.store/sha).is_file():
                Path(p).write_bytes((self.store/sha).read_bytes())
                self.note('changed outside its copy, put back: ' + p)

    def may_write(self, files, scope, tests):
        """A healer writes in its own epoch's folder and never a test; a test's author only that file."""
        with self.lock:
            suites = {p: s for s, b in self.state['born'].items() for p in b['files']}
            owned = {p: o['scope'] for p, o in self.state['owned'].items() if p not in suites}
        writes = self.touched(scope)[1]
        mine = {str(Path(p).parent) for p, s in owned.items() if s and s != 'CUT' and self.touched(s)[1] == writes}
        for p, candidate in files.items():
            require(os.path.isabs(p) and self.file_sha(candidate), 'not a file: ' + str(candidate))
            if tests:
                require(suites.get(p) == scope, 'not a test file of ' + scope + ': ' + p)
                continue
            require(p not in suites, 'a frozen test may not be changed: ' + p)
            require(not self.state['owned'].get(p, {}).get('engine'), 'an engine wrote it from the rows, so no agent may change it: ' + p)
            require(p in owned and self.touched(owned[p])[1] == writes or p not in owned and (
                not mine or any(Path(p).is_relative_to(m) for m in mine)), f'not a file of {scope}: {p}')

    def one_test_only(self, files, job):
        """The new test keeps its name and passes the born filters; every other test is untouched."""
        scope = job['born']
        marks = lambda: {m['test']: m['sha'] for m in self.read(self.state['born'][scope]['value'])['marks']}
        before = marks()
        with self.lock:
            for p in files:
                self.state['owned'][p]['sha'] = self.file_sha(p)
                self.hold_bytes(p)
        self.testgen_current(scope)
        after = marks()
        moved = sorted(n for n in before.keys() | after.keys() if before.get(n) != after.get(n))
        require(moved == [job['test']], 'more than the one test was changed: ' + ', '.join(moved))

    def part(self, names):
        """The rows of these features and their handoffs, as the files stand."""
        node = next(n for n in self.execution['nodes']
                    if n['operator'] == 'horus.run_suite' and n['scope'] == 'ROOT')
        frame, result = self.step(dict(node, address=node['address'] + '/part', only=names), {})
        self.record_step(frame, result)
        self.retire(frame, result, 'rule')
        return self.report_body(result)['rows']

    def run(self, capacity=None):
        """capacity is how many workers the host can run at once; unstated means it can scale."""
        with self.lock:
            require(not self.state.get('started'), 'reconcile existing run')
            self.state['started'] = True
            self.save()
        return self.drive(capacity)

    def resume(self, capacity=None):
        """Skip accepted work; rerun deferred and waiting lanes at their saved position."""
        with self.lock:
            require(self.state.get('started') and not self.state['complete'], 'nothing to resume')
            # Tickets still active were interrupted: their effect is unknown.
            for ticket, row in list(self.state['active'].items()):
                self.defer(row['lane'] or row['address'], row['address'], 'interrupted', True)
            self.carried_out()
            for key, held in list(self.state['deferred'].items()):
                if (self.state.get('backup', {}).get(key) or {}).get('aside'):
                    continue
                if held['reconcile'] and not all(
                        self.reconcile and self.reconcile(t, dict(row)) is True
                        for t, row in held['active'].items()):
                    continue
                del self.state['deferred'][key]
            self.state['partial'] = None
            self.save()
        return self.drive(capacity)

    def defer(self, key, address, reason, reconcile):
        """Hold one lane: keep its tickets and saved outputs out of the active set."""
        with self.lock:
            tickets = {t: row for t, row in self.state['active'].items() if row['lane'] == key}
            for t in tickets:
                del self.state['active'][t]
            old = self.state['deferred'].get(key, {})
            self.state['seq'] = self.state.get('seq', 0) + 1
            self.state['deferred'][key] = dict(
                seq=self.state['seq'], address=address, reason=reason, reconcile=reconcile or old.get('reconcile', False),
                ticket=next(reversed(tickets), None), active=dict(old.get('active', {}), **tickets))
            self.note(f'held {key} at {address}: {reason}')
            self.save()

    def lanes(self):
        result = {job: {} for job in self.execution['after']}
        for n in self.execution['nodes']:
            result[n['job']].setdefault(n['scope'], []).append(n)
        return result

    def done(self, nodes):
        return all(n['address'] in self.state['accepted'] for n in nodes)

    def blocked(self, lanes, job, scope, waiting):
        """Name what keeps this lane from ever starting while other lanes stay held."""
        if scope == 'CUT':
            return None
        held = set(self.state['deferred']) | waiting
        operators = {n['operator'] for n in lanes[job][scope]}
        if 'horus.deliver' in operators and self.open_findings():
            return 'unanswered finding'
        jobs = list(lanes)
        for name in jobs[:jobs.index(job)]:
            if name + '/admission' in held:
                return name + '/admission'
        if job != jobs[0]:
            for key in held:
                if key.startswith(jobs[0] + '/'):
                    return key
        for needed in lanes[job][scope][0]['requires']:
            key = needed.rsplit('/', 1)[0]
            if key in held:
                return key
        kind, _, name = scope.partition(':')
        cards = []
        if kind == 'card':
            cards = [name]
        elif kind == 'edge':
            cards = [e[end] for e in self.manifest['crossings'] if e['id'] == name
                     for end in ('from', 'to')]
        elif kind == 'GRAPH' or operators & {
                'examiner.independent', 'horus.reduce', 'horus.deliver'}:
            return next(iter(sorted(held)), None)
        for key in held:
            if key.partition('/')[2] in ['card:' + c for c in cards]:
                return key
        return None

    def work(self, key, nodes, run, revision, context):
        self.local.lane, self.local.address, self.local.seat = key, nodes[0]['address'], None
        done = False
        try:
            if key.startswith('Testgen/'):
                self.rows_first(nodes[0]['scope'])
            results = self.lane(nodes, run, revision, context, saved=key)
            if key.startswith('Build/card:'):
                self.check_built(nodes[0]['scope'], nodes[-1])
            done = True
        except Fault as fault:
            try:
                if self.heal(key, fault):
                    self.judge_again()
                    return
                left = self.state.get('survivors') or []
                self.defer(key, self.local.address, f'{fault}; healing is through, left: ' + '; '.join(
                    f"{r['feature']}/{r['test']}: {r['why'] or 'open'}" for r in left), False)
            except Hold as error:
                self.defer(key, self.local.address, str(error), False)
        except Hold as error:
            self.defer(key, self.local.address, str(error), isinstance(error, Uncertain))
        else:
            with self.lock:
                self.state['accepted'].update(results)
                self.state.get('rulings', {}).pop(key, None)    # that stall is over
                self.state.get('backup', {}).pop(key, None)
                self.save()
        finally:
            self.stand(done)
            self.local.lane = None

    def judge_again(self):
        """The product changed: whatever judged it before judges it afresh."""
        with self.lock:
            late = self.late()
            for key in {a.rsplit('/', 1)[0] for a in self.state['accepted']} | set(self.state['saved']):
                if key.split('/')[0] in late:
                    self.discard(key)
            for job in late:
                self.state['jobs'].pop(job, None)
            self.state.pop('report', None)
            self.save()

    def context(self, lanes, job, scope, waiting):
        prior = self.execution['after'][job]
        admitted = [p for p in self.state['accepted'] if p.split('/')[0] in prior]
        kind, _, name = scope.partition(':')
        followed = self.execution['follows'].get(job)
        if followed:
            # From the job it follows, a lane takes its own scope only, or a handoff's two ends.
            mine = {scope} if kind != 'edge' else {
                'card:' + e[end] for e in self.manifest['crossings'] if e['id'] == name
                for end in ('from', 'to')}
            admitted = [p for p in admitted
                        if not p.startswith(followed + '/') or p.split('/')[1] in mine]
        if kind in ('card', 'edge'):
            # Its own lane in full, and the final result of each declared crossing neighbour.
            own = [p for p in admitted if p.split('/')[1] == scope]
            neighbours = [e['from'] for e in self.manifest['crossings'] if e['to'] == name]
            if kind == 'edge':
                neighbours = [e[end] for e in self.manifest['crossings'] if e['id'] == name
                              for end in ('from', 'to')]
            last = {}
            for p in admitted:
                if p.split('/')[1] in ['card:' + c for c in neighbours]:
                    last[p.rsplit('/', 1)[0]] = max(p, last.get(p.rsplit('/', 1)[0], p))
            inputs = {p: self.put(p, self.state['accepted'][p])
                      for p in own + sorted(last.values())}
        else:
            inputs = self.bundle(admitted)
        context = dict(predecessors={j: self.put(j + '/admission', a)
                                     for j, a in self.state['jobs'].items()},
                       admitted_inputs=inputs)
        if scope == 'CUT':
            # The whole job, accepted and held alike, by reference.
            context.update(
                cut=self.bundle(k for k in self.state['accepted'] if k.startswith(job + '/')),
                residuals=sorted(k for k in set(self.state['deferred']) | waiting
                                 if k.startswith(job + '/')),
                suites=dict(self.state['suites']),
                gate_failures=list(self.state['gate_failures']),
                findings=copy.deepcopy(self.state['findings']))
        if any(n['operator'] == 'horus.deliver' for n in lanes[job][scope]):
            context['findings'] = copy.deepcopy(self.state['findings'])
        return context

    def admit(self, lanes, job, run, revision, waiting):
        results = self.bundle(k for k in self.state['accepted'] if k.startswith(job+'/'))
        residuals = sorted(k for k in set(self.state['deferred']) | waiting
                           if k.startswith(job+'/'))
        frame = dict(ticket=uuid4().hex, address=job, run=run, revision=revision,
                     attempt=1, identity=self.execution['identity'], output='admission',
                     results=results, residuals=residuals, no_enumeration=NO_ENUMERATION)
        if self.code_first:
            with self.lock:
                self.state['jobs'][job] = dict(decision='accept', current=True,
                                               evidence='rule: code first', residuals=residuals)
                self.save()
            receipting(self, lambda ledger: ledger.close(self._receipt_rule(
                ledger, f'rule/{run}/{job}/admit',
                ['R.run', 'R.bound', 'L.admit', 'L.disposition'],
                dict(run=run, address=job, revision=revision, operator='ada.checkpoint'),
                'admit', 'lovelace')))
            return
        self.local.lane, self.local.address = job + '/admission', job
        try:
            admission = self.invoke('lovelace','ada.checkpoint',frame,'admit')
            require(admission.get('decision')=='accept' and admission.get('current') is True,
                    'Ada withheld job')
        except Hold as error:
            self.defer(job + '/admission', job, str(error), isinstance(error, Uncertain))
        else:
            with self.lock:
                self.state['jobs'][job] = admission
            self.retire(frame,admission,'admit')
        finally:
            self.local.lane = None

    def drive(self, capacity):
        try:
            return self._drive(capacity)
        finally:
            if self.queue:
                with self.lock:
                    found = self.state['swarm'] = self.queue.record(len(self.manifest['cards']))
                    self.save()
                self.note(f"queue: {found['dispatches']} jobs, {found['started']} agents, {found['most_at_once']} at "
                          f"work at once, idle {found['idle_share']:.0%}")
            receipting(self, RECEIPTS.Ledger.flush)

    def _drive(self, capacity):
        run = self.manifest['execution']
        rev = self.manifest['authority']
        lanes = self.lanes()
        every = sum(map(len, lanes.values()))
        self.capacity = max(1, min(capacity or every, every))       # calls at once: what the host states
        self.limit, self.limited, self.alone, self.probe_after = self.capacity, False, False, 0
        self.fill_queue()
        if self.capacity == 1:
            self.say_single('the host states a width of 1')
        # One thread per lane; the queue decides who works, the slots how many calls run.
        with ThreadPoolExecutor(max_workers=every) as pool:
            flying = {}
            while True:
                waiting, progressed = set(), False
                for job, prior in self.execution['after'].items():
                    ready, grew = [], True
                    while grew:
                        grew = False
                        for scope, nodes in lanes[job].items():
                            key = job + '/' + scope
                            if key in waiting or key in self.state['deferred'] or self.done(nodes) \
                                    or key in flying.values():
                                continue
                            if self.blocked(lanes, job, scope, waiting):
                                waiting.add(key)
                                grew = True
                    # While lanes run, only those of one epoch or one handoff start beside them.
                    chain = {*self.execution['follows'], *self.execution['follows'].values()}
                    early = bool(flying) and job in chain
                    pending = [job + '/' + s for s, some in lanes[job].items() if not (
                        job + '/' + s in waiting or job + '/' + s in self.state['deferred'] or self.done(some))]
                    for scope, nodes in lanes[job].items():
                        key = job + '/' + scope
                        rows = job == 'Testgen' and scope == 'ROOT' and self.undecided(scope)
                        if key in waiting or key in self.state['deferred'] or self.done(nodes) \
                                or key in flying.values() or (early and ':' not in scope and not rows) \
                                or rows and self.waits_for_rows(job, scope, pending):
                            continue
                        if scope == 'CUT':
                            # Settle starts once every lane it waits on is terminal.
                            needed = {a.rsplit('/', 1)[0] for a in nodes[0]['requires']}
                            if all(k in waiting or k in self.state['deferred']
                                   or self.done(lanes[job][k.split('/')[1]]) for k in needed):
                                ready.append((key, scope, nodes))
                        elif set(nodes[0]['requires']) <= self.state['accepted'].keys():
                            ready.append((key, scope, nodes))
                    for key, scope, nodes in ready:
                        with self.lock:
                            context = self.context(lanes, job, scope, waiting)
                        flying[pool.submit(self.work, key, nodes, run, rev, context)] = key
                    if flying:
                        if job in self.state['jobs'] or job in self.execution['follows'].values():
                            continue    # a job after this one may have ready lanes too
                        break
                    for scope, nodes in lanes[job].items():
                        key = job + '/' + scope
                        require(key in waiting or key in self.state['deferred']
                                or self.done(nodes), 'blocked join')
                    # A job is admitted with whatever it accepted plus its residual list.
                    if (job not in self.state['jobs']
                            and job + '/admission' not in self.state['deferred']
                            and any(k.startswith(job+'/') for k in self.state['accepted'])):
                        require(all(p in self.state['jobs'] or any(
                                k.startswith(p+'/') for k in set(self.state['deferred']) | waiting)
                                for p in prior), 'missing admission')
                        self.admit(lanes, job, run, rev, waiting)
                        progressed = True
                        break
                if flying:
                    # Refill as each lane returns, without waiting for the others.
                    for future in wait(flying, return_when=FIRST_COMPLETED).done:
                        del flying[future]
                        future.result()
                    continue
                if not progressed:
                    break
        require(not self.state['active'],'outstanding work')
        if self.state['deferred'] or any(f['edited'] for f in self.state['gate_failures']):
            try:
                self.audit_stalls()
            except Exception as error:          # an audit never changes what the run does
                self.note(f'ariadne could not audit: {type(error).__name__}: {error}')
        if self.state['deferred'] or waiting:
            self.partial(lanes, run, rev, waiting)
        self.state['complete']=True
        self.save()
        return self.state['jobs']

    def partial(self, lanes, run, revision, waiting):
        """Keep the accepted work and residuals local for resumption."""
        residuals = [dict(lane=k, state='deferred', address=v['address'], reason=v['reason'])
                     for k, v in sorted(self.state['deferred'].items())]
        lanes = self.lanes()
        for k in sorted(waiting):
            job, _, scope = k.partition('/')
            # Name the held lane at the root of the wait, not another lane that is also waiting.
            on = self.blocked(lanes, job, scope, set()) if scope in lanes.get(job, {}) else None
            residuals.append(dict(lane=k, state='waiting',
                                  on=on or ', '.join(sorted(self.state['deferred'])[:3])))
        residuals += [dict(finding=k, state='unanswered', owner=self.state['findings'][k]['owner'],
                           reason='unanswered finding: ' + k) for k in self.open_findings()]
        # A withheld release must not fall through to a second shipping channel.
        self.state['partial'] = dict(residuals=residuals, shipped=None,
                                     accepted=sorted(self.state['accepted']),
                                     refused='unqualified release',
                                     continuation=self.put('continuation', dict(
                                         accepted=self.bundle(self.state['accepted']),
                                         residuals=residuals)))
        self.save()
        reasons = [f"{r['lane']}: {r['reason']}" if 'lane' in r else r['reason']
                   for r in residuals if 'reason' in r]
        reasons += [f"{r['lane']} waits for {r['on']}" for r in residuals if r.get('state') == 'waiting']
        raise Hold(f"partial: {len(residuals)} residuals; " + '; '.join(reasons))
