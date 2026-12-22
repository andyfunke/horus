"""Independent, executable host-orchestration controls for Horus.

All workers and examiners in these controls are local fixtures; they exercise
host scheduling and evidence semantics, never claim native product behavior.
"""
from pathlib import Path
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from horus import canonical, digest, run_round


SPEC = """
# Host orchestration probe
R01 • Required • P01. Independent left constituent.
R02 • Required • P02. Independent right constituent.
R03 • Required • P03. Join both constituents.
| P01 | Left | emit | - | - ~ input ~ work ~ left ~ 03 ~ lawful ~ adverse ~ retained ~ challenge | owner |
| P02 | Right | emit | - | - ~ input ~ work ~ right ~ 03 ~ lawful ~ adverse ~ retained ~ challenge | owner |
| P03 | Join | consume | - | 01,02 ~ input ~ work ~ root ~ owner ~ lawful ~ adverse ~ retained ~ challenge | owner |
""".lstrip()


class Fixture:
    def __init__(self, worker_hook=None, examiner_hook=None):
        self.calls = []
        self.examined = []
        self.lock = threading.Lock()
        self.worker_hook = worker_hook
        self.examiner_hook = examiner_hook

    def adapter(self, request, inputs):
        with self.lock:
            self.calls.append(dict(dict.items(request)))
        def normal():
            if request["stage"] in ("testgen", "pseudocode", "codegen", "assemble"):
                request["source"]  # Exercise the actual generation source boundary.
            observed = dict(inputs)
            return {
                "id": request["id"],
                "stage": request["stage"],
                "role": request.get("role"),
                "attempt": request["attempt"],
                "value": {"observed": observed},
            }
        result = self.worker_hook(request, inputs, normal) if self.worker_hook else normal()
        if request["stage"] == "testgen" and isinstance(result.get("value"), dict):
            value = result["value"]
            value.setdefault("convergence", {
                "cycles": [{op: "synthetic orchestration fixture" for op in
                            ("hecate_expand", "hecate_reduce", "megistus_up", "megistus_down")}],
                "gates": {f"G{i}": "PASS" for i in range(1, 7)},
                "open_obligations": [], "exhaustion_witness": "synthetic fixture",
                "tests_sha256": digest(canonical(value.get("files", {}))),
            })
        return result

    def examiner(self, request, result, inputs):
        with self.lock:
            self.examined.append(dict(request))
        dict(inputs)
        if self.examiner_hook is not None:
            return self.examiner_hook(request, result)
        return True

    def calls_for(self, stage, role=None):
        return [request for request in self.calls
                if request["stage"] == stage
                and (role is None or request.get("role") == role)]


class HorusControls(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "spec.md"
        self.source.write_bytes(SPEC.encode("utf-8"))

    def run_probe(self, fixture, **settings):
        settings.setdefault("workers", 2)
        settings.setdefault("allowance", 100)
        settings.setdefault("repair_limit", 0)
        return run_round(self.source, self.root / "run", fixture.adapter,
                         fixture.examiner, **settings)

    def test_runtime_prerequisites_do_not_serialize_construction(self):
        concurrent = threading.Barrier(3, timeout=5)
        finished = set()
        lock = threading.Lock()
        def worker(request, inputs, normal):
            role = request.get("role")
            stage = request["stage"]
            if stage == "codegen" and role in {"P01", "P02", "P03"}:
                concurrent.wait()
                with lock:
                    finished.add(role)
            if stage == "assemble" and role == "root":
                with lock:
                    if finished != {"P01", "P02", "P03"}:
                        raise AssertionError("Root integration released before local construction")
            return normal()
        fixture = Fixture(worker_hook=worker)
        outcome = self.run_probe(fixture, workers=3)
        self.assertTrue(outcome["qualified"], outcome)
        self.assertEqual(finished, {"P01", "P02", "P03"})
        self.assertEqual(len(fixture.calls_for("codegen", "P03")), 1)
        self.assertTrue(fixture.calls_for("assemble", "root"))

    def test_frozen_lowering_order_and_patron_invocations(self):
        fixture = Fixture()
        outcome = self.run_probe(fixture)
        self.assertTrue(outcome["qualified"], outcome)
        for stage in ("hecate", "jacquard", "ada", "megistus"):
            calls = fixture.calls_for(stage)
            self.assertTrue(calls, stage)
            self.assertTrue(all(request.get("pins") for request in calls), stage)
        for role in ("P01", "P02", "P03"):
            sequence = [call["stage"] for call in fixture.calls
                        if call.get("role") == role]
            self.assertLess(sequence.index("testgen"), sequence.index("pseudocode"))
            self.assertLess(sequence.index("pseudocode"), sequence.index("codegen"))
            for call in fixture.calls_for("testgen", role):
                self.assertIn("triple-hecate", call["pins"])
                self.assertEqual(call["generation_phase"], "testgen")
            for stage in ("pseudocode", "codegen", "assemble"):
                for call in fixture.calls_for(stage, role):
                    self.assertEqual(call["generation_phase"], "featuregen")
                    self.assertIn(SPEC, call["source"])
                    self.assertTrue(any(key.endswith("/testgen") for key in call["dependencies"]))
        self.assertTrue(fixture.calls_for("assemble", "root"))
        for stage in ("testgen", "pseudocode", "codegen", "assemble"):
            calls = fixture.calls_for(stage)
            self.assertTrue(calls, stage)
            for call in calls:
                self.assertEqual(call["pins"]["trismegistus"]["commit"],
                                 "33fa30db292140a9d4330065ced73f7c6a9da1d7",
                                 call["id"])
        root_inputs = outcome["root"]["value"]["observed"]
        self.assertEqual(root_inputs["root/megistus"]["stage"], "megistus")
        self.assertEqual(root_inputs["root/testgen"]["stage"], "testgen")

    def test_open_testgen_does_not_release_featuregen(self):
        def worker(request, inputs, normal):
            if request["stage"] == "pseudocode" and request["role"] == "P03":
                return {"id": request["id"], "stage": request["stage"], "role": request["role"],
                        "attempt": request["attempt"], "value": {"observed": dict(inputs)}}
            result = normal()
            if request["stage"] == "testgen" and request["role"] == "P01":
                result["value"]["convergence"] = None
            return result
        fixture = Fixture(worker_hook=worker)
        outcome = self.run_probe(fixture)
        self.assertFalse(outcome["qualified"])
        self.assertFalse(fixture.calls_for("pseudocode", "P01"))
        self.assertTrue(fixture.calls_for("codegen", "P02"))
        self.assertFalse(fixture.calls_for("codegen", "P03"))

    def test_ignoring_required_inputs_cannot_advance_join(self):
        def worker(request, inputs, normal):
            if request["stage"] == "codegen" and request.get("role") == "P01":
                # Apparently plausible, well-formed return. No actual read.
                return {"id": request["id"], "stage": "codegen", "role": "P01",
                        "attempt": request["attempt"], "value": "claimed success"}
            return normal()
        fixture = Fixture(worker_hook=worker)
        outcome = self.run_probe(fixture)
        self.assertFalse(outcome["qualified"], outcome)
        self.assertTrue(fixture.calls_for("codegen", "P02"))
        self.assertTrue(fixture.calls_for("codegen", "P03"))
        self.assertFalse(fixture.calls_for("assemble", "root"))

    def test_all_local_leaves_pass_but_independent_root_rejects(self):
        fixture = Fixture(examiner_hook=lambda request, result:
                          not (request["stage"] == "assemble" and request.get("role") == "root"))
        outcome = self.run_probe(fixture)
        for role in ("P01", "P02", "P03"):
            self.assertTrue(fixture.calls_for("codegen", role))
        self.assertTrue(fixture.calls_for("assemble", "root"))
        self.assertFalse(outcome["qualified"], outcome)

    def test_accumulates_two_reachable_failures_and_holds_root_integration(self):
        def worker(request, inputs, normal):
            if request["stage"] == "codegen" and request.get("role") in {"P01", "P02"}:
                raise RuntimeError(f"independent defect {request['role']}")
            return normal()
        fixture = Fixture(worker_hook=worker)
        outcome = self.run_probe(fixture)
        self.assertFalse(outcome["qualified"], outcome)
        self.assertTrue(fixture.calls_for("codegen", "P01"))
        self.assertTrue(fixture.calls_for("codegen", "P02"))
        self.assertTrue(fixture.calls_for("codegen", "P03"))
        self.assertFalse(fixture.calls_for("assemble", "root"))
        # No unchanged, blind retry after an uncertain external effect.
        self.assertEqual(len(fixture.calls_for("codegen", "P01")), 1)
        self.assertEqual(len(fixture.calls_for("codegen", "P02")), 1)

    def test_shared_allowance_never_overdraws(self):
        fixture = Fixture()
        outcome = self.run_probe(fixture, allowance=3)
        self.assertLessEqual(len(fixture.calls), 3, fixture.calls)
        self.assertFalse(outcome["qualified"], outcome)
        self.assertFalse(fixture.calls_for("assemble", "root"))


    def test_stale_return_cannot_be_consumed_by_current_caller(self):
        def worker(request, inputs, normal):
            result = normal()
            if request["stage"] == "codegen" and request.get("role") == "P01":
                result["attempt"] = "stale-attempt"
            return result
        fixture = Fixture(worker_hook=worker)
        outcome = self.run_probe(fixture)
        self.assertFalse(outcome["qualified"], outcome)
        self.assertTrue(fixture.calls_for("codegen", "P02"))
        self.assertTrue(fixture.calls_for("codegen", "P03"))
        self.assertFalse(fixture.calls_for("assemble", "root"))

    def test_repair_collects_defects_and_preserves_healthy_branch(self):
        source = SPEC + ("R04 • Required • P04. Independently healthy.\n"
                        "| P04 | Healthy | emit | - | - ~ input ~ work ~ port ~ owner ~ lawful ~ adverse ~ retained ~ challenge | owner |\n")
        self.source.write_bytes(source.encode("utf-8"))
        repaired = set()
        def worker(request, inputs, normal):
            result = normal()
            if request["stage"] == "reaper":
                result["value"]["repairs"] = [
                    {"failed": identity, "responsible": identity,
                     "witness": "The independent codegen examiner rejected this candidate."}
                    for identity in request["contract"]["failed"]
                ]
            if request["stage"] == "flash":
                repaired.add(request.get("role"))
            return result
        def examiner(request, result):
            role = request.get("role")
            if request["stage"] == "codegen" and role in {"P01", "P02"}:
                return role in repaired
            return True
        fixture = Fixture(worker_hook=worker, examiner_hook=examiner)
        outcome = self.run_probe(fixture, repair_limit=1)
        self.assertTrue(outcome["qualified"], outcome)
        self.assertGreaterEqual(len(fixture.calls_for("reaper")), 1)
        self.assertEqual(repaired, {"P01", "P02"})
        self.assertEqual(len(fixture.calls_for("codegen", "P04")), 1)
        self.assertEqual(len(fixture.calls_for("codegen", "P03")), 1)
        self.assertGreaterEqual(len(fixture.calls_for("codegen", "P01")), 2)
        self.assertGreaterEqual(len(fixture.calls_for("codegen", "P02")), 2)

    def test_janus_fires_only_for_material_competing_rivals(self):
        for name, rivals, expected in (
            ("none", [], False),
            ("duplicate", [{"action": "same", "prediction": "same"},
                           {"action": "same", "prediction": "same"}], False),
            ("material", [{"action": "retain", "prediction": "observed-pass"},
                          {"action": "replace", "prediction": "observed-fail"}], True),
        ):
            with self.subTest(name=name):
                def worker(request, inputs, normal):
                    result = normal()
                    if request["stage"] == "hecate" and request.get("role") == "root":
                        result["value"]["rivals"] = rivals
                    return result
                fixture = Fixture(worker_hook=worker)
                outcome = run_round(self.source, self.root / name, fixture.adapter,
                                    fixture.examiner, workers=2, allowance=100,
                                    repair_limit=0)
                self.assertTrue(outcome["qualified"], outcome)
                self.assertEqual(bool(fixture.calls_for("janus", "root")), expected)


if __name__ == "__main__":
    unittest.main()
