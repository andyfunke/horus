"""Panoptic 0.1.0. Each mutable instance has one serialized owner."""
from collections import defaultdict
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
