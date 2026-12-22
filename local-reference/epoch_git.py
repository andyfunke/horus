"""Local, append-only Git worktrees for Horus construction epochs."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import threading


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class EpochGit:
    """One common admission root, one append-only branch per semantic epoch.

    The caller owns the run lock. Each branch has its own index, worktree and
    in-process lock. Git commits update refs with a compare-and-swap fence.
    Interrupted dirty worktrees are preserved and require reconciliation.
    """

    BASE = "refs/horus/admission"
    PHASES = frozenset(("dispatch", "settled", "deferred", "reopened", "join"))

    def __init__(self, directory, source, authority):
        self.directory = Path(directory).resolve()
        self.worktrees = self.directory.parent / "epoch-worktrees"
        self._guard = threading.Lock()
        self._locks = {}
        self._admitted = set()
        self._source = bytes(source)
        self._authority = canonical(authority)
        if not (self.directory / "HEAD").is_file():
            if self.directory.exists() and any(self.directory.iterdir()):
                raise ValueError("Epoch Git directory has no repository; preserve for reconciliation")
            self._run("init", "--bare", "--quiet", str(self.directory), bare=False)
        self.worktrees.mkdir(parents=True, exist_ok=True)
        self.base = self._ref(self.BASE)
        if self.base is None:
            if self._git("for-each-ref"):
                raise ValueError("Epoch Git admission missing in nonempty repository")
            records = {"source.bin": self._source, "authority.json": self._authority}
            entries = b"".join(f"100644 blob {self._git('hash-object', '-w', '--stdin', data=raw).decode().strip()}\t{name}\n".encode("ascii")
                               for name, raw in sorted(records.items()))
            tree = self._git("mktree", data=entries).decode().strip()
            self.base = self._git("commit-tree", tree, "-m", "Horus epoch admission").decode().strip()
            self._git("update-ref", self.BASE, self.base, "")
        if (self._git("show", self.base + ":source.bin") != self._source or
                self._git("show", self.base + ":authority.json") != self._authority):
            raise ValueError("Epoch Git admission authority differs from frozen source")

    def _run(self, *args, data=None, cwd=None, bare=True):
        command = ["git", "-c", "user.name=Horus", "-c", "user.email=horus@local.invalid",
                   "-c", "core.autocrlf=false", "-c", "core.longpaths=true"]
        if bare:
            command.extend(("--git-dir", str(self.directory)))
        completed = subprocess.run(command + list(args), input=data, cwd=cwd, check=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return completed.stdout

    def _git(self, *args, data=None):
        return self._run(*args, data=data)

    def _work(self, path, *args):
        return self._run(*args, cwd=path, bare=False)

    def _ref(self, ref):
        try:
            return self._git("rev-parse", "--verify", ref).decode().strip()
        except subprocess.CalledProcessError:
            return None

    @staticmethod
    def identity(epoch):
        if not isinstance(epoch, str) or not epoch.strip():
            raise ValueError("Epoch requires a stable semantic address")
        slug = sha(canonical(epoch))
        full = sha(f"ecta:v1|horus|epoch|{slug}".encode("utf-8"))
        return {"key": "horus:" + full[:20], "full_identity": full,
                "namespace": "horus", "kind": "epoch", "slug": slug, "semantic": epoch}

    def _location(self, epoch):
        slug = self.identity(epoch)["slug"][:24]
        return "refs/heads/epochs/" + slug, self.worktrees / slug

    def _lock(self, epoch):
        with self._guard:
            return self._locks.setdefault(epoch, threading.RLock())

    def _clean(self, path, ref, commit):
        status = self._work(path, "status", "--porcelain=v2", "--branch", "--untracked-files=all", "--ignored")
        lines = status.splitlines()
        branch_name = ref.removeprefix("refs/heads/") if ref else "(detached)"
        if (b"# branch.oid " + commit.encode("ascii") not in lines or
                b"# branch.head " + branch_name.encode("ascii") not in lines):
            raise ValueError("Epoch worktree identity or head differs from branch")
        if any(not line.startswith(b"# ") for line in lines):
            raise ValueError("Epoch worktree has uncommitted evidence; preserve for reconciliation")

    def admit(self, epoch):
        identity = self.identity(epoch)
        ref, worktree = self._location(epoch)
        with self._lock(epoch):
            with self._guard:
                head = self._ref(ref)
                if head is None:
                    if self._ref(self._archive_ref(epoch)) is not None:
                        raise ValueError("Reduced epoch requires a new authorized occurrence")
                    if worktree.exists():
                        raise ValueError("Epoch worktree exists without its branch")
                    self._git("update-ref", ref, self.base, "")
                    head = self.base
                if not worktree.exists():
                    self._git("worktree", "add", "--quiet", str(worktree), ref.removeprefix("refs/heads/"))
            self._clean(worktree, ref, head)
            marker = canonical(identity)
            if head == self.base:
                self._write(worktree / "epoch.json", marker)
                head = self._commit(worktree, ref, head, "Admit " + epoch, {"epoch.json": marker})
            elif self._git("show", head + ":epoch.json") != marker:
                raise ValueError("Epoch branch identity mismatch")
            self._admitted.add(epoch)
            return self._receipt(epoch, head)

    def _receipt(self, epoch, commit):
        ref, worktree = self._location(epoch)
        return {"epoch": epoch, "identity": self.identity(epoch), "ref": ref,
                "commit": commit, "worktree": str(worktree)}

    def head(self, epoch):
        ref, path = self._location(epoch)
        with self._lock(epoch):
            head = self._ref(ref)
            if head is None:
                archive = self._archive_ref(epoch)
                head = self._ref(archive)
                if head is None:
                    raise ValueError("Epoch not admitted")
                self._clean(path, None, head)
                self._check_identity(epoch, head)
                return {**self._receipt(epoch, head), "archive": archive}
            self._clean(path, ref, head)
            self._check_identity(epoch, head)
            return self._receipt(epoch, head)

    def _check_identity(self, epoch, commit):
        expected = [canonical(self.identity(epoch)), self._source, self._authority]
        if self._objects(commit, ("epoch.json", "source.bin", "authority.json")) != expected:
            raise ValueError("Epoch branch identity or frozen authority mismatch")

    def verify(self, epoch, commit=None):
        """Validate a pinned first-parent revision, including historical attempts."""
        current = self.head(epoch)
        selected = commit or current["commit"]
        if selected != current["commit"]:
            if selected not in self._git("rev-list", "--first-parent", current["commit"]).decode().splitlines():
                raise ValueError("Epoch commit is absent from its first-parent history")
            self._check_identity(epoch, selected)
        result = self._receipt(epoch, selected)
        result["tree"] = self._git("rev-parse", selected + "^{tree}").decode().strip()
        return result

    def epochs(self):
        """Enumerate refs independently of the caller journal, including orphan admissions."""
        result = {}
        for ref, commit in self.refs().items():
            if commit == self.base:
                raise ValueError("Incomplete epoch branch admission: " + ref)
            identity = json.loads(self._git("show", commit + ":epoch.json"))
            epoch = identity["semantic"]
            if self._location(epoch)[0] != ref or self.identity(epoch) != identity:
                raise ValueError("Epoch registry ref and identity disagree")
            result[epoch] = self.head(epoch)
        return result

    def refs(self):
        """List physical branch refs without interpreting worktree state."""
        refs = self._git("for-each-ref", "--format=%(refname) %(objectname)", "refs/heads/epochs/")
        return dict(line.split() for line in refs.decode().splitlines())

    def _archive_ref(self, epoch):
        return "refs/horus/epoch-archive/" + self.identity(epoch)["slug"][:24]

    def archive(self, epoch, commit):
        """Retain a defeated epoch's exact history while retiring its active ref."""
        with self._lock(epoch):
            current = self.head(epoch)
            if current["commit"] != commit:
                raise ValueError("Epoch changed before authorized reduction")
            if "archive" in current:
                return current
            archive = self._archive_ref(epoch)
            existing = self._ref(archive)
            if existing is None:
                self._git("update-ref", archive, commit, "")
            elif existing != commit:
                raise ValueError("Epoch archive already has a different revision")
            path = Path(current["worktree"])
            self._work(path, "checkout", "--quiet", "--detach", commit)
            self._clean(path, None, commit)
            self._git("update-ref", "-d", current["ref"], commit)
            return self.head(epoch)

    def evidence(self, epoch, commit, occurrence, phase):
        """Read the precise phase manifest and verify each captured Git object."""
        result = self.verify(epoch, commit)
        prefix = "history/" + sha(canonical(occurrence))[:20] + "/" + phase
        manifest = json.loads(self._git("show", commit + ":" + prefix + "/entry.json"))
        if (manifest["epoch"] != self.identity(epoch) or manifest["occurrence"] != occurrence or
                manifest["phase"] != phase):
            raise ValueError("Epoch evidence identity mismatch")
        parents = [manifest["previous"], *(parent for parent in manifest["parents"]
                                          if parent != manifest["previous"])]
        if self._git("rev-list", "--parents", "-1", commit).decode().split()[1:] != parents:
            raise ValueError("Epoch evidence commit parents differ from declared lineage")
        names = list(manifest["files"])
        captured = self._objects(commit, [prefix + "/" + name for name in names])
        for name, raw in zip(names, captured):
            if sha(raw) != manifest["files"][name]:
                raise ValueError("Epoch evidence digest mismatch: " + name)
        result["manifest"] = manifest
        return result

    @staticmethod
    def _write(path, raw):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(raw)

    @staticmethod
    def _files(directory):
        if directory is None:
            return {}
        directory = Path(directory)
        if not directory.is_dir() or directory.is_symlink():
            raise ValueError("Evidence directory unavailable or symbolic")
        result = {}
        paths = set()
        for path in sorted(directory.rglob("*")):
            if path.is_symlink():
                raise ValueError("Symbolic evidence cannot be admitted")
            name = path.relative_to(directory).as_posix()
            if any(character in name for character in ("\n", "\r", "\0")):
                raise ValueError("Evidence path contains a protocol delimiter")
            if any(part.casefold() == ".git" for part in path.relative_to(directory).parts):
                raise ValueError("Evidence cannot contain Git control paths")
            if name.casefold() in paths:
                raise ValueError("Case-conflicting evidence path: " + name)
            paths.add(name.casefold())
            if path.is_file():
                result[name] = path.read_bytes()
        return result

    def _objects(self, revision, names):
        """Read exact blobs in one Git invocation, including binary payloads."""
        raw = self._git("cat-file", "--batch", data=b"".join(
            (revision + ":" + name + "\n").encode("utf-8") for name in names))
        offset = 0
        result = []
        for name in names:
            boundary = raw.index(b"\n", offset)
            fields = raw[offset:boundary].split()
            if len(fields) != 3 or fields[1] != b"blob":
                raise ValueError("Git evidence object missing or not a blob: " + name)
            size = int(fields[2])
            start = boundary + 1
            result.append(raw[start:start + size])
            offset = start + size + 1
        return result

    def _commit(self, worktree, ref, previous, message, records, parents=()):
        self._work(worktree, "add", "-f", "--", *sorted({name.rsplit("/", 1)[0] if "/" in name else name
                                                       for name in records}))
        tree = self._work(worktree, "write-tree").decode().strip()
        # Check captured object bytes before moving the public branch ref.
        for name, raw in zip(records, self._objects(tree, records)):
            if records[name] != raw:
                raise ValueError("Git object differs from exact evidence bytes")
        args = ["commit-tree", tree, "-m", message, "-p", previous]
        for parent in dict.fromkeys(parents):
            if parent == previous:
                continue
            self._git("merge-base", "--is-ancestor", self.base, parent)
            args.extend(("-p", parent))
        commit = self._git(*args).decode().strip()
        self._git("update-ref", ref, commit, previous)
        self._clean(worktree, ref, commit)
        return commit

    def snapshot(self, epoch, occurrence, phase, receipt_dir, *, candidate_dir=None,
                 parents=(), expected=None):
        if phase not in self.PHASES or not isinstance(occurrence, str) or not occurrence:
            raise ValueError("Snapshot requires an occurrence and recognized phase")
        parents = tuple(dict.fromkeys(parents))
        with self._lock(epoch):
            current = self.head(epoch) if epoch in self._admitted else self.admit(epoch)
            if "archive" in current:
                raise ValueError("Reduced epoch cannot accept a new snapshot")
            previous = current["commit"]
            if expected is not None and previous != expected:
                raise ValueError("Stale epoch snapshot parent")
            worktree = Path(current["worktree"])
            prefix = "history/" + sha(canonical(occurrence))[:20] + "/" + phase
            # The candidate is copied once into its own namespace. Do not copy
            # candidate payloads a second time from the surrounding attempt.
            receipts = self._files(receipt_dir)
            if candidate_dir is not None:
                try:
                    candidate_prefix = Path(candidate_dir).resolve().relative_to(Path(receipt_dir).resolve()).as_posix()
                except ValueError:
                    candidate_prefix = None
                if candidate_prefix and candidate_prefix != ".":
                    receipts = {name: raw for name, raw in receipts.items()
                                if not name.startswith(candidate_prefix + "/")}
            files = {"receipt/" + name: raw for name, raw in receipts.items()}
            files.update({"candidate/" + name: raw for name, raw in self._files(candidate_dir).items()})
            entries = {"epoch": self.identity(epoch), "occurrence": occurrence, "phase": phase,
                       "parents": list(dict.fromkeys(parents)),
                       "files": {name: sha(raw) for name, raw in sorted(files.items())}}
            location = worktree / prefix
            if location.exists():
                stored = json.loads((location / "entry.json").read_bytes())
                recorded_parent = stored.pop("previous")
                if stored != entries or any((location / name).read_bytes() != raw for name, raw in files.items()):
                    raise ValueError("Conflicting immutable epoch occurrence")
                commit = self._git("log", "--first-parent", "-1", "--format=%H", previous, "--", prefix).decode().strip()
                if self._git("rev-parse", commit + "^1").decode().strip() != recorded_parent:
                    raise ValueError("Epoch snapshot parent differs from recorded lineage")
                return self.verify(epoch, commit)
            entries["previous"] = previous
            files["entry.json"] = canonical(entries)
            records = {prefix + "/" + name: raw for name, raw in files.items()}
            for name, raw in records.items():
                self._write(worktree / name, raw)
            commit = self._commit(worktree, current["ref"], previous, phase + " " + occurrence, records, parents)
            return self._receipt(epoch, commit)
