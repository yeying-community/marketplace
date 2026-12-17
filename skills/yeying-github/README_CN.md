# 夜莺 GitHub 交付

[English](README.md)

`yeying-github` 将个人 Fork 的已提交改动推送到 `origin/main`，并向社区 `upstream/main` 创建或更新一个 Pull Request。它负责发布和 PR 管理，不会合并 PR。

## 开始前

- 在 Agent 中安装并启用此 Skill；支持 Codex、Claude 等兼容 `SKILL.md` 的客户端。
- 仓库配置 `origin`（个人 Fork）和 `upstream`（社区仓库）两个 GitHub remote，当前分支为 `main`。
- 先提交本次要发布的变更，并确认没有混入无关提交。

### 配置

默认配置文件：`~/.yeying/skills/github/config.toml`

```toml
[github]
mode = "api"
fork_token = "<发布到个人 Fork 的 PAT>"
pull_request_token = "<读取仓库并管理 PR 的 PAT>"
```

对于公开仓库的常见跨 Fork 流程，同一个具有 `public_repo` 权限的 Classic PAT 可以填写在两个字段中。私有仓库、Fine-grained PAT 或 GitHub App 的配置见[认证与高级配置](references/configuration.md)。

保护配置文件：

```bash
mkdir -p ~/.yeying/skills/github
chmod 700 ~/.yeying/skills/github
chmod 600 ~/.yeying/skills/github/config.toml
```

## 发布

将命令中的 /path/to/yeying-github 替换为 Skill 安装目录（例如 ~/.codex/skills/yeying-github），然后在目标仓库根目录先预览：

```bash
python3 /path/to/yeying-github/scripts/github_delivery.py \
  --title "docs(scope): describe the change" \
  --dry-run
```

确认远端、提交范围和 PR 目标正确后，去掉 `--dry-run` 执行发布：

```bash
python3 /path/to/yeying-github/scripts/github_delivery.py \
  --title "docs(scope): describe the change"
```

默认使用 GitHub API；Git 推送可用时，也可通过 `--mode git` 选择仓库已有的 Git/gh 脚本。传输选择和配置优先级见[配置说明](references/configuration.md)。

## 结果

Skill 会把提交发布到个人 `origin/main`，检查社区仓库是否已有对应 PR，然后创建或复用 PR，并返回链接。提交哈希可能因 API 发布而变化；Skill 会核对最终文件树。它不会强推、合并 PR 或更改仓库权限。

遇到访问权限问题，尤其是私有 Fork 首次交付时，先按[私有仓库访问检查](references/configuration.md#pat-权限)诊断。
