"""Independent Janus branch evidence and reduction controls."""
from pathlib import Path
import json
import subprocess
import tempfile
import unittest

from test_horus import Fixture, SPEC, run_round


class JanusGitControls(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "spec.md"
        self.source.write_bytes(SPEC.encode("utf-8"))

    def git(self, repository, *arguments):
        return subprocess.check_output(
            ["git", f"--git-dir={repository}", *arguments],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            stderr=subprocess.STDOUT)

    def refs(self, repository, prefix):
        result = self.git(repository, "for-each-ref",
                          "--format=%(refname) %(objectname)", prefix)
        return dict(line.split() for line in result.decode("utf-8").splitlines() if line)

    def recorded_probe(self, repository, commit, expected):
        paths = self.git(repository, "ls-tree", "-r", "--name-only", commit)
        for path in paths.decode("utf-8").splitlines():
            if path.endswith("return.json"):
                raw = self.git(repository, "show", f"{commit}:{path}")
                payload = json.loads(raw)
                if payload == expected:
                    return True
        return False

    def run_comparison(self, label, root_accepted):
        directory = self.root / label
        repository = directory / "janus.git"
        heads_before = {}
        selected = {}
        defeated = {}
        returned = {}

        def worker(request, inputs, normal):
            result = normal()
            role = request.get("role")
            stage = request["stage"]
            if role != "root":
                return result
            if stage == "hecate":
                result["value"]["rivals"] = [
                    {"action": "retain", "prediction": "pass"},
                    {"action": "replace", "prediction": "fail"},
                ]
            elif stage == "janus-probe":
                result["value"]["observation"] = f"observed {request['id']}"
            elif stage == "janus":
                probes = sorted((item for item in dict(inputs).values()
                                 if item["stage"] == "janus-probe"),
                                key=lambda item: item["id"])
                returned.update({item["id"]: item for item in probes})
                self.assertEqual(len(probes), 2)
                heads_before.update(self.refs(repository, "refs/heads/janus/"))
                self.assertEqual(len(heads_before), 2, heads_before)
                for probe, destination in zip(probes, (selected, defeated)):
                    matches = [(ref, commit) for ref, commit in heads_before.items()
                               if self.recorded_probe(repository, commit, probe)]
                    self.assertEqual(len(matches), 1, (probe["id"], matches))
                    destination.update(dict(matches))
                result["value"]["branch_dispositions"] = {
                    probes[0]["id"]: {"disposition": "selected",
                                     "witness": "The first retained actual probe supports selection."},
                    probes[1]["id"]: {"disposition": "defeated",
                                     "witness": "The second retained actual probe supports defeat."},
                }
            return result

        def examiner(request, result):
            if request["stage"] == "assemble" and request.get("role") == "root":
                return root_accepted
            return True

        fixture = Fixture(worker_hook=worker, examiner_hook=examiner)
        result = run_round(self.source, directory, fixture.adapter,
                           fixture.examiner, workers=2, allowance=100,
                           repair_limit=0)
        self.assertEqual(result["qualified"], root_accepted, result)
        self.assertEqual(len(fixture.calls_for("janus-probe", "root")), 2)
        self.assertTrue(fixture.calls_for("assemble", "root"))
        self.assertEqual(len(selected), 1)
        self.assertEqual(len(defeated), 1)
        self.assertEqual(len(returned), 2)
        heads_after = self.refs(repository, "refs/heads/janus/")
        archive_after = self.refs(repository, "refs/horus/archive/")
        # Preserve the exact objects and returned evidence, even for defeated branches.
        for probe in returned.values():
            matches = [commit for commit in heads_before.values()
                       if self.recorded_probe(repository, commit, probe)]
            self.assertEqual(len(matches), 1, probe["id"])
        return heads_before, selected, defeated, heads_after, archive_after

    def test_qualified_root_reduces_only_defeated_branch_preserving_commit(self):
        before, selected, defeated, after, archive = self.run_comparison("qualified", True)
        self.assertEqual(after, selected)
        self.assertEqual(len(archive), 1)
        self.assertEqual(set(archive.values()), set(defeated.values()))
        self.assertEqual(set(before.values()), set(after.values()) | set(archive.values()))

    def test_held_root_leaves_both_janus_heads_unpruned(self):
        before, selected, defeated, after, archive = self.run_comparison("held", False)
        self.assertEqual(after, before)
        self.assertFalse(archive)


if __name__ == "__main__":
    unittest.main()
