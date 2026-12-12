# Documentation

The [main README](../README.md) has the headline results. This page indexes the engineering docs by purpose.

## Product

| Doc | What it covers |
|---|---|
| [Atlas plan](../atlas/docs/PLAN.md) | Durable site maps and one-shot Playwright scripts from a map. |
| [Compass spec](../atlas/docs/COMPASS_SPEC.md) | The multi-site planner: reuse-or-map decisions, steps and receipts. |
| [Compass results](../atlas/docs/COMPASS_RESULTS.md) | Compass results on the development set. |
| [Compass MCP](../atlas/docs/COMPASS_MCP.md) | Running Compass as an MCP server. |
| [Launch plan](../plan/LAUNCH.md) and [decisions](../plan/DECISIONS.md) | What ships next and the tunable limits behind it. |

## Measurement and grading

| Doc | What it covers |
|---|---|
| [Test results](TEST_RESULTS.md) | The current scoreboard. |
| [Grader](GRADER.md) | The frozen post-run grader and its pin. |
| [Fairness](FAIRNESS.md) | How every arm gets the same tasks, models and rules. |
| [Measurement](MEASUREMENT.md) | How probes are timed and costed. |
| [Failure taxonomy](FAILURE_TAXONOMY.md) and [failure bundles](FAILURE_BUNDLES.md) | How each failure is classified: ours, the site's, or a proper refusal. |
| [Verifier false-reject audit](VERIFIER_FALSE_REJECT_AUDIT.md) | How often the answer checker rejects a correct answer. |
| [heldout3 plan](HELDOUT3_PLAN.md) | The pre-registered held-out test plan. |

## Research and earlier designs

| Doc | What it covers |
|---|---|
| [Architecture research](ARCHITECTURE_RESEARCH.md) | Browser-agent architectures compared. |
| [Browser-Use review](BROWSER_USE_REVIEW.md) | What we took from browser-use 1.0. |
| [Cascade arm](CASCADE.md) | The earlier script-then-browser cascade. |
| [Grounded segments](GROUNDED_SEGMENTS.md), [plan](GROUNDED_SEGMENTS_PLAN.md), [review](GROUNDED_SEGMENTS_REVIEW.md) | An opt-in prototype for script segments. |
| [Desktop arm](DESKTOP_ARM.md) | The desktop computer-use arm. |
| [Codegen review](../atlas/docs/CODEGEN_REVIEW.md) | Whether a Playwright script can always be generated from a map. |

## History and logs

| Doc | What it covers |
|---|---|
| [Project history](HISTORY.md) | How the project got here, including the move from Cursor Origin. |
| [Atlas log](../atlas/LOG.md) | The running build log. |
| [PR disposition](PR_DISPOSITION.md) and [PR integration, 16 Nov](PR_INTEGRATION_20261116/README.md) | What happened to each older pull request. |
| Task-set verifications: [dev3](DEV3_VERIFY.md), [extdev](EXTDEV_VERIFY.md), [val3](VAL3_VERIFY.md), [heldout2](HELDOUT2_VERIFY.md), [heldout3a](HELDOUT3A_VERIFY.md), [3b](HELDOUT3B_VERIFY.md), [3c](HELDOUT3C_VERIFY.md), [3d](HELDOUT3D_VERIFY.md) | Checks that each task set's answers match the live public pages. |
| [`results/`](results) | Raw results from earlier runs, one folder per run. |
