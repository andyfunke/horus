"""Independent controls for epoch isolation, lineage and saved continuation."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_horus import Fixture, SPEC, run_round


class EpochBranchControls(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.source = self.directory / "spec.md"
        self.source.write_bytes(SPEC.encode("utf-8"))
        self.run_dir = self.directory / "run"

    def git(self, worktree, *args):
        process = subprocess.run(["git", "-c", "core.longpaths=true", "-C", str(worktree), *args], capture_output=True,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(process.returncode, 0, (args, process.stderr.decode(errors="replace")))
        return process.stdout

    def assert_ancestor(self, worktree, prior, successor):
        self.git(worktree, "merge-base", "--is-ancestor", prior, successor)

    def assert_blob_present(self, worktree, commit, suffix, expected):
        objects = self.git(worktree, "ls-tree", "-r", "-z", commit).decode().split("\0")
        entries = [entry.split("\t", 1) for entry in objects if entry]
        matching = [info.split()[2] for info, path in entries if path.endswith(suffix)]
        self.assertTrue(matching, (commit, suffix, entries))
        self.assertIn(expected, [self.git(worktree, "cat-file", "blob", oid) for oid in matching])

    def test_targeted_flash_reopens_saved_reader_and_preserves_epoch_lineage(self):
        def worker(request, inputs, normal):
            result = normal()
            stage, role = request["stage"], request.get("role")
            if stage == "testgen":
                result["value"]["files"] = {f"test_{role}.py": f"# tests for {role}\n"}
                if role == "P01" and request["attempt"] == 1:
                    result["value"].update(disposition="hold", convergence=None)
            elif stage == "reaper":
                result["value"]["repairs"] = [{"failed": "P01:1/testgen", "responsible": "P01:1/testgen",
                                                "witness": "Fixture detects the omitted P01 test obligation"}]
            elif stage == "assemble" and role == "root":
                result["value"]["files"] = {"joined.py": "# fixture composed artifact\n"}
            return result

        fixture = Fixture(worker_hook=worker)
        report = run_round(self.source, self.run_dir, fixture.adapter, fixture.examiner,
                           workers=3, allowance=100, repair_limit=1)
        self.assertTrue(report["qualified"], report)
        branches, qualified = report["epoch_branches"], report["epoch_qualified"]
        events = report["events"]
        self.assertEqual(len({branches[key]["worktree"] for key in ("root", "P01:1", "P02:1", "P03:1")}), 4)
        self.assertEqual(len({branches[key]["ref"] for key in ("root", "P01:1", "P02:1", "P03:1")}), 4)
        for epoch, branch in branches.items():
            head = self.git(branch["worktree"], "rev-parse", "HEAD").decode().strip()
            self.assertEqual(head, branch["commit"], epoch)
            admission = next(e for e in events if e["event"] == "epoch-admitted" and e["epoch"] == epoch)
            dispatch = next(e for e in events if e["event"] == "dispatch" and e["id"].startswith(epoch + "/"))
            self.assertLess(admission["sequence"], dispatch["sequence"])
            self.assertEqual(self.git(branch["worktree"], "show", admission["commit"] + ":source.bin"),
                             self.source.read_bytes())

        left = branches["P01:1"]["worktree"]
        right = branches["P02:1"]["worktree"]
        left_test = qualified["P01:1/testgen"]
        right_test = qualified["P02:1/testgen"]
        self.assert_blob_present(left, left_test, "/candidate/test_P01.py", b"# tests for P01\n")
        self.assert_blob_present(right, right_test, "/candidate/test_P02.py", b"# tests for P02\n")
        for role, test_commit in (("P01", left_test), ("P02", right_test)):
            epoch = role + ":1"
            for stage in ("pseudocode", "codegen", "assemble"):
                self.assert_ancestor(branches[epoch]["worktree"], test_commit, qualified[f"{epoch}/{stage}"])
            feature = fixture.calls_for("pseudocode", role)[0]
            self.assertEqual(feature["epoch"], epoch)
            self.assert_ancestor(branches[epoch]["worktree"], test_commit, feature["epoch_branch"]["commit"])

        flash = fixture.calls_for("flash", "P01")
        self.assertEqual(len(flash), 1)
        self.assertEqual(flash[0]["epoch"], "P01:1")
        flash_id = flash[0]["id"]
        failed_attempt = next(e for e in events if e["event"] == "epoch-snapshot" and e["id"] == "P01:1/testgen"
                              and e["phase"] == "settled")
        flash_commit = next(e["commit"] for e in events if e["event"] == "epoch-snapshot" and e["id"] == flash_id
                            and e["phase"] == "settled")
        self.assert_ancestor(left, failed_attempt["commit"], flash_commit)
        self.assert_ancestor(left, flash_commit, left_test)
        self.assertEqual(len(fixture.calls_for("testgen", "P01")), 2)
        self.assertEqual(len(fixture.calls_for("testgen", "P02")), 1)
        self.assertEqual(len(fixture.calls_for("codegen", "P01")), 1)
        self.assertEqual(len(fixture.calls_for("codegen", "P02")), 1)
        right_completed = next(e for e in events if e["event"] == "settled" and e["id"] == "P02:1/assemble")
        flash_dispatch = next(e for e in events if e["event"] == "dispatch" and e["id"] == flash_id)
        self.assertLess(right_completed["sequence"], flash_dispatch["sequence"])

        deferred = [e for e in events if e["event"] == "epoch-deferred" and e["id"] == "P01:1/pseudocode"]
        resumed = [e for e in events if e["event"] == "epoch-resumed" and e["id"] == "P01:1/pseudocode"]
        self.assertEqual(len(deferred), 1)
        self.assertEqual(len(resumed), 1)
        self.assertLess(deferred[0]["sequence"], resumed[0]["sequence"])
        self.assertEqual(report["deferrals"]["P01:1/pseudocode"]["status"], "resumed")
        self.assert_ancestor(left, deferred[0]["commit"], resumed[0]["commit"])
        root_parents = self.git(branches["root"]["worktree"], "rev-list", "--parents", "-n", "1",
                                qualified["root/assemble"]).decode().strip().split()[1:]
        self.assert_blob_present(branches["root"]["worktree"], qualified["root/assemble"],
                                 "/candidate/joined.py", b"# fixture composed artifact\n")
        for epoch in ("P01:1", "P02:1", "P03:1"):
            self.assertIn(qualified[epoch + "/assemble"], root_parents)
            self.assertEqual(fixture.calls_for("assemble", "root")[0]["epoch_parents"][epoch + "/assemble"],
                             qualified[epoch + "/assemble"])
        matrix = json.loads(Path(report["canary_matrix"]).read_bytes())
        for consumer, producer in (("P01:1/pseudocode/@epoch", "P01:1/testgen"),
                                   ("root/assemble/@epoch", "P02:1/assemble")):
            rows = [row for row in matrix if row["site"] == "git-qualified-input"
                    and row["consumer"] == consumer and row["producer"] == producer]
            self.assertTrue(rows, (consumer, producer))
            self.assertTrue(any(row["actual_count"] == row["qualified_count"] == 1 for row in rows), rows)

    def test_unresolved_deferral_is_durable_and_replay_does_not_restart(self):
        def worker(request, inputs, normal):
            result = normal()
            if request["stage"] == "testgen" and request.get("role") == "P01":
                result["value"].update(disposition="hold", convergence=None)
            return result

        fixture = Fixture(worker_hook=worker)
        settings = dict(workers=3, allowance=100, repair_limit=0)
        report = run_round(self.source, self.run_dir, fixture.adapter, fixture.examiner, **settings)
        self.assertFalse(report["qualified"])
        held = report["deferrals"]["P01:1/pseudocode"]
        self.assertTrue(held["owner"])
        self.assertTrue(held["blockers"])
        self.assertTrue(held["continuation"])
        self.assertEqual(held["status"], "open")
        branch = report["epoch_branches"]["P01:1"]
        replay = run_round(self.source, self.run_dir, fixture.adapter, fixture.examiner, resume=True, **settings)
        self.assertFalse(replay["qualified"])
        current = replay["epoch_branches"]["P01:1"]
        self.assertEqual(current["ref"], branch["ref"])
        self.assert_ancestor(current["worktree"], branch["commit"], current["commit"])
        self.assertEqual(replay["deferrals"]["P01:1/pseudocode"]["continuation"], held["continuation"])
        self.assertEqual(len(fixture.calls_for("testgen", "P01")), 1)
        self.assertFalse(fixture.calls_for("pseudocode", "P01"))
        self.assertEqual(len(fixture.calls_for("codegen", "P02")), 1)

        unexpected = Path(current["worktree"]) / "unexpected.txt"
        unexpected.write_bytes(b"uncommitted evidence")
        tampered = run_round(self.source, self.run_dir, fixture.adapter, fixture.examiner, resume=True, **settings)
        self.assertFalse(tampered["qualified"])
        self.assertIn("P01:1", tampered["epoch_holds"])
        self.assertNotIn("P02:1", tampered["epoch_holds"])
        self.assertEqual(tampered["states"]["P02:1/assemble"], "qualified")
        self.assertEqual(unexpected.read_bytes(), b"uncommitted evidence")
        self.assertEqual(len(fixture.calls_for("testgen", "P01")), 1)
        self.assertEqual(len(fixture.calls_for("codegen", "P02")), 1)


if __name__ == "__main__":
    unittest.main()
