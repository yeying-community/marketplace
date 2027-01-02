# 夜莺 Project 协作

[English](README.md)

`yeying-project` 让 Codex、Claude 等兼容 Agent Skill 的工具，按 Project 任务协作并记录分析、方案审批、验证、PR 和执行归档。

### 安装与使用

将 `skills/yeying-project/` 安装到 Agent 的 Skill 目录并重新加载。常见位置：

- Codex：`~/.codex/skills/yeying-project/`
- Claude Code：`~/.claude/skills/yeying-project/`

直接告诉 Agent 任务即可，例如：

- “使用 yeying-project 处理 Project 任务 178，先读取任务和讨论，整理方案与验收标准，等待评审通过后再开发。”
- “把当前已评审的社区文档同步到 Project 文件柜，并核对回读内容。”

### 配置

默认配置文件：`~/.yeying/skills/project/config.toml`

```toml
[project]
url = "https://project.example.com"
access_key = "yyak_..."
secret_key = "<创建时显示一次>"

[agent]
access_key = "yyak_..." # 可选的 Agent 执行令牌
secret_key = "<创建时显示一次>"

[tester]
path = "../tester" # 可选；相对当前产品项目根目录
```

配置选择优先级：命令行 `--config` → `YEYING_PROJECT_CONFIG` → 默认配置文件。`YEYING_PROJECT_URL`、`YEYING_PROJECT_AK` 和 `YEYING_PROJECT_SK` 可分别覆盖 TOML 对应字段。依赖：Python 3.9 或更高版本；Python 3.9/3.10 还需要 `tomli`。

在 Project 的“设置 → 访问令牌”创建常规令牌，并选择你已加入的项目。需要本地 Agent 领取和回报执行时，另建一个勾选“Agent 执行”的令牌并放入 `[agent]`。该令牌不能编辑任务、创建运行、变更状态、评论或访问文件柜。只有需要管理文件柜时才授予常规令牌文件柜权限。将 Access Key 和 Secret Key 保存到配置文件；Secret Key 关闭创建窗口后无法再次查看。保护凭证文件：

```bash
mkdir -p ~/.yeying/skills/project
chmod 700 ~/.yeying/skills/project
chmod 600 ~/.yeying/skills/project/config.toml
```

在 Skill 目录执行只读连通性检查：

```bash
python3 scripts/project_api.py projects
```

### 工作边界

- 方案须在 Project 留有可追溯的批准记录后才能开始实现；完成验证、PR 记录和执行归档后才能标记任务完成。
- 不要把 AK/SK 写入仓库、任务评论或执行归档；不得声称归档了 Agent 未提供的隐藏提示或推理。
- 跨产品 E2E 用例使用共享 `tester` 仓库；`[tester].path` 仅在需要时配置。

### 进阶说明

- [Skill 执行说明](SKILL.md)
- [任务生命周期](references/lifecycle.md)
- [执行归档与恢复](references/execution-archive.md)
- [文件柜文档同步](references/document-sync.md)
- [API 与认证](references/api.md)
- [本地 Agent 执行接口](references/execution-api.md)

需要监督本机已获准的命令时，使用执行接口中记录的 `project_execution_supervisor.py`，命令仍在本地执行。任务暂停、修订变化、到达单调截止、用量失效或控制面持续不可用时，它会停止自己创建的进程 session，并保留停止回执。重启先清理旧进程，不会自动重跑命令。

## 结构化方案评审

先升级 Project 服务和网页，参考[示例方案](references/solution.json)填写待决定事项、流程步骤、范围、风险、成本与验收。运行 `project_lifecycle.py record --kind solution --publish` 直接提交评审。用 `proposal-status` 查看退回理由，修订时补上 `revision_note`。真人作出决定后，用 `approve` 核实服务端批准的确切版本。详见[生命周期](references/lifecycle.md)。

继续处理退回方案时，用 `proposal-revision --state 文件 --output 新文件` 恢复草稿。若确认人要求逐项回应，保留每条原意见，写明修改结果或保留理由及依据。按返回的 `base_revision` 重提，等待人工复审。恢复草稿不会发评论或提交决定。

## 读取审核摘要和安排跟进

每天开始工作时，用 `execution-daily --project-id 8` 发一次常规项目签名请求，查看本人待审、本人跟进和本人负责的阻塞任务。每组显示总数及前五项，跨组会重复。待审先排复查逾期，再优先待审方案或阻塞任务，随后看风险和等待时间。旧服务返回普通列表时命令提示核对版本。摘要按需读取，不会自动提醒或审批。

`execution-inbox --project-id 8 --filter auto` 使用常规项目令牌查看本人待办。处理前用 `execution-review --task-id 123` 重新读取当前目标、执行报告、证据、关卡、下一步与预算，默认使用受限 Agent 令牌。只有常规令牌时明确加 `--profile project`。

查看方案时，用 `execution-inbox --project-id 8 --filter solution_mine` 列出等我处理的方案，改用 `solution_others` 查看正在等谁。服务端先按等待时间排序再分页。`solution_counts` 汇总两个分类，`solution_review` 显示处理人、等待秒数和简短意见。完整退回理由和原文通过 `proposal-status --include-document` 读取。旧服务可继续使用原分类。

`execution-waits --project-id 8` 使用常规项目令牌，一次请求读取两个分类中等待最久的方案，以及审核、修订各自的有效次数、中位用时和最长用时。样本限于本人工作台可见未完成任务的最近 200 条方案事件。先核对起点未知数、样本截断和未配对决定。无样本时长为 null，同秒完成为 0。

`execution-history --task-id 123` 用常规项目令牌读取最近 100 条关卡事件和服务端配对的等待区间，省略方案正文与长篇审批依据。没有可靠起点时不估算。查看当前结论与依据可用 `execution-review`。

有权限的常规令牌可用 `execution-follow-up` 指派跟进，传入任务修订、跟进版本、跟进人、原因、下一步、复查时间与恢复条件。只记录待办。实际审批、修改人工跟进和结束跟进都在网页处理。版本冲突时先回读，参数见[执行接口](references/execution-api.md)。

需要跟进退回意见时，附上 `--returned-proposal-id` 和 `--gate-revision`。重提后 `proposal_changed` 提醒跟进人复核原事项，保留初始来源。

关联 PR 后重新读取审核摘要，核对新修订、GitHub 核验进度、Tester 必测套件和证据统计。常规令牌读取的 `review.permissions.sync_github` 为真时，可用 `execution-sync --task-id 123 --revision 6` 按当前修订请求重查。遇到冲突先回读。

## 执行预算与本机停止

任务可设置累计授权秒数、运行请求次数、Token 和微美元费用上限，默认均未设置。预算累计全部历史运行，修订、暂停恢复、重开或重新执行不清零。未知用量保持未知，客户端报告费用未经供应商账单核验。扩大或移除已有上限由实际用户在网页确认。

`execution-plan --proposal-file` 提交带理由的执行约定。预算运行领取使用 `--supervised`，Token 或费用预算还需对应的 `--usage-metric` 以及宿主提供的私有累计用量文件。`final=true` 仅表达最终结算，不能用作运行心跳。监督器先停止本机进程，再保存和上传回执，失败后用 `execution-observe --retry` 重试。

独立观察凭据允许在原授权撤销后补交有限用量和停止反馈，不能恢复旧运行或批准任务。通用监督器的宿主原生中断标为不可用，脱离 session 的进程与远端作业需独立处理。同版本整页交互、真实模型中断和供应商费用仍需各自验收。文件格式、最终用量和升级顺序见[本地执行接口](references/execution-api.md)。
