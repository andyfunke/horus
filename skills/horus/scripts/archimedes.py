"""Finite models for the Archimedes TestGen proof. Use immutable, hashable labels."""
from itertools import combinations


class BlindPair(ValueError):
    """A record that collapses two distinct answers."""

    def __init__(self, left, right):
        self.left, self.right = left, right
        super().__init__(f"indistinguishable cases disagree: {left!r}, {right!r}")


def decoder(histories, observe, question):
    """Construct the finite decoder or exhibit a pair violating Theorem 1."""
    first, answers = {}, {}
    for h in histories:
        record, answer = observe(h), question(h)
        if record in answers and answers[record] != answer:
            raise BlindPair(first[record], h)
        first.setdefault(record, h)
        answers[record] = answer
    if not answers:
        raise ValueError("empty observation domain")
    return answers


def interactions(rows, groups):
    """Map each case ID to its feasible joint tuples within the given rows."""
    groups = tuple(tuple(g) for g in groups)
    if not rows or not groups or any(not g or len(set(g)) != len(g) for g in groups):
        raise ValueError("supply rows and nonempty groups of distinct factor names")
    return {case: frozenset((g, tuple(row[k] for k in g)) for g in groups)
            for case, row in rows.items()}


def reduce_cases(cases, signature, obligations, verdicts):
    """Check Theorem 2 on a finite model. Return every case's representative.

    verdicts maps model IDs to functions returning complete semantic verdicts.
    Use occurrence-specific obligations when sharing a run is forbidden.
    """
    cases = tuple(cases)
    if not verdicts or len(set(cases)) != len(cases):
        raise ValueError("need a nonempty model family and unique case IDs")
    def answer(case):
        return frozenset(obligations[case]), tuple(f(case) for f in verdicts.values())

    keys = {case: signature(case) for case in cases}
    decoder(cases, keys.__getitem__, answer)
    representatives = {}
    return {case: representatives.setdefault(keys[case], case) for case in cases}


def minimum_suite(required, candidates):
    """Exact unit-cost set cover for small inventories. Candidates may be bundles."""
    required = frozenset(required)
    covers = {case: frozenset(items) for case, items in candidates.items()}
    missing = required.difference(*covers.values())
    if missing:
        raise ValueError(f"uncovered obligations: {missing!r}")
    for count in range(len(covers) + 1):
        for selected in combinations(covers, count):
            if not required.difference(*(covers[c] for c in selected)):
                return selected
