"""Independent durable-return and interrupted-dispatch controls."""
from collections import Counter
from pathlib import Path
import tempfile
import unittest

from test_horus import Fixture, SPEC, run_round


class ResumeControls(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "spec.md"
        self.source.write_bytes(SPEC.encode("utf-8"))
        self.directory = self.root / "run"

    def test_resume_preserves_settled_and_uncertain_occurrences(self):
        interrupted = False
        def worker(request, inputs, normal):
            nonlocal interrupted
            if request["stage"] == "codegen" and request.get("role") == "P01" and not interrupted:
                interrupted = True
                # A process loss after durable dispatch and before a return.
                raise KeyboardInterrupt("interrupted after dispatch")
            return normal()
        fixture = Fixture(worker_hook=worker)
        # Retain the same connected adapter/examiner objects throughout.
        adapter = fixture.adapter
        examiner = fixture.examiner
        options = dict(workers=1, allowance=100, repair_limit=0)

        with self.assertRaises(KeyboardInterrupt):
            run_round(self.source, self.directory, adapter, examiner, **options)
        self.assertTrue(interrupted)
        self.assertEqual(len(fixture.calls_for("codegen", "P01")), 1)
        settled = {(request["id"], request["attempt"])
                   for request in fixture.examined}
        self.assertTrue(fixture.calls_for("testgen", "P01"))
        self.assertTrue(any(request["stage"] == "testgen" for request in fixture.examined))
        calls_before_resume = len(fixture.calls)

        result = run_round(self.source, self.directory, adapter, examiner,
                           resume=True, **options)

        self.assertFalse(result["qualified"], result)
        all_counts = Counter((request["id"], request["attempt"])
                             for request in fixture.calls)
        for occurrence in settled:
            self.assertEqual(all_counts[occurrence], 1, occurrence)
        self.assertEqual(len(fixture.calls_for("codegen", "P01")), 1)
        self.assertTrue(fixture.calls_for("codegen", "P02"))
        self.assertTrue(fixture.calls_for("codegen", "P03"))
        self.assertFalse(fixture.calls_for("assemble", "root"))
        self.assertGreater(len(fixture.calls), calls_before_resume)
        self.assertLessEqual(len(fixture.calls), options["allowance"])
        self.assertTrue(any(state in ("unknown", "unsettled")
                            for identity, state in result["states"].items()
                            if identity.endswith("/codegen") and "P01" in identity))

        # Re-admission with changed literal authority cannot reuse this ledger.
        self.source.write_bytes((SPEC + "\n# Changed literal input\n").encode("utf-8"))
        count = len(fixture.calls)
        with self.assertRaises((ValueError, RuntimeError)):
            run_round(self.source, self.directory, adapter, examiner,
                      resume=True, **options)
        self.assertEqual(len(fixture.calls), count)


if __name__ == "__main__":
    unittest.main()
