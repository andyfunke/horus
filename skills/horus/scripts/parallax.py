"""Ada casts Parallax. The host authenticates evidence and serializes each observer."""
from collections import defaultdict
from graphlib import TopologicalSorter
from heapq import heappop, heappush


def _name(value):
    if not isinstance(value, str) or not value:
        raise ValueError("expected a nonempty identifier")
    return value


class Circuit:
    """Named Boolean expressions, with exact initial inputs and sparse updates."""

    def __init__(self, outputs, initial):
        self._gates = []
        self._users = defaultdict(list)
        self._values = {}
        intern = {}

        def emit(expr):
            if isinstance(expr, str):
                self._values[_name(expr)] = None
                return expr
            if not isinstance(expr, (tuple, list)) or not expr:
                raise ValueError("expected expression")
            op, *args = expr
            if op not in ("not", "and", "or") or len(args) != (1 if op == "not" else 2):
                raise ValueError("invalid operator or arity")
            inputs = tuple(map(emit, args))
            if op != "not":
                if inputs[0] == inputs[1]:
                    return inputs[0]
                inputs = tuple(sorted(inputs, key=signal_key))
            key = (op, inputs)
            if key not in intern:
                index = len(self._gates)
                intern[key] = index
                self._gates.append(key)
                for signal in inputs:
                    self._users[signal].append(index)
            return intern[key]

        def signal_key(x):
            return (isinstance(x, str), x)

        self._outputs = {_name(k): emit(v) for k, v in outputs.items()}
        if not outputs or initial.keys() != self._values.keys():
            raise ValueError("supply exactly the declared inputs and at least one output")
        self._inputs = frozenset(initial)
        self.update(initial)

    @property
    def size(self):
        return len(self._gates)

    def update(self, delta):
        """Return output snapshot and topologically ordered gate indices visited."""
        if any(k not in self._inputs or type(v) is not bool for k, v in delta.items()):
            raise ValueError("unknown input or non-Boolean value")
        queue, seen, fired = [], set(), []

        def publish(signal, value):
            if self._values.get(signal) is value:
                return
            self._values[signal] = value
            for gate in self._users.get(signal, ()):
                if gate not in seen:
                    heappush(queue, gate)
                    seen.add(gate)

        for key, value in delta.items():
            publish(key, value)
        while queue:
            gate = heappop(queue)
            fired.append(gate)
            op, args = self._gates[gate]
            values = [self._values[a] for a in args]
            publish(gate, not values[0] if op == "not" else
                    all(values) if op == "and" else any(values))
        return {k: self._values[v] for k, v in self._outputs.items()}, tuple(fired)


def conjunction(names):
    it = iter(names)
    expr = _name(next(it))
    for name in it:
        expr = ("and", expr, _name(name))
    return expr


CONVERGED = conjunction("ZKO")
ASCEND = ("and", CONVERGED, ("and", "V", "S"))
CONTROLLER = {"converged": CONVERGED, "ascend": ASCEND,
              "premature": ("and", "actual", ("not", ASCEND))}


class Epoch:
    """One closed-world plan. Each ticket maps to (parent or None, node).
    Register before sending. Accept authenticated observations in causal order.
    """

    def __init__(self, epoch, revision, plan):
        self._scope = (_name(epoch), _name(revision))
        self._plan = {}
        self._children = defaultdict(set)
        for ticket, (parent, node) in plan.items():
            self._plan[_name(ticket)] = (None if parent is None else _name(parent), _name(node))
            self._children[parent].add(ticket)
        stack = list(self._children[None])
        count = 0
        while stack:
            count += 1
            stack.extend(self._children[stack.pop()])
        if not count or count != len(plan):
            raise ValueError("empty plan, cycle or missing parent")
        self._state = {k: "missing" for k in self._plan}
        self._sealed = False
        self._evidence = {}
        self._events = []
        self._invalid = False

    @property
    def events(self):
        return tuple(self._events)

    def invalidate(self):
        """Withdraw authorization after a dependency or observed absence changes."""
        self._invalid = True

    def seal(self):
        self._sealed = True

    def observe(self, epoch, revision, ticket, node, action, *, passed=None, evidence=None):
        """Actions send, start, finish, ack. Any protocol conflict poisons this epoch."""
        def check(ok):
            if not ok:
                self._invalid = True
                raise ValueError("incompatible event, reconcile in a fresh epoch")

        check(not self._invalid and (epoch, revision) == self._scope
              and isinstance(ticket, str) and ticket in self._plan)
        parent, owner = self._plan[ticket]
        state = self._state[ticket]
        check(owner == node and (action == "finish" or (passed is None and evidence is None)))
        if action == "send":
            check(state == "missing" and (not self._sealed if parent is None
                                          else self._state[parent] == "active"))
            new = "in_flight"
        elif action == "start":
            check(state == "in_flight")
            new = "active"
        elif action == "finish":
            check(state == "active" and type(passed) is bool
                  and isinstance(evidence, str) and bool(evidence)
                  and all(self._state[c] == "returned" for c in self._children[ticket]))
            self._evidence[ticket] = (passed, evidence)
            new = "awaiting_ack"
        else:
            check(action == "ack" and state == "awaiting_ack")
            new = "returned"
        self._state[ticket] = new
        self._events.append((epoch, revision, ticket, parent, node, action, passed, evidence))

    def report(self, *, actual=False):
        visible = self._evidence.keys() == self._plan.keys() and not self._invalid
        facts = dict(Z=self._sealed, K=all(s == "returned" for s in self._state.values()),
                     O=len(self._evidence) == len(self._plan), V=visible,
                     S=visible and all(v for v, _ in self._evidence.values()), actual=actual)
        outputs, _ = Circuit(CONTROLLER, facts).update({})
        return dict(outputs, facts=facts, states=self._state.copy(), scope=self._scope)


def combine(states):
    return max(states, key=('PASS','HOLD','FAIL').index, default='PASS')

def truth(value):
    return 'PASS' if value is True else 'FAIL' if value is False else 'HOLD'

def trajectory(history, alternative):
    """Settled comparable attempts since last reset, oldest first."""
    if not history:
        return 'OBSERVE'
    local, external, consumed = history[-1]
    if type(local) is not bool or type(external) is not bool:
        return 'OBSERVE'
    if local and external:
        sustained = consumed is True and len(history)>1 and all(
            x is True for x in history[-2][:2])
        return 'FLOW' if sustained else 'PROVISIONAL'
    if local:
        return 'TRACE'
    if external:
        return 'CAPTURE'
    if alternative is True and len(history)>1 and all(
            x is False for x in history[-2][:2]):
        return 'TROUGH'
    return 'OBSERVE'

def interval(pair):
    a,b=pair
    if type(a) is not int or type(b) is not int or a>b:
        raise ValueError('invalid interval')
    return a,b

def regret(n):
    a=n['selected']
    rivals=set(n['alternatives'])
    t=n['tolerance']
    if a not in rivals or type(t) is not int or t<0:
        return 'HOLD'
    low,high=interval(n['bounds'][a])
    state='PASS'
    for b in rivals-{a}:
        if b not in n['bounds']:
            state='HOLD'
            continue
        l,h=interval(n['bounds'][b])
        if l-high>t:
            return 'FAIL'
        if h-low>t:
            state='HOLD'
    return state

def reliability(n):
    l,h=interval(n['probability'])
    f=n['floor']
    if type(f) is not int or not 0<f<=1000 or l<0 or h>1000:
        return 'HOLD'
    return 'PASS' if l>=f else 'FAIL' if h<f else 'HOLD'

def cast(root,revision,plan,receipts):
    """One frozen decision slice. Recompute from scratch on each call."""
    try:
        def names(values):
            return (isinstance(values, (list, tuple)) and
                    all(isinstance(v, str) and v.strip() for v in values) and
                    len(set(values)) == len(values))
        if not names(list(plan)) or not isinstance(receipts, (list, tuple)):
            raise ValueError()
        for n in plan.values():
            if (not names(n['children']) or not names(n['alternatives']) or
                    not names([n['recipient']]) or not isinstance(n['bounds'], dict)):
                raise ValueError()
        graph={i:tuple(n['children']) for i,n in plan.items()}
        if any(c not in graph for cs in graph.values() for c in cs):
            raise ValueError()
        if not revision or root not in graph or set(graph)-{c for cs in graph.values() for c in cs}!={root}:
            raise ValueError()
        rows=defaultdict(list)
        for r in receipts:
            if r['node'] not in graph or not names(r['children']):
                raise ValueError()
            rows[r['node']].append(r)
        trace={}
        for i in TopologicalSorter(graph).static_order():
            n=plan[i]
            cs=graph[i]
            r=rows[i][0] if len(rows[i])==1 else {}
            bound=(r.get('verified') is True and r.get('revision')==revision
                   and r.get('recipient')==n['recipient'] and r.get('action')==n['selected']
                   and tuple(r['children'])==cs)
            checks={'receipt':'PASS' if bound else 'HOLD',
                    'hit':truth(r.get('hit')) if bound else 'HOLD',
                    'join':truth(r.get('join')) if bound else 'HOLD',
                    'model':truth(n.get('model')),
                    'reliability':reliability(n),
                    'regret':regret(n),
                    'children':{c:trace[c]['verdict'] for c in cs}}
            checks['verdict']=combine([v for k,v in checks.items() if k!='children']
                                      +list(checks['children'].values()))
            trace[i]=checks
        return dict(verdict=trace[root]['verdict'],trace=trace)
    except (ValueError,TypeError,KeyError,AttributeError):
        return dict(verdict='HOLD',trace={},reason='invalid plan or evidence format')


def checkpoint(ticket, revision, evidence):
    """Review one decision from a trusted reader. Never accept a worker's verdict."""
    hold = dict(verdict='HOLD', trajectory='OBSERVE', trace={})
    if not evidence:
        return dict(hold, reason='missing evidence')
    try:
        if not ticket or evidence['ticket'] != ticket or evidence['revision'] != revision:
            return dict(hold, reason='stale evidence')
        history = evidence.get('history', [])
        if not isinstance(history, (list, tuple)) or any(
            not isinstance(row, (list, tuple)) or len(row) != 3 or
            any(v is not None and type(v) is not bool for v in row)
            for row in history
        ):
            raise ValueError()
        result = cast(evidence['root'], revision, evidence['plan'], evidence['receipts'])
        return dict(result, trajectory=trajectory(history, evidence.get('alternative')))
    except (AttributeError, KeyError, TypeError, ValueError):
        return dict(hold, reason='invalid evidence')


def review(ticket, revision, evidence, epoch):
    """Join a current execution tree with Ada's decision on that same tree.

    A shared prerequisite needs explicit read occurrences in the execution plan.
    The host supplies independently authenticated, resolved receipt locators.
    """
    decision = checkpoint(ticket, revision, evidence)
    causal = 'HOLD'
    try:
        report = epoch.report()
        if (report['scope'] == (ticket, revision) and report['converged']
                and report['facts']['V'] and decision['trace']):
            plan = evidence['plan']
            parents = {evidence['root']: None}
            for parent, spec in plan.items():
                for child in spec['children']:
                    if child in parents:
                        raise ValueError('ambiguous execution parent')
                    parents[child] = parent
            expected = {k: (parents[k], spec['recipient']) for k, spec in plan.items()}
            if expected == epoch._plan and all(
                decision['trace'][r['node']]['receipt'] == 'PASS'
                and epoch._evidence[r['node']][1] == r['locator']
                for r in evidence['receipts']
            ) and len(evidence['receipts']) == len(plan):
                causal = truth(report['ascend'])
    except (AttributeError, KeyError, TypeError, ValueError):
        causal = 'HOLD'
    return dict(decision, causal=causal, verdict=combine([causal, decision['verdict']]))


def runner_review(ticket, revision, operator, evidence, execution=None):
    """Ada's settled review. A host journal takes precedence over a snapshot."""
    decision = checkpoint(ticket, revision, evidence)
    held = dict(decision, causal='HOLD', verdict=combine(['HOLD', decision['verdict']]))
    if not decision['trace']:
        return held
    if not operator or evidence.get('operator') != operator:
        return dict(verdict='HOLD', causal='HOLD', trajectory='OBSERVE',
                    trace={}, reason='wrong operator')
    try:
        journal = execution if execution is not None else evidence['execution']
        plan = journal['plan']
        if not isinstance(plan, dict) or any(
                not isinstance(pair, (list, tuple)) or len(pair) != 2
                for pair in plan.values()):
            raise ValueError()
        epoch = Epoch(ticket, revision, plan)
        sealed = False
        for event in journal['events']:
            if event == 'seal' and not sealed:
                epoch.seal()
                sealed = True
            elif event == 'invalidate':
                epoch.invalidate()
            else:
                epoch.observe(**event)
        return review(ticket, revision, evidence, epoch)
    except (AttributeError, KeyError, TypeError, ValueError):
        return dict(held, reason='missing or conflicting execution journal')


def decision_receipt(frame, decision, advice):
    """Ada records a disposition separately from the recipient's actual effect."""
    if (not frame.get('ticket') or decision.get('ticket') != frame['ticket']
            or not decision.get('decision') or not decision.get('evidence')):
        raise ValueError('unbound Ada disposition')
    fields = ('ticket', 'revision', 'operator', 'address', 'attempt', 'run',
              'scope', 'identity', 'caller_ticket', 'selection', 'observation')
    return dict(schema='ada.receipt/v1', actor='lovelace',
                occurrence={k: frame[k] for k in fields if k in frame},
                effect=frame.get('result'), disposition=decision, parallax=advice)
