# Quality gates

The Developer workflow combines established open-source engineering practices with YeYing's Project, Tester, and GitHub contracts. Each gate produces evidence that another person can inspect.

## Gate table

| Gate | Required evidence | Stop condition |
| --- | --- | --- |
| Task identity | Project task, project ID, repository, task revision, owner, current discussion | Any binding or revision mismatch |
| Analysis | Understanding, scope, non-goals, constraints, evidence, risks, unanswered questions | Missing evidence or unresolved high-risk decision |
| Solution | Compared options, recommendation, acceptance criteria, test plan, docs and rollback impact | No feasible option, uncovered criterion, or approval absent |
| Solution decision | Current Project solution gate, reviewer, decision time and published solution identifier | Local approval only, task drift, changed decision or failed Project read |
| Design PRs | Published Project evidence per repository, merged docs-only changes, current final head, declared checks and applicable review | Missing repository, incomplete file list, mixed change, stale head, failed or missing check |
| Implementation | Changed paths, decisions, regression coverage, no unrelated files | Scope drift, dirty unrelated work, or approval changed |
| Documentation | `docs` and `books/yeying` closeout with paths and cross-project impact | Closeout missing before verification |
| Verification | Fresh commands, environment, exit codes, criterion coverage, test report links | Failure, skip, block, flake, stale artifact, or untrusted environment |
| Delivery | Preflight evidence, reviewed diff, commit SHA, PR URL, CI and review state | Dirty range, stale base, unrelated commit, or delivery error |
| Audit | Execution archive manifest, hashes, completeness and lifecycle link | Missing or unpublished archive |
| Completion | Project acceptance and required evidence | PR still blocked, required review absent, or completion decision absent |

Use the exact `flow-item-id` values returned by a fresh Project task read for status updates. A local lifecycle stage is not a Project workflow transition. For automation-managed tasks, use the current server execution protocol and permissions.

## Design quality

A solution must state what is observable from a user, API, operator, or stored-data boundary. Avoid acceptance criteria such as “code is improved” or “the command succeeds”. Include compatibility, migration, security, operational, and rollback effects when the change touches them.

Compare at least two feasible options. The comparison should explain behavior, complexity, failure modes, maintenance cost, and testability. Record why the rejected option was not chosen. A changed requirement or material design decision invalidates the old approval and requires a new solution record.

Use `developer_quality.py design --file <bundle.json>` to check a bundle containing `design_scope` from the solution and a `design_pull_requests` array of collected records. This checks structure and coverage only. The result has `online_verified=false`. The Project lifecycle always rereads both services before permitting work.

## Implementation quality

Use test-driven development where a regression can be isolated. The regression should fail against the original defect or a controlled fixture and pass after the correction. Keep tests deterministic, isolated, and free of production credentials. Avoid weakening assertions, deleting tests, adding broad retries, fixed sleeps, or silencing failures to make a run pass.

Use systematic debugging for failures. Compare the failing evidence with a known good run, form a hypothesis, identify an alternative explanation, and run the smallest read-only check that distinguishes them. Do not change code only to make a single assertion green.

## Verification quality

Fresh evidence means it was generated after the final source changes in the reviewed checkout. Capture the product commit, Tester commit when used, environment, command, suite, case IDs, start and finish times, exit code, report path, and cleanup result. Run verification against committed source and record the complete tested SHA for each repository. A delivered SHA must match its verification SHA.

A unit or integration test cannot be labeled E2E. A stale full-suite result cannot prove the current PR. A skipped case, blocked dependency, flaky result, or cleanup failure remains visible and prevents a passing verification record unless the approved acceptance criteria explicitly mark that check as not applicable with a reason.

## Delivery quality

Inspect the full `upstream/main...HEAD` comparison. Check generated files, dependency changes, migrations, secret-shaped values, compatibility, logs, permissions, test coverage, and documentation. Use `yeying-github` for publication so the fork and upstream routing, tree equality, and PR identity are verified. The PR body should summarize the problem, solution, tests, risks, and remaining work without copying raw execution logs.

## Sources and attribution

The following open-source methods were reviewed for this workflow. No source code or private prompt is copied.

The bundled JSON helper validates evidence shape, criterion mapping, result consistency, and commit/PR fields. It does not execute tests or authenticate that user-supplied commands, timestamps, report paths, or SHAs are true. The Developer must run the recorded commands in the named checkout and inspect their actual reports before recording verification. The checker output is a consistency check, not a passing test result.

| Method | License and reference | Adaptation |
| --- | --- | --- |
| Superpowers systematic debugging | MIT, [systematic debugging](https://github.com/obra/superpowers/blob/522986dabe61efd8bee711a6ffe30df679cf6195/skills/systematic-debugging/SKILL.md) | Compare working and failing evidence, state hypotheses, and distinguish causes before editing |
| Superpowers test-driven development | MIT, [test-driven development](https://github.com/obra/superpowers/blob/5bf4e78011075bcfc0dc295f0724994cd123ee71/skills/test-driven-development/SKILL.md) | Prefer a minimal regression before the correction |
| Superpowers verification before completion | MIT, [verification before completion](https://github.com/obra/superpowers/blob/3be5aad3dd2400ef23b15680969f4bcd3b6d7b8b/skills/verification-before-completion/SKILL.md) | Require fresh controller-owned evidence before delivery |
| mini-swe-agent | MIT, [project repository](https://github.com/SWE-agent/mini-swe-agent) | Keep orchestration deterministic and execution environments replaceable |
| Playwright | Apache-2.0, [best practices](https://github.com/microsoft/playwright/blob/fe5a1c6eb42418ab81cb9f1b9b594daefe0f9f3f/docs/src/best-practices-js.md) | Test observable user behavior with isolated data and web-first assertions |
| YeYing Project and Tester | YeYing community contracts | Bind task revisions, shared E2E cases, audit archives, and PR evidence |
