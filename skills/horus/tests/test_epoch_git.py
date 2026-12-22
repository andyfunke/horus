"""Executable controls for exact epoch branch ownership and history."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from epoch_git import EpochGit, sha


class EpochGitTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = EpochGit(self.root / "epoch.git", b"spec\r\n", {"revision": "frozen"})
        self.receipts = self.root / "receipts"
        self.receipts.mkdir()
        (self.receipts / "request.json").write_bytes(b"{\"request\":1}\r\n")
        self.candidate = self.receipts / "candidate"
        self.candidate.mkdir()
        (self.candidate / "test.py").write_bytes(b"# exact\r\n")

    def test_concurrent_branch_admission_and_root_join(self):
        def run(epoch):
            initial = self.store.admit(epoch)
            dispatch = self.store.snapshot(epoch, "attempt", "dispatch", self.receipts,
                                           candidate_dir=self.candidate, expected=initial["commit"])
            settled = self.store.snapshot(epoch, "attempt", "settled", self.receipts,
                                          candidate_dir=self.candidate, expected=dispatch["commit"])
            return settled
        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = list(pool.map(run, ("A", "B")))
        self.assertNotEqual(a["ref"], b["ref"])
        self.assertNotEqual(a["worktree"], b["worktree"])
        receipt = self.store.evidence("A", a["commit"], "attempt", "settled")
        self.assertEqual(receipt["manifest"]["files"]["candidate/test.py"], sha(b"# exact\r\n"))
        later = self.store.snapshot("A", "later", "deferred", self.receipts)
        self.assertNotEqual(a["commit"], later["commit"])
        join = self.store.snapshot("root", "join", "join", self.receipts,
                                   parents=[a["commit"], b["commit"]])
        parents = self.store._git("rev-list", "--parents", "-1", join["commit"]).decode().split()
        self.assertEqual(parents[2:], [a["commit"], b["commit"]])
        resumed = EpochGit(self.root / "epoch.git", b"spec\r\n", {"revision": "frozen"})
        self.assertEqual(set(resumed.epochs()), {"A", "B", "root"})
        self.assertEqual(resumed.verify("A", a["commit"])["commit"], a["commit"])
        with self.assertRaises(ValueError):
            resumed.verify("A", b["commit"])

    def test_replay_and_conflict_preserve_original(self):
        first = self.store.snapshot("A", "attempt", "settled", self.receipts, candidate_dir=self.candidate)
        replay = self.store.snapshot("A", "attempt", "settled", self.receipts, candidate_dir=self.candidate)
        self.assertEqual(first["commit"], replay["commit"])
        (self.candidate / "test.py").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.store.snapshot("A", "attempt", "settled", self.receipts, candidate_dir=self.candidate)
        self.assertEqual(self.store.head("A")["commit"], first["commit"])
        with self.assertRaises(ValueError):
            EpochGit(self.root / "epoch.git", b"different", {"revision": "frozen"})
        (Path(first["worktree"]) / "unexpected.txt").write_bytes(b"unreconciled")
        with self.assertRaises(ValueError):
            self.store.head("A")

    def test_defeated_branch_archives_before_active_ref_removal(self):
        branch = self.store.snapshot("rival", "attempt", "settled", self.receipts)
        archived = self.store.archive("rival", branch["commit"])
        self.assertNotIn(branch["ref"], self.store.refs())
        self.assertEqual(self.store._ref(archived["archive"]), branch["commit"])
        self.assertEqual(self.store.evidence("rival", branch["commit"], "attempt", "settled")["commit"], branch["commit"])
        self.assertEqual(self.store.archive("rival", branch["commit"]), archived)


if __name__ == "__main__":
    unittest.main()
