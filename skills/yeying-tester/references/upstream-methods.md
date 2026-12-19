# Open-source methods used by Tester maintenance

Reviewed on 2026-12-19. These references inform the maintenance workflow. No third-party skill is automatically installed or executed, and no implementation or license text is copied into this package.

| Source | Pinned reference | Adaptation |
| --- | --- | --- |
| Superpowers systematic debugging, MIT | [root-cause investigation](https://github.com/obra/superpowers/blob/522986dabe61efd8bee711a6ffe30df679cf6195/skills/systematic-debugging/SKILL.md) | Compare failures with working evidence, form a supported hypothesis, separate product, test and dependency causes before editing |
| Superpowers test-driven development, MIT | [regression before correction](https://github.com/obra/superpowers/blob/5bf4e78011075bcfc0dc295f0724994cd123ee71/skills/test-driven-development/SKILL.md) | Prefer a minimal regression that demonstrates the original behavior, then apply the smallest justified fix |
| Superpowers verification before completion, MIT | [fresh verification evidence](https://github.com/obra/superpowers/blob/3be5aad3dd2400ef23b15680969f4bcd3b6d7b8b/skills/verification-before-completion/SKILL.md) | Controller-owned commands and recorded exit codes are required before publication |
| mini-swe-agent, MIT | [small agent and replaceable execution environments](https://github.com/SWE-agent/mini-swe-agent/blob/93ab96c5f74af33da6b23cdd94e127ddc87dea13/README.md) | Keep collection and delivery deterministic, reuse Codex for reasoning and editing, and isolate subprocess execution with bubblewrap |
| Playwright, Apache-2.0 | [best practices](https://github.com/microsoft/playwright/blob/fe5a1c6eb42418ab81cb9f1b9b594daefe0f9f3f/docs/src/best-practices-js.md) | Exercise user-visible behavior, isolate data and browser state, prefer role-based locators and web-first assertions |

Tester applies its own real-service E2E standard to community product boundaries. Playwright's examples of mocking unrelated external dependencies do not authorize replacing the core product service, database writes, SMTP delivery or wallet popup lifecycle in a claimed E2E case. Mock-based component and fault-injection tests remain useful when their limited evidence boundary is labeled.

The current implementation records the agent's regression evidence and independently runs configured verification. It does not mechanically prove that every new assertion would fail against every historical defective revision. A maintainer should review that claim and the preserved evidence in the PR.
