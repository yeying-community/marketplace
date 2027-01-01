# YeYing Developer

[English](README.md)

`yeying-developer` 将 YeYing Project 需求任务推进到设计、实现、测试、Project 更新和 GitHub PR 交付。它负责把已有能力串成一个可恢复的工程流程。

- `yeying-project` 负责任务事实、方案审批、生命周期记录、执行归档和任务状态。
- 产品仓库负责代码、方案文档和产品内部测试。
- `yeying-tester` 负责社区共享的用户流程和端到端测试。
- `yeying-github` 负责提交、Fork 发布、PR 创建或复用以及 PR 状态读取。

这个 Skill 不会创建第二套任务系统，不会在没有 Project 审批时修改代码，也不会合并 PR、部署服务或改变分支保护。

## 适用范围

适用于以下工作

- 从 Project 工作台读取一个明确的开发任务
- 分析需求、范围、约束、风险和依赖
- 形成方案并等待可追溯的负责人审批
- 在批准的产品仓库中实现功能和回归测试
- 在共享 Tester 仓库中维护跨产品用户流程或 E2E 用例
- 运行新鲜的单元、集成、冒烟和 E2E 验证
- 更新 Project 的阶段记录、测试证据、PR 信息和执行归档
- 通过 `yeying-github` 提交 commit 并创建或更新 PR

它不适合只需要代码审查、生产部署、日志巡检或单独维护 Tester 质量报告的工作。这些工作分别使用 `yeying-github`、`yeying-deployer` 和 `yeying-tester`。

## 质量原则

- 需求、方案、审批、实现、文档收口、验证、交付和审计按顺序形成证据。
- 方案中的每条验收标准都必须对应测试计划和验证结果。
- 缺失、失败、跳过、阻塞和不稳定的测试都保留原状态，不能包装成通过。
- 缺陷修复优先先写能复现原问题的回归测试，再做最小修复。
- 失败调查要比较已知正常证据，提出假设和替代解释，再运行能区分原因的检查。
- E2E 用例验证真实可观察的用户结果，不能用单元测试或静态 API 检查冒充。
- 交付前检查完整的 `upstream/main...HEAD` 差异、依赖、权限、敏感信息和文档影响。
- 任务、代码、Tester、PR 和归档必须能够通过任务 ID、commit SHA 和 PR URL 互相追溯。

详细门禁和成熟方法来源见[质量门禁](references/quality-gates.md)。分阶段操作见[开发流程](references/development-workflow.md)。

## 快速流程

以下路径假定产品仓库当前目录已经确定，并且 `yeying-project`、`yeying-tester` 和 `yeying-github` 已安装。

### 读取任务

有任务 ID 时读取完整上下文和最近讨论

```bash
python3 ../yeying-project/scripts/project_api.py task --task-id 123
python3 ../yeying-project/scripts/project_api.py execution-review --task-id 123 --profile project
```

没有任务 ID 时先读取工作台。多个候选任务必须由用户或负责人明确选择。

```bash
python3 ../yeying-project/scripts/project_api.py projects
python3 ../yeying-project/scripts/project_api.py execution-inbox --project-id 8 --filter auto
python3 ../yeying-project/scripts/project_api.py tasks --project-id 8 --page 1 --pagesize 50
```

执行到某个真实工作状态后，使用当前 `task` 返回的精确 `flow-item-id` 更新 Project 工作流。不得猜测 ID，也不能把本地生命周期阶段当成 Project 状态。自动化任务按执行协议更新。

### 绑定任务和执行归档

```bash
python3 ../yeying-project/scripts/project_lifecycle.py bind \
  --project-id 8 --task-id 123 --workdir "$PWD" \
  --source-tool codex --model "$YEYING_AGENT_MODEL"

python3 ../yeying-project/scripts/project_execution_archive.py start \
  --project-id 8 --task-id 123 --source-tool codex \
  --model "$YEYING_AGENT_MODEL" --session-id "$SESSION_ID" \
  --state .project/execution-123.json \
  --output-dir .project/execution-123 \
  --lifecycle-file .project/lifecycle-123.json
```

宿主没有暴露模型或客户端会话 ID 时不要猜测。省略参数并在归档中保留缺失原因。执行归档只保存客户端实际提供的公开事件，不补写隐藏提示、隐藏推理、平台内部轨迹或凭证。

### 分析、方案和审批

先记录 `analysis`，再记录 `solution`。方案至少包含

- 两个可行方案和取舍
- 推荐方案和选择理由
- 带稳定 ID 的验收标准
- 每条验收标准对应的测试计划
- 文档、兼容性、安全、运维和回退影响
- 需要负责人明确决定的事项

用本 Skill 的本地检查器验证方案

```bash
python3 skills/yeying-developer/scripts/developer_quality.py solution --file /tmp/solution.json
python3 ../yeying-project/scripts/project_lifecycle.py record \
  --state .project/lifecycle-123.json --kind solution \
  --file /tmp/solution.json --publish
```

方案使用 [design_scope 示例](references/development-workflow.md) 列出所有受影响仓库。Project 自动关联审核人看到的方案版本。用 `proposal-status` 读取意见，退回后修改方案并填写 `revision_note` 重新评审。`approve` 仅读取人工决定。

### 独立设计文档 PR

每个仓库只提交约定的 `docs/` 设计文档和必要索引。合并后在对应仓库运行 `design-pr`，共用同一个状态文件。所有仓库通过后才能开发、测试。

```bash
lifecycle="$HOME/.codex/skills/yeying-project/scripts/project_lifecycle.py"
state="$PWD/.project/lifecycle-123.json"
python3 "$lifecycle" approve --state "$state"
# 独立设计文档 PR 合并后
python3 "$lifecycle" design-pr --state "$state" --number 42 --publish
python3 "$lifecycle" advance --state "$state" --to implementation
```

多仓库时，每个额外仓库传一次 `--checkout`。恢复、回退、测试前和交付前都要重跑对应阶段的在线检查，详见[生命周期](../yeying-project/references/lifecycle.md)。离线 `developer_quality.py design` 只检查材料格式和仓库覆盖。

### 实现和测试

读取产品仓库的贡献说明、测试入口和既有实现。保持 YeYing 当前的个人 Fork `main` 工作流，不自行创建临时分支。保留用户已有的无关修改，不用未声明的 stash 隐藏冲突。

产品内部测试留在产品仓库。社区用户流程和 E2E 用例放到 Project 配置指向的共享 `tester` 仓库，并按稳定用例 ID、隔离数据、明确清理和可观察断言编写。不要为了方便在产品仓库复制 Tester 用例。

在验证前检查 `docs` 和 `books/yeying`。行为、接口、配置、权限、部署或维护约定发生变化时更新对应文档。即使确认无需更新，也要记录路径、理由和跨项目影响。

### 验证

先在规定的 `main` 上生成最终本地 commit，再在该已提交的准确 checkout 上运行所有必需测试。每个命令保存环境、时间、退出码、报告位置、仓库完整 SHA 和对应验收标准。源码变动后产生新 commit，并重新运行受影响的测试。示例

```bash
python3 skills/yeying-developer/scripts/developer_quality.py verification --file /tmp/verification.json
python3 ../yeying-project/scripts/project_lifecycle.py record \
  --state .project/lifecycle-123.json --kind verification \
  --file /tmp/verification.json --publish
```

`passed=true` 只能用于所有必需命令均执行且成功的情况。失败、跳过、阻塞、不稳定、清理失败或过期报告都不能作为通过证据。

### PR 和 Project 收口

先用 `yeying-github` 做只读 preflight，检查完整差异并运行适用测试。只提交当前任务文件，然后使用 Skill 的 delivery wrapper 发布 PR。不要手工绕过 Fork 和 upstream 路由。

记录每个受影响仓库的仓库名、`main` 分支、完整 commit SHA、PR URL、PR 编号、CI 和审查状态。最后完成归档并关联到 Project。

```bash
python3 skills/yeying-developer/scripts/developer_quality.py pr --file /tmp/pull-request.json
python3 ../yeying-project/scripts/project_lifecycle.py record \
  --state .project/lifecycle-123.json --kind pull_request \
  --file /tmp/pull-request.json --publish

python3 ../yeying-project/scripts/project_execution_archive.py finalize \
  --state .project/execution-123.json --result-file /tmp/result.md \
  --lifecycle-file .project/lifecycle-123.json
python3 ../yeying-project/scripts/project_execution_archive.py publish \
  --state .project/execution-123.json
python3 ../yeying-project/scripts/project_lifecycle.py archive-link \
  --state .project/lifecycle-123.json \
  --manifest .project/execution-123/manifest.json --publish
```

PR 等待评审或 CI 时，Project 记录当前状态、阻塞原因、负责人和下一检查点。只有必需验证、PR 证据、执行归档和人工验收都满足时才进入完成状态。

### 配置

本 Skill 没有独立的凭证或任务配置文件。它复用三个已有配置来源

| 配置 | 用途 | 默认位置 |
| --- | --- | --- |
| Project TOML | Project API、任务讨论、生命周期和执行接口 | `~/.yeying/skills/project/config.toml` |
| GitHub TOML | `yeying-github` 的 Fork 和 PR 认证 | `~/.yeying/skills/github/config.toml` |
| Project 的 `[tester]` | 共享 Tester checkout 路径 | 产品 checkout 同级的 `tester` |

Project 配置支持 `--config`、`YEYING_PROJECT_CONFIG` 和默认路径。GitHub 配置支持 `--config`、`YEYING_GITHUB_CONFIG` 和 Skill 约定的默认路径。Tester 路径优先使用 Project TOML 中的 `[tester].path`，相对路径以产品仓库为基准，未设置时使用产品仓库的同级 `tester`。

Project、GitHub 和 Tester 配置必须保存在仓库外并限制为当前用户读取。不要把 AK、SK、PAT、Cookie、测试密码或私钥放进生命周期文件、测试报告、PR 正文或执行归档。项目状态和归档放在被 Git 忽略的产品仓库 `.project/` 目录中。

运行依赖包括 Python 3.9 或更新版本、Git、产品仓库的既有测试工具，以及需要 E2E 时的共享 Tester 环境。执行器模型和客户端身份由宿主通过 `YEYING_AGENT_*` 环境变量或命令参数提供，不由 Skill 推测。

本地质量检查器只读取 JSON 并输出门禁结果，不访问网络，不修改 Project，不提交 Git，也不创建 PR。

检查器验证证据的结构、验收标准覆盖、退出码一致性以及 PR 和已验证 SHA 是否相同。它不会实际执行测试，也不会证明提交、时间和测试报告真实存在。执行者仍必须亲自运行命令，并检查报告与 checkout。

## 阻塞和恢复

- Project 修订、范围、审批或权限发生变化时停止编辑并重新读取任务。
- 本地工作区有无关修改时保留原样并报告具体路径。
- 测试失败时保留失败证据，分类为产品、测试、依赖或环境问题，再决定下一步。
- PR 或 CI 阻塞时不标记完成，记录恢复条件和下次检查时间。
- 重试沿用同一个任务、生命周期文件和执行 ID，避免重复创建任务、评论、附件或 PR。

## 验证 Skill

```bash
python3 -m unittest discover -s skills/yeying-developer/tests -v
python3 "$HOME/.codex/skills/.system/skill-creator/scripts/quick_validate.py" skills/yeying-developer
npm run check
```
