"""Contract receipts: one record for each contract in force on each exchange.

An exchange is one handoff. Horus opens it, judges its contracts from what it observed, and closes
it, which writes one line per contract to the canary box. A contract nobody judged reads HOLD,
never PASS. Receipts record only: nothing here raises into the run or changes what it does.
The contract list and every position's reply contract are Legis's references/contracts.json.
"""
import hashlib
import json
import os
import threading
import time
from pathlib import Path

PASS, HOLD, FAIL = 'PASS', 'HOLD', 'FAIL'
SCHEMA = 'contract.receipt/v1'
IN = ('IN.size', 'IN.tools', 'IN.budget', 'IN.pins', 'IN.told')
LOVELACE = dict(select=('L.select', 'L.disposition'), review=('L.decision', 'L.disposition'),
                admit=('L.admit', 'L.disposition'))
# Contracts no check exists for yet.
UNCHECKED = ('R.noenum', 'R.rules', 'C.frozen', 'audit.delivered', 'chiron.guards')
BASIS = {'IN.tools': 'host', 'R.bound': 'word', 'R.current': 'word', 'A.author': 'word',
         'G.judgments': 'word', 'suite.green': 'word', 'suite.blank_red': 'word',
         'canary.reader': 'word', 'canary.matrix': 'word', 'L.select': 'word', 'L.admit': 'word',
         'G.records': 'record', 'born.report': 'record', 'born.marks': 'record',
         'report.complete': 'record', 'report.green': 'record', 'exam.witness': 'record',
         'deliver.effect': 'record', 'arch.coverage': 'record', 'P.input': 'parallax',
         'P.causal': 'parallax', 'P.obligations': 'parallax', 'P.verdict': 'parallax'}
OCCURRENCE = ('ticket', 'revision', 'operator', 'address', 'attempt', 'run', 'scope', 'phase')


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                      default=str).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def now():
    return time.time_ns() // 1_000_000


def occurrence(frame, phase=None):
    found = {k: frame.get(k) for k in OCCURRENCE}
    found['phase'] = phase
    return found


class Book:
    """The keyed contract file."""

    def __init__(self, path, hashing):
        self.data = json.loads(Path(path).read_bytes())
        self.contracts = self.data['contracts']
        self.positions = self.data['positions']
        self.hashing = hashing
        self._keys = {}

    def mint(self, namespace, kind, name):
        return self.hashing.mint(namespace, kind, hashlib.sha256(name.encode()).hexdigest()[:32])['key']

    def key(self, name):
        if name not in self._keys:
            entry = self.contracts[name]
            self._keys[name] = self.mint('contract', entry['kind'], name) + '@' + digest(entry)
        return self._keys[name]

    def position(self, operator, frame, phase):
        """The entry in force for this operator, as this frame and phase use it."""
        if operator == 'ada.checkpoint':
            return self.data['lovelace'].get(phase) or self.positions[operator]
        entry = self.positions.get(operator) or dict(instruction='', reply={}, contracts=[])
        if frame.get('report') and frame.get('suites') and 'report' in entry:
            return dict(entry['report'])
        if 'child' in frame and 'healing' in entry:
            return dict(entry['healing'])
        if phase == 'blank' and 'blank_contracts' in entry:
            return dict(entry, contracts=entry['blank_contracts'])
        return entry

    def names(self, operator, frame, phase, rules=False):
        """Every contract in force for one exchange, in the order it is written."""
        if phase in LOVELACE:
            return [*IN, 'R.run', 'R.bound', *LOVELACE[phase]]
        names = [*IN, 'R.run', 'R.bound', 'R.output']
        if phase == 'execute':
            names += ['R.readonce', 'R.current']
            if operator not in ('horus.flash', 'megistus.gate_repair'):
                names.append('R.revision')
        names += self.position(operator, frame, phase)['contracts']
        if operator != 'hecate.enumerate':
            names.append('R.noenum')
        if rules:
            names.append('R.rules')
        return names

    def reply_contract(self, operator, frame, phase):
        """What the worker is told: the same entry the reply is judged by."""
        entry = self.position(operator, frame, phase)
        envelope = self.data['envelope'].get(phase, self.data['envelope']['execute'])
        must = [dict(name=n, key=self.key(n), text=self.contracts[n]['text'])
                for n in self.names(operator, frame, phase)
                if self.contracts.get(n, {}).get('text')]
        key = self.mint('contract', 'position', operator) + '@' + digest(entry)
        return dict(key=key, instruction=entry['instruction'],
                    reply=dict(envelope, **entry.get('reply', {})), must_hold=must)


class Exchange:
    def __init__(self, eid, names, where, giver, taker, parent, patron, mode):
        self.id, self.names, self.occurrence = eid, list(names), where
        self.giver, self.taker, self.parent = giver, taker, parent
        self.patron, self.mode = patron or taker, mode
        self.verdicts, self.refs = {}, dict(request=None, reply=None, evidence=[])
        self.start, self.spec_line, self.closed = now(), None, False
        self.node = None      # a callable giving the step's AST node once it is recorded


class Ledger:
    """Open exchanges and the append-only file they close into."""

    def __init__(self, folder, book, note):
        self.book, self.note = book, note
        self.path = Path(folder) / 'records.jsonl'
        self.lock = threading.RLock()
        self.open_ones, self.used, self.latest, self.noted = {}, {}, {}, set()
        self.revisions = set()     # revisions flash has handed back
        self.previous = None
        try:
            if self.path.is_file():
                for line in self.path.read_bytes().splitlines():
                    self.previous = hashlib.sha256(line).hexdigest()
                    base = json.loads(line)['record']['exchange']
                    head, mark, number = base.rpartition('#')
                    if not (mark and number.isdigit()):
                        head, number = base, '1'
                    self.used[head] = max(self.used.get(head, 0), int(number))
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.complain(error)

    def complain(self, error):
        text = f'contract receipts: {type(error).__name__}: {error}'
        if text not in self.noted:
            self.noted.add(text)
            self.note(text[:500])

    def open(self, eid, names, where, taker, giver='horus', parent=None, patron=None,
             mode='worker', key=None):
        with self.lock:
            count = self.used.get(eid, 0) + 1
            self.used[eid] = count
            x = Exchange(eid if count == 1 else f'{eid}#{count}', names, where, giver, taker,
                         parent, patron, mode)
            self.open_ones[x.id] = x
            if key:
                self.latest[key] = x
            return x

    def of(self, ticket, phase):
        return self.latest.get((ticket, phase))

    def judge(self, x, name, verdict, reason=None, basis=None):
        """The first judgement of a contract stands."""
        if x is None or x.closed or name not in x.names or name in x.verdicts:
            return
        if verdict != PASS and reason is None:
            reason = 'not checked' if verdict == HOLD else 'check failed'
        x.verdicts[name] = (verdict, None if verdict == PASS else str(reason)[:500],
                            basis or BASIS.get(name, 'rail'))

    def check(self, x, name, test, reason, basis=None):
        self.judge(x, name, PASS if test else FAIL, None if test else reason, basis)

    def add(self, x, *names):
        if x is not None and not x.closed:
            at = x.names.index('R.noenum') if 'R.noenum' in x.names else len(x.names)
            x.names[at:at] = [n for n in names if n not in x.names]

    def unjudged(self, x, name):
        if x.mode == 'rule':
            return HOLD, 'passed by rule', 'rule'
        if name in UNCHECKED:
            return HOLD, 'no check exists', 'none'
        if name == 'F.canary':
            return HOLD, 'the step was not recorded', 'none'
        return HOLD, 'not reached', 'none'

    def close(self, x):
        with self.lock:
            if x is None or x.closed:
                return
            x.closed = True
            self.open_ones.pop(x.id, None)
            try:
                self.write(x)
            except Exception as error:      # a receipt never changes a run
                self.complain(error)

    def write(self, x):
        lines = []
        previous = self.previous
        node = x.node() if x.node else None
        for name in x.names:
            verdict, reason, basis = x.verdicts.get(name) or self.unjudged(x, name)
            entry = self.book.contracts[name]
            record = dict(schema=SCHEMA, contract=self.book.key(name), name=name, io=entry['io'],
                          exchange=x.id, parent=x.parent, occurrence=x.occurrence, giver=x.giver,
                          taker=x.taker, verdict=verdict, basis=basis, reason=reason, refs=x.refs,
                          after=None, at_ms=now())
            if name == 'R.run':
                ran = x.mode != 'rule' and verdict == PASS
                bound = x.verdicts.get('R.bound', (PASS,))[0]
                outcome = 'ruled' if x.mode == 'rule' else 'crashed' if verdict == FAIL \
                    else 'held_before_send' if verdict == HOLD \
                    else 'refused' if bound == FAIL else 'returned'
                record['ran'] = dict(patron=x.patron, mode=x.mode, ran=ran, node=node,
                                     spec_line=x.spec_line,
                                     unplaced=None if node else 'no recorded node',
                                     start_ms=x.start, end_ms=record['at_ms'], outcome=outcome)
            key = self.book.mint('receipts', 'receipt', f'{x.id}/{name}') + '@' + digest(record)
            line = canonical(dict(prev=previous, key=key, record=record))
            previous = hashlib.sha256(line).hexdigest()
            lines.append(line + b'\n')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, 'ab') as handle:
            handle.write(b''.join(lines))
        self.previous = previous

    def close_ticket(self, ticket):
        with self.lock:
            for x in [x for x in self.open_ones.values() if x.occurrence.get('ticket') == ticket]:
                self.close(x)

    def flush(self):
        with self.lock:
            for x in list(self.open_ones.values()):
                self.close(x)

    def nested(self, parent, suffix, verdicts, patron, mode='script'):
        """A whole exchange inside another, judged and closed at once.

        `verdicts` is [(name, verdict, reason, basis)]."""
        if parent is None:
            return
        x = self.open(f'{parent.id}/{suffix}', [v[0] for v in verdicts], parent.occurrence,
                      parent.taker, parent=parent.id, patron=patron, mode=mode)
        x.spec_line = parent.spec_line
        for name, verdict, reason, basis in verdicts:
            self.judge(x, name, verdict, reason, basis)
        self.close(x)


def read_cases(cases):
    if not (isinstance(cases, list) and cases and all(
            isinstance(c, dict) and isinstance(c.get('id'), str)
            and c.get('result') in ('passed', 'failed', 'skipped') for c in cases)
            and len({c['id'] for c in cases}) == len(cases)):
        return None
    return {c['id']: c['result'] for c in cases}


def judge_reply(ledger, x, host, frame, reply, phase):
    """Every check that needs only the reply, the frame and what the host already holds.

    Each is judged on its own, so one failure never hides another."""
    op = frame.get('operator') or 'ada.checkpoint'
    if not isinstance(reply, dict):
        ledger.judge(x, 'R.bound', FAIL, 'the reply is not an object')
        return
    same = reply.get('ticket') == frame.get('ticket')
    ledger.check(x, 'R.bound', same and bool(reply.get('evidence')) and reply.get('consumed') is True,
                 'missing evidence, unconsumed or wrong ticket', None if same else 'rail')
    if phase in LOVELACE:
        word = reply.get('decision')
        if phase == 'select':
            ledger.check(x, 'L.select', word == 'dispatch' and bool(reply.get('imminent'))
                         and bool(reply.get('epochal')), 'dispatch withheld')
        elif phase == 'admit':
            ledger.check(x, 'L.admit', word == 'accept' and reply.get('current') is True,
                         'job withheld')
        else:
            branches = host.book['branches']
            needs = dict(accept=(), repeat=('counterexample',), heal=('owner', 'readers'),
                         **{b: ('new_premise',) for b in branches})
            needs['released'] = ('new_premise', 'release_condition')
            known = isinstance(word, str) and word in needs
            ledger.check(x, 'L.decision', known and all(reply.get(f) for f in needs[word]),
                         'not an allowed decision with its fields')
        return
    ledger.check(x, 'R.output', reply.get('output') == frame.get('output') and 'value' in reply,
                 'wrong output')
    ledger.check(x, 'R.current', reply.get('current') is True, 'current is not true')
    ledger.check(x, 'R.revision', reply.get('revision') == frame.get('revision'), 'stale revision')
    for name in list(x.names if x else ()):
        judge = JUDGES.get(name)
        if not judge:
            continue
        try:
            found = judge(ledger, host, frame, reply)
        except Exception as error:      # an unreadable record or a failed check
            found = (FAIL, str(error))
        if found is not None:
            ledger.judge(x, name, *found)


def outcome(test, reason):
    return (PASS, None) if test else (FAIL, reason)


def author(ledger, host, frame, reply):
    return outcome(isinstance(reply.get('actor'), str) and bool(reply['actor']), 'unnamed actor')


def files(ledger, host, frame, reply):
    found = reply.get('files')
    must = frame['operator'] in ('megistus.testgen', 'megistus.root_integration_testgen')
    if not isinstance(found, (list, dict)) or (must and not found):
        return FAIL, 'the reply names no files'
    return outcome(all(isinstance(p, str) and os.path.isabs(p) and os.path.isfile(p) for p in found),
                   'a named path is not an existing absolute file')


def witness_file(ledger, host, frame, reply):
    found = reply.get('files')
    return outcome(isinstance(found, (list, dict)) and any(
        str(p).endswith('.witness.json') for p in found), 'no witness file among the files')


def flash_revision(ledger, host, frame, reply):
    new = reply.get('revision')
    fresh = isinstance(new, str) and bool(new) and new != frame.get('revision') \
        and new not in ledger.revisions
    if fresh:
        ledger.revisions.add(new)
    return outcome(fresh, 'unchanged correction')


def repair_independent(ledger, host, frame, reply):
    why = frame.get('gate_failure') or {}
    if 'sha256' in why:
        why = host.read(why)
    return outcome(reply.get('current') is True and bool(reply.get('actor'))
                   and reply['actor'] != why.get('judge') and not reply.get('stall'),
                   'not current, unnamed, by the judge or stalled')


def judgments(ledger, host, frame, reply):
    failed = host.failed(frame, reply)
    return outcome(not failed, 'not passed: ' + ', '.join(failed))


def records(ledger, host, frame, reply):
    passed = [k for k in host.guards['megistus'] if reply.get(k) == 'PASS']
    if not passed:
        return HOLD, 'no PASS to back'
    for k in passed:
        host.receipt((reply.get('records') or {}).get(k), frame, 'gate', k)
    return PASS, None


def claim(ledger, host, frame, reply):
    return outcome(reply.get('claim') == frame.get('address'), 'wrong claim')


def tree(ledger, host, frame, reply):
    row = host.record(reply['value']) if host.record and isinstance(reply.get('value'), str) else None
    if not (isinstance(row, dict) and isinstance(row.get('bytes'), bytes)
            and hashlib.sha256(row['bytes']).hexdigest() == row.get('sha256')):
        return FAIL, 'unresolved case list'
    host.bounded(json.loads(row['bytes']))
    return PASS, None


def suite_frozen(ledger, host, frame, reply):
    return outcome(reply.get('suite') == (frame.get('suite') or {}).get('sha256'),
                   'suite is not the frozen tests')


def suite_green(ledger, host, frame, reply):
    found = read_cases(reply.get('cases'))
    return outcome(found is not None and 'failed' not in found.values()
                   and 'passed' in found.values(), 'no passing run of the suite')


def independent(ledger, host, frame, reply):
    return outcome(bool(reply.get('actor')) and reply['actor'] not in host.state['producers'],
                   'not run by an independent actor')


def report_body(host, reply):
    reference = reply.get('report')
    row = host.record(reference) if host.record and isinstance(reference, str) else None
    if not (row and hashlib.sha256(row['bytes']).hexdigest() == row.get('sha256')):
        raise ValueError('unresolved report record')
    return json.loads(row['bytes'])['rows']


def report_complete(ledger, host, frame, reply):
    rows = report_body(host, reply)
    tested = {r['feature'] for r in rows if r['test'] != 'wiring'}
    wired = {r['feature'] for r in rows if r['test'] == 'wiring'}
    return outcome(set(host.manifest['cards'] + ['ROOT']) <= tested and
                   {f"{e['from']}-{e['to']}" for e in host.manifest['crossings']} <= wired,
                   'the report leaves out a card or crossing')


def report_green(ledger, host, frame, reply):
    rows = report_body(host, reply)
    return outcome(bool(rows) and all(r['status'] == 'green' for r in rows), 'a row is not green')


def exam_witness(ledger, host, frame, reply):
    host.receipt(reply.get('independent_witness'), frame, 'witness')
    return PASS, None


def exam_independent(ledger, host, frame, reply):
    try:
        witness = host.receipt(reply.get('independent_witness'), frame, 'witness')
    except Exception:
        return HOLD, 'no witness record to read'
    producers = host.state['producers']
    return outcome(bool(producers) and witness['actor'] not in producers,
                   'examiner is not independent of the producer')


def no_findings(ledger, host, frame, reply):
    return outcome(not host.open_findings(), 'a finding is open')


def effect(ledger, host, frame, reply):
    host.receipt(reply.get('recipient_effect'), frame, 'effect')
    return PASS, None


def findings(ledger, host, frame, reply):
    host.reported(reply)
    return PASS, None


def grant(ledger, host, frame, reply):
    return outcome(all(reply.get(k) for k in host.guards['flash'])
                   and reply.get('owner') == frame['child']['owner']
                   and reply.get('original_revision') == frame.get('revision'),
                   'missing finding or grant, or not the child\'s owner and revision')


def reader(ledger, host, frame, reply):
    return outcome(reply.get('reader') == frame['scope'][7:] and bool(reply.get('receipt')),
                   'wrong reader observation')


def matrix(ledger, host, frame, reply):
    return outcome(bool(reply.get('matrix')) and (frame['scope'] != 'JOIN'
                   or reply.get('clear') is True), 'unsettled population')


def readers(ledger, host, frame, reply):
    return outcome(reply.get('readers') == frame['child']['readers'], 'reader mismatch')


def caller(ledger, host, frame, reply):
    return outcome(reply.get('caller_ticket') == frame['caller']['ticket']
                   and reply.get('healing_run') == frame.get('run'), 'wrong healing return')


JUDGES = {'A.author': author, 'F.files': files, 'testgen.witness': witness_file,
          'flash.revision': flash_revision, 'repair.independent': repair_independent,
          'G.claim': claim, 'G.judgments': judgments, 'G.records': records, 'enum.tree': tree,
          'suite.frozen': suite_frozen, 'suite.green': suite_green,
          'suite.independent': independent, 'report.complete': report_complete,
          'report.green': report_green, 'exam.witness': exam_witness,
          'exam.independent': exam_independent, 'deliver.no_findings': no_findings,
          'deliver.effect': effect, 'reaper.findings': findings, 'reaper.grant': grant,
          'canary.reader': reader, 'canary.matrix': matrix, 'reopen.readers': readers,
          'rejoin.caller': caller}


def parallax_verdicts(frame, data, result):
    """The four contracts of a Parallax cast, from what was read and what it returned."""
    reason = result.get('reason')
    bound = isinstance(data, dict) and data.get('ticket') == frame.get('ticket') \
        and data.get('revision') == frame.get('revision') \
        and data.get('operator') == frame.get('operator')
    trace = result.get('trace') or {}
    root = trace.get(data.get('root')) if bound else None
    obligations = root['verdict'] if root else HOLD
    rows = [('P.input', PASS if bound else HOLD, None if bound else reason or 'missing evidence')]
    for name, verdict in (('P.causal', result.get('causal', HOLD)), ('P.obligations', obligations),
                          ('P.verdict', result.get('verdict', HOLD))):
        rows.append((name, verdict, None if verdict == PASS else reason or 'Parallax ' + verdict))
    return [(n, v, r, 'parallax') for n, v, r in rows]
