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
            if "panoptic_delta" in request:
                for delta in ({"token": True}, {"token": True}, {"blocked": False}):
                    self.traces.append(request["panoptic_delta"](delta))
            return dict(ticket="T", consumed=True, evidence="saved")

        run.binding = {"emit": {"panoptic": policy}}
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
