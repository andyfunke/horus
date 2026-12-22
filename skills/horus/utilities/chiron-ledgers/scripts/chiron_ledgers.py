"""Durable Chiron development-session ledgers and derived telemetry."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import base64
from pathlib import Path
import sqlite3
import sys
from uuid import uuid4


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def mint(kind, semantic):
    slug = digest(canonical(semantic))
    full = digest(f"ecta:v1|chiron|{kind}|{slug}".encode("utf-8"))
    return {"key": "chiron:" + full[:20], "full_identity": full,
            "namespace": "chiron", "kind": kind, "slug": slug, "semantic": semantic}


def read_json(path):
    return json.loads(Path(path).read_bytes())


# Baseline views are conveniences. The immutable event envelope admits further
# namespaced telemetry kinds without a storage migration.
VIEWS = {"inference": "inference", "healing": "heal", "operator": "operator",
         "canary": "observation", "artifact": "artifact", "resource": "resource",
         "error": "error", "metatelemetry": "metatelemetry", "decision": "decision"}


class Ledger:
    """One disk-backed dev-session ledger. All actual event identities are immutable."""

    def __init__(self, directory=None):
        self.directory = Path(directory if directory is not None else Path.cwd() / ".chiron").resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "ledgers.sqlite"
        if (self.directory / "session.json").exists() and not self.path.is_file():
            raise ValueError("Existing session manifest has no ledger; preserve it for recovery")
        self.blobs = self.directory / "supergit" / "objects"
        self.blobs.mkdir(parents=True, exist_ok=True)
        (self.directory / "canary").mkdir(exist_ok=True)
        (self.directory / "reports").mkdir(exist_ok=True)
        ignore = self.directory / ".gitignore"
        if not ignore.exists():
            try:
                with ignore.open("x") as stream:
                    stream.write("*\n!.gitignore\n")
            except FileExistsError:
                pass
        with closing(sqlite3.connect(self.path, timeout=30)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS session(id INTEGER PRIMARY KEY CHECK(id=1), manifest BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    key TEXT UNIQUE NOT NULL, identity TEXT NOT NULL, revision TEXT NOT NULL,
                    run_id TEXT NOT NULL, kind TEXT NOT NULL, phase TEXT NOT NULL,
                    observed_at TEXT, recorded_at TEXT NOT NULL, payload BLOB NOT NULL, raw_sha TEXT);
                CREATE INDEX IF NOT EXISTS event_scope ON events(run_id,kind,phase);
                CREATE TABLE IF NOT EXISTS conflicts(key TEXT, revision TEXT, payload BLOB NOT NULL,
                    raw_sha TEXT, recorded_at TEXT NOT NULL, PRIMARY KEY(key,revision));
                CREATE TABLE IF NOT EXISTS relations(source_key TEXT, target_key TEXT,
                    kind TEXT, PRIMARY KEY(source_key,target_key,kind));
            """)
            for view, kind in VIEWS.items():
                db.execute(f"CREATE VIEW IF NOT EXISTS {view}_ledger AS SELECT * FROM events WHERE kind='{kind}'")
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT manifest FROM session WHERE id=1").fetchone()
            if row is None:
                manifest = {"schema": "chiron-ledgers/v1", "session_id": str(uuid4()),
                            "workspace": str(self.directory.parent), "created_at": utc()}
                db.execute("INSERT INTO session VALUES(1,?)", (canonical(manifest),))
            else:
                manifest = json.loads(row[0])
            db.commit()
        self.manifest = manifest
        path = self.directory / "session.json"
        expected = canonical(manifest)
        with self.transaction():
            if path.exists():
                if path.read_bytes() != expected:
                    raise ValueError("Session manifest conflicts with the ledger")
            else:
                temporary = path.with_name("session." + uuid4().hex + ".tmp")
                try:
                    with temporary.open("xb") as stream:
                        stream.write(expected)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temporary, path)
                finally:
                    temporary.unlink(missing_ok=True)
        self.session_id = manifest["session_id"]

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            yield db

    def capture(self, raw):
        """Content-address exact raw bytes before committing their reference."""
        if not isinstance(raw, bytes):
            raise TypeError("Raw evidence must be bytes")
        sha = digest(raw)
        path = self.blobs / (sha + ".bin")
        # Concurrent identical captures must only expose a completely written object.
        temporary = self.blobs / (sha + "." + uuid4().hex + ".tmp")
        try:
            with temporary.open("xb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temporary, path)
            except FileExistsError:
                pass
            except OSError:
                # Some filesystems do not support hard links. Serialize fallback publication.
                with self.transaction():
                    if not path.exists():
                        os.replace(temporary, path)
            if path.read_bytes() != raw:
                raise ValueError("Supergit raw object conflicts with its content digest")
        finally:
            temporary.unlink(missing_ok=True)
        return sha

    def record(self, kind, run_id, occurrence, phase, *, data=None, observed_at=None,
               raw=None, links=(), measurement=None, schema="chiron/event/1"):
        """Key one actual event; a conflicting replay is retained and cannot overwrite it."""
        if not isinstance(kind, str) or not re.fullmatch(r"[a-z][a-z0-9._/-]*", kind) or not all(isinstance(v, str) and v.strip()
                                       for v in (run_id, occurrence, phase)):
            raise ValueError("Event requires kind, run, occurrence and phase")
        if data is not None and not isinstance(data, dict):
            raise ValueError("Event data must be a structured object")
        if measurement is not None and not isinstance(measurement, dict):
            raise ValueError("Measurement metadata must be a structured object")
        identity = mint("event", [self.session_id, run_id, kind, occurrence, phase])
        raw_sha = self.capture(raw) if raw is not None else None
        record = {"identity": identity, "run_id": run_id, "kind": kind,
                  "occurrence": occurrence, "phase": phase, "observed_at": observed_at,
                  "schema": schema, "measurement": measurement or {},
                  "data": data or {}, "raw_sha256": raw_sha,
                  "links": sorted({(str(target), str(relation)) for target, relation in links})}
        payload = canonical(record)
        revision = digest(payload)
        key = identity["key"]
        with self.transaction() as db:
            previous = db.execute("SELECT identity,revision FROM events WHERE key=?", (key,)).fetchone()
            if previous:
                if previous[0] != identity["full_identity"]:
                    raise ValueError("Supergit key collision")
                if previous[1] != revision:
                    db.execute("INSERT OR IGNORE INTO conflicts VALUES(?,?,?,?,?)",
                               (key, revision, payload, raw_sha, utc()))
                    return {"key": key, "revision": revision, "disposition": "conflict"}
                return {"key": key, "revision": revision, "disposition": "replayed"}
            db.execute("INSERT INTO events(key,identity,revision,run_id,kind,phase,observed_at,recorded_at,payload,raw_sha) "
                       "VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (key, identity["full_identity"], revision, run_id, kind, phase,
                        observed_at, utc(), payload, raw_sha))
            for target, relation in record["links"]:
                db.execute("INSERT OR IGNORE INTO relations VALUES(?,?,?)", (key, target, relation))
            if raw_sha:
                db.execute("INSERT OR IGNORE INTO relations VALUES(?,?,?)", (key, raw_sha, "raw-receipt"))
        return {"key": key, "revision": revision, "disposition": "recorded"}

    def artifact(self, run_id, path, *, artifact_type, occurrence=None):
        path = Path(path).resolve()
        raw = path.read_bytes()
        sha = digest(raw)
        data = {"type": artifact_type, "path": str(path), "sha256": sha, "bytes": len(raw)}
        if artifact_type == "canary-matrix":
            matrix = json.loads(raw)
            if isinstance(matrix, dict):
                matrix = matrix.get("rows")
            if not isinstance(matrix, list) or not all(isinstance(row, dict) for row in matrix):
                raise ValueError("Canary matrix must expose placement records")
            data["placements"] = len(matrix)
            data["dispositions"] = dict(Counter(row.get("disposition", "unknown") for row in matrix))
            data["counts"] = {}
            for field in ("expected_count", "actual_count", "qualified_count", "missing_count", "transport_count"):
                counts = [row.get(field) for row in matrix]
                measured = [value for value in counts if type(value) is int]
                data["counts"][field] = {"known_sum": sum(measured) if measured else None,
                                         "unknown_placements": len(counts)-len(measured)}
        return self.record("artifact", run_id, occurrence or str(path) + "/" + sha,
                           "captured", data=data, raw=raw)

    def token_usage(self, usage):
        """Normalize only provider-reported counters. Unknown is null, never zero."""
        if not isinstance(usage, dict):
            usage = {}
        prompt = usage.get("prompt_tokens_details") or {}
        completion = usage.get("completion_tokens_details") or {}
        def integer(value):
            return value if type(value) is int and value >= 0 else None
        return {"input_tokens": integer(usage.get("input_tokens", usage.get("prompt_tokens"))),
                "output_tokens": integer(usage.get("output_tokens", usage.get("completion_tokens"))),
                "cached_input_tokens": integer(usage.get("cached_input_tokens", prompt.get("cached_tokens"))),
                "reasoning_output_tokens": integer(usage.get("reasoning_output_tokens", completion.get("reasoning_tokens"))),
                "provider_calls": integer(usage.get("provider_calls"))}

    def inference(self, run_id, call_id, *, provider, stage, side, phase="finished", model=None,
                  status=None, elapsed_ns=None, first_token_ns=None, last_token_ns=None,
                  usage=None, observed_at=None, evidence=None, error=None, reported_turns=None, measurement=None,
                  generation_phase=None):
        counters = self.token_usage(usage)
        data = {"provider": provider, "model": model, "stage": stage, "side": side,
                "status": status or phase, "elapsed_ns": elapsed_ns, "first_token_ns": first_token_ns,
                "last_token_ns": last_token_ns, "usage": counters, "reported_turns": reported_turns,
                "evidence": evidence, "error": error, "generation_phase": generation_phase}
        return self.record("inference", run_id, call_id, phase, data=data,
                           observed_at=observed_at, raw=canonical(usage) if usage is not None else None,
                           measurement=measurement)

    def report(self, run_id=None):
        with closing(sqlite3.connect(self.path)) as db:
            query = "SELECT payload FROM events"
            params = ()
            if run_id is not None:
                query += " WHERE run_id=?"
                params = (run_id,)
            rows = [json.loads(raw) for raw, in db.execute(query + " ORDER BY seq", params)]
            conflicts, = db.execute("SELECT COUNT(*) FROM conflicts").fetchone()
            raw_refs = {row["raw_sha256"] for row in rows if row["raw_sha256"]}
        phases = Counter((row["kind"], row["phase"]) for row in rows)
        calls = {}
        terminal_conflicts = set()
        started = set()
        for row in rows:
            if row["kind"] != "inference":
                continue
            identity = (row["run_id"], row["occurrence"])
            if row["phase"] == "started":
                started.add(identity)
            elif row["phase"] in ("finished", "failed", "unknown"):
                if identity in calls:
                    terminal_conflicts.add(identity)
                calls[identity] = row["data"]
        for identity in terminal_conflicts:
            calls.pop(identity)
        groups = defaultdict(list)
        for call in calls.values():
            groups[(call.get("provider"), call.get("model"), call.get("stage"), call.get("side"),
                    call.get("generation_phase"))].append(call)
        def usage_summary(items):
            metrics = ("input_tokens", "output_tokens", "cached_input_tokens",
                       "reasoning_output_tokens", "provider_calls")
            counts = {}
            for metric in metrics:
                known = [c.get("usage", {}).get(metric) for c in items]
                measured = [v for v in known if type(v) is int]
                counts[metric] = {"known_sum": sum(measured) if measured else None,
                                  "known_calls": len(measured), "unknown_calls": len(items)-len(measured)}
            wall = [c for c in items if type(c.get("elapsed_ns")) is int and c["elapsed_ns"] > 0]
            timed = [c for c in wall if type(c.get("usage", {}).get("output_tokens")) is int]
            seconds = sum(c["elapsed_ns"] for c in timed) / 1e9
            generated = [c for c in items if type(c.get("first_token_ns")) is int
                         and type(c.get("last_token_ns")) is int
                         and c["last_token_ns"] > c["first_token_ns"]
                         and type(c.get("usage", {}).get("output_tokens")) is int]
            windows = sum(c["last_token_ns"]-c["first_token_ns"] for c in generated) / 1e9
            return {"terminal_invocations": len(items), "statuses": dict(Counter(c["status"] for c in items)),
                    "usage": counts, "measured_call_seconds": sum(c["elapsed_ns"] for c in wall)/1e9,
                    "output_tokens_per_call_second": (sum(c["usage"]["output_tokens"] for c in timed)/seconds
                                                       if seconds else None),
                    "output_tokens_per_observed_token_window_second":
                        (sum(c["usage"]["output_tokens"] for c in generated)/windows if windows else None),
                    "timed_token_calls": len(timed), "observed_token_window_calls": len(generated)}
        heals = Counter((r["data"].get("heal_type", "unspecified"), r["phase"])
                        for r in rows if r["kind"] == "heal")
        operators = Counter((r["data"].get("stage") or "unspecified", r["phase"])
                            for r in rows if r["kind"] == "operator")
        run_segments = [r["data"]["duration_ns"] for r in rows if r["kind"] == "run"
                        and r["phase"] == "finished" and type(r["data"].get("duration_ns")) is int]
        errors = Counter((r["data"].get("stage") or "unspecified",
                          r["data"].get("error") or r["phase"]) for r in rows if r["kind"] == "error")
        heal_occurrences = defaultdict(set)
        for row in rows:
            if row["kind"] == "heal" and row["phase"] in ("dispatch", "dispatched", "fired"):
                heal_occurrences[row["data"].get("heal_type", "unspecified")].add(
                    (row["run_id"], row["data"].get("heal_id", row["occurrence"])))
        return {"session": self.manifest, "selected_run": run_id, "events": len(rows),
                "event_counts": [{"kind": k, "phase": p, "count": n} for (k, p), n in sorted(phases.items())],
                "inference": {**usage_summary(list(calls.values())), "observed_invocations_started": len(started),
                              "started_without_terminal": len(started-set(calls)-terminal_conflicts),
                              "conflicting_terminal_invocations": sorted(terminal_conflicts)},
                "inference_calls": [{"run_id": run, "call_id": call_id, **data} for (run, call_id), data in calls.items()],
                "inference_groups": [{"provider": p, "model": m, "stage": s, "side": a,
                                      "generation_phase": phase, **usage_summary(items)}
                                     for (p,m,s,a,phase),items in groups.items()],
                "operator_counts": [{"operator": k, "phase": p, "count": n} for (k,p),n in sorted(operators.items())],
                "healing": [{"type": k, "phase": p, "count": n} for (k,p),n in sorted(heals.items())],
                "self_heals_fired": {k: len(v) for k,v in sorted(heal_occurrences.items())},
                "errors": [{"stage": k, "type": p, "count": n} for (k,p),n in sorted(errors.items())],
                "measured_run_segment_seconds": sum(run_segments)/1e9,
                "conflicting_event_records": conflicts,
                "metatelemetry": {"explicit_events": [r for r in rows if r["kind"] == "metatelemetry"],
                                  "raw_object_count": len(raw_refs),
                                  "raw_object_bytes_present": sum((self.blobs/(sha+".bin")).stat().st_size
                                                                  for sha in raw_refs if (self.blobs/(sha+".bin")).is_file()),
                                  "missing_raw_objects": sum(not (self.blobs/(sha+".bin")).is_file() for sha in raw_refs)},
                "artifacts": [r["data"] for r in rows if r["kind"] == "artifact"]}

    def snapshot_report(self, run_id=None):
        result = self.report(run_id)
        raw = canonical(result)
        sha = digest(raw)
        path = self.directory / "reports" / (sha + ".json")
        try:
            with path.open("xb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
        except FileExistsError:
            if path.read_bytes() != raw:
                raise ValueError("Conflicting report snapshot")
        return {"report_path": str(path), "report_sha256": sha, "report": result}

    def trace(self, key):
        with closing(sqlite3.connect(self.path)) as db:
            relations = list(db.execute("SELECT source_key,target_key,kind FROM relations WHERE source_key=? OR target_key=?", (key,key)))
            linked = {key, *(source for source, _, _ in relations), *(target for _, target, _ in relations)}
            records = [json.loads(raw) for event_key, revision, raw in db.execute("SELECT key,revision,payload FROM events")
                       if event_key in linked or revision == key]
        conflicts = []
        with closing(sqlite3.connect(self.path)) as db:
            conflicts = [json.loads(raw) for target, raw in db.execute("SELECT key,payload FROM conflicts")
                         if target in linked]
        return {"key": key, "events": records, "relations": relations, "conflicts": conflicts}

    def verify(self):
        with closing(sqlite3.connect(self.path)) as db:
            integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
            rows = list(db.execute("SELECT key,identity,revision,payload,raw_sha FROM events"))
            conflict_count, = db.execute("SELECT COUNT(*) FROM conflicts").fetchone()
            conflict_rows = list(db.execute("SELECT key,revision,payload,raw_sha FROM conflicts"))
        errors = []
        for key, identity, revision, payload, raw_sha in rows:
            entry = json.loads(payload)
            expected = mint("event", entry["identity"]["semantic"])
            if key != expected["key"] or identity != expected["full_identity"] or digest(payload) != revision:
                errors.append({"key": key, "reason": "event identity or digest mismatch"})
            if raw_sha:
                path = self.blobs / (raw_sha + ".bin")
                if not path.is_file() or digest(path.read_bytes()) != raw_sha:
                    errors.append({"key": key, "reason": "missing or changed raw bytes"})
        for key, revision, payload, raw_sha in conflict_rows:
            if digest(payload) != revision:
                errors.append({"key": key, "reason": "conflict payload digest mismatch"})
            if raw_sha and (not (self.blobs / (raw_sha + ".bin")).is_file()
                            or digest((self.blobs / (raw_sha + ".bin")).read_bytes()) != raw_sha):
                errors.append({"key": key, "reason": "missing or changed conflicting raw bytes"})
        manifest_path = self.directory / "session.json"
        if not manifest_path.is_file() or manifest_path.read_bytes() != canonical(self.manifest):
            errors.append({"reason": "session manifest mismatch"})
        return {"integrity": integrity, "events": len(rows), "errors": errors,
                "conflicting_events": conflict_count, "valid": integrity == "ok" and not errors and not conflict_count}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=None, help="Default: current working directory/.chiron")
    parser.add_argument("operation", choices=("init", "record", "artifact", "inference",
                                             "report", "trace", "verify"))
    args = parser.parse_args()
    ledger = Ledger(args.directory)
    raw = sys.stdin.read() if not sys.stdin.isatty() else ""
    payload = json.loads(raw) if raw.strip() else {}
    if args.operation == "record":
        if "raw_path" in payload:
            payload["raw"] = Path(payload.pop("raw_path")).read_bytes()
        elif "raw_base64" in payload:
            payload["raw"] = base64.b64decode(payload.pop("raw_base64"), validate=True)
    if args.operation == "init":
        result = {"directory": str(ledger.directory), **ledger.manifest}
    elif args.operation == "report":
        result = ledger.snapshot_report(**payload)
    else:
        result = getattr(ledger, args.operation.replace("-", "_"))(**payload)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
