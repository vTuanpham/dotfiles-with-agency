---
name: model-selection
description: Recommend or compare models, harnesses and reasoning effort for a specific job, including worker selection, switching sessions and quota tradeoffs.
---

# Model selection

Start with the actual work, verification and stakes. If the user or project
already chose a route, check that exact route with `--backend NAME --choice ID`
and the requested `--effort LEVEL`. Investigate missing IDs in the selected
native session. Preserve the provider, variant, effort and billing route. Report
any unresolved mismatch without substituting another model.

## Get a shortlist

```sh
model-guide suggest --task "Reproduce lost concurrent writes, patch the database and add a regression test"
```

- Check the inferred focus. Use `--domain` to correct it, repeating it in
  priority order for mixed work. Use `--query` only for a name lookup or a
  focused follow-up. It narrows the candidate pool.
- Supply known restrictions on the first call. Use `--backend` for one harness
  or `--context PATH|-` for ephemeral JSON. For example, pipe
  `{"allowed_backends":["codex","claude"]}` to `--context -`.
  `allowed_backends` closes the list. `allowed_routes` restricts only the
  backends it names. `allowed_efforts` intersects their native controls.
  `suggest --help` describes exact IDs and optional session, account and task
  fields. Weigh prose constraints yourself.
- For automation, read `.recommendations` from `--json`. Keep the same task
  and restrictions for follow-ups. Use `--compare` for other access pools and
  `--choice ID` for one candidate's supported settings and measurements.

## Decide

**Best fit** leads on the displayed benchmark. **Efficient** minimizes published
cost and **Fastest** minimizes measured task time among settings at or above
median quality in that comparison. One setting can cover several roles.
Missing roles mean insufficient comparable evidence. A single measured option,
stale source or different harness weakens the case for switching.

Check native worker controls, tools, modalities, privacy, active account and
reset windows. Use a bundled ID as printed, without a separate effort flag.
Verify any unknown effort before setting it. Profile quota can
be shared or unbound. Benchmark costs cannot predict subscription consumption.
Use `model-guide policy --backend NAME` if plan conditions could change the
decision. Honor user preferences and weigh verification, retries, urgency,
competing work and the context lost by switching.

Return one available harness, exact model ID and supported effort, or stay in
the current session. Give the decisive tradeoff in one sentence. Mention an
alternative or check only when uncertainty matters. A recommendation grants
no authority to spend, switch accounts or delegate.

Use cached evidence normally. Inspect `model-guide benchmarks` or
`model-guide read models` for measurement scope and research material gaps.
Read `model-guide read sources` and `model-guide read maintenance` before
changing adapters or applying reference updates. Choosing a model requires
no proposal approval.
