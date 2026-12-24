# Legis dispatch contract

This is the construction entry point. Keep Horus as supervisor. Load the pinned Legis SKILL.md (PROCEDURE.md in Chiron), instruction book, compiler and calling convention. Bind the original commission, available actions, controls, return address and independent source roster. Carry the literal operands or immutable references resolving to them. Preserve separate IDs for repeated crossings. Resolve every actor to its verified procedure, including nested dependencies. Missing bindings hold affected operations.

## Operate in the host

1. From the admitted source derive the card and port inventory before scheduling. Invoke legis.compile on commission, authority, execution, cards and crossings. Keep the result and digest as the subordinate rail. Validate that its population matches the independent duty register. Bind Admission's install and admission positions to actual verified installation and admission receipts. Reconcile the provisional roster with the frozen contracts before dispatch. Recompile on a changed scope and invalidate affected readers.
2. For every eligible position send Ada the actual instruction, current cursor, both predictions, branch history, allowance and prerequisites. Consume the guarded selection even when worker messaging is silent. Preserve active leases. Claim a unique ticket before the effect. Dispatch only the exact selected code and operand to its registered recipient. Independent lanes proceed concurrently within the current job. Honor the compiled job barriers.
3. Execute the recipient's pinned procedure in the authorized host. Use a separate worker or examiner where required. A worker launch, file read or description of an operation cannot satisfy the position. Record the raw product and actual consuming observation, including each generated case at its real reader. Return to Ada on the same ticket. Only current accepted returns release dependent positions. Keep unsuccessful evidence. Request a fresh Ada admission after all required positions in each job. Nexus receives only admitted jobs.
4. Call Triple Hecate only in Testgen, once for a feature (and once for the root tests), to list the cases the tests must cover. Never wire it into a step that acts on one fixed thing: build, healing, wiring, root, settle or delivery. For each Megistus crossing retain the lower candidate, challenge it upward and return corrections downward. Require all six current judgments. Restart the indicated macro on a changed premise. Use the existing stalled convergence procedure on spent routes. Apply Janus, deferral, resumption and reproduction only under their existing authority and evidence rules.
5. At a material fault suspend the exact execution ticket. Call legis.compile again with the same identity, fresh Healing run, saved caller, owner, original revision and affected readers. Run the entire compiled child through Ada. The Flash commission needs a supported Reaper finding and actual grant. Reconcile the reader roster. Reopen changed absences, actual consumers and parent joins. A rejected repair returns to settlement. After a current closing matrix, consume ada.rejoin once against the suspended ticket. Redispatch the exact saved operator and operand with a fresh attempt and the repaired revision. Require its own current result.
6. Keep a single session Canary Box in host storage. Record outstanding tickets before effects. At shutdown retain a consolidated disposition and evidence references. Reconcile interrupted effects before any retry. Respect cancellation and authority limits. No qualifying fallback to direct dispatch.

## Callable binding

The [host bridge](../scripts/legis_host.py) implements this ordering in Python. Pass the verified package directory, manifest, fresh session directory and a trusted host callable to Run. Call run() for the standard swarm, or run(capacity) with the most the host can run at once (see Swarm width). A callback must be thread-safe. Chiron supplies the verified package and procedure paths. Other hosts implement the same protocol with their native agent tools and disclose any missing mechanical enforcement.

The callable receives (actor, operator, frame). Resolve the supplied procedure, execute it and return JSON-safe evidence references. Every response echoes the ticket and includes evidence and consumed=true. Ada select returns decision=dispatch plus imminent and epochal predictions. During execute the recipient calls frame['read_instruction']() once to acquire the selection before acting. Return output matching the declared port, value, current and revision. Attach the applicable guard fields from Legis.json. Gate claim equals the instruction address. Canary returns reader and receipt at actual read, matrix and closing clear at settlement. Flash returns the new revision. Rejoin returns caller_ticket and healing_run.

Ada review returns decision accept, repeat (counterexample and new_premise), heal (owner and readers), a named conditional branch with a new premise, or a hold. Mark repair_failed on a repeat that needs a fresh settlement. Job admit requires current acceptance. Keep bulky evidence outside the session file. Verify the independent effects before accepting any acknowledgment. The built-in Canary placement covers adapter input only. Product instrumentation, authentication, host wakeup, independent review and reconciliation after interruption are host duties. A Hold leaves the session for reconciliation. Never relaunch it as fresh to clear a debt.

An independent examination attaches independent_witness to its report. Delivery attaches recipient_effect for the actual target. The host must resolve both evidence references before accepting the return.

## Configure a host

Run(patrons_dir, manifest, session_dir, act, record=..., tools=..., binding=..., settings=..., reconcile=..., resume=False). Then run(), or resume() on a session started earlier; both take the optional capacity. act(actor, operator, frame) is described above. Without record and tools the run holds.

**tools(actor, operator)** returns the names of every tool the worker for this position actually holds. Nothing returned means refused. The allow-list is settings shell_tools, file_tools and return_tools. Only operators in settings shell_operators may hold a shell. If your host names tools differently, set shell_tools and file_tools to its names. binding[operator]['tools'] can narrow the list and cannot widen it. A refusal does not remove a tool: start each worker with only these tools, so their definitions never enter its context.

**Claude Code worker.** Define one agent type with `tools: Bash, Read, Write, Edit` for shell operators and one with `tools: Read, Write, Edit` for the rest, in .claude/agents/ before the session starts. From the command line, `claude -p --tools "Bash,Read,Write,Edit" --strict-mcp-config` offers the same four.

**A shell reaches the network.** The tool list does not stop that. Limit it outside the worker: an outbound allow-list on the machine or cloud environment, a container with no network, or the host's shell sandbox. Name rules such as "no curl" are not a limit.

**record(ref)** returns {'sha256', 'bytes'} for a stored record. The bytes are JSON with kind (gate, witness or effect), ticket, revision, gate (G1 to G6, or null), verdict 'PASS' and actor, matching the frame. A gate position replies records {G1..G6: ref}, the independent examiner replies independent_witness, delivery replies recipient_effect. Keep the store where workers cannot write. Every producing position replies actor, and the examiner's actor must not be one of them.

**Suite runner (actor 'bound runner').** horus.run_suite is called twice with the same ticket: phase execute, then phase blank with frame['blank'] true and frame['blank_scope'] naming the features to blank. Reply cases [{id, result: passed, failed or skipped}], suite = frame['suite']['sha256'] (the frozen tests reference), and actor. Your host turns that reference into the files it runs, and runs Legis `run_suite.py`, which handles Python unittest and TypeScript node:test (`run(suite_dir, source_dir, modules, blank=frame['blank'])`). Its blank keeps names and makes every function return nothing.

**Born check (actor 'bound runner').** horus.born runs once per feature after its tests are written, and for ROOT after the integration tests. The frame carries `born` (`tests` and `witness`: the files the test writer left, `scope`, `mode`) and `script` naming Legis `born.py`. Write its feature file from your layout, as for the central report: `name` (the scope), `mode`, `tests` (the folder of the test files), `witness` (omit it: the `*.witness.json` beside each test file are read), `source` (folders, upstream first), `modules` (the feature's module paths), then run `python3 -B <script.path> FEATURE.json --out DIR` and store `DIR/born-<name>.json` as a record. Reply with `value` naming that record, plus `actor`. Horus compares the report's hashes with the files it hashed: a missing report, a changed test, witness or script is refused. Tests the report rejects go back to their writer with the reasons; a mark never stands after an edit. When there is no witness file at all, Horus refuses the report and holds the lane with `born marks refused: no witness file`. `no_witness` is the verdict for a single test with no right answer or no wrong answer in a witness file that does exist; that test goes back to its writer.

**Stall and deadline.** Call frame['activity']('token') while a worker generates and frame['activity']('tool') while it runs a tool or test. Silence for stall_seconds (30) marks a stall. A tool run is bounded by binding[operator]['deadline'] in seconds, so declare one for every shell operator. Set stall_seconds to None only where tokens cannot be observed. reconcile(ticket, row) returns True once you know what a stalled or interrupted send did. Each ticket row (`active`, and the rows kept on a held lane) carries `sent`, `heard`, `returned` and `silent` in epoch seconds and `limit` in seconds. `heard` is present only when the host called `activity`; a host that cannot report gets dispatch and return only. A ticket with no `sent` is still queued. `silent` is set when the limit passes with nothing heard: the operator's `deadline`, else `stall_seconds`, else `silent_seconds` (900).

**Swarm width.** The standard is 4 parallel workers. Whenever 4 or more steps are ready, at least 4 run; when fewer are ready, all of them run; a slot refills as soon as its worker returns, without waiting for a round. A host that states no width gets this standard.

**Scaling up.** The swarm starts at 4 and adds one slot each time a worker returns cleanly while another step is waiting for a slot, up to the host's capacity, or 28 (setting `swarm_ceiling`) when the host states none.

**Provider limit.** The limit halves the slots, which may take the swarm below 4; the run records that in `notes`. After a limit it adds one slot only after as many clean returns as there are slots, and records when it is back to 4.

**Single runner.** A host that serves one request at a time is supported. Declare it (`capacity=1`), or raise Run.Busy() when a second request cannot be taken and nothing was sent, or queue requests silently: a queued step raises no stall alarm while an earlier one is producing. The run settles to one worker, carries on in dependency order with the same gates, receipts and results, and notes `single runner` once. If it dropped to one mid-run, it tries two again after 4 clean returns (doubling the wait each time it drops) and scales up if the host takes them. Hosts with 2 or 3 run at their width. The ledger records each worker's `start` and `end`.

**Limits and spend.** act must be safe when called in parallel. On a provider limit raise Run.RateLimit(retry_after, sent=False) only if nothing was sent. An allowance in the manifest needs binding[operator]['input'] and ['output'] maxima, and replies report usage {input, output}.

**Frames.** Payloads arrive as {address, sha256} references: frame['read_reference'](reference) opens one.

**Code first (standard, setting `code_first`).** After the last code write nothing is dispatched until the final judgment, and a position passed by rule is recorded as accepted with `by_rule`. Passed by rule: every test, plan, code, wire and integration gate; `megistus.up`, `down`, `trace_wire`, `root`; `reaper.inquire`; each feature's own `run_suite`; job admissions. The final root gate runs once, before the examiner, with `report` and `judge_from`, and a failure sets it aside with no repair rounds. Frames a script can do carry `mechanical`: spend no worker on them. Addresses and `Legis.json` are unchanged, so a session started on the judged order resumes: accepted steps stay, and notes from a held gate become `advisories`.

**Contracts.** For a specification with `### Shared types` and `### Typed ports` tables, run Legis `contracts_gen.py SPEC OUTDIR` before the first code dispatch and put `OUTDIR` on every feature's source path, so no feature writes its own copy. No step does this for you. A plan feature may also name a `workspace` folder, laid beside `source` and `tests` for files the tests read from above them.

**The central report.** The ROOT `horus.run_suite` frame carries `report: true`, `suites` (frozen tests by feature) and `advisories`, with `script` naming Legis `report.py`. Write its plan from your layout: each feature and `ROOT` with its `tests` folder, `source` folders (upstream first, its own last), `modules`, `after`, `spec` (its slice file) and `keys`; the crossings as `edges`. Pass the frame's `canary_box` as `--canary-box`. Run it with `--propose` (one worker per red, returns patches) and `--correct` (a second author, returns a corrected test). Reply with `report` naming a stored record of `report.json`, plus `actor`. Any row not green holds the lane; run it again with `resume`. It also runs by hand at any time. Wiring reds are reported and not healed. Run it with `--freeze` once the tests are written: it records their hashes. The report raises a Canary for every red, missing test and changed frozen test file (hash key, who, step; name other editors in `edits`), writes them to `canary.sqlite`, and the session keeps them in `canaries`.

**Canaries.** Horus lays a marker in every product file a code position names, and records each as a node in `SESSION/ast`. Marked lines and spans (`~f:`) belong to the rails: a writer leaves them, and they are laid again after it replies. The report's `Canary flow` section reads them.

**Failed gate (judged order, the final gate and Healing).** A gate (test, integration, plan, code, wire, root, repair, reader, join) with any judgment not PASS is never accepted and never waits for a decision. Horus stores the judgments and notes, dispatches `megistus.gate_repair` to a worker other than the judge (frame `gate_failure` holds the judgments and notes by reference; `repair_only` is its instruction), then a fresh gate. Judgments that already passed are listed in `carried`; the fresh gate may answer `UNAFFECTED` for one the repair does not bear on. A repair by the judge, or one that changes nothing new, is dropped. After 3 repairs (`gate_repair_limit`) Ada sees the case, the lane is set aside with its open notes and the others continue. A resume looks at a set-aside gate once more as it stands. A gate or repair reply may carry `spec_gaps: [{judgment, note}]`; those are kept in the session for the owner and not repaired.

**Gates are read-only.** A gate judges and never corrects what it judges; a correction is a separate step by another worker. Every gate frame carries `read_only`; pass that line to the worker. Horus hashes the recorded files a gate judges before and after it, with no host option (the final gate hashes them all). A changed byte, or a file that no longer matches what its writer left, fails the gate whatever it answered, and `megistus.gate_repair` goes to another worker with the file and the step that owns it. An optional `snapshot(frame)` adds files that no step recorded.

**Tombstones.** A defect that was shown and then fixed keeps a sentinel, written only by Legis `tombstone.py` (Canary's records). Give the report's plan `"tombstones": DIR`, a folder in the run's own state, never among the product's committed files; without it they sit under the report's `--out` folder. Records last only as long as that folder, so give a later run of the same product the same one. `report.py` challenges every case before and after healing and opens a case for each red before its first patch. A repair run by hand on `horus.flash` passes `--before "python3 -B tombstone.py born PLAN.json FEATURE TEST --home DIR"` to `spot_heal.py`. A recurred, collided, blocked or unverified case makes the report not green; reply as for any red and never edit the folder by hand. Only the owner runs `tombstone.py retire`.

**The record (AST).** Every step that settles or fails a gate writes one node into the Legis store in `SESSION/ast`: operator, step, recipient, input and output `key@revision`, and the nodes it came from. `CanaryBox.json` holds the node references under `ast`. Writers (`testgen`, `root_integration_testgen`, `lower_code`) reply `files` with the absolute path of every file written; wiring, gate repair and Flash Healing reply `files` too, which may be empty. Frames that need it carry `report_files`. A step whose output cannot be hashed does not settle. Heals and test corrections made by `report.py` are nodes as well. `scripts/walk.py SESSION HASH` walks any output back to the specification and names the step of a missing node.

**Older sessions.** Before `resume`, `gate_failed(address, notes)` gives a held gate the notes from your stored reply so it goes straight to repair, and `gate_void(address, why)` withdraws a pass whose judge edited. Neither can pass a gate.

**Ariadne, when a run stops.** Pass `auditor(packet) -> reply` (a read-only Haiku worker given the packet and nothing else) and Horus calls her itself for each distinct stall; `decide(lane, repair, why)` carries the owner's answer. Call Legis `audit.py` on a stall, on a red still failing after spot heal, on a voided or edited gate or frozen test, or when the owner asks what happened. An ordinary red goes straight to spot heal and a green run makes no call. It collects the witnesses, settles what code can, and asks at most one worker (Haiku, read only) through `--ask` or `--packet` and `--reply`; give that worker the packet and nothing else. Pass `--heartbeat` with each open ticket's last progress time, or State stays Open. Hand the record to `audit_ruling`: Horus refuses a repair of that card while a decisive field is Open. Ariadne repairs nothing.

**Nothing stops silently.** Each held lane is noted when it is held, and the final error names every unfinished lane with its reason or what it waits for.

**Slices.** Before dispatch, run Legis `slices.py admit SPEC STORE NAMESPACE` with `SUPERGIT` naming Supergit's `hashing.py`. A specification whose rule ids carry a prefix (`XX-R01`) also needs `--cite OTHER.md`, the file its bare `R05` or `P14` citations name; only the cited entries are sent. It exits 1 on a gap (a missing rule, type, port, rubric or epoch row, an unresolved citation or prerequisite, or an epoch no rule reaches); dispatch nothing until the specification is fixed. Give the folder to the run as `slices` (`--slices` on the Chiron command line). Each frame then carries `slice` (`key@revision` references and the file holding just those pieces) and `doctrine` references, and `procedure` names a file cut to that operator. Hand the worker those files and never the specification. After a specification edit, admit into a new folder and resume with it: only lanes whose pieces changed run again.

**Scripts.** A frame whose step has a script carries `script` (`key` and `path`); run that file and write none of your own. Legis `scripts/README.md` lists them all. For Flash Healing run `spot_heal.py` with `--propose` set to one worker call that returns `{"patches": [...]}`, then return the accepted revision; exit 2 means the node is set aside and exit 3 that no node could be named.

**No other enumeration.** Every other step's frame carries `no_enumeration`; pass that line to the worker. This line overrides any pinned procedure that would call Hecate. Nothing checks that a worker obeyed.

**Enumeration.** hecate.enumerate gets one entry and nothing else: frame['entry'], case_limit and case_bytes. Give that worker only that feature's specification slice. Its value is the name of a record holding a tree: {title, children: [...]} down to leaves {title, spec}, where spec names the specification line; {title, cut: true} marks a branch the worker did not finish. Horus keeps at most case_limit (40) leaves and case_bytes (8,000) bytes, marks what it drops as cut, and does not ask again. A leaf without a spec line holds the feature. Testgen receives a reference to the kept tree.

**Reaper.** Outside a repair, reaper.inquire replies findings [{id, owner}], or an empty list with no_material_defect true.

**Standing rules.** A host may give `Run` rule files as `standing_rules` (files with path and sha256, default, operators). Each step's frame then names a file in `standing_rules` holding that operator's rules, and `standing_rules_keys`; the keys are inputs of the step's node. This is separate from `doctrine`, the Patron's own procedure slices.

## Panoptic observation

Apply the [Panoptic binding](panoptic.md) at the existing execute position when commissioned. Freeze the duty plan before dispatch. Keep the observer outside worker control. A required missing binding holds that position. Retain independent examiner and recipient checks. Observation adds no scheduling position or waiver of the existing job barriers.

## Archimedes in TestGen

This contract applies to both code-first and judged runs. Hecate still enumerates once per entry. Horus loads the [Archimedes core](https://github.com/andyfunke/archimedes/blob/f93c20009e78e2adc157d9d31f9cc9bd6f954840/archimedes.py) from `scripts/archimedes.py` and the pinned [Panoptic observer](panoptic.md). Ship both beside the bridge. No second enumeration or model call occurs.

1. At `megistus.testgen` and `megistus.root_integration_testgen`, read `frame.archimedes.cases`. Each key identifies a retained occurrence by scope, tree digest and path. Its value contains scope, path, JSON-encoded spec reference and title. Preserve cuts as explicit residuals. Treat equal titles as separate obligations. The joint tuple is a structural coverage requirement. Megistus must still challenge semantic adequacy, expected observations and the parent join in both directions.
2. Write a discriminating test for each occurrence. Set each witness entry's `case` to its exact key alongside the usual right and wrong answers. Multiple tests can cover the same key. The integration writer adds its own tests for the root obligations. Keep earlier root tests and witnesses.
3. At each `horus.born` pass **copy frame.born.cases into the feature JSON as cases**. Use the pinned runner as above. An omitted case yields an unwritten rejection. Missing or inconsistent evidence holds the scope. Never invent a passing mark.
4. Horus checks the current report against the declared tests, witnesses and roster. Archimedes reconstructs each test's occurrence from the validated mark and witness. Panoptic observes one local verification per retained leaf. Freeze requires all those checks to return and pass. The latest proof reference is in `CanaryBox.json → born → scope → archimedes`. Read it through Run.read. Compare its tree digest, cuts, test bindings, report digest, events and verdict at reuse. These observations concern the local evidence check only. Product execution and independent recipient evidence remain separate.
5. For an older workspace with frozen marks lacking these bindings, requalify TestGen under the new contract before reuse. Preserve the old evidence. Pin changes require updating the byte checks in the bridge and the Chiron source register together.

### Bidirectional checks

From the promise, remove a leaf or swap an equal title and demand a rejection. From the observed mark, recover the exact occurrence and report. Vary unrelated file locations lawfully. Check both feature and integration writers, including the second root Born pass. Revoke the proof if the source tree, witness, script, mark or test changes. Passing all retained leaves leaves every cut outside the coverage claim.

### Finite oracle reduction before writing

For a repeatable finite commission, supply a trusted `manifest.testgen_reduction` object keyed by `ROOT` or `card:NAME`. Obtain the source and case keys from the frozen inventory of the same authority. The host supplies the independently derived oracle before the run. No oracle table goes to Hecate. A scope without a contract keeps the full ordinary inventory. The following abbreviated shape assumes one retained leaf.

```json
{
  "ROOT": {
    "authority": "same-as-manifest-authority",
    "source": "sha256-of-capped-case-tree",
    "rows": [
      {"case":"leaf-id","input":"00","signature":"denied","expected":false},
      {"case":"leaf-id","input":"01","signature":"denied","expected":false}
    ]
  }
}
```

Hecate enumerates once. After capping, Archimedes checks each declared input exactly once per leaf, groups only inside that occurrence and rejects a proposed signature if any typed expected answer differs. It reconstructs the entire declared table from the representatives and member IDs before releasing the plan. The host stores its digest at `case_lists[scope].plan`. A changed contract invalidates session identity. A changed tree requires a new contract.

Both TestGen writers consume `frame.archimedes.reduction.classes`. Construct each oracle once per class. Exercise every member and retain all separate histories, controls, witnesses and writer obligations. Put the plan's `sha256` in each witness entry's `plan` and the covered IDs in its `inputs` array. The Born feature file keeps the original case roster. Each required writer must cover every input in every leaf before Panoptic can admit the proof. For large domains respect the ordinary frame budget. Repartition or run without compression if the frame is too large.

Triple Hecate reduction applies to the oracle representation. R1 preserves every independently falsifiable duty. R2 shares identical expected answers under the same signature. R3 is unnecessary for this bounded cost objective. Strict improvement means fewer stored oracle classes than input rows. Equal counts describe an identity plan. The count excludes membership data, oracle derivation, validation and runtime work. The host checks witness declarations and Born marks. Independently trace calls to prove actual input coverage. The finite table cannot license skipping a raw input or transferring a verdict across histories.

## Mandatory release

Horus runs the pinned false-battery adapter before every delivery send, including
a retry after a refused send. Only the host starts this check. Keep the release
session, runner and evidence store outside worker control. Set
`FALSE_BATTERY_HOME` to a trusted checkout after running `python3 battery.py`
to stage its offline fixture. Otherwise the adapter fetches the pinned runner and
fixture inputs from GitHub. Budget time for a complete run per delivery.

The isolated regression suite uses the frozen pre-gate fixtures to prevent
recursive delivery. Separately the host reconstructs this run's Born proofs for
each card and ROOT, checks both root writer roles and compares the subject before
and after the suite. Its reference binds authority, execution, attempt ticket,
revision, inputs, declared files, frozen suites, report and accepted steps.
Inspect `CanaryBox.json` → `false_battery` by ticket. Resolve the reference
through the session store to read the 47 checks and 15 falsifiers.
The recipient must use the exact qualified snapshot. Keep it immutable through
the external effect. The gate cannot see undeclared files or undo a send.
A hold saves a local continuation. No partial shipment is authorized.
