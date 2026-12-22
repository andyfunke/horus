---
name: chiron-ledgers
description: Initialize and maintain deterministic, extensible on-disk telemetry and metatelemetry ledgers for any Chiron development or Genesis session, including local and remote intelligence hosts.
---

# Chiron ledgers

This executable utility belongs to Horus's control plane. Use the current working environment as the session's default storage location. The same schema works with any intelligence, runtime or adapter. Read [the schema](references/schema.md) for the event envelope and measurements.

1. From the working directory, run `python -B <skill-dir>/scripts/chiron_ledgers.py init`. Preserve the existing session identity on resume. The default is `.chiron/` in that directory. An explicit `--directory` can select another session store.
2. Observe the telemetry actually exposed by your host. Record the available facts, source and measurement method at execution boundaries. Capture original authorized evidence bytes when possible. Missing measurements are unknown (`null`). Never invent usage, counts, time, qualification, or successful operations from a plan.
3. Record `inference`, `operator`, `heal`, `observation`, `artifact`, `resource`, `error`, `metatelemetry`, `decision` and `run` events using the CLI or Python library. Add namespaced event kinds when needed. Use stable run and occurrence identities. Preserve parent and descendant attribution, spec and artifact keys, phase, causal links and provenance. Record actual dispatches separately from results and independent qualification.
4. In a Horus Genesis run capture Testgen and Featuregen as generation phases. Record each node's Hecate and Megistus operations, actual frozen tests, Featuregen source/test consumption, Canary receipts, and failed or qualified outcomes when available. Record actual environment creation, release, and termination as lifecycle events.
5. Capture observational coverage, unknown measurements, gaps, observer overhead and clock characteristics as metatelemetry. Record all reached defects and healing outcomes, including unqualified and uncertain executions.
6. Run `report`, `verify` and `trace` as needed. Persist the report snapshot and preserve evidence for handoff. The session may be ephemeral at the end of the commission. Keep its on-disk records while the work is active.

The CLI accepts JSON on stdin. It uses only Python standard library and local storage. The host chooses how to obtain its measurements. It can supply exact receipts from its own tools or invoke this utility directly.

## CC-01.1 · Convergence recovery
Keep a stalled convergence obligation open. Record attempt history, caller, evidence, program, claim before dispatch, actual effect and resumed read separately. Restore pending claims before retry. A missing receipt requires reconciliation.
