# YeYing GitHub Delivery

[简体中文](README_CN.md)

`yeying-github` publishes committed changes from a personal fork to `origin/main`, then creates or updates a pull request into community `upstream/main`. It handles publishing and PR management; it does not merge PRs.

## Before you start

- Install and enable this Skill in an Agent that supports `SKILL.md`, such as Codex or Claude.
- Configure two GitHub remotes: `origin` for your fork and `upstream` for the community repository. Work from the `main` branch.
- Commit the changes you intend to publish and check that the commit range contains no unrelated work.

### Configuration

Default file: `~/.yeying/skills/github/config.toml`

```toml
[github]
mode = "api"
fork_token = "<PAT that publishes to your fork>"
pull_request_token = "<PAT that reads repositories and manages PRs>"
```

For a typical public cross-fork workflow, one Classic PAT with `public_repo` scope can be used in both fields. For private repositories, fine-grained PATs, or GitHub Apps, see [authentication and advanced configuration](references/configuration.md).

Protect the configuration file:

```bash
mkdir -p ~/.yeying/skills/github
chmod 700 ~/.yeying/skills/github
chmod 600 ~/.yeying/skills/github/config.toml
```

## Publish

Replace /path/to/yeying-github in the commands with the Skill installation directory (for example, ~/.codex/skills/yeying-github), then preview from the target repository root:

```bash
python3 /path/to/yeying-github/scripts/github_delivery.py \
  --title "docs(scope): describe the change" \
  --dry-run
```

After confirming the remote, commit range, and PR target, publish by removing `--dry-run`:

```bash
python3 /path/to/yeying-github/scripts/github_delivery.py \
  --title "docs(scope): describe the change"
```

GitHub API is the default transport. When Git push is available, use `--mode git` to select the repository's existing Git/gh scripts. See [configuration](references/configuration.md) for transport and configuration precedence.

## Result

The Skill publishes commits to personal `origin/main`, checks for an existing PR into the community repository, then creates or reuses one and returns its URL. API delivery may change commit hashes; the Skill verifies the final file tree. It does not force-push, merge PRs, or change repository permissions.

For access errors, especially on a first delivery from a private fork, follow the [private repository access check](references/configuration.md#pat-%E6%9D%83%E9%99%90).
