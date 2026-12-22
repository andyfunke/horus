from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from chiron_ledgers import Ledger, digest


class LedgerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.ledger = Ledger(self.directory / ".chiron")

    def test_resume_and_conflicting_replay(self):
        ledger = Ledger(self.ledger.directory)
        self.assertEqual(ledger.session_id, self.ledger.session_id)
        first = ledger.record("operator", "run", "node", "fired", raw=b"actual")
        self.assertEqual(ledger.record("operator", "run", "node", "fired", raw=b"actual")["disposition"], "replayed")
        self.assertEqual(ledger.record("operator", "run", "node", "fired", raw=b"changed")["disposition"], "conflict")
        self.assertEqual((ledger.blobs / (digest(b"actual") + ".bin")).read_bytes(), b"actual")
        self.assertEqual(len(ledger.trace(first["key"])["conflicts"]), 1)
        self.assertFalse(ledger.verify()["valid"])

    def test_metrics_and_unknowns(self):
        ledger = self.ledger
        ledger.inference("run", "a", provider="local", stage="testgen", side="worker",
                         generation_phase="testgen", usage={"output_tokens": 100, "provider_calls": 1},
                         elapsed_ns=2_000_000_000, first_token_ns=500_000_000, last_token_ns=1_500_000_000)
        ledger.inference("run", "b", provider="another", stage="codegen", side="worker",
                         generation_phase="featuregen")
        ledger.record("heal", "run", "h", "dispatched", data={"heal_type": "flash"})
        ledger.record("heal", "run", "h", "qualified", data={"heal_type": "flash"})
        ledger.record("telemetry.local.gpu", "run", "gpu", "observed", data={"sample": None})
        report = ledger.snapshot_report("run")["report"]
        metrics = report["inference"]
        self.assertEqual(metrics["terminal_invocations"], 2)
        self.assertEqual(metrics["usage"]["output_tokens"], {"known_sum": 100, "known_calls": 1, "unknown_calls": 1})
        self.assertEqual(metrics["output_tokens_per_call_second"], 50)
        self.assertEqual(metrics["output_tokens_per_observed_token_window_second"], 100)
        self.assertEqual(report["self_heals_fired"], {"flash": 1})
        self.assertTrue(ledger.verify()["valid"])

    def test_concurrent_records_and_canary_artifact(self):
        def write(index):
            ledger = Ledger(self.ledger.directory)
            return ledger.record("observation", "run", str(index), "actual", raw=b"same")
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(write, range(12)))
        self.assertEqual(len({r["key"] for r in results}), 12)
        path = self.directory / "matrix.json"
        path.write_text(json.dumps([{"disposition": "qualified", "expected_count": 1, "actual_count": 1,
                                    "qualified_count": 1}, {"disposition": "missing", "expected_count": 1}]))
        self.ledger.artifact("run", path, artifact_type="canary-matrix")
        matrix = self.ledger.report()["artifacts"][0]
        self.assertEqual(matrix["counts"]["qualified_count"], {"known_sum": 1, "unknown_placements": 1})
        self.assertTrue(self.ledger.verify()["valid"])
        (self.ledger.blobs / (digest(b"same") + ".bin")).write_bytes(b"tampered")
        self.assertFalse(self.ledger.verify()["valid"])


if __name__ == "__main__":
    unittest.main()
