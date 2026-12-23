"""The adopted timeout and reopen cases, host and auditor side by side.

Run with PATRONS pointing to the verified dependency directory."""
import importlib.util
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'skills/horus/scripts'))
import legis_host                                                      # noqa: E402

SCRIPTS = Path(os.environ['PATRONS'])/'legis/scripts'
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location('audit', SCRIPTS/'audit.py')
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)

Run, DEFAULT = legis_host.Run, 900


def host(now, beat, tool, stall, deadline):
    """The host's answer for a call that is not queued: dispatched at 0."""
    since = 0 if beat is None else beat
    return 'live' if now - since <= Run.window(tool, stall, deadline, DEFAULT) else 'silent'


def auditor(now, beat, tool, stall, deadline, **rows):
    """The auditor's answer from the ticket the host would have written."""
    row = dict(sent=0, limit=Run.window(tool, stall, deadline, DEFAULT))
    if beat is not None:
        row['heard'] = beat
    row.update(rows.pop('row', {}))
    o = dict(returned=set(), beats={}, now=now, budget=30)
    return audit.liveness('q', row, o, dict(rows.pop('others', {}), q=row))


def ran(now, last, tool=None, deadline=None, end=None):
    return dict(first=0, end=end, last=last, tool=tool, deadline=deadline)


class Timeouts(unittest.TestCase):
    # name, beat, tool, stall, deadline, last live second
    CASES = [('T1', 100, True, 30, 900, 1000), ('T2', 100, True, 30, None, 1000),
             ('T3', 100, False, 30, 900, 130), ('T4', 100, False, None, 900, 1000),
             ('T5', 100, False, None, None, 1000), ('T6', None, False, 30, None, 30),
             ('T7', None, True, 30, 900, 900)]

    def test_host_and_auditor_give_the_same_answer(self):
        for name, beat, tool, stall, deadline, last in self.CASES:
            for now, expected in ((last, 'live'), (last + 1, 'silent')):
                with self.subTest(name, now=now):
                    self.assertEqual(host(now, beat, tool, stall, deadline), expected)
                    self.assertEqual(auditor(now, beat, tool, stall, deadline), expected)

    def queued(self, now, head, call, released=None):
        """(host holds the queued call or times it, auditor's answer). head: the call ahead."""
        held = Run.queued_behind([call], now, 30, DEFAULT)
        since = now if held else (released or 0)
        mine = 'live' if now - since <= 30 else 'silent'
        other = dict(sent=0, heard=head['heard'], limit=head['limit'])
        if head.get('returned'):
            other['returned'] = head['returned']
        theirs = auditor(now, None, False, 30, None, row=dict(ahead=['p']), others=dict(p=other))
        return mine, theirs

    def test_a_queued_call_is_not_timed_while_the_one_ahead_is_at_work(self):
        self.assertEqual(self.queued(120, dict(heard=100, limit=30), ran(120, 100)),
                         ('live', 'live'))                                        # Q1
        self.assertEqual(self.queued(300, dict(heard=0, limit=900), ran(300, 0, 0, 900)),
                         ('live', 'live'))                                        # Q2

    def test_its_window_starts_when_nothing_ahead_is_live(self):
        head = dict(heard=0, limit=900, returned=300)
        for now, expected in ((330, 'live'), (331, 'silent')):                    # Q3
            self.assertEqual(self.queued(now, head, ran(now, 0, 0, 900, end=300), 300),
                             (expected, expected))
        for now, expected in ((931, 'live'), (932, 'silent')):                    # Q4
            self.assertEqual(self.queued(now, dict(heard=0, limit=900),
                                         ran(now, 0, 0, 900), 901), (expected, expected))


class Reopening(unittest.TestCase):
    EDGES = [dict(id=f'e{i}', **{'from': a, 'to': b})
             for i, (a, b) in enumerate((('U', 'A'), ('A', 'B'), ('B', 'C'), ('D', 'F')))]
    CARDS = ['U', 'A', 'B', 'C', 'D', 'F']
    SCOPES = ['card:U', 'card:A', 'card:B', 'card:C', 'card:D', 'card:F',
              'edge:e0', 'edge:e1', 'edge:e2', 'edge:e3', 'ROOT']
    CLAIMS = []
    for job in ('Testgen', 'Build'):
        for scope in SCOPES:
            CLAIMS += [f'{job}/{scope}/01', f'{job}/{scope}/09']

    def test_reopens_exactly_these(self):
        after_a = 'card:A card:B card:C edge:e0 edge:e1 edge:e2 ROOT'
        cases = [('R1', 'card:A', after_a), ('R2', 'edge:e1', after_a),
                 ('R3', 'ROOT', ' '.join(self.SCOPES)), ('R4', 'card:C', 'card:C edge:e2 ROOT'),
                 ('R5', 'owner:B', 'card:B card:C edge:e1 edge:e2 ROOT')]
        for name, fault, expected in cases:
            with self.subTest(name):
                stale, _ = audit.reopened({audit.epoch_of('Build/' + fault)}, self.CARDS,
                                          self.EDGES, self.CLAIMS)
                self.assertEqual(sorted(stale), sorted(
                    c for c in self.CLAIMS if c.split('/')[1] in expected.split()))


if __name__ == '__main__':
    unittest.main()
