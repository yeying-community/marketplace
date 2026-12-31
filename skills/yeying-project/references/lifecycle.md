# Project 研发任务标准生命周期

`yeying-project` 将 Project 任务作为唯一的任务事实源，将本地仓库作为代码事实源，将 GitHub PR 作为交付事实源。三者通过 `project_id`、`task_id`、执行 `executionId`、commit SHA 和 PR URL 互相引用。

## 阶段

阶段必须按顺序推进，不能跳过门禁：

| 阶段/门禁产物 | 必须形成的输入/输出 | 进入下一阶段的条件 |
| --- | --- | --- |
| `intake` | 用户请求、任务标题、范围初稿 | 任务已创建并绑定工作区 |
| `analysis` | 需求理解、现状证据、范围/非目标、约束和风险 | 分析记录已写入任务或生命周期文件 |
| `solution` | 至少一种可行方案、方案对比、推荐方案、验收标准、测试计划 | 方案记录已写入 |
| `approval` | Project 人工评审和每个仓库的独立设计 PR | 人工结论、审批版本、文件范围、合并、检查及最终 head 均已在线复核 |
| `implementation` | 修改文件、关键决策、实现过程 | 已完成获批方案的实现 |
| 文档收口记录（`documentation`） | 检查/更新的 `docs`、`books/yeying` 路径、无需更新理由、跨项目影响 | 在 `implementation` 完成后、`verification` 前记录；PlantUML 仅在复杂流程需要时记录 |
| `verification` | 命令、结果、时间、环境、失败信息、测试用例位置 | `passed=true`，覆盖验收标准和文档收口；任务级测试用例遵守 [testing.md](testing.md)，E2E 用例放在共享 `tester` 仓库 |
| `delivery` | 分支、commit SHA、仓库、PR URL/编号 | PR 已创建或复用，状态和 CI 信息已记录 |
| `audit` | 执行归档、脱敏状态、缺失项、审计索引 | 归档已发布到任务附件并可复用 |
| `completed` | 最终结果、合并状态或明确阻塞 | PR、验证和归档记录完整 |

## 记录格式

在工作区创建生命周期状态：

```bash
python3 scripts/project_lifecycle.py bind \
  --project-id 8 --task-id 123 --workdir /path/to/repository \
  --source-tool codex --model "<model-id>" \
  --config ~/.yeying/skills/project/config.toml
```

创建新任务并绑定：

```bash
python3 scripts/project_lifecycle.py create \
  --project-id 8 --name "实现某功能" --workdir /path/to/repository \
  --times '["2026-10-24 09:00","2026-10-25 18:00"]' \
  --content-file /tmp/request.md
```

使用 AK/SK 创建任务时，`--owner` 默认省略：Project 服务端从已认证令牌取得签发该凭证的用户，并将其设为任务负责人。只有改派给其他 Project 成员时才显式传 `--owner`；只有明确创建待认领 backlog 时才传 `--allow-unassigned`，客户端会用显式空 `owner` 区分“待认领”和“采用凭证用户默认值”。生命周期 `create` 仍要求明确的开始/结束时间，缺失时直接失败；只有明确需要无计划任务时才使用 `--allow-unscheduled`。服务端默认负责人能力必须先于依赖它的 skill 客户端部署。

新状态文件统一写入工作区根目录的 `.project/`：任务绑定为 `task-<task-id>.json`，生命周期为 `lifecycle-<task-id>.json`，执行状态为 `execution-<task-id>.json`，执行归档目录为 `execution-<task-id>/`。例如任务 123 对应 `.project/task-123.json` 和 `.project/lifecycle-123.json`。不同任务使用不同文件，因此可以在同一工作区并行执行。状态文件不得写入 AK/SK，Git 应忽略根目录下的 `/.project/`。旧工作区根目录的 `.project-task-<task-id>.json`、`.project-lifecycle-<task-id>.json` 和 `.project-execution-*` 路径仍可读取；若旧状态已存在，工具会沿用原路径避免创建分叉。完成一次性迁移到 `.project/` 后，后续状态会统一写入新目录。

设计与功能 PR 按类型和仓库分别存储。每份产物按 SHA-256 去重，保留被替换版本：

```bash
python3 scripts/project_lifecycle.py record --state .project/lifecycle-123.json \
  --kind analysis --file /tmp/analysis.json \
  --config ~/.yeying/skills/project/config.toml
python3 scripts/project_lifecycle.py record --state .project/lifecycle-123.json \
  --kind solution --file /tmp/solution.json --publish
python3 scripts/project_lifecycle.py record --state .project/lifecycle-123.json \
  --kind documentation --file /tmp/documentation.json
```

建议字段：

- `analysis`：`understanding`、`in_scope`、`out_of_scope`、`evidence`、`constraints`、`risks`；
- `solution`：`options`、`comparison`、`recommendation`、`acceptance_criteria`、`test_plan`；
- `documentation`：`paths`、`status`、`updated`、`no_update_reason`、`cross_project_impact`；
- `verification`：`commands`、`environment`、`passed`、`results`、`failures`；
- `pull_request`：`repository`、`branch`、`commit_sha`、`url`、`number`、`state`、`ci`、`review`、`merged_at`；
- `execution_archive`：`execution_id`、`manifest_sha256`、`complete`、`missing`、`published_at`。

申请审批时，在任务中写清推荐方案、具体验收条件及需要谁决定什么。涉及架构、API、权限、跨项目行为或后续维护约定时，按被改项目已有目录在 `docs/` 新建或更新方案。文档有远端版本后，通过 `document_url` 引用任务成员可访问的提交固定链接或 PR。审批时记录所审版本，实质性修订后重新确认。所有开发任务都需要独立设计 PR。

记录默认保存在本地。需要成员行动、计划发生变化或有验收结果时才加 `--publish`。可用 `summary` 写一句面向成员的结论，`next_step` 写负责人及下一步。方案评论将验收标准逐条显示为 Markdown 列表，并展示执行工具和模型。交付时可在 PR 记录的 `summary` 中合并验证结果和剩余问题。结构化详情和被修订的历史记录随生命周期快照进入执行归档。

## 方案版本与独立设计 PR

在 `solution` 中增加 `design_scope`，为每个受影响仓库提供一项。下例是方案的一部分。

```json
{
  "design_scope": [
    {
      "repository": "yeying-community/example",
      "document_paths": ["docs/example-design.md"],
      "index_paths": ["docs/README.md"],
      "required_checks": ["upstream/github-actions/check", "origin/github-actions/check"],
      "review_required": true
    }
  ]
}
```

`document_paths` 中的设计文件都要修改，`index_paths` 仅允许额外索引。路径限于 `docs/` 下的 Markdown、MDX 或 reStructuredText。按仓库实际策略填写检查，格式为 `upstream/应用 slug/检查名` 或 `origin/status/提交状态名称`。至少指定一项。强制人工审查时设 `review_required=true`，其余情况仍记录审查状态。检查来源、结论和完整 head 均须匹配。客户端不会推断仓库的全部保护规则。

1. 发布方案时，客户端从 Project 绑定任务、负责人、正文摘要及适用的任务修订。在 Project 的“确认关卡 → 方案评审”里，由人工决策人把方案评论显示的 `solution:<16 位摘要>` 写入依据。该版本号用于核对所审内容。Agent 不调用审批接口。普通任务核对 `delivery_gates.solution`，已启用协作的任务使用 `execution-review` 的同一份任务版本和关卡。读取失败即停止。
2. 只读运行 `approve` 核对关卡。历史 `--by`、`--reference` 只能额外校验决策人 ID 和方案评论 ID。旧本地审批、缺少版本的旧方案和未发布材料均不能放行。升级时保留旧记录，按当前范围重新发布并评审。
3. 在各产品仓库单独提交文档 PR，禁止混入代码或测试。合并后从对应工作区运行 `design-pr`，指定共享的绝对状态文件路径。它读取 GitHub 的最终差异和检查结果，核对文件总数、重命名双方路径和适用审查，再次读取 Project 后写入独立的设计记录。`--publish` 发布并回读证据。不要把设计 PR 写入功能交付目标。
4. 重新进入开发、验证、交付或回退前执行对应 `advance`，即使当前已处在该阶段。每个额外仓库追加一次 `--checkout /path/to/other`。缺证、版本变化、超时或无法从最近 100 条讨论确认最新记录时，保留现状，记录一次具体阻塞并重新核实。功能 PR 的 `verification_commit_sha` 和 `commit_sha` 必须等于该仓库验证记录 `source_revisions` 中的 SHA。

```bash
lifecycle="$HOME/.codex/skills/yeying-project/scripts/project_lifecycle.py"
state="$PWD/.project/lifecycle-123.json"
python3 "$lifecycle" approve --state "$state"
# 独立文档 PR 合并后在对应仓库执行
python3 "$lifecycle" design-pr --state "$state" --number 42 --publish
```

阶段推进由门禁检查完成：

```bash
python3 scripts/project_lifecycle.py advance --state .project/lifecycle-123.json --to analysis
python3 scripts/project_lifecycle.py advance --state .project/lifecycle-123.json --to solution
python3 scripts/project_lifecycle.py advance --state .project/lifecycle-123.json --to approval
python3 scripts/project_lifecycle.py advance --state .project/lifecycle-123.json --to implementation
python3 scripts/project_lifecycle.py advance --state .project/lifecycle-123.json --to verification
python3 scripts/project_lifecycle.py advance --state .project/lifecycle-123.json --to delivery
python3 scripts/project_lifecycle.py advance --state .project/lifecycle-123.json --to audit
python3 scripts/project_lifecycle.py advance --state .project/lifecycle-123.json --to completed
```

`github-api-push` 负责把本地 commit 推到 GitHub、查找或创建 PR；完成后将同一组 `repository`、`branch`、`commit_sha` 和 `url` 写入 `pull_request` 产物。Project Skill 不复制 GitHub API，也不把“已提交本地 commit”误报为“已创建 PR”。

## 方案确认与等待

方案发布后，如果需要负责人确认，Agent 结束当前生成回合即可。等待不是后台驻留状态：skill 不轮询 Project、不发送心跳、也不定时唤醒模型，因此不会自行产生新的模型调用。用户后续回复后，宿主启动新回合，Agent 必须重新读取任务讨论：实际人工关卡批准当前版本后核验独立设计 PR，提出修改则保留旧方案并记录新方案，拒绝则记录决定并停止。宿主的订阅或 token 计费规则不由 skill 定义。

## 流程图（复杂任务可选）

简单任务使用阶段表即可；只有分支多、回退或跨项目影响明显时才附 PlantUML：

```plantuml
start
:读取任务并绑定工作区;
:记录分析与方案;
:发布方案;
stop

' 用户回复后由宿主启动新回合
start
:重读最新讨论;
if (批准?) then (是)
  :在线核对方案版本并发布独立设计 PR;
  if (全部仓库已合并并核验?) then (是)
    :记录设计证据;
  else (否)
    stop
  endif
  :实施;
  :记录 docs/books 文档收口;
  :验证;
  if (通过?) then (是)
    :交付 PR;
    :发布脱敏归档;
  else (否)
    :回退 implementation 并记录失败;
  endif
elseif (修改) then (是)
  :保留旧方案并修订;
else (拒绝)
  :记录决定并停止;
endif
stop
@enduml
```

## 执行会话与审计

一次 AI 执行使用一个稳定的 `executionId`。执行归档可通过 `--lifecycle-file` 关联状态快照：

```bash
python3 scripts/project_execution_archive.py start \
  --project-id 8 --task-id 123 --source-tool codex --model "<model-id>" \
  --state /path/to/repository/.project/execution-123.json \
  --output-dir /path/to/repository/.project/execution-123 \
  --lifecycle-file /path/to/repository/.project/lifecycle-123.json
```

`finalize` 会把生命周期快照、仓库/commit/PR/验证元数据、结构化 Agent/模型上下文和会话记录写入 `transcript.json`、`transcript.md` 与 `manifest.json`。模型 ID 必须来自宿主明确输入或公开事件，不得根据执行工具猜测；拿不到时保留 `model_missing_reason`。显式模型是 `primary`，事件中的其他模型是 `participant`，finalize 后模型集合被冻结。归档只包含宿主实际暴露的公开事件；隐藏系统提示词、隐藏推理和未暴露的内部工具轨迹必须标记在 `missing` 中，不得猜测补写。

归档发布后，用 `archive-link` 校验 manifest 中每个文件的 SHA-256，并自动生成审计记录：

```bash
python3 scripts/project_lifecycle.py archive-link \
  --state .project/lifecycle-123.json \
  --manifest .project/execution-123/manifest.json
```

只有通过该校验并关联到当前 Project/Task 的归档，才满足 `audit` 到 `completed` 的执行归档门禁。

如果 Agent 会话已经结束但没有归档，任务不得推进到 `completed`。归档可以是 `complete=false`，但必须说明缺失原因；这保证审计事实和“客户端未暴露完整会话”的边界同时可见。

## 失败、阻塞和重试

- 分析或方案不完整时停在对应阶段，不直接编码；
- 文档收口记录未形成时停在 `implementation`，不能进入 `verification`；它是验证前门禁，不单独增加状态迁移；
- 负责人拒绝方案时保留原方案记录，新增决策记录，不覆盖历史事实；
- 验证失败时记录命令和失败输出，使用允许的回退路径回到 `implementation`，不能推进 `delivery`；
- PR 或 CI 阻塞时记录阻塞原因和下一步，不能标记 `completed`；
- 重试复用同一个任务、状态文件和 `executionId`；记录按类型和摘要哈希幂等，执行归档按确定性附件名幂等；
- 删除任务、删除评论、删除附件、移动文件等破坏性操作不属于自动生命周期推进，必须单独确认。
