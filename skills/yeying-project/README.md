# YeYing Project Collaboration

[简体中文](README_CN.md)

`yeying-project` helps Codex, Claude, and other Agent Skill-compatible tools manage Project work, including analysis, solution approval, verification, PR delivery, and execution archives.

### Install and use

Install `skills/yeying-project/` in your Agent's skill directory, then reload the Agent. Common locations:

- Codex: `~/.codex/skills/yeying-project/`
- Claude Code: `~/.claude/skills/yeying-project/`

Ask the Agent for the task you need, for example:

- “Use yeying-project for Project task 178. Read the task and discussion, prepare a solution and acceptance criteria, and wait for approval before implementation.”
- “Sync the reviewed community documents to the Project file cabinet and verify them by reading them back.”

### Configuration

Default file: `~/.yeying/skills/project/config.toml`

```toml
[project]
url = "https://project.example.com"
access_key = "yyak_..."
secret_key = "<shown once when created>"

[agent]
access_key = "yyak_..." # optional restricted Agent execution token
secret_key = "<shown once when created>"

[tester]
path = "../tester" # optional; relative to the active product project root
```

Configuration priority: command-line `--config` → `YEYING_PROJECT_CONFIG` → the default file. `YEYING_PROJECT_URL`, `YEYING_PROJECT_AK`, and `YEYING_PROJECT_SK` override their corresponding TOML fields. Requires Python 3.9 or later; Python 3.9 and 3.10 also require `tomli`.

Create a regular token in Project under **Settings → Access Tokens** and select a project you belong to. For local Agent claim/report calls, create a separate token with **Agent Execution** and place it under `[agent]`. This token cannot edit tasks, create runs, change workflow state, post comments, or access the file cabinet. Grant File Cabinet access to the regular token only when the workflow needs it. Save both keys in the config file; the Secret Key cannot be viewed again after the creation dialog closes. Protect the file:

```bash
mkdir -p ~/.yeying/skills/project
chmod 700 ~/.yeying/skills/project
chmod 600 ~/.yeying/skills/project/config.toml
```

Run this read-only connection check from the skill directory:

```bash
python3 scripts/project_api.py projects
```

### Boundaries

- Implementation starts only after solution approval is recorded in Project. Mark a task complete only after verification, PR details, and the execution archive are recorded.
- Never put AK/SK in a repository, task comment, or execution archive. Do not claim to have captured hidden prompts or reasoning unavailable from the Agent host.
- Put cross-product E2E cases in the shared `tester` repository. Configure `[tester].path` only when needed.

### Details

- [Skill instructions](SKILL.md)
- [Task lifecycle](references/lifecycle.md)
- [Execution archive and recovery](references/execution-archive.md)
- [File cabinet document sync](references/document-sync.md)
- [API and authentication](references/api.md)
- [Local Agent execution API](references/execution-api.md)
