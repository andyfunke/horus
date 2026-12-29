"""Exercise the real Horus invoke/dispatch and receipt boundaries with local fixtures."""
import hashlib
import json
import runpy
import threading
import unittest
from pathlib import Path

host = runpy.run_path(str(Path(__file__).parent / "skills/horus/scripts/legis_host.py"))
Run, Hold = host["Run"], host["Hold"]


class Integration(unittest.TestCase):
    def setUp(self):
        run = self.run_host = Run.__new__(Run)
        self.frame = dict(ticket="T", revision="R", address="crossing", run="one", attempt=1)
        run.entries = {}
        run.standing_rules = None
        run.settings = dict(host["SETTINGS"], stall_seconds=None, silent_seconds=5)
        run.lock = threading.RLock()
        run.slots = threading.Condition()
        run.calls_in_flight = []
        run.local = threading.local()
        run.state = {"active": {}}
        run.parallel = False
        run.waiting = run.busy = 0
        run.limit = 1
        run.permit = run.save = run.grow = run.settle_usage = lambda *a: None
        run.reserve = lambda *a: {}
        run.put = lambda *a: {"sha256": "fixture"}
        self.events = []
        self.traces = []

        def policy(ticket, revision):
            return ({"veto": ("and", "token", "blocked")}, {"token": False, "blocked": True},
                    {"x": (None, "reader")}, lambda: self.events)

        def act(actor, op, request):
            if "parallax_delta" in request:
                for delta in ({"token": True}, {"token": True}, {"blocked": False}):
                    self.traces.append(request["parallax_delta"](delta))
            return dict(ticket="T", consumed=True, evidence="saved")

        run.binding = {"emit": {"parallax_observer": policy}}
        run.act = act

    def invoke(self):
        return self.run_host.invoke("worker", "emit", self.frame, "execute")

    def evidence(self, passed=True):
        for action in ["send", "start", "finish", "ack"]:
            event = dict(epoch="T", revision="R", ticket="x", node="reader", action=action)
            if action == "finish":
                event.update(passed=passed, evidence="independent-read")
            self.events.append(event)
        self.events.insert(1, "seal")

    def test_dispatch(self):
        self.evidence()
        self.assertTrue(self.invoke()["consumed"])
        self.assertEqual(self.traces, [({"veto": True}, (0,)), ({"veto": True}, ()),
                                      ({"veto": False}, (0,))])

    def test_binding_saved_under_the_earlier_key_is_still_read_and_gets_only_the_new_request_key(self):
        run = self.run_host
        run.binding = {"emit": {"panoptic": run.binding["emit"]["parallax_observer"]}}
        self.evidence()
        self.assertTrue(self.invoke()["consumed"])
        self.assertEqual(len(self.traces), 3)
        policy = run.binding["emit"]["panoptic"]
        run.binding = {"emit": {"panoptic": policy, "parallax_observer": policy}}
        with self.assertRaises(Exception):
            self.invoke()

    def test_unbound(self):
        self.run_host.binding = {}
        self.assertTrue(self.invoke()["consumed"])
        self.assertFalse(self.traces)

    def test_ack_missing(self):
        self.evidence()
        self.events.pop()
        with self.assertRaisesRegex(Hold, "Parallax hold"):
            self.invoke()

    def test_veto(self):
        self.evidence(False)
        with self.assertRaisesRegex(Hold, "Parallax hold"):
            self.invoke()

    def test_stale(self):
        self.evidence()
        self.events[-1]["revision"] = "old"
        with self.assertRaisesRegex(Hold, "conflicting Parallax"):
            self.invoke()

    def test_invalidated(self):
        self.evidence()
        self.events.append("invalidate")
        with self.assertRaisesRegex(Hold, "Parallax hold"):
            self.invoke()

    def test_receipts(self):
        for kind, gate in [("gate", "G1"), ("effect", None), ("witness", None)]:
            record = dict(kind=kind, gate=gate, actor="reader", ticket="T",
                          revision="R", verdict="PASS")
            def read(ref):
                data = json.dumps(record).encode()
                return {"bytes": data, "sha256": hashlib.sha256(data).hexdigest()}
            self.run_host.record = read
            receipt = self.run_host.receipt
            self.assertEqual(receipt("ref", self.frame, kind, gate), record)
            for key in record:
                old = record[key]
                record[key] = ""
                with self.assertRaises(Hold):
                    receipt("ref", self.frame, kind, gate)
                record[key] = old

    def test_ada_joins_live_wiring_and_runner_receipts(self):
        from tempfile import TemporaryDirectory
        run = self.run_host
        run.parallax = host['PARALLAX'].runner_review
        run.ada_receipt = host['PARALLAX'].decision_receipt
        run.put, run.read = Run.put.__get__(run), Run.read.__get__(run)
        run.state['ledger'] = []

        def reserve(actor, op, frame, phase):
            row = dict(ticket=frame['ticket'], phase=phase, operator=op)
            run.state['ledger'].append(row)
            return row

        run.reserve = reserve
        self.evidence()
        policy = run.binding["emit"]["parallax_observer"]
        for op in ('horus.wire', 'horus.run_suite'):
            with self.subTest(op=op), TemporaryDirectory() as directory:
                run.store = Path(directory)
                run.state['ledger'].clear()
                frame = dict(self.frame, operator=op)
                spec = dict(children=[], recipient='reader', selected='A',
                            alternatives=['A','B'], bounds={'A':[70,70],'B':[60,60]},
                            probability=[900,900],floor=800,tolerance=0,model=True)
                receipt = dict(node='x',revision='R',recipient='reader',action='A',
                               children=[],hit=True,join=True,verified=True,
                               locator='independent-read')
                data = dict(ticket='T',revision='R',operator=op,root='x',
                            plan={'x':spec},receipts=[receipt],history=[[True]*3]*2)
                run.binding = {op:dict(parallax_observer=policy),
                               'ada.checkpoint':dict(parallax=lambda t,r:data)}
                run.act = lambda actor, code, req: dict(ticket='T',consumed=True,
                                                        evidence='saved',decision='accept')
                frame['result'] = run.invoke('worker',op,frame,'execute')
                run.invoke('lovelace','ada.checkpoint',frame,'review')
                row = run.state['ledger'][-1]
                stored = run.read(row['ada_receipt'])
                self.assertEqual(stored['occurrence']['operator'],op)
                self.assertEqual(stored['parallax']['verdict'],'PASS')
                self.assertEqual(stored['parallax']['trajectory'],'FLOW')
                receipt['locator'] = 'unrelated'
                self.assertEqual(run.review_parallax(frame)['verdict'],'HOLD')
