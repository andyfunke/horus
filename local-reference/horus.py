"""Host Genesis orchestration. Actual work and independent examination are injected."""
import argparse
from collections.abc import Mapping
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from dataclasses import dataclass, replace
import hashlib
import json
import os
import re
import runpy
from pathlib import Path, PurePosixPath, PureWindowsPath
import subprocess
import sys
import shutil
import threading

AUTHORITY = Path(__file__).resolve().parents[1] / "skills" / "horus"
DESIGN = Path(os.environ.get("HORUS_SKILL_ROOT", str(AUTHORITY / "dependencies"))).resolve()
CHECKOUT = DESIGN
from runtime import parse_source, isolation_command
from epoch_git import EpochGit

CONSTELLATION_LOCK = AUTHORITY / "constellation-lock.json"


def verify_constellation():
    if not CONSTELLATION_LOCK.is_file():
        raise ValueError("Required Git-pinned constellation authority is absent")
    raw = CONSTELLATION_LOCK.read_bytes()
    lock = json.loads(raw)
    verified = {}
    for name in ("canary", "reaper"):
        selected = lock["skills"][name]
        commit = selected["commit"]
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError(f"Constellation Git revision absent: {name}")
        files = {}
        for relative, record in selected["files"].items():
            local = (CHECKOUT / record["local"]).resolve()
            if not local.is_relative_to(DESIGN / name):
                raise ValueError(f"Constellation path escapes its selected skill: {name}/{relative}")
            content = local.read_bytes()
            if hashlib.sha256(content).hexdigest() != record["sha256"]:
                raise ValueError(f"Constellation Git pin drift: {name}/{relative}")
            files[relative] = {"sha256": record["sha256"]}
            if relative.endswith(".md"):
                files[relative]["text"] = content.decode("utf-8")
        required = "scripts/canary.py" if name == "canary" else "reaper.py"
        if required not in files or "SKILL.md" not in files:
            raise ValueError(f"Constellation executable or literal skill absent: {name}")
        if (CHECKOUT / selected["files"][required]["local"]).resolve() != (DESIGN / name / required).resolve():
            raise ValueError(f"Constellation executable binding differs from the verified source: {name}")
        verified[name] = {"commit": commit, "repo": selected["repo"], "files": files}
    return verified, hashlib.sha256(raw).hexdigest()


CONSTELLATION_PINS, CONSTELLATION_DIGEST = verify_constellation()
sys.path.insert(0, str(DESIGN / "canary/scripts"))
from canary import Canary
sys.path.insert(0, str(DESIGN / "reaper"))
from reaper import diagnose
if (Path(sys.modules[Canary.__module__].__file__).resolve() != (DESIGN / "canary/scripts/canary.py").resolve()
        or Path(sys.modules[diagnose.__module__].__file__).resolve() != (DESIGN / "reaper/reaper.py").resolve()):
    raise ValueError("Imported constellation executable differs from its pinned Git source")

PATRONS = {"hecate": "triple-hecate", "jacquard": "jacquard",
           "ada": "lovelace", "megistus": "trismegistus", "janus": "janus", "janus-probe": "janus",
           "testgen": "trismegistus", "pseudocode": "trismegistus",
           "codegen": "trismegistus", "assemble": "trismegistus"}
LOWERING = ("hecate", "janus", "jacquard", "ada", "megistus",
            "testgen", "pseudocode", "codegen", "assemble")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def freeze(path, value):
    raw = canonical(value)
    with path.open("xb") as stream:
        stream.write(raw)
    return digest(raw)


def mint_key(kind, slug):
    path = DESIGN / "supergit/scripts/supergit/hashing.py"
    lock = json.loads((AUTHORITY / "pin-lock.json").read_bytes())
    pinned = lock["skills"]["supergit"]["files"]["scripts/supergit/hashing.py"]
    if digest(path.read_bytes()) != pinned["sha256"]:
        raise ValueError("Supergit hashing authority drift")
    return runpy.run_path(str(path))["mint"]("horus", kind, slug)


def load_pins():
    lock = json.loads((AUTHORITY / "pin-lock.json").read_bytes())
    result = {}
    for name, entry in lock["skills"].items():
        files = {}
        for relative, record in entry["files"].items():
            installed = DESIGN / name / relative
            raw = installed.read_bytes()
            if digest(raw) != record["sha256"]:
                raise ValueError(f"Patron archive drift: {name}/{relative}")
            # Lossless UTF-8 instruction text and exact digests; no regenerated procedures.
            files[relative] = {"sha256": digest(raw)}
            if relative.endswith(".md"):
                files[relative]["text"] = raw.decode("utf-8")
        result[name] = {"commit": entry["commit"], "files": files}
    return {**result, **CONSTELLATION_PINS}


class Inputs(Mapping):
    """Observe reads at the actual adapter boundary, separately from output claims."""
    def __init__(self, values, observe=None):
        self.values = values
        self.reads = {}
        self.observe = observe
        self.ordinals = {}

    def __getitem__(self, key):
        raw = self.values[key]
        captured = canonical(raw)
        self.reads[key] = digest(captured)
        ordinal = self.ordinals.get(key, 0) + 1
        self.ordinals[key] = ordinal
        if self.observe:
            self.observe(key, captured, ordinal)
        return json.loads(captured)

    def __iter__(self):
        return iter(self.values)

    def __len__(self):
        return len(self.values)

    @property
    def complete(self):
        return self.reads.keys() == self.values.keys()


class ObservedRequest(dict):
    """Observe actual request field reads; serialization is classified separately."""
    fields = ("source", "contract", "pins")

    def __init__(self, value, observe):
        super().__init__(value)
        self.observe = observe
        self.ordinals = {}

    def __getitem__(self, key):
        value = super().__getitem__(key)
        if key in self.fields:
            ordinal = self.ordinals.get(key, 0) + 1
            self.ordinals[key] = ordinal
            self.observe(key, canonical(value), ordinal)
        return value

    def __iter__(self):
        return super().__iter__()

    def get(self, key, default=None):
        return self[key] if key in self else default

    def items(self):
        return ((key, self[key]) for key in self)

    def values(self):
        return (self[key] for key in self)

    def copy(self):
        return dict(self.items())


@dataclass(frozen=True)
class Node:
    id: str
    stage: str
    role: str
    dependencies: tuple
    contract: dict


def lowering_nodes(prefix, role, previous, contract):
    nodes = {}
    for stage in LOWERING:
        key = f"{prefix}/{stage}"
        deps = [previous]
        if stage == "pseudocode":
            deps.append(f"{prefix}/megistus")
        if stage in ("codegen", "assemble"):
            deps.extend(f"{prefix}/{s}" for s in ("megistus", "testgen"))
        nodes[key] = Node(key, stage, role, tuple(dict.fromkeys(deps)), contract)
        previous = key
    return nodes


def roster(inventory):
    nodes = {}
    root = Node("root/hecate", "hecate", "root", (), {})
    nodes[root.id] = root
    previous = root.id
    for stage in ("janus", "jacquard", "ada", "megistus", "testgen"):
        key = f"root/{stage}"
        nodes[key] = Node(key, stage, "root", (previous,), {})
        previous = key
    terminals = []
    for role in inventory["roles"]:
        # R04: runtime prerequisites are not construction gates.
        nodes.update(lowering_nodes(role["id"], role["role"], root.id, role))
        terminals.append(f'{role["id"]}/assemble')
    runtime_contract = {"roles": inventory["roles"], "runtime_prerequisites_not_construction_gates": True}
    root_inputs = ["root/megistus", "root/testgen"] + terminals + [f'{role["id"]}/testgen' for role in inventory["roles"]]
    nodes["root/assemble"] = Node("root/assemble", "assemble", "root", tuple(root_inputs), runtime_contract)
    return nodes


def expected_host_duties(inventory):
    """Independent R05/R88 host crossing control; never enumerate the dispatch roster.

    R88 establishes the applicable Patron drafting order. R05 separately names
    the test, plan, implementation and assembly crossings. R04 makes each
    source role eligible from the root specification rather than runtime peers.
    """
    controls = {
        "janus": ("hecate",),
        "jacquard": ("janus",),
        "ada": ("jacquard",),
        "megistus": ("ada",),
        "testgen": ("megistus",),
    }
    root = {f"root/{stage}": Node(f"root/{stage}", stage, "root",
            tuple(f"root/{producer}" for producer in producers), {})
            for stage, producers in controls.items()}
    root["root/hecate"] = Node("root/hecate", "hecate", "root", (), {})
    result = dict(root)
    role_lowering = {
        **controls,
        "pseudocode": ("testgen", "megistus"),
        "codegen": ("pseudocode", "megistus", "testgen"),
        "assemble": ("codegen", "megistus", "testgen"),
    }
    for role in inventory["roles"]:
        prefix = role["id"]
        result[f"{prefix}/hecate"] = Node(f"{prefix}/hecate", "hecate", role["role"],
                                         ("root/hecate",), role)
        for stage, producers in role_lowering.items():
            key = f"{prefix}/{stage}"
            result[key] = Node(key, stage, role["role"],
                               tuple(f"{prefix}/{producer}" for producer in producers), role)
    root_inputs = ["root/megistus", "root/testgen"]
    root_inputs.extend(f'{role["id"]}/assemble' for role in inventory["roles"])
    root_inputs.extend(f'{role["id"]}/testgen' for role in inventory["roles"])
    result["root/assemble"] = Node("root/assemble", "assemble", "root", tuple(root_inputs),
                                  {"roles": inventory["roles"],
                                   "runtime_prerequisites_not_construction_gates": True})
    return result


class JanusBranches:
    """Local Git evidence branches for material rival invocations. No remote."""
    def __init__(self, directory):
        self.directory = directory
        self.lock = threading.Lock()

    def git(self, *args, data=None):
        output = subprocess.run(["git", "--git-dir", str(self.directory),
                                 "-c", "user.name=Horus", "-c", "user.email=horus@local.invalid",
                                 *args], input=data, capture_output=True, check=True,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return output.stdout.decode("ascii").strip()

    def ensure(self):
        with self.lock:
            if not (self.directory / "HEAD").is_file():
                subprocess.run(["git", "init", "--bare", "--quiet", str(self.directory)],
                               capture_output=True, check=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def ref(self, key, attempt):
        return "refs/heads/janus/" + digest(canonical([key, attempt]))[:24]

    def snapshot(self, ref, folder, parent=None):
        self.ensure()
        entries = []
        for path in sorted(folder.glob("*.json")):
            blob = self.git("hash-object", "-w", "--stdin", data=path.read_bytes())
            entries.append(f"100644 blob {blob}\t{path.name}\n")
        tree = self.git("mktree", data="".join(entries).encode("ascii"))
        args = ["commit-tree", tree, "-m", "Horus Janus exact scope and evidence"]
        if parent:
            args.extend(("-p", parent))
        commit = self.git(*args)
        self.git("update-ref", ref, commit, parent or "")
        return commit

    def archive(self, ref, commit):
        archive = "refs/horus/archive/" + ref.rsplit("/", 1)[-1]
        self.git("update-ref", archive, commit)
        if self.git("rev-parse", archive) != commit:
            raise RuntimeError("Janus archive did not preserve exact commit")
        try:
            current = self.git("rev-parse", "--verify", ref)
        except subprocess.CalledProcessError:
            return archive
        if current != commit:
            raise RuntimeError("Janus active ref moved after qualification")
        self.git("update-ref", "-d", ref, commit)
        return archive


class Round:
    def __init__(self, source, directory, adapter, examiner, workers, allowance, repair_limit, resume=False, isolation=None):
        if workers < 1 or allowance < 1 or (repair_limit is not None and repair_limit < 0):
            raise ValueError("positive capacity/allowance and nonnegative repair limit required")
        if adapter is examiner:
            raise ValueError("independent examination requires a separate handler")
        self.source = source.read_bytes()
        self.expansions = {}
        self.pins = load_pins()
        directory = Path(directory).resolve()
        self.directory = directory
        self.branches = JanusBranches(directory / "janus.git")
        self.branch_receipts = {}
        if not resume:
            directory.mkdir(parents=True, exist_ok=False)
            (directory / "source.bin").write_bytes(self.source)
        elif (directory / "source.bin").read_bytes() != self.source:
            raise ValueError("resume source does not match frozen authority")
        self.anchor = digest(self.source)
        self.root_key = mint_key("obligation", "genesis-orchestration")["key"]
        self.host_verification = {"source_sha256": self.anchor, "source_byte_count": len(self.source),
            "root_key": self.root_key, "controller_sha256": digest(Path(__file__).read_bytes()),
            "epoch_git_sha256": digest(Path(sys.modules[EpochGit.__module__].__file__).read_bytes()),
            "runtime_sha256": digest(Path(__file__).with_name("runtime.py").read_bytes()),
            "pin_lock_sha256": digest((AUTHORITY / "pin-lock.json").read_bytes()),
            "constellation_lock_sha256": CONSTELLATION_DIGEST,
            "verified_pins": {name: {"commit": pin["commit"],
                "files": {path: value["sha256"] for path, value in pin["files"].items()}}
                for name, pin in self.pins.items()},
            "observation": "Host read exact source bytes and checked every pinned authority file against the Git-imported SHA-256 lock."}
        self.adapter, self.examiner = adapter, examiner
        self.isolation = isolation
        self.workers, self.remaining, self.repair_limit = workers, allowance, repair_limit
        self.results, self.states, self.attempts = {}, {}, {}
        self.history, self.repairs = [], {}
        self.repair_signatures = {}
        self.tombstones = {}
        self.counter = 0
        self.receipts = {}
        self.auxiliary = {}
        self.replaying = False
        self.repair_cycles = 0
        self.repair_held = False
        self.guard = threading.Lock()
        self.epochs = EpochGit(directory / "epochs.git", self.source, self.host_verification)
        self.epoch_branches = {}
        self.epoch_qualified = {}
        self.epoch_holds = {}
        self.deferrals = {}
        self.journal = directory / "events.jsonl"
        self.canary = Canary(directory / "canary", self.anchor,
                             self.root_key + ":" + digest(str(directory).encode("utf-8"))[:20])
        if not resume:
            admission = "root/@admission"
            self.canary.declare(admission, "specification", revision=self.anchor,
                                metadata={"source_obligation": self.root_key,
                                          "authority": self.anchor, "site": "parse-source"})
            self.canary.register_attempt(admission, 1, {"specification": self.anchor},
                                         fence=self.anchor,
                                         revision=self.anchor)
            admitted_bytes = self.canary.capture_value(admission, "specification", 1, self.source,
                                                       fence=self.anchor)
        else:
            admitted_bytes = self.source
        self.inventory = parse_source(admitted_bytes)
        self.expected_duties = expected_host_duties(self.inventory)
        self.nodes = roster(self.inventory)
        self.base_nodes = dict(self.nodes)
        self.canary_placements = {}
        self.canary_keys = {}
        self.canary_graph = set()
        self.epoch_canary_graph = {}
        if not resume:
            self._interpolate()
        expected = {
            "authority": self.anchor, "root_key": self.root_key, "allowance": allowance,
            "adapter": adapter_identity(adapter), "examiner": adapter_identity(examiner),
            "isolation": isolation,
            "pins": {k: v["commit"] for k, v in self.pins.items()},
            "parse_diagnostics": self.inventory["diagnostics"],
            "independent_nodes": {key: {"role": node.role, "stage": node.stage, "dependencies": node.dependencies}
                                  for key, node in self.expected_duties.items()},
            "nodes": {k: {"role": n.role, "stage": n.stage, "dependencies": n.dependencies}
                      for k, n in self.nodes.items()}}
        self.expected_digest = digest(canonical(expected))
        self.host_verification["expected_roster_sha256"] = self.expected_digest
        self.verification_digest = digest(canonical(self.host_verification))
        if resume:
            if (directory / "expected.json").read_bytes() != canonical(expected):
                raise ValueError("resume adapter, allowance or authority changed")
            if (directory / "host-verification.json").read_bytes() != canonical(self.host_verification):
                raise ValueError("resume host verification changed")
            self.restore(allowance)
            self._interpolate()
        else:
            freeze(directory / "expected.json", expected)
            freeze(directory / "host-verification.json", self.host_verification)
            self.event("admitted", authority=self.anchor, attribution="host")

    @staticmethod
    def epoch_for(node):
        if node.stage in ("flash", "tombstone"):
            return node.contract["responsible"].rsplit("/", 1)[0]
        if node.stage == "janus-probe":
            return node.id
        if node.stage == "reaper" or node.id.startswith("root/ada-settle/"):
            return "root"
        return node.id.rsplit("/", 1)[0]

    def admit_epoch(self, node):
        epoch = self.epoch_for(node)
        if epoch in self.epoch_holds:
            raise RuntimeError("Epoch has unreconciled Git evidence")
        if epoch not in self.epoch_branches:
            branch = self.epochs.admit(epoch)
            self.epoch_branches[epoch] = branch
            self.event("epoch-admitted", id=node.id, **branch)
        return epoch, self.epoch_branches[epoch]

    def snapshot_epoch(self, node, occurrence, phase, folder, *, candidate=None, parents=()):
        epoch, previous = self.admit_epoch(node)
        branch = self.epochs.snapshot(epoch, occurrence, phase, folder, candidate_dir=candidate,
                                      parents=parents, expected=previous["commit"])
        self.epoch_branches[epoch] = branch
        self.event("epoch-snapshot", id=node.id, occurrence=occurrence, phase=phase,
                   previous_commit=previous["commit"], **branch)
        return branch

    def continuation_snapshot(self, node, phase, record):
        occurrence = digest(canonical(record))
        folder = self.directory / "continuations" / occurrence
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "continuation.json"
        if path.exists():
            if path.read_bytes() != canonical(record):
                raise ValueError("Continuation evidence changed")
        else:
            freeze(path, record)
        return self.snapshot_epoch(node, occurrence, phase, folder)

    def defer_unsettled(self):
        """Wright Bros preserves the open caller and its exact branch lineage."""
        expected = self._expected_graph()
        for key, state in sorted(self.states.items()):
            if key not in expected or state in ("qualified", "excluded"):
                continue
            node = expected[key]
            previous = self.deferrals.get(key)
            if previous and previous["status"] == "open" and previous["state"] == state:
                continue
            blockers = {p: self.states.get(p, "due") for p in node.dependencies
                        if self.states.get(p) not in ("qualified", "excluded")}
            try:
                epoch, branch = self.admit_epoch(node)
                record = {"id": key, "owner": node.role, "epoch": epoch, "state": state,
                          "continuation": key, "blockers": blockers, "dependencies": list(node.dependencies),
                          "input_revisions": {p: self.receipts.get(p) for p in node.dependencies},
                          "original_receipt": self.receipts.get(key), "original_commit": branch["commit"],
                          "affected_readers": sorted(self.affected_readers({key})), "remaining": self.remaining,
                          "reopen_condition": ("reconcile uncertain execution" if state == "unknown" else
                                               "qualified changed premise and current prerequisite receipts"),
                          "status": "open"}
                committed = self.continuation_snapshot(node, "deferred", record)
                record["commit"] = committed["commit"]
                self.deferrals[key] = record
                self.event("epoch-deferred", **record)
            except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
                self.epoch_holds[self.epoch_for(node)] = str(error)
                self.event("epoch-evidence-hold", id=key, epoch=self.epoch_for(node), reason=str(error))

    def resume_continuation(self, node):
        prior = self.deferrals.get(node.id)
        if prior is None or prior["status"] != "released":
            return
        record = {**prior, "status": "resumed", "current_inputs": {
            p: self.receipts.get(p) for p in node.dependencies}, "next_attempt": self.attempts.get(node.id, 0) + 1}
        branch = self.continuation_snapshot(node, "reopened", record)
        record["commit"] = branch["commit"]
        self.deferrals[node.id] = record
        self.event("epoch-resumed", **record)

    def _placement(self, node, producer, *, request=False, repeat=False, guard="applicable", reason=None, pending=None):
        consumer = node.id + "/@request" if request else node.id
        if repeat:
            consumer += "/@local-reads"
            if guard == "applicable":
                guard = "unknown"
                reason = "additional handler-local accesses have no independently fixed multiplicity"
        identity = (consumer, producer)
        current = (node, request, repeat, guard, reason)
        if self.canary_placements.get(identity) == current:
            return
        if node.id not in self.canary_keys:
            self.canary_keys[node.id] = mint_key("obligation", node.id.lower().replace(":", "."))["key"]
        metadata = {"stage": node.stage, "role": node.role, "parent_node": node.id,
                    "source_obligation": self.canary_keys[node.id],
                    "authority": self.anchor, "source_span": node.contract.get("scope",
                        node.contract.get("occurrence")),
                    "contract_revision": digest(canonical(node.contract)), "guard_reason": reason,
                    "boundary": "handler-local access" if repeat else "first semantic consumption"}
        placement = {"consumer": consumer, "producer": producer, "guard": guard,
                     "revision": self.anchor, "predecessors": node.dependencies, "metadata": metadata,
                     "multiplicity": None if repeat else 1}
        if pending is None:
            self.canary.declare(**placement)
        else:
            pending.append(placement)
        self.canary_placements[identity] = current

    def _expected_graph(self):
        expected = dict(self.nodes)
        for key, obligation in self.expected_duties.items():
            if key in expected:
                actual = expected[key]
                expected[key] = replace(actual, dependencies=tuple(dict.fromkeys(actual.dependencies + obligation.dependencies)))
            else:
                expected[key] = obligation
        return expected

    def _interpolate(self):
        current = set()
        epoch_current = {}
        pending = []
        for node in self._expected_graph().values():
            excluded = self.states.get(node.id) == "excluded"
            guard = "excluded" if excluded else "applicable"
            reason = "no material rival" if excluded else None
            for producer in node.dependencies:
                current.add((node.id, producer))
                current.add((node.id + "/@local-reads", producer))
                self._placement(node, producer, guard=guard, reason=reason, pending=pending)
                self._placement(node, producer, repeat=True, guard=guard, reason=reason, pending=pending)
                if producer.endswith(("/testgen", "/assemble")):
                    placement = {"consumer": node.id + "/@epoch", "producer": producer,
                        "site": "git-qualified-input", "revision": self.anchor, "predecessors": node.dependencies,
                        "guard": guard, "metadata": {"boundary": "actual Git object verification", "stage": node.stage}}
                    crossing = (node.id, producer)
                    epoch_current[crossing] = placement
                    if self.epoch_canary_graph.get(crossing) != placement:
                        pending.append(placement)
            for field in ObservedRequest.fields:
                current.add((node.id + "/@request", field))
                current.add((node.id + "/@request/@local-reads", field))
                self._placement(node, field, request=True, guard=guard, reason=reason, pending=pending)
                self._placement(node, field, request=True, repeat=True, guard=guard, reason=reason, pending=pending)
        for identity in self.canary_graph - current:
            previous, request, repeat, _, _ = self.canary_placements[identity]
            self._placement(previous, identity[1], request=request, repeat=repeat, guard="excluded", reason="superseded graph placement", pending=pending)
        for crossing in self.epoch_canary_graph.keys() - epoch_current.keys():
            pending.append({**self.epoch_canary_graph[crossing], "guard": "excluded"})
        if pending:
            self.canary.interpolate(pending)
        self.canary_graph = current
        self.epoch_canary_graph = epoch_current

    def event(self, kind, **data):
        if self.replaying:
            return
        with self.guard:
            self.counter += 1
            row = {"sequence": self.counter, "event": kind, **data}
            self.history.append(row)
            with self.journal.open("ab") as stream:
                stream.write(canonical(row) + b"\n")
                stream.flush()
                os.fsync(stream.fileno())

    def restore(self, allowance):
        """Replay exact dispatch and result evidence. A send without a valid
        terminal receipt stays unknown; no model call is repeated on restart."""
        history = [json.loads(line) for line in self.journal.read_bytes().splitlines()]
        if not history or [row["sequence"] for row in history] != list(range(1, len(history) + 1)):
            raise ValueError("journal sequence is incomplete or inconsistent")
        self.replaying = True
        self.history = history
        self.counter = len(history)
        self.remaining = allowance
        auxiliary = self.auxiliary
        branch_dispatches = {}
        sent = set()
        held_before_send = set()
        applied_flash = set()
        for event in history:
            kind = event["event"]
            key = event.get("id")
            if kind in ("epoch-admitted", "epoch-snapshot", "epoch-archive"):
                epoch = event["epoch"]
                previous = self.epoch_branches.get(epoch)
                if kind == "epoch-snapshot" and (previous is None or previous["commit"] != event["previous_commit"]):
                    self.epoch_holds[epoch] = "Discontinuous epoch journal"
                self.epoch_branches[epoch] = {field: event[field] for field in
                    ("epoch", "identity", "ref", "commit", "worktree")}
                if kind == "epoch-archive":
                    self.epoch_branches[epoch]["archive"] = event["archive"]
                if kind == "epoch-snapshot" and event["phase"] == "dispatch":
                    branch_dispatches[event["occurrence"]] = (key, epoch)
            elif kind in ("epoch-deferred", "epoch-deferral-released", "epoch-resumed"):
                self.deferrals[key] = {field: value for field, value in event.items() if field not in ("event", "sequence")}
            elif kind == "epoch-evidence-hold":
                self.epoch_holds[event["epoch"]] = event["reason"]
            elif kind == "dispatch":
                sent.add(event["receipt"])
                self.remaining -= 1
                self.attempts[key] = max(self.attempts.get(key, 0), event["attempt"])
                if key in self.nodes:
                    self.states[key] = "unknown"
                else:
                    auxiliary[key] = ("unknown", None)
                    suffix = re.search(r"/(?:reaper|flash)/(\d+)$", key)
                    if suffix:
                        self.repair_cycles = max(self.repair_cycles, int(suffix[1]))
            elif kind == "settled":
                folder = self.directory / "attempts" / event["receipt"]
                files = {name: (folder / (name + ".json")).read_bytes()
                         for name in ("request", "inputs", "return", "judgment")}
                if digest(files["request"]) != event["receipt"] or any(
                        digest(files[name]) != event["digests"][name] for name in files):
                    raise ValueError("resume receipt changed")
                request, result, judgment = (json.loads(files[n]) for n in ("request", "return", "judgment"))
                if request["authority"] != self.anchor or request["id"] != key or request["attempt"] != event["attempt"]:
                    raise ValueError("resume stale receipt")
                status = judgment.get("disposition", "qualified" if judgment["qualified"] else "failed")
                epoch, commit = event["epoch"], event["epoch_commit"]
                try:
                    if self.epoch_branches[epoch]["commit"] != commit:
                        raise ValueError("Settled receipt lacks matching epoch snapshot")
                    evidence = self.epochs.evidence(epoch, commit, event["receipt"], "settled")["manifest"]["files"]
                    if any(evidence.get("receipt/" + name + ".json") != digest(raw) for name, raw in files.items()):
                        raise ValueError("Settled receipt differs from Git evidence")
                    for name, expected in judgment.get("candidate_manifest", {}).items():
                        if (evidence.get("candidate/" + name) != expected or
                                digest((folder / "candidate" / name).read_bytes()) != expected):
                            raise ValueError("Settled candidate differs from qualified Git evidence")
                except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as error:
                    self.epoch_holds[epoch] = str(error)
                    status = "observer-gap"
                self.receipts[key] = {"request": digest(files["request"]), "input": digest(files["inputs"]),
                                      "return": digest(files["return"]), "judgment": digest(files["judgment"]),
                                      "path": str(folder), "hashkey": request["hashkey"], "epoch_commit": commit}
                if status == "qualified":
                    self.epoch_qualified[key] = commit
                if key in self.nodes:
                    self.states[key], self.results[key] = status, result
                    if status == "qualified" and self.nodes[key].stage == "hecate":
                        self.extend(self.nodes[key], result)
                else:
                    auxiliary[key] = (status, result)
            elif kind == "excluded" and key in self.nodes:
                producer = self.nodes[key].dependencies[0]
                self.states[key] = "excluded"
                self.results[key] = self.results[producer]
                self.receipts[key] = {"excluded": True, "pass_through": producer,
                                      "source_receipt": self.receipts.get(producer)}
            elif kind == "roster-missing-duty":
                self.states[key] = "missing"
            elif kind == "pre-dispatch-hold":
                if event.get("receipt"):
                    held_before_send.add(event["receipt"])
                self.attempts[key] = max(self.attempts.get(key, 0), event["attempt"])
                if key in self.nodes:
                    self.states[key] = "observer-gap"
                else:
                    auxiliary[key] = ("observer-gap", None)
            elif kind in ("blocked", "unknown", "observer-gap", "rejected"):
                status = "failed" if kind == "rejected" else kind
                if key in self.nodes:
                    self.states[key] = status
                elif key in auxiliary:
                    auxiliary[key] = (status, None)
            elif kind == "janus-branch":
                self.branch_receipts[key] = {k: event[k] for k in ("ref", "commit", "attempt")}
            elif kind == "janus-archive":
                self.branch_receipts[key]["archive"] = event["archive"]
            elif kind == "tombstone-review":
                self.tombstones[key] = event["disposition"]
            elif kind == "reopened":
                cycle = event["cycle"]
                for changed in event["corrections"]:
                    flash = f"{changed}/flash/{cycle}"
                    applied_flash.add(flash)
                    status, correction = auxiliary[flash]
                    if status != "qualified" or self.epoch_qualified.get(flash) != event["correction_commits"][changed]:
                        self.epoch_holds[self.epoch_for(self.nodes[changed])] = "Unreconciled Flash Healing revision"
                        continue
                    self.repairs[changed] = correction
                    self.repair_signatures[changed] = digest(canonical(correction.get("value")))
                self.deferrals.update(event["deferrals"])
                for reopened in event["readers"]:
                    self.states.pop(reopened, None)
                    self.results.pop(reopened, None)
                    self.receipts.pop(reopened, None)
                    self.epoch_qualified.pop(reopened, None)
            elif kind == "unchanged-correction":
                applied_flash.add(f"{key}/flash/{event['cycle']}")
        if self.remaining < 0:
            raise ValueError("journal exceeds frozen allowance")
        physical_refs = self.epochs.refs()
        expected_refs = {branch["ref"]: epoch for epoch, branch in self.epoch_branches.items()}
        for epoch, branch in self.epoch_branches.items():
            try:
                actual = self.epochs.head(epoch)
                active = physical_refs.get(branch["ref"])
                if (actual["commit"] != branch["commit"] or actual.get("archive") != branch.get("archive") or
                        active != (None if "archive" in branch else branch["commit"])):
                    raise ValueError("Epoch branch and journal heads differ")
            except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
                self.epoch_holds[epoch] = str(error)
        for ref in set(physical_refs) - set(expected_refs):
            known = next((self.epoch_for(node) for node in self.nodes.values()
                          if ref.endswith(EpochGit.identity(self.epoch_for(node))["slug"][:24])), ref)
            self.epoch_holds[known] = "Unjournaled epoch branch admission"
        for receipt, (key, epoch) in branch_dispatches.items():
            if receipt not in sent and receipt not in held_before_send:
                self.epoch_holds[epoch] = "Unreconciled dispatch snapshot"
                self.states[key] = "unknown"
        held_nodes = {key for key, node in self.nodes.items() if self.epoch_for(node) in self.epoch_holds}
        for key in self.affected_readers(held_nodes):
            self.epoch_qualified.pop(key, None)
            if self.states.get(key) != "unknown":
                self.states[key] = "observer-gap" if key in held_nodes else "blocked"
        unapplied_flash = {key for key, (status, _) in auxiliary.items()
                           if status == "qualified" and "/flash/" in key and key not in applied_flash}
        self.repair_held = bool(unapplied_flash) or any(status == "unknown" for status, _ in auxiliary.values())
        self.replaying = False
        for epoch, reason in self.epoch_holds.items():
            self.event("epoch-evidence-hold", epoch=epoch, reason=reason)
        self.event("resumed", remaining=self.remaining, held_unknown=sorted(
            key for key, state in self.states.items() if state == "unknown"), unapplied_flash=sorted(unapplied_flash))

    def invoke(self, node, inputs, *, attempt):
        # Freeze exact request and input bytes before invocation, and spend on dispatch.
        with self.guard:
            if not self.remaining:
                return "budget", None
            self.remaining -= 1
        try:
            epoch, epoch_branch = self.admit_epoch(node)
            epoch_parents = {key: self.epoch_qualified[key] for key in inputs
                             if key.endswith("/assemble") and key in self.epoch_qualified}
            required = {key: {"commit": self.epoch_qualified[key], "receipt": self.receipts[key]["request"],
                              "return_sha256": self.receipts[key]["return"]}
                        for key in inputs if key.endswith(("/testgen", "/assemble"))}
            epoch_consumer = node.id + "/@epoch"
            epoch_fence = digest(canonical([self.anchor, node.id, attempt, required]))
            if required:
                self.canary.register_attempt(epoch_consumer, attempt,
                    {key: digest(canonical(value)) for key, value in required.items()},
                    fence=epoch_fence, revision=self.anchor)
            for key, reference in required.items():
                producer = self.nodes[key]
                commit = reference["commit"]
                prior = self.receipts[key]
                evidence = self.epochs.evidence(self.epoch_for(producer), commit, prior["request"], "settled")
                if evidence["manifest"]["files"].get("receipt/return.json") != digest(canonical(inputs[key])):
                    raise ValueError("Epoch input return differs from its qualified commit")
                canary_receipt = self.canary.observe_read(epoch_consumer, key, attempt, canonical(reference),
                    reader=epoch_consumer, fence=epoch_fence, site="git-qualified-input")
                self.canary.qualify(canary_receipt, independent_witness={"commit": commit,
                    "tree": evidence["tree"], "judgment_sha256": prior["judgment"]},
                    effect_pass=True, forbidden_absence=True)
                self.event("epoch-consumed", id=node.id, producer=key, epoch=epoch, commit=commit,
                           tree=evidence["tree"], receipt=prior["request"], return_sha256=prior["return"],
                           canary_receipt=canary_receipt)
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as error:
            with self.guard:
                self.remaining += 1
            self.epoch_holds[self.epoch_for(node)] = str(error)
            self.event("pre-dispatch-hold", id=node.id, attempt=attempt, reason=str(error))
            return "observer-gap", None
        selected = PATRONS.get(node.stage)
        pins = {"supergit": self.pins["supergit"]}
        if selected:
            pins[selected] = self.pins[selected]
        if node.stage == "testgen":
            pins["triple-hecate"] = self.pins["triple-hecate"]
        if node.stage in ("reaper", "flash", "tombstone"):
            pins.update({name: self.pins[name] for name in PATRONS.values()})
            pins.update({name: self.pins[name] for name in ("reaper", "canary") if name in self.pins})
        identity = mint_key("obligation", node.id.lower().replace(":", "."))["key"]
        generation_phase = ("testgen" if node.stage == "testgen" else "featuregen"
                            if node.stage in ("pseudocode", "codegen", "assemble") else None)
        request = {"id": node.id, "stage": node.stage, "role": node.role,
                   "epoch": epoch, "epoch_branch": epoch_branch, "epoch_parents": epoch_parents,
                   "epoch_inputs": required,
                   "generation_phase": generation_phase,
                   "stage_directive": STAGE_DIRECTIVES[node.stage],
                   "hashkey": identity, "root_hashkey": self.root_key,
                   "expected_roster_sha256": self.expected_digest,
                   "host_verification": self.host_verification,
                   "host_verification_sha256": self.verification_digest,
                   "parent": node.contract.get("parent", "root"),
                   "planned_consumers": [key for key, other in self.nodes.items() if node.id in other.dependencies],
                   "attempt": attempt, "authority": self.anchor,
                   "source": self.source.decode("utf-8"), "contract": node.contract,
                   "pins": pins, "dependencies": {k: digest(canonical(v)) for k, v in inputs.items()},
                   "prior_receipts": {k: self.receipts[k] for k in inputs if k in self.receipts},
                   "attribution": "host"}
        receipt = digest(canonical(request))
        folder = self.directory / "attempts" / receipt
        folder.mkdir(parents=True, exist_ok=False)
        request_sha = freeze(folder / "request.json", request)
        input_sha = freeze(folder / "inputs.json", inputs)
        try:
            dispatch_branch = self.snapshot_epoch(node, receipt, "dispatch", folder)
        except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
            with self.guard:
                self.remaining += 1
            self.epoch_holds[epoch] = str(error)
            self.event("pre-dispatch-hold", id=node.id, attempt=attempt, receipt=receipt, reason=str(error))
            return "observer-gap", None
        pending = []
        for producer in inputs:
            self._placement(node, producer, pending=pending)
            self._placement(node, producer, repeat=True, pending=pending)
        for field in ObservedRequest.fields:
            self._placement(node, field, request=True, pending=pending)
            self._placement(node, field, request=True, repeat=True, pending=pending)
        if pending:
            self.canary.interpolate(pending)
        request_consumer = node.id + "/@request"
        request_dependencies = {key: digest(canonical(request[key])) for key in ObservedRequest.fields}
        for consumer, dependencies in ((node.id, request["dependencies"]),
                                       (node.id + "/@local-reads", request["dependencies"]),
                                       (request_consumer, request_dependencies),
                                       (request_consumer + "/@local-reads", request_dependencies)):
            self.canary.register_attempt(consumer, attempt, dependencies, fence=receipt, revision=self.anchor)
        if node.id not in self.attempts:
            self.attempts[node.id] = attempt
        self.attempts[request_consumer] = attempt
        if node.stage == "janus-probe":
            ref = self.branches.ref(node.id, attempt)
            try:
                commit = self.branches.snapshot(ref, folder)
            except (OSError, subprocess.CalledProcessError) as error:
                with self.guard:
                    self.remaining += 1
                self.event("pre-dispatch-hold", id=node.id, attempt=attempt, receipt=receipt,
                           reason=type(error).__name__)
                return "observer-gap", None
            self.branch_receipts[node.id] = {"ref": ref, "commit": commit, "attempt": attempt}
            self.event("janus-branch", id=node.id, ref=ref, commit=commit, attempt=attempt)
        self.event("dispatch", id=node.id, attempt=attempt, receipt=receipt,
                   stage=node.stage, generation_phase=generation_phase, epoch=epoch,
                   epoch_commit=dispatch_branch["commit"])
        def nonqualified(kind, status, **details):
            freeze(folder / "terminal.json", {"id": node.id, "attempt": attempt, "status": status,
                                               "disposition": kind, **details})
            try:
                self.snapshot_epoch(node, receipt, "settled", folder,
                                    candidate=folder / "candidate" if (folder / "candidate").is_dir() else None)
            except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
                self.epoch_holds[epoch] = str(error)
                self.event("epoch-evidence-hold", id=node.id, epoch=epoch, reason=str(error))
            self.event(kind, id=node.id, attempt=attempt, **details)
        observation = getattr(self.adapter, "observation", "in-process read")
        observation_kind = "actual" if observation == "in-process read" else "transport"
        actual_receipts = []
        request_receipts = {}
        observation_gaps = []
        def observe(consumer, producer, raw, ordinal):
            original_consumer = consumer
            if ordinal > 1:
                consumer += "/@local-reads"
            try:
                receipt_key = self.canary.observe_read(consumer, producer, attempt, raw,
                            kind=observation_kind, ordinal=ordinal, reader=consumer, fence=receipt)
            except Exception as error:
                observation_gaps.append((consumer, producer, ordinal))
                self.event("observer-gap", id=consumer, attempt=attempt, producer=producer,
                           reason=type(error).__name__)
                return
            if observation_kind == "actual" and consumer == original_consumer:
                if consumer == request_consumer:
                    request_receipts.setdefault(producer, []).append(receipt_key)
                else:
                    actual_receipts.append(receipt_key)
            try:
                self.event("canary" if observation_kind == "actual" else "transport",
                           id=consumer, attempt=attempt, producer=producer, digest=digest(raw),
                           observation=observation, canary_receipt=receipt_key, ordinal=ordinal)
            except OSError:
                observation_gaps.append((consumer, producer, ordinal))
        reader = Inputs(inputs, lambda key, raw, ordinal: observe(node.id, key, raw, ordinal))
        observed_request = ObservedRequest(json.loads(canonical(request)),
                        lambda key, raw, ordinal: observe(request_consumer, key, raw, ordinal))
        try:
            result = self.adapter(observed_request, reader)
            return_sha = freeze(folder / "return.json", result)
        except Exception as error:
            nonqualified("unknown", "unknown", error=type(error).__name__)
            return "unknown", None
        if not isinstance(result, dict) or any(result.get(k) != request[k] for k in ("id", "stage", "role", "attempt")):
            nonqualified("rejected", "failed", reason="misdirected return")
            return "failed", None
        if not reader.complete:
            nonqualified("rejected", "failed", reason="missing consumer reads",
                         missing=sorted(set(inputs) - set(reader.reads)))
            return "failed", None
        independent = Inputs(inputs)
        try:
            manifest = materialize(folder / "candidate", result)
            if node.stage == "hecate":
                self.expansion_plan(node, result)
            if node.stage == "assemble" and getattr(self.adapter, "strict_artifacts", False):
                for predecessor, value in inputs.items():
                    if predecessor.endswith(("/testgen", "/codegen", "/assemble")):
                        frozen = value.get("value", {}).get("files", {})
                        if any(manifest.get(name) != digest(content.encode("utf-8"))
                               for name, content in frozen.items()):
                            raise ValueError("assembly does not preserve qualified constituent bytes")
        except (TypeError, ValueError, OSError, KeyError) as error:
            nonqualified("rejected", "failed", reason=str(error))
            return "failed", result
        try:
            if (getattr(self.adapter, "strict_artifacts", False) and node.stage in
                    ("testgen", "codegen", "assemble") and not manifest):
                nonqualified("rejected", "failed", reason="missing actual artifact")
                return "failed", result
            examination = json.loads(canonical(request))
            examination["request_sha256"] = request_sha
            examination["input_receipt_sha256"] = input_sha
            examination["return_sha256"] = return_sha
            examination["candidate_manifest"] = manifest
            examination["candidate_directory"] = str(folder / "candidate")
            examination["request_consumption_digests"] = {field: digest(canonical(request[field]))
                                                          for field in ObservedRequest.fields}
            qualified = self.examiner(examination, json.loads(canonical(result)), independent)
        except Exception as error:
            nonqualified("observer-gap", "observer-gap", error=type(error).__name__)
            return "observer-gap", None
        declared = qualified is True or (isinstance(qualified, dict)
                        and qualified.get("qualified") is True and bool(qualified.get("witness")))
        passed = declared and independent.complete and not observation_gaps
        if observation_kind == "transport":
            observed = qualified.get("consumption", {}) if isinstance(qualified, dict) else {}
            if not isinstance(observed, dict) or any(
                    not isinstance(observed.get(key), dict)
                    or observed[key].get("digest") != request["dependencies"][key]
                    or not observed[key].get("witness")
                    for key in inputs):
                passed = False
            if isinstance(observed, dict):
                for key, evidence in observed.items():
                    if (key in inputs and isinstance(evidence, dict)
                            and evidence.get("digest") == request["dependencies"][key]
                            and evidence.get("witness")):
                        receipt_key = self.canary.observe_read(
                            node.id, key, attempt, canonical(inputs[key]), kind="independent",
                            reader=node.id, fence=receipt, witness=evidence)
                        actual_receipts.append(receipt_key)
                        self.event("independent-consumption", id=node.id, attempt=attempt,
                                   producer=key, canary_receipt=receipt_key, **evidence)
        metadata_witnesses = qualified.get("request_consumption", {}) if isinstance(qualified, dict) else {}
        independently_observed_fields = set()
        if isinstance(metadata_witnesses, dict):
            for field, evidence in metadata_witnesses.items():
                if (field in ObservedRequest.fields and isinstance(evidence, dict)
                        and evidence.get("digest") == digest(canonical(request[field]))
                        and evidence.get("witness")):
                    if observation_kind == "transport":
                        receipt_key = self.canary.observe_read(request_consumer, field, attempt,
                            canonical(request[field]), kind="independent", reader=request_consumer,
                            fence=receipt, witness=evidence)
                        actual_receipts.append(receipt_key)
                        independently_observed_fields.add(field)
                    else:
                        actual_receipts.extend(request_receipts.get(field, ()))
        if generation_phase:
            source_observed = ("source" in independently_observed_fields if observation_kind == "transport"
                               else bool(request_receipts.get("source")))
            if not source_observed:
                self.event("generation-source-unobserved", id=node.id, attempt=attempt)
                passed = False
            elif observation_kind == "actual":
                for receipt_key in request_receipts["source"]:
                    if receipt_key not in actual_receipts:
                        actual_receipts.append(receipt_key)
        if (passed and getattr(self.adapter, "strict_artifacts", False) and
                getattr(self.examiner, "observation", "in-process read") != "in-process read"
                and node.stage == "assemble" and node.role == "root"):
            try:
                passed = self.qualify_product(folder, manifest)
            except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as error:
                self.event("product-observer-gap", id=node.id, attempt=attempt, reason=str(error))
                passed = False
        value = result.get("value")
        if node.stage == "testgen" and not testgen_converged(value):
            self.event("testgen-convergence-open", id=node.id, attempt=attempt)
            passed = False
        directive = value.get("disposition") if isinstance(value, dict) else None
        held = directive in ("hold", "stop", "blocked", "unresolved")
        if held:
            self.event("patron-hold", id=node.id, attempt=attempt, disposition=directive)
        disposition = "held" if held else ("qualified" if passed else "failed")
        passed = passed and not held
        judgment_sha = freeze(folder / "judgment.json", {"qualified": passed, "disposition": disposition, "observer_reads": independent.reads,
                                          "consumer_reads": reader.reads, "examiner": qualified,
                                          "candidate_manifest": manifest})
        try:
            settled_branch = self.snapshot_epoch(node, receipt, "settled", folder,
                candidate=folder / "candidate" if (folder / "candidate").is_dir() else None,
                parents=tuple(epoch_parents.values()) if passed and node.stage == "assemble" else ())
        except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
            self.epoch_holds[epoch] = str(error)
            self.event("epoch-evidence-hold", id=node.id, epoch=epoch, reason=str(error))
            self.event("observer-gap", id=node.id, attempt=attempt, reason="epoch snapshot failed")
            return "observer-gap", result
        for receipt_key in actual_receipts:
            try:
                self.canary.qualify(receipt_key,
                                    independent_witness={"judgment_sha256": judgment_sha,
                                                         "judgment_path": str(folder / "judgment.json"),
                                                         "request_sha256": request_sha,
                                                         "return_sha256": return_sha},
                                    effect_pass=passed, forbidden_absence=passed)
            except Exception as error:
                self.event("observer-gap", id=node.id, attempt=attempt, reason=type(error).__name__)
                return "observer-gap", result
        with self.guard:
            self.receipts[node.id] = {"request": request_sha, "input": input_sha, "return": return_sha,
                                      "judgment": judgment_sha, "path": str(folder), "hashkey": identity,
                                      "epoch_commit": settled_branch["commit"]}
            if passed:
                self.epoch_qualified[node.id] = settled_branch["commit"]
        if node.stage == "janus-probe":
            branch = self.branch_receipts[node.id]
            try:
                branch["commit"] = self.branches.snapshot(branch["ref"], folder, branch["commit"])
            except (OSError, subprocess.CalledProcessError) as error:
                self.epoch_qualified.pop(node.id, None)
                self.event("observer-gap", id=node.id, attempt=attempt, reason=type(error).__name__)
                return "observer-gap", None
            self.event("janus-branch", id=node.id, **branch)
        self.event("settled", id=node.id, attempt=attempt, qualified=passed, receipt=receipt,
                   stage=node.stage, generation_phase=generation_phase, epoch=epoch,
                   epoch_commit=settled_branch["commit"],
                   digests={"request": request_sha, "inputs": input_sha, "return": return_sha,
                            "judgment": judgment_sha})
        return disposition, result

    def qualify_product(self, folder, manifest):
        """Execute the frozen root suite through the explicitly selected native
        isolation mechanism; a model's shell claim cannot qualify the product."""
        if not self.isolation:
            self.event("product-observer-gap", reason="no connected execution isolation")
            return False
        if "test_implementation.py" not in manifest:
            self.event("product-observer-gap", reason="root frozen test_implementation.py absent")
            return False
        candidate = folder / "candidate"
        # Reuse the installed RHA isolation mechanism and root suite entry point.
        command = isolation_command(self.isolation, candidate) + [
            "-B", "-m", "unittest", "discover", "-s", ".", "-p", "test_implementation.py", "-v"]
        timeout = self.isolation.get("test_timeout", 60)
        if not isinstance(timeout, (float, int)) or timeout <= 0:
            raise ValueError("invalid explicit test deadline")
        execution = subprocess.run(command, cwd=candidate, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   timeout=timeout,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        output_path = folder / "native-test-output.txt"
        output_path.write_bytes(execution.stdout)
        text = execution.stdout.decode("utf-8", errors="replace")
        match = re.search(r"Ran (\d+) tests?", text)
        current = {name: digest((candidate / name).read_bytes()) for name in manifest}
        passed = bool(execution.returncode == 0 and match and int(match[1]) > 0 and current == manifest)
        freeze(folder / "native-test-receipt.json", {"command": command, "returncode": execution.returncode,
               "output_sha256": digest(execution.stdout), "observed_tests": int(match[1]) if match else 0,
               "candidate_manifest": current, "qualified": passed})
        self.event("product-execution", path=str(output_path), qualified=passed,
                   observed_tests=int(match[1]) if match else 0, returncode=execution.returncode)
        return passed

    def expansion_plan(self, node, result):
        value = result.get("value")
        if not isinstance(value, dict):
            return [], []
        raw_children = value.get("children", [])
        raw_rivals = value.get("rivals", [])
        if not isinstance(raw_children, list) or not isinstance(raw_rivals, list):
            raise ValueError("Hecate expansion must identify explicit child and rival populations")
        if "scope" in node.contract:
            spans = [node.contract["scope"]]
        elif "occurrence" in node.contract:
            # R03: a role inherits its own literal row and every governing rule.
            spans = [node.contract["occurrence"], *node.contract.get("rules", [])]
        else:
            spans = [{"start": 0, "end": len(self.source)}]
        ancestry = node.contract.get("ancestry", [])
        children = []
        seen = set()
        for child in raw_children:
            if not isinstance(child, dict):
                raise ValueError("invalid constituent")
            identity, start, end, promise = (child.get(k) for k in ("id", "start", "end", "promise"))
            if (not isinstance(identity, str) or not all(re.fullmatch(r"[a-zA-Z0-9_.-]+", segment)
                    and segment not in (".", "..") for segment in identity.split("/"))
                    or identity.casefold() in seen
                    or type(start) is not int or type(end) is not int
                    or not any(span["start"] <= start < end <= span["end"] for span in spans)
                    or not isinstance(promise, str) or not promise.strip()):
                raise ValueError("constituent escapes its parent source scope or lacks independent promise")
            literal = self.source[start:end].decode("utf-8")
            premise = digest(canonical([start, end, promise]))
            if premise in ancestry:
                raise ValueError("recursive expansion repeats an unchanged ancestor premise")
            seen.add(identity.casefold())
            child_key = identity if "/" not in identity else identity.replace("/", ".") + "-" + digest(identity.encode())[:8]
            children.append({"id": identity, "key": child_key, "scope": {"start": start, "end": end, "literal": literal},
                             "promise": promise, "ancestry": ancestry + [premise]})
        rivals = {}
        for candidate in raw_rivals:
            if (isinstance(candidate, dict) and isinstance(candidate.get("action"), str)
                    and isinstance(candidate.get("prediction"), str) and candidate["action"].strip()
                    and candidate["prediction"].strip()):
                rivals[digest(canonical([candidate["action"], candidate["prediction"]]))] = candidate
        return children, list(rivals.items()) if len(rivals) > 1 else []

    def existing_role(self, child):
        """Reconcile a rediscovered complete source role with its frozen occurrence."""
        matches = [role for role in self.inventory["roles"]
                   if child["id"].casefold() in (role["role"].casefold(), role["id"].casefold())]
        if len(matches) != 1:
            return None
        role = matches[0]
        start, end = child["scope"]["start"], child["scope"]["end"]
        def content_span(span):
            first = span["start"]
            return first, first + len(self.source[first:span["end"]].rstrip(b"\r\n"))
        spans = [content_span(span) for span in [role["occurrence"], *role["rules"]]]
        if not all(start <= first and last <= end for first, last in spans):
            return None
        for other in self.inventory["roles"]:
            if other["id"] != role["id"]:
                first, last = content_span(other["occurrence"])
                if max(start, first) < min(end, last):
                    return None
        return role["id"]

    def extend(self, node, result):
        children, rivals = self.expansion_plan(node, result)
        prefix = node.id.rsplit("/", 1)[0]
        old = self.expansions.pop(node.id, [])
        retired = {key for key in self.base_nodes if any(key == base or key.startswith(base + "/")
                    for base in old)}
        for key in retired:
            self.base_nodes.pop(key, None)
            self.expansions.pop(key, None)
            self.states.pop(key, None)
            self.results.pop(key, None)
            self.receipts.pop(key, None)
            self.epoch_qualified.pop(key, None)
        if retired:
            self.event("superseded-expansion", id=node.id, retired=sorted(retired))
        added = []
        for child in children:
            existing = self.existing_role(child) if node.id == "root/hecate" else None
            if existing is not None:
                self.event("reconciled-child", id=node.id, child=child["id"], existing=existing,
                           scope=child["scope"], promise=child["promise"])
                continue
            base = f'{prefix}/child/{child["key"]}'
            added.append(base)
            contract = {"parent": node.id, "role_contract": node.contract, **child}
            self.base_nodes.update(lowering_nodes(base, node.role, f"{prefix}/megistus", contract))
        for identity, alternative in rivals:
            key = f"{prefix}/rival/{identity[:20]}"
            added.append(key)
            self.base_nodes[key] = Node(key, "janus-probe", node.role, (node.id,),
                                        {"parent": node.id, "alternative": alternative})
        self.expansions[node.id] = added
        self.nodes = dict(self.base_nodes)
        for origin, bases in self.expansions.items():
            owner = origin.rsplit("/", 1)[0]
            for base in bases:
                if base in self.nodes and self.nodes[base].stage == "janus-probe":
                    destination, extras = f"{owner}/janus", (base,)
                else:
                    destination, extras = f"{owner}/assemble", (f"{base}/assemble", f"{base}/testgen")
                parent = self.nodes[destination]
                self.nodes[destination] = replace(parent, dependencies=tuple(dict.fromkeys(parent.dependencies + extras)))
        parent = self.nodes["root/assemble"]
        all_tests = tuple(key for key, candidate in self.nodes.items() if candidate.stage == "testgen")
        self.nodes[parent.id] = replace(parent, dependencies=tuple(dict.fromkeys(parent.dependencies + all_tests)))
        if not self.replaying:
            self._interpolate()
        if added:
            self.event("expected-expansion", id=node.id, children=added,
                       graph={key: self.nodes[key].dependencies for key in self.nodes})

    def execute(self, node):
        inputs = {p: self.results[p] for p in node.dependencies}
        if node.id in self.repairs:
            inputs["repair"] = self.repairs[node.id]
        try:
            self.resume_continuation(node)
        except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
            self.epoch_holds[self.epoch_for(node)] = str(error)
            self.event("epoch-evidence-hold", id=node.id, epoch=self.epoch_for(node), reason=str(error))
            return "observer-gap", None
        if node.stage == "janus" and len(node.dependencies) == 1:
            pending = []
            for producer in node.dependencies:
                self._placement(node, producer, guard="excluded", reason="no material rival", pending=pending)
                self._placement(node, producer, repeat=True, guard="excluded", reason="no material rival", pending=pending)
            for field in ObservedRequest.fields:
                self._placement(node, field, request=True, guard="excluded", reason="no material rival", pending=pending)
                self._placement(node, field, request=True, repeat=True, guard="excluded", reason="no material rival", pending=pending)
            if pending:
                self.canary.interpolate(pending)
            self.event("excluded", id=node.id, reason="no material rival")
            with self.guard:
                self.receipts[node.id] = {"excluded": True, "pass_through": next(iter(node.dependencies)),
                                          "source_receipt": self.receipts.get(next(iter(node.dependencies)))}
            return "excluded", next(iter(inputs.values()))
        attempt = self.attempts.get(node.id, 0) + 1
        self.attempts[node.id] = attempt
        return self.invoke(node, inputs, attempt=attempt)

    def roster_gaps(self):
        gaps = {}
        for key, expected in self.expected_duties.items():
            actual = self.nodes.get(key)
            if actual is None:
                gaps[key] = {"missing_node": True, "missing_predecessors": list(expected.dependencies)}
            else:
                missing = sorted(set(expected.dependencies) - set(actual.dependencies))
                if missing:
                    gaps[key] = {"missing_node": False, "missing_predecessors": missing}
        return gaps

    def _record_roster_gaps(self):
        for key, gap in self.roster_gaps().items():
            if gap["missing_node"] and self.states.get(key) != "missing":
                self.states[key] = "missing"
                self.event("roster-missing-duty", id=key, **gap)

    def sweep(self):
        self._record_roster_gaps()
        pending = set(self.nodes) - set(self.states)
        active = {}
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            while pending or active:
                for key in sorted(pending):
                    node = self.nodes[key]
                    if key in self.roster_gaps() or any(p in self.states and self.states[p] not in ("qualified", "excluded") for p in node.dependencies):
                        self.states[key] = "blocked"
                        self.event("blocked", id=key)
                        pending.remove(key)
                    elif len(active) < self.workers and all(self.states.get(p) in ("qualified", "excluded") for p in node.dependencies):
                        pending.remove(key)
                        active[pool.submit(self.execute, node)] = key
                if active:
                    done, _ = wait(active, return_when=FIRST_COMPLETED)
                    for future in done:
                        key = active.pop(future)
                        status, result = future.result()
                        self.states[key] = status
                        if result is not None:
                            self.results[key] = result
                        if status == "qualified" and self.nodes[key].stage == "hecate":
                            self.extend(self.nodes[key], result)
                            pending.intersection_update(self.nodes)
                            pending.update(set(self.nodes) - set(self.states) - set(active.values()))
                elif pending:
                    # A blocked ancestor can be visited later in sorted order.
                    if not any(all(p in self.states for p in self.nodes[k].dependencies) for k in pending):
                        raise RuntimeError("unresolved dependency graph")
        self.defer_unsettled()

    def ancestors(self, key):
        cut = {key}
        while True:
            dependencies = {p for item in cut for p in self.nodes[item].dependencies}
            if dependencies <= cut:
                return cut
            cut |= dependencies

    def affected_readers(self, changed):
        reopened = set(changed)
        while True:
            more = {k for k, n in self.nodes.items() if set(n.dependencies) & reopened}
            if more <= reopened:
                return reopened
            reopened |= more

    def repair(self, cycle, review):
        defects = sorted(k for k, v in self.states.items() if v in ("failed", "unknown", "observer-gap", "missing")
                         or (v == "held" and self.nodes[k].stage == "testgen"))
        if not defects:
            return False
        cut = {k: {"state": v, "result": self.results.get(k), "receipt": self.receipts.get(k),
                   "epoch_branch": self.epoch_branches.get(self.epoch_for(self.nodes[k])) if k in self.nodes else None,
                   "deferral": self.deferrals.get(k)} for k, v in self.states.items()}
        reaper = Node(f"root/reaper/{cycle}", "reaper", "root", (), {"failed": defects})
        report = diagnose(self.census(), cut,
                          dependencies={key: candidate.dependencies for key, candidate in self._expected_graph().items()})
        report_bytes = canonical(report)
        report_digest = digest(report_bytes)
        report_path = self.directory / f"reaper-report-{cycle}-{report_digest[:20]}.json"
        if report_path.exists():
            if report_path.read_bytes() != report_bytes:
                raise ValueError("Reaper report digest collision")
        else:
            freeze(report_path, report)
        compact_report = {key: value for key, value in report.items() if key != "settled_cut"}
        compact_report["full_report_sha256"] = report_digest
        status, finding = self.invoke(reaper, {"settled_cut": cut, "ada_review": review,
                                               "reaper_report": compact_report}, attempt=1)
        if status != "qualified":
            return False
        value = finding.get("value")
        assignments = value.get("repairs", []) if isinstance(value, dict) else []
        responsible = {}
        for row in assignments if isinstance(assignments, list) else []:
            if not isinstance(row, dict):
                continue
            failed, key, witness = (row.get(field) for field in ("failed", "responsible", "witness"))
            if (failed not in defects or (self.states[failed] != "failed" and
                    not (self.states[failed] == "held" and self.nodes[failed].stage == "testgen")) or
                    key not in self.ancestors(failed) or not isinstance(witness, str) or not witness.strip()):
                self.event("unqualified-repair-assignment", assignment=row)
                continue
            if any(self.states.get(reader) == "unknown" for reader in self.affected_readers({key})):
                self.event("repair-held", id=key, reason="affected uncertain execution requires reconciliation")
                continue
            responsible.setdefault(key, []).append(row)
        if not responsible:
            self.event("repair-held", reason="no independently qualified responsible premise")
            return False
        changed = set()
        for key, diagnosis in responsible.items():
            node = self.nodes[key]
            flash = Node(f"{key}/flash/{cycle}", "flash", node.role, (),
                         {"responsible": key, "diagnosis": diagnosis, "contract": node.contract})
            status, correction = self.invoke(flash, {"finding": finding,
                                                      "responsible": cut[key]}, attempt=1)
            if status == "qualified":
                signature = digest(canonical(correction.get("value")))
                if self.repair_signatures.get(key) != signature:
                    self.repair_signatures[key] = signature
                    self.repairs[key] = correction
                    changed.add(key)
                else:
                    self.event("unchanged-correction", id=key, cycle=cycle, signature=signature)
        if not changed:
            return False
        reopened = self.affected_readers(changed)
        correction_commits = {item: self.epoch_qualified[f"{item}/flash/{cycle}"] for item in changed}
        released = {}
        for key in reopened:
            prior = self.deferrals.get(key)
            if prior and prior["status"] == "open":
                released[key] = {**prior, "status": "released", "corrections": sorted(changed),
                                 "repair_commits": correction_commits}
        self.event("reopened", cycle=cycle, corrections=sorted(changed), readers=sorted(reopened),
                   correction_commits=correction_commits, deferrals=released)
        self.deferrals.update(released)
        for key in reopened:
            self.states.pop(key, None)
            self.results.pop(key, None)
            self.receipts.pop(key, None)
            self.epoch_qualified.pop(key, None)
        return True

    def census(self):
        """Project the current independently registered Canary graph."""
        states = dict(self.states)
        states["root/@admission"] = "admitted"
        states.update({key: row[0] for key, row in self.auxiliary.items()})
        for key in self.nodes:
            states[key + "/@epoch"] = states.get(key, "due")
        for event in self.history:
            if event["event"] == "settled":
                key = event["id"]
                if key not in self.nodes:
                    states[key] = "qualified" if event["qualified"] else "failed"
            elif event["event"] in ("rejected", "observer-gap", "unknown"):
                if event.get("id") not in self.nodes and event.get("id"):
                    states[event["id"]] = event["event"]
        attempts = dict(self.attempts)
        attempts["root/@admission"] = 1
        for key, attempt in self.attempts.items():
            if not key.endswith("/@request"):
                attempts[key + "/@request"] = attempt
                attempts[key + "/@local-reads"] = attempt
                attempts[key + "/@request/@local-reads"] = attempt
                attempts[key + "/@epoch"] = attempt
                states[key + "/@request"] = states.get(key, "due")
                states[key + "/@local-reads"] = states.get(key, "due")
                states[key + "/@request/@local-reads"] = states.get(key, "due")
        return self.canary.matrix(states, attempts)

    def settlement_review(self, cycle):
        settled = {k: {"state": v, "receipt": self.receipts.get(k)} for k, v in self.states.items()}
        identity = digest(canonical(settled))[:20]
        node = Node(f"root/ada-settle/{cycle}/{identity}", "ada", "root", (),
                    {"scope": "settled epoch and root continuation"})
        if node.id in self.auxiliary:
            status, result = self.auxiliary[node.id]
        else:
            status, result = self.invoke(node, {"settled": settled}, attempt=1)
            self.auxiliary[node.id] = (status, result)
        return result if status == "qualified" else None

    def requalify_tombstones(self):
        for key in self.repairs:
            if key in self.tombstones or self.states.get(key) != "qualified":
                continue
            affected = self.affected_readers({key})
            readers = [row for row in self.census() if row["producer"] == key and row["qualified"]]
            if not readers or any(self.states.get(item) not in ("qualified", "excluded") for item in affected):
                continue
            node = Node(f"{key}/tombstone/{self.attempts.get(key,0)}", "tombstone",
                        self.nodes[key].role, (), {"responsible": key})
            original = [row for row in self.history if row.get("id") == key and
                        row["event"] in ("rejected", "settled") and not row.get("qualified", False)]
            status, result = self.invoke(node, {"original": original, "current": self.receipts.get(key),
                                               "readers": readers}, attempt=1)
            value = result.get("value") if isinstance(result, dict) else None
            if (status == "qualified" and isinstance(value, dict)
                    and all(value.get(k) for k in ("exposure", "recurrence_absent", "positive_recipient"))):
                self.tombstones[key] = "qualified"
            else:
                self.tombstones[key] = "open"
            self.event("tombstone-review", id=key, disposition=self.tombstones[key])

    def reduce_janus(self):
        complete = True
        for key, branch in self.branch_receipts.items():
            if key not in self.nodes:
                continue
            owner = key.rsplit("/rival/", 1)[0] + "/janus"
            if self.states.get(owner) != "qualified":
                continue
            value = self.results[owner].get("value")
            decisions = value.get("branch_dispositions", {}) if isinstance(value, dict) else {}
            decision = decisions.get(key, {}) if isinstance(decisions, dict) else {}
            if (isinstance(decision, dict) and decision.get("disposition") == "defeated"
                    and isinstance(decision.get("witness"), str) and decision["witness"].strip()):
                try:
                    if "archive" not in branch:
                        archive = self.branches.archive(branch["ref"], branch["commit"])
                        branch["archive"] = archive
                        self.event("janus-archive", id=key, archive=archive, commit=branch["commit"], witness=decision["witness"])
                    epoch = self.epoch_for(self.nodes[key])
                    epoch_branch = self.epoch_branches[epoch]
                    if "archive" not in epoch_branch:
                        archived = self.epochs.archive(epoch, epoch_branch["commit"])
                        self.epoch_branches[epoch] = archived
                        self.event("epoch-archive", id=key, witness=decision["witness"], **archived)
                except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as error:
                    complete = False
                    self.event("branch-reduction-held", id=key, reason=type(error).__name__)
                    continue
        return complete

    def verify_root_epoch(self):
        """Reconcile the released root with its exact tested branch and join parents."""
        key = "root/assemble"
        receipt = self.receipts[key]
        commit = self.epoch_qualified[key]
        folder = Path(receipt["path"])
        try:
            evidence = self.epochs.evidence("root", commit, receipt["request"], "settled")
            request = json.loads((folder / "request.json").read_bytes())
            judgment = json.loads((folder / "judgment.json").read_bytes())
            parents = {producer: self.epoch_qualified[producer] for producer in self.nodes[key].dependencies
                       if producer.endswith("/assemble")}
            if (request["epoch_parents"] != parents or
                    evidence["manifest"]["parents"] != list(dict.fromkeys(parents.values()))):
                raise ValueError("Root join does not bind the current qualified child commits")
            manifest = judgment["candidate_manifest"]
            git_manifest = {name.removeprefix("candidate/"): sha for name, sha in evidence["manifest"]["files"].items()
                            if name.startswith("candidate/")}
            if git_manifest != manifest or any(digest((folder / "candidate" / name).read_bytes()) != sha
                                                for name, sha in manifest.items()):
                raise ValueError("Root branch differs from the independently qualified candidate")
            self.event("epoch-root-verified", id=key, commit=commit, tree=evidence["tree"], parents=parents,
                       artifact_manifest=manifest)
            return True
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as error:
            self.epoch_holds["root"] = str(error)
            self.event("epoch-evidence-hold", id=key, epoch="root", reason=str(error))
            return False

    def run(self):
        self.sweep()
        cycle = self.repair_cycles
        review = self.settlement_review(cycle) if self.remaining else None
        while not self.repair_held and self.remaining and (self.repair_limit is None or cycle < self.repair_limit):
            cycle += 1
            if self.states.get("root/assemble") == "qualified" or review is None or not self.repair(cycle, review):
                break
            self.sweep()
            review = self.settlement_review(cycle) if self.remaining else None
        self.requalify_tombstones()
        qualified = (self.states.get("root/assemble") == "qualified" and bool(self.inventory["roles"])
                     and "root/assemble" in self.epoch_qualified and not self.epoch_holds
                     and not any(record["status"] in ("open", "released") and key in self.nodes
                                 for key, record in self.deferrals.items())
                     and not self.inventory["diagnostics"] and not self.roster_gaps() and review is not None)
        if qualified:
            qualified = self.verify_root_epoch() and self.reduce_janus()
        report = {"qualified": qualified, "attribution": "host",
                  "janus_branches": self.branch_receipts,
                  "epoch_branches": self.epoch_branches, "epoch_qualified": self.epoch_qualified,
                  "epoch_holds": self.epoch_holds, "deferrals": self.deferrals,
                  "authority": self.anchor, "states": self.states, "remaining": self.remaining,
                  "roster_gaps": self.roster_gaps(),
                  "root": self.results.get("root/assemble"), "root_receipt": self.receipts.get("root/assemble"),
                  "artifact_directory": (str(Path(self.receipts["root/assemble"]["path"]) / "candidate")
                                         if "root/assemble" in self.receipts and
                                         (Path(self.receipts["root/assemble"]["path"]) / "candidate").is_dir() else None),
                  "recoverable_artifacts": {k: str(Path(item["path"]) / "candidate")
                    for k, item in self.receipts.items() if "path" in item and
                    (Path(item["path"]) / "candidate").is_dir()},
                  "events": self.history, "settlement_review": review,
                  "tombstone_reviews": self.tombstones,
                  "native_test_receipt": (str(Path(self.receipts["root/assemble"]["path"]) / "native-test-receipt.json")
                                          if "root/assemble" in self.receipts and
                                          (Path(self.receipts["root/assemble"]["path"]) / "native-test-receipt.json").exists()
                                          else None),
                  "parse_diagnostics": self.inventory["diagnostics"]}
        report_path = self.directory / "report.json"
        if report_path.exists():
            report_path = self.directory / f"report-{self.counter}.json"
        matrix_path = report_path.with_name(report_path.stem + "-canary-matrix.json")
        matrix = self.census()
        report["canary_matrix_sha256"] = freeze(matrix_path, matrix)
        dispositions = {}
        for row in matrix:
            disposition = row["disposition"]
            dispositions[disposition] = dispositions.get(disposition, 0) + 1
        report["canary_dispositions"] = dispositions
        report["canary_matrix"] = str(matrix_path)
        report["canary_registry"] = str(self.directory / "canary")
        export_path = self.directory / "supergit-canary"
        self.canary.flush(export_path)
        report["canary_supergit_receipts"] = str(export_path)
        report["canary_pending_outbox"] = len(self.canary.pending_outbox())
        freeze(report_path, report)
        return report


def adapter_identity(adapter):
    return getattr(adapter, "identity", getattr(adapter, "__qualname__", type(adapter).__qualname__))


@contextmanager
def run_ownership(run_dir):
    path = Path(run_dir).resolve().with_name(Path(run_dir).name + ".owner.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as lock:
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            lock.seek(0)
            if os.name == "nt":
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def run_round(source, run_dir, adapter, examiner, *, workers=2, allowance=100, repair_limit=None, resume=False, isolation=None):
    with run_ownership(run_dir):
        return Round(Path(source), Path(run_dir), adapter, examiner, workers, allowance, repair_limit, resume, isolation).run()


def materialize(destination, result):
    """Retain exact text artifacts, never trust generated file paths."""
    value = result.get("value")
    if not isinstance(value, dict) or "files" not in value:
        return {}
    files = value["files"]
    if not isinstance(files, dict) or not files:
        raise ValueError("artifact files must be a nonempty name-to-text map")
    manifest = {}
    folded = set()
    for name, content in files.items():
        if not isinstance(name, str) or not isinstance(content, str):
            raise ValueError("file paths and contents must be text")
        path = PurePosixPath(name)
        win = PureWindowsPath(name)
        if (path.is_absolute() or win.drive or "\\" in name or not path.parts or
                any(part in (".", "..") or part.endswith((" ", ".")) or ":" in part or
                    PureWindowsPath(part).is_reserved() for part in path.parts)):
            raise ValueError("artifact escapes its write scope")
        if name.casefold() in folded:
            raise ValueError("case-colliding artifact paths")
        folded.add(name.casefold())
        target = destination.joinpath(*path.parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = content.encode("utf-8")
        with target.open("xb") as stream:
            stream.write(raw)
        manifest[name] = digest(raw)
    return manifest


def testgen_converged(value):
    """Structural admission only; the independent examiner judges the evidence."""
    if not isinstance(value, dict):
        return False
    convergence = value.get("convergence", {})
    if not isinstance(convergence, dict):
        return False
    cycles = convergence.get("cycles")
    if not isinstance(cycles, list) or not cycles:
        return False
    operations = ("hecate_expand", "hecate_reduce", "megistus_up", "megistus_down")
    if any(not isinstance(cycle, dict) or any(not isinstance(cycle.get(op), str) or not cycle[op].strip()
                                               for op in operations) for cycle in cycles):
        return False
    gates = convergence.get("gates", {})
    return (isinstance(gates, dict) and all(gates.get(f"G{i}") == "PASS" for i in range(1, 7))
            and convergence.get("open_obligations") == []
            and isinstance(convergence.get("exhaustion_witness"), str)
            and bool(convergence["exhaustion_witness"].strip())
            and convergence.get("tests_sha256") == digest(canonical(value.get("files", {}))))


STAGE_DIRECTIVES = {
    "hecate": "Apply the pinned procedure to this scope under the exact supplied Supergit keys, source digest and frozen roster. Expand during initial Genesis; reduce only in explicitly commissioned healing. Return obligations, exclusions and distinctions; value.children may contain independently checkable scoped children with id, start, end and promise. A role can cite its own row or any exact inherited rule span; a child stays in its admitted span. Include rivals only for materially distinct action/prediction cases.",
    "janus-probe": "Apply the pinned Janus procedure to the assigned material alternative. Return an actual scoped distinguishing observation and retain contrary evidence.",
    "janus": "Apply the pinned procedure to the actual competing alternatives. Return comparative evidence and a recommended decision or unresolved hold. Bind value.branch_dispositions to actual rival probe IDs, each with disposition selected, defeated, retained or unresolved and distinguishing witness. Use value.disposition=hold when the decision remains unresolved; do not authorize a change.",
    "jacquard": "Apply the pinned procedure. Return exact scoped contracts, expected and forbidden effects, independent oracle and join obligations.",
    "ada": "Apply the pinned procedure to this actual frame, predictions and eligible work. Return the guarded continuation and value.disposition proceed, hold or stop.",
    "megistus": "Apply the pinned procedure. Freeze an independent discrimination and test-lowering contract before generation; return unresolved obligations explicitly with value.disposition=hold when lowering is held.",
    "testgen": "For this specification node execute the pinned Triple Hecate full three-tier EXPAND then authorized CONTRACT on the test obligations, followed by the pinned Trismegistus bidirectional Testgen repair. Repeat until the tests exhaust the bounded source obligations and all six Trismegistus judgments pass on the same test revision. Return defects upward and corrections downward; preserve contrary cases and prior evidence. Do not use later candidate code. Produce actual executable tests and independent expectations. The root suite is test_implementation.py and must exercise the composed native artifact; use unique paths for constituent suites. Return value.files as a map of relative UTF-8 filenames to contents. Return value.convergence with cycles (ordered objects containing specific evidence strings hecate_expand, hecate_reduce, megistus_up, megistus_down), gates (G1 through G6), open_obligations, exhaustion_witness and tests_sha256 (SHA-256 of canonical sorted compact UTF-8 JSON of files). If unresolved, return disposition hold and the residuals. Never equate unchanged output with exhaustion.",
    "pseudocode": "Consume both the exact admitted specification and actual frozen tests, along with the contract. Return precise pseudocode with test and source correspondence.",
    "codegen": "Consume both the exact admitted specification and actual frozen tests. Implement the exact contract from the frozen controls and pseudocode. Return actual source files in value.files, with relative paths and UTF-8 contents.",
    "assemble": "Consume actual input artifacts and frozen tests. Compose the requested role or root files, preserve test files, and return the complete assembled value.files map. Never claim execution from prose.",
    "reaper": "Investigate the entire settled failure and contrary-success population under the admitted Reaper authority. Return value.repairs as a list of {failed, responsible, witness}. Each responsible key must be the failing node or a causal predecessor; an unconfirmed effect remains held. A finding grants no authority beyond this commissioned repair scope.",
    "tombstone": "Apply the governing Canary and Tombstone authority to the exact original defect and current recipient evidence. Return value.exposure, recurrence_absent and positive_recipient only when independently demonstrated; otherwise preserve an open finding.",
    "flash": "Use the connected adapter and authorized failed scope. Consume the responsible epoch's exact branch revision, original failure and deferral evidence. Return the smallest correction to the responsible premise; preserve the original commit and unrelated epochs. The host commits the result to that epoch and only releases saved affected readers after a current qualified correction.",
}


class CodexFrontier:
    """Explicit user-account Codex adapter; every invocation has a persisted local session."""
    observation = "process transport"
    strict_artifacts = True

    def __init__(self, executable, evidence, *, model=None, examine=False, timeout=None):
        self.executable = executable
        self.evidence = Path(evidence).resolve()
        self.model = model
        self.examine = examine
        self.timeout = timeout
        self.identity = {"executable": str(Path(executable).resolve()), "model": model, "examine": examine, "timeout": timeout}
        self.evidence.mkdir(parents=True, exist_ok=True)

    def __call__(self, request, *args):
        inputs = dict(args[-1])
        result = args[0] if self.examine else None
        stage = request["stage"]
        role = "independent examiner" if self.examine else "authorized Frontier worker"
        instructions = (
            "You are the " + role + " in a local Horus Genesis run. "
            "Read the exact admitted inputs and pinned instructions below. The supplied host_verification "
            "records the actual deterministic hash checks already performed by Horus; use those receipts "
            "as host observations. Evaluate only this commissioned stage and its declared predecessors. "
            "A specification-expansion result has no implementation or native-test prerequisite. "
            "Only use local read-only "
            "operations and your signed-in ChatGPT intelligence. Do not use apps, external connectors, "
            "network tools, external storage, or publish anything. Return a single JSON object, no fences. "
        )
        if self.examine:
            instructions += ("Independently evaluate the stage against its frozen source, controls, "
                             "predecessor outputs and candidate_manifest. Inspect actual materialized files "
                             "and run safe local read-only controls when applicable. Return "
                             '{"qualified":true/false,"witness":"specific independently observed evidence",'
                             '"consumption":{"input key":{"digest":"exact digest","witness":"actual recipient effect"}}}. '
                             "Assess every dependency individually. In request_consumption give source, contract, and pins per-field exact SHA-256 of the compact sorted UTF-8 JSON representation and concrete witness of their actual use, when independently supported. Do not infer an actual reader from prompt transport. At root assembly independently review the materialized candidate "
                             "and its frozen tests; the host will execute the frozen suite separately using the explicit isolation grant. "
                             "A missing observation holds qualification. A worker's claimed success is insufficient.")
            if stage == "testgen":
                instructions += (" Independently examine the per-node Hecate expansion and reduction, Megistus upward and downward repair, "
                                 "exhaustion witness, each G1-G6 judgment and actual executable test files against the exact source. "
                                 "Reject incomplete or unsupported convergence even when the worker claims PASS.")
        else:
            instructions += STAGE_DIRECTIVES[stage] + (
                ' Return {"id":request.id,"stage":request.stage,"role":request.role,'
                '"attempt":request.attempt,"value":{...}}; preserve exact identities.')
        payload = {"request": request, "inputs": inputs}
        if self.examine:
            payload["result"] = result
        prompt = instructions + "\n" + canonical(payload).decode("utf-8")
        job = digest(canonical({"side": role, "request": request}))
        folder = self.evidence / job
        folder.mkdir(exist_ok=False)
        (folder / "prompt.txt").write_bytes(prompt.encode("utf-8"))
        last = folder / "last.json"
        command = [self.executable, "exec", "--ignore-user-config", "--disable", "apps",
                   "--no-subagents", "--skip-git-repo-check", "--sandbox", "read-only",
                   "--color", "never", "--json", "-o", str(last)]
        if self.model:
            command.extend(("-m", self.model))
        command.append("-")
        environment = os.environ.copy()
        environment.pop("OPENAI_API_KEY", None)
        environment.pop("CODEX_API_KEY", None)
        events_path = folder / "events.jsonl"
        error_path = folder / "stderr.txt"
        # Stream the live session to disk; the controller's console stays silent.
        with events_path.open("xb") as events_stream, error_path.open("xb") as errors_stream:
            process = subprocess.run(command, input=prompt.encode("utf-8"), stdout=events_stream,
                                     stderr=errors_stream, cwd=self.evidence, env=environment,
                                     timeout=self.timeout,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if process.returncode or not last.is_file():
            raise RuntimeError(f"Frontier session failed; receipt {folder}")
        answer = json.loads(last.read_bytes())
        if self.examine and isinstance(answer, dict):
            # Preserve observed subprocess execution as distinct evidence, never a
            # fabricated native invocation or a model's assertion.
            completed = []
            for line in events_path.read_bytes().splitlines():
                try:
                    event = json.loads(line)
                except (ValueError, UnicodeDecodeError):
                    continue
                item = event.get("item", {})
                if (event.get("type") == "item.completed" and item.get("type") == "command_execution"
                        and item.get("exit_code") == 0):
                    completed.append({"command": item.get("command"), "output": item.get("aggregated_output")})
            answer["observed_commands"] = completed
        return answer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("run_directory", type=Path)
    parser.add_argument("--worker", help="Explicit worker executable (JSON stdin/stdout)")
    parser.add_argument("--examiner", help="Independent examiner executable (JSON stdin/stdout)")
    parser.add_argument("--frontier-codex", action="store_true", help="Use the signed-in local ChatGPT Codex CLI")
    parser.add_argument("--model", help="Optional explicitly selected Frontier model")
    parser.add_argument("--invocation-timeout", type=float, help="Optional commissioned per-invocation seconds")
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--allowance", type=int, required=True)
    parser.add_argument("--repair-limit", type=int, default=None)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--isolation-config", type=Path, help="Explicit native isolation and execution grant JSON")
    args = parser.parse_args()
    if args.invocation_timeout is not None and args.invocation_timeout <= 0:
        parser.error("invocation timeout must be positive")
    isolation = json.loads(args.isolation_config.read_bytes()) if args.isolation_config else None
    if args.frontier_codex:
        if args.worker or args.examiner:
            parser.error("choose one adapter mode")
        executable = shutil.which("codex")
        if not executable:
            parser.error("local Codex CLI unavailable")
        auth = subprocess.run([executable, "login", "status"], capture_output=True,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if auth.returncode or b"Logged in using ChatGPT" not in auth.stdout + auth.stderr:
            parser.error("Codex must use the signed-in ChatGPT account")
        transport = args.run_directory.absolute().with_name(args.run_directory.name + "-frontier")
        worker = CodexFrontier(executable, transport, model=args.model, timeout=args.invocation_timeout)
        examiner = CodexFrontier(executable, transport, model=args.model, examine=True, timeout=args.invocation_timeout)
        report = run_round(args.source, args.run_directory, worker, examiner, workers=args.workers,
                           allowance=args.allowance, repair_limit=args.repair_limit, resume=args.resume, isolation=isolation)
        print(json.dumps({"qualified": report["qualified"], "remaining": report["remaining"]}))
        return 0 if report["qualified"] else 1
    if not args.worker or not args.examiner:
        parser.error("select a connected worker and independent examiner")
    if Path(args.worker).resolve() == Path(args.examiner).resolve():
        parser.error("independent examiner cannot be the same executable")
    def call(command, payload):
        process = subprocess.run([command], input=canonical(payload), stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, check=True, timeout=args.invocation_timeout,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return json.loads(process.stdout)
    def worker(request, inputs):
        # The worker receives exact values; this is a transport observation only.
        response = call(args.worker, {"request": request, "inputs": dict(inputs)})
        return response
    def examiner(request, result, inputs):
        return call(args.examiner, {"request": request, "result": result, "inputs": dict(inputs)})
    worker.identity = str(Path(args.worker).resolve())
    examiner.identity = str(Path(args.examiner).resolve())
    worker.observation = "process transport"
    worker.strict_artifacts = True
    examiner.observation = "process transport"
    report = run_round(args.source, args.run_directory, worker, examiner,
                       workers=args.workers, allowance=args.allowance, repair_limit=args.repair_limit, resume=args.resume, isolation=isolation)
    print(json.dumps({"qualified": report["qualified"], "remaining": report["remaining"]}))
    return 0 if report["qualified"] else 1


if __name__ == "__main__":
    sys.exit(main())
