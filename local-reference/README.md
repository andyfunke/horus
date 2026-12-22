# Optional local Horus reference controller

The agent-operated Horus skill lives in [skills/horus/SKILL.md](../skills/horus/SKILL.md). This separate Python implementation is one optional local execution mechanism. It shares the actor skill's pinned authority registers.

To use this mechanism explicitly, materialize exact dependencies with `python -B local-reference/bootstrap.py` or set HORUS_SKILL_ROOT to the verified package directory. Then invoke `python -B local-reference/horus.py <approved-spec> <fresh-run-directory> --worker <executable> --examiner <executable> --workers <capacity> --allowance <approved-invocations> --isolation-config <approved-isolation.json>`. The explicit `--frontier-codex` mode uses a signed-in local ChatGPT CLI. Native direct execution requires explicit direct consent, or use an admitted pinned Docker image. Resume on the exact same authority, adapter and continuation with `--resume`.

Run the synthetic controls from local-reference/tests under the selected verified source dependencies. These exercise the local mechanisms; a real product shipment requires independent live qualification.
