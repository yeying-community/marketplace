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
- `solution` 按[完整示例](solution.json)填写需求背景、建议、取舍、方案步骤、范围、风险、回滚、时间和费用、验收标准、测试映射及各仓库的设计范围。
- `documentation`：`paths`、`status`、`updated`、`no_update_reason`、`cross_project_impact`；
- `verification`：`commands`、`environment`、`passed`、`results`、`failures`；
- `pull_request`：`repository`、`branch`、`commit_sha`、`url`、`number`、`state`、`ci`、`review`、`merged_at`；
- `execution_archive`：`execution_id`、`manifest_sha256`、`complete`、`missing`、`published_at`。

申请审批时，在任务中写清推荐方案、具体验收条件及需要谁决定什么。涉及架构、API、权限、跨项目行为或后续维护约定时，按被改项目已有目录在 `docs/` 新建或更新方案。文档有远端版本后，通过 `document_url` 引用任务成员可访问的提交固定链接或 PR。审批时记录所审版本，实质性修订后重新确认。所有开发任务都需要独立设计 PR。

记录默认保存在本地。方案的 `--publish` 直接提交评审，其他产物需要成员行动、计划变化或有验收结果时才发布到讨论。不要在项目任务中粘贴密钥、本机路径、执行日志或思考过程。正式方案对有权查看任务的成员可见。

## 提交、退回和再次审核

先升级 Project 服务和 Web 并完成方案表迁移。使用常规项目凭据，提交人须为项目或任务负责人。工具自动填入 `schema_version=2`、`task_binding` 和当前工具与模型信息。流程 `flow` 填 2 至 8 个短步骤，每步至多 80 字。用 `decision_points` 明确需要确认的事项。费用和时长使用带单位的估算，不能估算时写明原因。公开方案最多 64 KiB，长文用 `document_url` 指向 HTTPS 文档或 PR。

```bash
state="$PWD/.project/lifecycle-123.json"
python3 scripts/project_lifecycle.py record --state "$state" --kind solution --file /tmp/solution.json --publish
python3 scripts/project_lifecycle.py proposal-status --state "$state"
```

- 首次提交默认交给项目负责人，已有确认人时沿用。提交和重试都回读方案 ID 与完整摘要。同版重试返回 `created=false`，保留当前结论。响应丢失可重试原文件。接口缺失或回读不符时停止，不会降级到评论。
- `wait_for_review` 表示仍待真人决定。审核人在 Project 打开方案概况和详情，核对流程、风险与成本，直接写结论依据。工具不会代审。
- `revise` 时阅读 `evidence`，从退回版本恢复草稿，按意见补充 `revision_note`。已通过的方案必须由负责人先在网页重新发起，才能修订。
- `check_version` 时加 `--include-document` 读取当前原文。跨工作区接手修订时先核对任务及内容，再向发布命令追加 `--base-revision N`，N 是刚读到的关卡 `revision`。不要用任务修订代替。确认人失去权限时由负责人在网页改派。
- `verify_approval` 只提示下一步，仍需运行 `approve`。审批绑定方案 ID、完整 SHA-256、当前任务与人工决定。任务有变化时旧引用失效。

### 恢复退回版本并逐项回应

用户要求继续处理退回任务时，先核对当前任务和执行状态。用常规凭据读取，按实际路径指定新文件。

```bash
pyenv exec python3 scripts/project_lifecycle.py proposal-revision --state "$state" --output /tmp/revision-123.json
```

跨工作区可用 `--project-id 8 --task-id 123` 代替 `--state` 读取。命令核对当前任务绑定、原文摘要和决定，只接受仍被退回的结构化方案。返回 `base_revision`、原方案 ID 与摘要、退回依据、决定人及当前确认人。省略 `--output` 时结果中包含 `draft`。指定后只新建权限为 0600 的草稿文件，不覆盖旧文件，不修改生命周期记录或 Project。

1. 对照原要求修改方案内容。填入本轮 `revision_note`。草稿不会沿用旧的回应或提交身份。普通退回无需增加逐项回应。
2. 有 `revision_response` 时保留 `proposal_id`、`decision_revision` 及每个 `items[].request` 的原文和顺序。按意见修改时填 `outcome=changed`，保留原方案填 `retained`。每项用 `response` 说明变更或保留理由，`evidence` 提供可核对的字段、验收编号或文档位置，各 1 至 1000 字。依据不足先反馈缺口。不得将提交方的说明当成人工批准。
3. 核对当前工作区已绑定同一任务。用刚读取的 `base_revision` 重提，下例假定为 6。改派可能使它大于原退回的 `decision_revision`。若提示版本变化，重新读取并比较，不能直接替换修订号重试。

```bash
pyenv exec python3 scripts/project_lifecycle.py record --state "$state" --kind solution --file /tmp/revision-123.json --publish --base-revision 6
pyenv exec python3 scripts/project_lifecycle.py proposal-status --state "$state"
```

待审期间再编辑时用 `proposal-status --include-document` 读取当前版本，保留此前的逐项回应。再次退回后重新生成草稿，由人决定新一轮要求。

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

1. 发布结构化方案时，客户端从 Project 绑定任务、负责人、正文摘要及适用的任务修订。普通任务核对 `delivery_gates.solution`，自动化任务核对审核摘要。服务端返回的方案原文、当前决定与本地版本必须一致。
2. 只读运行 `approve` 核对关卡。可用 `--by` 和 `--reference` 额外核对实际决定人和方案 ID。旧版讨论方案仍检查原评论、版本标记、发表时间与审批依据，结构化方案校验失败时不能走旧路径。
3. 在各产品仓库单独提交文档 PR，禁止混入代码或测试。合并后从对应工作区运行 `design-pr`，指定共享的绝对状态文件路径。它读取 GitHub 的最终差异和检查结果，核对文件总数、重命名双方路径和适用审查，再次读取 Project 后写入独立的设计记录。`--publish` 发布并回读证据。不要把设计 PR 写入功能交付目标。
4. 重新进入开发、验证、交付或回退前执行对应 `advance`，即使当前已处在该阶段。每个额外仓库追加一次 `--checkout /path/to/other`。缺证、版本变化、超时或无法从最近 100 条讨论确认最新设计 PR 记录时，保留现状，记录一次具体阻塞并重新核实。功能 PR 的 `verification_commit_sha` 和 `commit_sha` 必须等于该仓库验证记录 `source_revisions` 中的 SHA。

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
