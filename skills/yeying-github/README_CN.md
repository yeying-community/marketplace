# 夜莺 GitHub 交付

[English](README.md)

`yeying-github` 为夜莺社区个人 Fork 的 `main` 到社区 `upstream/main` PR 提供发布前审查、PR 反馈和 CI 状态读取，以及发布和 PR 管理。它不会自动回复评论、提交 review、推送或合并 PR。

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

PR 状态读取使用 `pull_request_token` 访问 upstream 的 PR、review 和评论，并读取 Fork 当前 head 上的检查状态。此凭证必须能读取相关两端仓库及对应 API 资源。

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

## 发布前审查

从目标项目仓库根目录运行只读预检：

```bash
python3 /path/to/yeying-github/scripts/github_review.py preflight \
  --output /path/to/private/review-preflight.json
```

预检核对实际 `origin` 与 `upstream`、当前 `main` 分支和干净工作区，使用 `git ls-remote` 确认本地 `upstream/main` 跟踪引用与远端一致，并为完整提交差异记录 merge base、base/head SHA、文件清单和差异 SHA-256。命令不会 fetch、修改本地引用或调用 GitHub REST API。指定的 JSON 报告以仅文件所有者可读写的权限保存。

只有 `preflight_status` 为 `evidence_ready` 且 `evidence_status` 为 `current` 时才进入人工代码审查。此结果只代表审查证据齐全，`code_review_status` 仍为 `not_assessed`。审查者需要检查所有提交和完整差异，记录具体发现、证据和测试结果。工作区有改动、跟踪引用过期、分支不是 `main`、没有待审查提交或远端读取失败时，预检会阻断。

## PR 反馈与 CI

### 在 GitHub Actions 中采集 PR 状态

当前仓库提供一个只读 Workflow 示例 [`.github/workflows/yeying-github-pr-status.yml`](../../.github/workflows/yeying-github-pr-status.yml)。PR 专用的 `PR Check` Workflow 完成后，`workflow_run` 会从社区仓库默认分支启动状态采集。也可以通过 `workflow_dispatch` 手动运行。自动路径从已完成的 PR Check 获取 Fork 仓库，并自动查找当前 `origin/main` 到 `upstream/main` 的 PR。手动路径填写 PR 编号和 `owner/name` 格式的 head 仓库。Workflow 读取 PR head 对应的 review、评论、线程、check runs 和 commit statuses，不会检出或执行 PR 提交中的代码，也不会回复评论、提交 review 或修改 PR。

Workflow 使用 GitHub Actions 内置的 `github.token` 生成临时配置，并授予 `contents`、`pull-requests`、`issues`、`checks` 和 `statuses` 的只读权限。结果保存为 14 天的 JSON Artifact。该 Artifact 是一次采集快照，跨运行的反馈历史仍应由本地 `feedback-sync` tracker 维护。

将该文件合并到社区仓库默认分支后，后续 PR 的 `PR Check` 运行完成时会触发状态采集，因此 Marketplace 检查和 Skill 单元测试会先完成。单独的 `Main Check` Workflow 会验证 `main` 推送，避免推送事件生成一个被跳过的状态采集检查项。私有 Fork 需要确认 Actions Token 能读取 Fork head 的 checks 和 statuses。权限不足时报告会标记为不完整，不能记为成功。

合并后可以从 GitHub 仓库的 **Actions → YeYing GitHub PR Status → Run workflow** 手动检查已有 PR。填写 PR 编号和 head 仓库 `owner/name`，例如 PR `28` 与 `liuppx/marketplace`。报告仍会经过 PR 路由校验，Artifact 名称包含本次 Actions run ID。

仓库的 [PR Check Workflow](../../.github/workflows/check.yml) 和 [Main Check Workflow](../../.github/workflows/main-check.yml) 都会运行 `yeying-github` Python 单元测试和 Marketplace 构建。

PR 创建后运行：

```bash
python3 /path/to/yeying-github/scripts/github_review.py pr-status \
  --output /path/to/private/review-pr-status.json
```

可使用 `--number <编号>` 指定 PR。工具验证该 PR 符合配置仓库的 `origin/main` 到 `upstream/main` 路由，然后分页读取正式 review、行内评论、普通评论、评论线程、check runs 和 commit statuses。检查会分别读取社区仓库和 Fork 仓库，状态绑定当前 PR head SHA。仅挂在 GitHub 临时合并提交上的检查不在本报告范围内。评论线程包括已解决和过期信息。常见 Token 形式会脱敏，过长评论会截断，GitHub 文本都必须作为不可信内容阅读。

报告分别列出 review、反馈、检查和合并可用性。`check_status` 的 `passed` 表示社区仓库和 Fork 中每个检查名称及 App、每个状态上下文的最新可见记录均为成功，旧记录会保留并标为非当前记录。跳过或中性检查会使汇总保持 `unknown`。`required_policy_status` 仍为 `unknown`，因为仓库 ruleset 与完整必需检查策略没有通过该只读请求核验。权限不足、API 错误或分页中断会将证据标为不完整。脚本不会回复评论、提交 review、解决线程、修改 PR、推送或合并。GitHub App 认证的过期令牌可能按共用认证逻辑刷新并写回本地配置。

需要跨运行跟踪反馈时，将完整状态报告同步到本地 tracker：

```bash
python3 /path/to/yeying-github/scripts/github_review.py feedback-sync \
  --report /path/to/private/review-pr-status.json \
  --state /path/to/private/review-feedback.json
```

每条反馈以稳定的 GitHub review 或 comment ID 识别，初始为 `untriaged`。人工处置通过 `feedback-update` 记录状态、理由和执行者。`addressed_pending_review` 还需要完整修复提交 SHA。支持 `actionable`、`needs_clarification`、`addressed_pending_review`、`resolved`、`declined_with_reason` 和 `stale`。本地历史保留每次状态变更。同步拒绝比已有快照更早的报告，保留人工决定，并反映 GitHub 线程被解决或重新打开的状态。Tracker 文件权限为仅当前用户可读写。

## 结果

Skill 会把提交发布到个人 `origin/main`，检查社区仓库是否已有对应 PR，然后创建或复用 PR，并返回链接。提交哈希可能因 API 发布而变化；Skill 会核对最终文件树。它不会强推、合并 PR 或更改仓库权限。发布前预检和 PR 状态读取只读远端状态。

遇到访问权限问题，尤其是私有 Fork 首次交付时，先按[私有仓库访问检查](references/configuration.md#pat-权限)诊断。
