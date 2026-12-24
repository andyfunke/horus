# Panoptic in Horus

Horus owns the observation boundary. Legis still orders work, Ada consumes continuations, Canary supplies observations and the examiner remains independent. The [recursive proof and falsifiers](https://github.com/andyfunke/panoptic/blob/a5c8c6b0010a323214e2e167421182873df41fd6/PROOF.md) explain which joins require separate witnesses.

## Runtime

Ship `scripts/panoptic.py` beside `scripts/legis_host.py`. The bridge verifies its bytes before loading. The source is [chiron-panoptic 0.1.0](https://github.com/andyfunke/panoptic/blob/a5c8c6b0010a323214e2e167421182873df41fd6/panoptic.py), SHA-256 `5c3df9ede332a80e5b1d3d8ef4f952371cea18765aca0544be4b6660767f47a2`. To upgrade, replace the copy, pin and links together and rerun both suites. This is a bundled Python dependency. It introduces no additional Patron dispatch.

Every stored gate, examiner witness and delivery effect checked by Run.receipt passes through the conjunction of kind, ticket, revision, gate, verdict and actor after digest verification. Preserve existing producer exclusion and independent readback requirements.

## Instrumenting an operator

At admission require a policy for every operator whose commission requires multi-node observation. Construct the binding in trusted host code. Retain all existing operator fields. A minimal adapter has this shape.

~~~python
def policy(ticket, revision):
    plan = {"read": (None, "reader"), "veto": ("read", "examiner")}
    rules = {"premature": ("and", "candidate", ("not", "ready"))}
    initial = {"candidate": False, "ready": False}
    return rules, initial, plan, lambda: journal.verified_events(ticket, revision)

binding["my.operator"]["panoptic"] = policy
~~~

Here journal is supplied by the host. Freeze the plan independently of the worker. The policy runs for execute only. For an uninstrumented operator omit the key. A present but malformed policy holds the call. Bindings are host callables and must be restored when resuming.

The inference adapter calls `outputs, fired = request["panoptic_delta"]({"candidate": True})` for each feature delta, serially. Use the outputs to guide provisional work. Report liveness via the separate activity callback. A heartbeat conveys no predicate truth. Never rely on worker deltas alone to authorize release.

The trusted reader returns a causally ordered iterable. Each item is the literal string `seal`, the string `invalidate` or a dictionary like the following.

~~~python
dict(epoch=ticket, revision=revision, ticket="read", node="reader", action="send")
~~~

Use nonempty string IDs. Send each root before seal. Record start after send. Send children while their parent is active. Finish only after all direct children acknowledge. Include `passed` (bool) and `evidence` (resolved locator) on finish only. End with ack at actual return. Authenticate actors, bind the observed result to this unique invocation, verify all locators and include independent predicate and join decisions. Persist the plan, events, seal and invalidations. On ambiguous retries reconcile existing effects first.

Horus checks this snapshot after usage accounting and ordinary reply validation, before returning the execute result to its caller. A pending or negative snapshot holds the return. Reconcile late evidence before retry. The check cannot undo an effect already performed by a worker. For irreversible emission use a separate protected commit step behind the current certified frontier. Ensure authority and revision are still current at commit. Do not grant workers direct irreversible access.

The integration test uses the live Run.invoke, dispatch and receipt methods with a fixture worker, observer and local storage substitutes. Run `python -m unittest -v test_panoptic_host`. A production transport, externally installed Chiron copies and downstream pins have independent rollout requirements.
