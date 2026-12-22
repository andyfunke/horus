# Chiron session schema v1

## Storage

| Path | Content |
|---|---|
| `.chiron/session.json` | Session identity, creation time and workspace |
| `.chiron/ledgers.sqlite` | Transactional immutable events, conflicting revisions, relationships and typed ledger views |
| `.chiron/supergit/objects/<sha256>.bin` | Exact content-addressed evidence bytes |
| `.chiron/canary/` | Reserved location for an actual session Canary registry |
| `.chiron/reports/<sha256>.json` | Content-addressed derived reports |

The session identity, run, kind, occurrence and phase determine the event identity. Each event separately has a SHA-256 content revision. Conflicting submissions are retained alongside the original and fail verification. `links` are pairs of target key and relationship. Disk persistence and verification support detection and recovery. Preserve an independent snapshot when the commission requires protection from physical disk loss.

## Collect

Replace `<script>` with the actual location of `scripts/chiron_ledgers.py`. The examples contain illustrative values only.

```text
python -B <script> init
python -B <script> record     # JSON on stdin
python -B <script> inference # JSON on stdin
python -B <script> artifact  # JSON on stdin
python -B <script> report    # optional {"run_id":"..."}
python -B <script> verify
python -B <script> trace     # {"key":"..."}
```

Example generic event:

```json
{"kind":"operator","run_id":"example","occurrence":"node1/attempt1/hecate","phase":"dispatched","data":{"stage":"hecate","generation_phase":"testgen","node":"node1"},"measurement":{"source":"host execution journal","method":"observed dispatch"}}
```

Optional fields include `observed_at`, `raw_path` or `raw_base64`, `links`, `measurement` and `schema`. Raw input is content-addressed before the event is committed. `recorded_at` is the ledger's UTC receipt time. Keep actual event clocks and timing units explicit. Generic event kinds are extensible without a schema migration.

The inference command accepts `run_id`, `call_id`, `provider`, `stage`, `side`, `phase`, `model`, `status`, `elapsed_ns`, `first_token_ns`, `last_token_ns`, `usage`, `observed_at`, `evidence`, `error`, `reported_turns`, `measurement` and `generation_phase`. Supply provider-reported counters where available. Independent turns, provider requests and transport chunks have different meanings. The token-window throughput uses actual first/last-token timings when provided. Distinguish summed invocation durations from elapsed session wall time.

Use `artifact` with `run_id`, `path`, `artifact_type` and optional `occurrence` to preserve exact existing reports, matrices or other receipts. `artifact_type=canary-matrix` also summarizes available expected, actual, qualified, missing and transport counts. Unknown counts remain unknown.

Report covers inference invocations and usage coverage, timing, operator stage and phase, distinct fired heal identities and outcomes, errors, evidence bytes, observation coverage, and explicit metatelemetry. Put actual observer overhead, skipped collection, missing counters and source sampling in `metatelemetry` events. Retain original host-specific records as evidence and extend the event schema as required.

## Existing Horus evidence

Horus's run directory already includes `canary/canary.sqlite`, exported `supergit-canary/` receipts and raw objects, `report-canary-matrix.json`, `events.jsonl`, hashed attempt request/return/judgment receipts and Reaper reports. Actual Janus alternatives retain local Git commits. The ledger can register these existing artifacts without manufacturing new Canary observations. An agent can capture local inference usage and timing exposed by its host, or other execution telemetry using the same envelope.
