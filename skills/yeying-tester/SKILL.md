---
name: yeying-tester
description: Analyze YeYing Tester quality, E2E failures, coverage and stability, and run bounded maintenance investigations with isolated source changes, verification and yeying-github PR delivery. Use for release evidence, failed batches, real-user case reviews, or a scheduler-compatible Tester maintenance invocation.
---

Use the bundled `scripts/tester.py` with the Tester origin and read-only token in `~/.config/yeying/tester.json`. A wallet-authenticated Tester administrator issues the expiring read-only token from **Skill 分析 Token**. Refer to [configuration](README_CN.md) when credentials or the server release need setup. Keep tokens out of analysis output.

| Request | Command |
| --- | --- |
| Overall release quality and project status | `python3 scripts/tester.py overview` |
| Project case catalog and current configuration | `python3 scripts/tester.py project <project>` |
| Recent project and attributable full-suite runs | `python3 scripts/tester.py runs <project> --limit 10` |
| Batch configuration, outcomes, and attempts | `python3 scripts/tester.py run <project> <scope> <run>` |
| Sanitized failure assertions and stack traces | `python3 scripts/tester.py failures <project> <scope> <run>` |
| Historical stability by run mode and evidence type | `python3 scripts/tester.py stability <project> --limit 30` |

Use paths relative to this skill directory. Copy `scope` and `run` from the run list. Use `--case-id` on `run` or `stability` to focus on a documented case. Follow `next_cursor` with `--before` when the requested sample spans pages. See [analysis guidance](references/analysis.md) for interpreting the evidence and [E2E case standard](references/e2e-case-standard.md) when designing or reviewing cases.

Connect findings to a project, case ID or spec location, run ID, mode, and available commits. Cite links to the reports when present. Keep missing evidence visible. Classify an unexpected result as a candidate product regression, test defect, environment/dependency problem, or unresolved, and explain the evidence for the classification. The token supports the analysis API's read operations. Report links open in a Tester browser session.

## Bounded maintenance

For a headless or scheduler-compatible invocation, read [maintenance operations](references/maintenance.md). `python3 scripts/maintenance.py --config <private-json> run` executes one bounded cycle and exits. It does not install or enable a scheduler. `--collect-only` captures evidence without invoking a model. `verify-project <project>` runs the configured E2E gate on current community main without model or delivery. `doctor` checks prerequisites and `status` reads the latest receipt.

The controller keeps analysis, repository edits, configured verification and GitHub publication separate. The default mode is analysis. Repair mode uses independent clones and Linux bubblewrap. Existing checkouts, deployments, host configuration and middleware stay untouched. `repositories` describes the complete product dependency closure, while `writable_repositories` limits where the model may edit. Preserve the user's authorization scope when configuring repair and delivery. A read-only Tester token grants no run-trigger, code-write or GitHub permissions.

Review the newest attributable batch before older failures. Treat a failed full-suite preflight as one shared blocker. Review coverage even when no case failed, and keep documented, implemented, observed and genuinely end-to-end evidence distinct. Use real local product services and the actual browser or extension lifecycle for core user journeys. Missing evidence and blocked dependencies remain explicit outcomes.

Only the deterministic controller commits and invokes `yeying-github`. Automatic delivery requires configured verification with a fresh passing E2E result for the affected project. The model cannot merge, deploy, rewrite Git history, alter schedulers or send notifications. PRs remain reviewable by maintainers. See [upstream methods](references/upstream-methods.md) for the open-source approaches adapted to this workflow.
