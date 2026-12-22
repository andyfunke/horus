"""Independent actual-root-execution discrimination controls.

Only deterministic, harmless synthetic fixtures are executed under the explicit
direct-isolation grant. The examiner makes the same success claim in every run.
"""
from pathlib import Path
import tempfile
import unittest

from test_horus import Fixture, SPEC, run_round
from horus import canonical, digest


FROZEN_ROOT_TEST = """import unittest
from P01 import value

class FrozenRootExecution(unittest.TestCase):
    def test_frozen_frontier_execution_probe(self):
        self.assertEqual(value(), 17)

if __name__ == "__main__":
    unittest.main()
"""


class RootExecutionControls(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "spec.md"
        self.source.write_bytes(SPEC.encode("utf-8"))

    def run_probe(self, label, isolation, candidate_value=17, empty_test=False):
        def generate(request, inputs, normal):
            result = normal()
            observed = dict(inputs)
            stage = request["stage"]
            role = request.get("role")
            files = {}
            if stage == "testgen":
                if role == "root":
                    files["test_implementation.py"] = (
                        "import unittest\n" if empty_test else FROZEN_ROOT_TEST)
                else:
                    files[f"test_{role}.py"] = "import unittest\n"
            elif stage == "codegen":
                value = candidate_value if role == "P01" else 17
                files[f"{role}.py"] = f"def value():\n    return {value}\n"
            elif stage == "assemble":
                for predecessor in observed.values():
                    files.update(predecessor.get("value", {}).get("files", {}))
            if stage in ("testgen", "codegen", "assemble"):
                result["value"]["files"] = files
            return result

        fixture = Fixture(worker_hook=generate)

        def adapter(request, inputs):
            return fixture.adapter(request, inputs)

        def examiner(request, result, inputs):
            dict(inputs)
            # A transport-side success claim is not proof of execution.
            return {
                "qualified": True,
                "witness": "Examiner claims success for every candidate.",
                "consumption": {
                    key: {"digest": input_digest, "witness": "Transport witness claim"}
                    for key, input_digest in request["dependencies"].items()
                },
                "request_consumption": {"source": {"digest": digest(canonical(request["source"])),
                    "witness": "Synthetic examiner reads the exact fixture source"}},
                "successful_execution": True,
            }

        adapter.observation = "process transport"
        adapter.strict_artifacts = True
        examiner.observation = "process transport"
        examiner.strict_artifacts = True
        destination = self.root / label
        result = run_round(self.source, destination, adapter, examiner,
                           workers=2, allowance=100, repair_limit=0,
                           isolation=isolation)
        self.assertTrue(fixture.calls_for("assemble", "root"))
        outputs = [path.read_text(encoding="utf-8", errors="replace")
                   for path in destination.rglob("native-test-output.txt")]
        return result, outputs

    def test_examiner_execution_claim_without_isolation_cannot_qualify(self):
        result, outputs = self.run_probe("no-isolation", None)
        self.assertFalse(result["qualified"], result)
        self.assertFalse(any("test_frozen_frontier_execution_probe" in text
                             for text in outputs))

    def test_direct_consented_execution_distinguishes_true_and_false_candidates(self):
        isolation = {"isolation": "direct", "direct_consent": True,
                     "test_timeout": 10}
        passing, passing_outputs = self.run_probe("passing", isolation)
        self.assertTrue(passing["qualified"], passing)
        self.assertEqual(passing["root"]["value"]["files"]["test_implementation.py"],
                         FROZEN_ROOT_TEST)
        self.assertTrue(any("test_frozen_frontier_execution_probe" in text
                            and "Ran 1 test" in text and "OK" in text
                            for text in passing_outputs), passing_outputs)

        failing, failing_outputs = self.run_probe("failing", isolation, candidate_value=99)
        self.assertFalse(failing["qualified"], failing)
        self.assertTrue(any("test_frozen_frontier_execution_probe" in text
                            and "Ran 1 test" in text and "FAILED" in text
                            for text in failing_outputs), failing_outputs)

    def test_direct_execution_with_zero_discovered_tests_cannot_qualify(self):
        isolation = {"isolation": "direct", "direct_consent": True,
                     "test_timeout": 10}
        result, outputs = self.run_probe("zero-tests", isolation, empty_test=True)
        self.assertFalse(result["qualified"], result)
        self.assertTrue(any("Ran 0 tests" in text for text in outputs), outputs)


if __name__ == "__main__":
    unittest.main()
