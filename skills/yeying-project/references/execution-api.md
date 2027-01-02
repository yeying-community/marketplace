# Project 本地 Agent 执行接口

本文面向本地 Skill 与宿主适配器维护者。自动化任务的服务端修订号、关卡和运行记录是当前事实，本地 `.project/` 保存恢复所需的私有状态。Project 负责授权和审计，命令由本地监督器启动，测试和部署继续遵循当前仓库与用户的授权规则。预算接口以 [Project 预算与观察契约](https://github.com/yeying-community/project/blob/main/docs/openapi/任务执行预算与观察.md)为字段来源，部署前应核对服务端与 Skill 的匹配版本。

## 凭据与权限

- `[project]` 为常规用户范围令牌，用于任务维护、执行约定、创建请求、关联 PR 和请求 GitHub 核验，沿用签发用户的项目权限。
- `[agent]` 为单独选择「Agent 执行」范围的令牌，可读取任务与执行详情、领取已有运行、回报状态和提交有限观察，不能编辑任务、建运行、推进任务、评论或访问文件柜。
- 两类令牌都受签发用户、项目成员、任务可见性和相应操作权限限制。审批及扩大或移除已有预算只接受网页登录的实际用户，常规 AK/SK 也不能续额。
- `run_secret` 用于限时状态回报，`observation_secret` 用于有限用量与停止回执，两者分别保存在本地状态文件，彼此不能替代。命令输出不包含密钥。

## 先查工作台和审核摘要

需要 Project 服务端已完成 2026-12-26 的跟进迁移及配套代码升级。未提供摘要的旧服务会返回明确错误，客户端不会自动退回到包含讨论、附件和完整历史的读取。可按实际需要显式运行旧版 `execution-one`。

```bash
pyenv exec python3 scripts/project_api.py execution-daily --project-id 8
python3 scripts/project_api.py execution-inbox --project-id 8 --filter waiting --page 1
python3 scripts/project_api.py execution-inbox --project-id 8 --filter solution_mine
python3 scripts/project_api.py execution-inbox --project-id 8 --filter solution_others
python3 scripts/project_api.py execution-waits --project-id 8
python3 scripts/project_api.py execution-review --task-id 123
python3 scripts/project_api.py execution-review --task-id 123 --profile project
python3 scripts/project_api.py execution-history --task-id 123
```

`execution-daily` 使用常规项目令牌，一次读取 `GET /api/project/execution/workbench?view=daily&project_id=8`。按 `server_time` 标注读取时间，分别展示三组的完整数量 `total` 和前五项 `items`。同组按任务去重，跨组可能重叠。仅保留任务编号、项目编号、名称、风险、是否暂停、是否阻塞、复查日期和是否逾期。待审组另带 `reviews` 关卡种类和 `waiting_since` 等待起点。

| 分组 | 阅读顺序 |
| --- | --- |
| `reviews` | 本人被指派且可审核的任务。与工作台 `review` 顺序一致，先排复查逾期，再优先待审方案或阻塞任务，随后按风险和等待时间排列 |
| `follow_ups` | 本人负责的人工跟进，按复查时间从早到晚排列。任务暂停时保留跟进 |
| `blocked` | 本人负责的工作流阻塞任务。项目内已无任务负责人时由项目负责人接手。优先复查逾期和高风险事项 |

该命令不分页，旧服务返回普通列表、响应范围不符、组内重复或数量缺损时直接报错。处理前用 `execution-review` 核对当前版本和权限。决定由用户在网页逐项确认，签名令牌不能调用网页的 `review_queue` 视图。

`execution-inbox` 使用常规项目令牌，限定一个项目，列出当前账号参与、待审或负责跟进的任务。每页最多 50 条，返回实际分类、页码、总数和 `last_page`。默认 `auto`，翻页时传回实际分类。输出保留当前关卡类型、确认人离开项目提示、跟进、逾期、失败证据类型与运行状态，不复制配置提案、运行身份和完整事件。

支持方案分流的服务在任一分类返回 `solution_counts.mine` 和 `solution_counts.others`，分别统计本人和他人当前处理的可见方案。`solution_mine` 与 `solution_others` 在分页前按等待时间从长到短排序。暂停、已结束、失效和已批准的方案不计入。未提交和退回归负责人，提交和重提归当前确认人，确认人失去权限后归负责人处理改派。权限与计数均按本次请求重新计算。

`solution_review.queue` 为 `mine`、`others` 或 null。`waiting_seconds` 按服务端时间与本轮起点计算，0 表示刚开始，缺少可靠起点或暂停时为 null。等待时间不用于计算开发工时，也不触发催办。旧服务使用原分类时可以省略这些字段。显式请求方案分类时，若服务不支持、返回分类不一致或数量不符，命令报错，不会改查全部任务。

`execution-waits` 使用常规项目令牌读取一次 `GET /api/project/execution/workbench?view=solution_waits&project_id=8`。命令不分页。旧服务返回普通列表、响应范围不符或数据缺损时直接报错。

| 输出 | 使用方式 |
| --- | --- |
| `queues.mine`、`queues.others` | 分别表示等本人、等他人处理。总数 `total` 包含未知起点 `unknown`。只有可靠起点参与排序，无可排序项时 `oldest=null` |
| `oldest` | 包含任务 ID、项目 ID、标题、处理人、动作、等待起点和秒数。需要处理时先读取 `execution-review`，核对人工跟进、建议动作和权限 |
| `history.events`、`tasks`、`limit`、`truncated` | 当前账号可见的未完成、未归档工作台任务，按最近 200 条方案事件取样。完成任务会退出样本，不能直接对比项目全程表现 |
| `history.review`、`history.revision` | 提交至人工决定、退回至下一次提交各有 `count`、`median_seconds` 和 `max_seconds`。中位数可含半秒，无样本时两个时长均为 null。改派仅重置当前待审人的起点 |
| `history.unpaired_decisions` | 无法匹配提交的决定数，不计入审核样本。时长按自然时间计算，不能折算人工工时 |

`execution-history` 仅使用常规项目凭据读取 `/api/project/gates/history`。保留最近 100 条关卡事件的人员、结论状态和版本短标识，以及服务端配对的 `wait.phase`、起始日志 ID `wait.from_id` 和秒数 `wait.seconds`。省略审批依据、方案原文和完整 SHA。查看当前审批依据用 `execution-review`。缺少起点时不补算，0 秒表示同秒完成。

`review` 从本轮提交算到决定，同版待审期间改派只重置工作台中当前确认人的等待时间。`revision` 从退回算到重提。两段均按自然经过时间统计，不能折算成实际工时。

工作台的 `needs_proposal` 标记待发起的方案。审核摘要提供 `proposal_mode`、`proposal_id`、`proposal_version` 和 `proposal_sha256`，不展开正文。常规项目凭据可以通过[生命周期命令](lifecycle.md)单独回读原文。

待提交、待审和退回的方案可带 `solution_review`，旧服务、无方案关卡或已批准时省略。使用 `action` 和 `owner_ids` 区分提交、审核、修订、改派或处理暂停和阻塞。`waiting_since` 表示该关卡的等待起点，退回后以决定时间为准。首个问题 `decision_point` 与修订说明 `revision_note` 各最多 160 字，建议 `summary` 与退回原因 `return_reason` 各最多 240 字。关卡 `revision` 独立于任务修订，列表不返回完整摘要值或原文。实际行动先核对单任务的 `next_step` 和权限。

`execution-review` 中可选的 `review.gates.solution.revision_request` 只含被退回的方案编号 `proposal_id`、决定修订号 `decision_revision` 和意见数 `count`。已退回时用常规凭据运行 [proposal-revision](lifecycle.md#恢复退回版本并逐项回应)，以核对过的完整原文为准。重提待审时该引用仍指向原退回决定。

`execution-review` 只发一次 GET。默认 `[agent]`，也可明确选择 `[project]`，鉴权失败不会换用更高权限重试。核对 `review.revision`、`head_sha`、`risk`、`acceptance`、`gates`、`missing`、`evidence` 和 `next_step`。遇到 `needs_reassignment` 时将改派建议交给负责人，失去权限的原确认人或跟进人无法继续处理。Agent 的 `report` 只反映本修订执行情况。预算的 `request_blockers` 约束新运行，最终验收以服务端的关卡和证据校验为准。所有 AK/SK 都不能代表人工审批。

## 核对交付和重查 GitHub

关联 PR 后重新读摘要，核对仓库、PR、完整头提交和新修订。检查 `review.github_sync` 的 `state`、`hold`、`attempts`、`max_attempts`、`failure_code`、`last_attempt_at` 和 `next_at`。处于 `checking` 或 `unverified` 时不能沿用旧结论。只有需要重查且常规账号的 `review.permissions.sync_github` 为真时才请求排队。示例假设新修订为 6。

```bash
python3 scripts/project_api.py execution-review --task-id 123 --profile project
python3 scripts/project_api.py execution-sync --task-id 123 --revision 6
```

不传修订号的旧调用仍可用，缺少目标变更保护。结果不确定或版本过期时先回读并核对当前目标，禁止自动重放。重查不触发 Tester、合并或审批。

在测试开始前，用仅本人可读的文件保存完整审核响应。将 `review.tester_required` 的套件、版本和必测编号交给受信任的 Tester 环境核对。回传后再读 `review.missing` 和 `review.evidence.<kind>.facts`。CI 和 Tester 缺项名最多展示三个，完整要求以约定为准。未知统计保留为空，部署观察另查对应关卡版本。详见[任务审核与跟进](https://github.com/yeying-community/project/blob/main/docs/openapi/任务审核与跟进.md)。

## 指派一条跟进

先用常规令牌读取摘要并核对 `permissions.set_follow_up`。下列值只展示参数，实际采用服务器回读的版本号、可查看该任务的项目成员和未来时间。

```bash
python3 scripts/project_api.py execution-follow-up \
  --task-id 123 --revision 4 --follow-up-version 0 --owner-id 7 \
  --reason "缺少回归环境" --next-action "恢复环境后重新运行约定用例" \
  --resume-when "当前提交的必需用例全部通过" --review-at "2030-01-02T14:00:00+08:00"
python3 scripts/project_api.py execution-review --task-id 123 --profile project
```

跟进人、原因、下一步和恢复条件必填，三个文本字段分别最多 500 字。复查时间须包含秒与时区，由服务端判定未来时刻。成功时 `version` 增一，任务修订不变。再次更新或结束后版本不会归零。遇到响应丢失、版本冲突或回执不匹配先回读，确认同一内容是否已落库。出现 `stale` 时核对新目标，出现 `needs_reassignment` 时请负责人重新指派。暂停期间自动化写入被拒绝。人写的跟进只能由实际负责人修改，有权限的实际用户可以在网页记录处理结果。此命令只发送 `action=set`，不会审批、恢复、重新执行、自动到期处理或发评论。

### 关联退回的方案

经授权需要单独安排补充工作时，先用 `execution-review --profile project` 核对当前任务。只有 `review.gates.solution.can_link_follow_up=true` 且没有待处理跟进时才使用两个可选参数。从同一响应取出退回的方案编号 `proposal_id` 和当前方案关卡的 `revision`。改派后关卡修订可能高于作出退回决定时的 `decision_revision`。

```bash
pyenv exec python3 scripts/project_api.py execution-follow-up \
  --task-id 123 --revision 4 --follow-up-version 0 --owner-id 7 \
  --returned-proposal-id 23 --gate-revision 6 \
  --reason "退回意见要求补充停止条件" --next-action "核对阈值并提交修订方案" \
  --resume-when "修订方案已重提" --review-at "2030-01-02T14:00:00+08:00"
```

工具核对回执中的 `follow_up.returned_proposal`，失败时先回读。后续编辑保留来源，省略这两个参数。`proposal_changed=true` 表示原方案已更新，跟进人需核对是否已处理。新方案仍须独立审核。只需修订方案时，直接按[修订流程](lifecycle.md#恢复退回版本并逐项回应)处理。

## 执行顺序

1. `execution-one --task-id` 使用 Agent 令牌读取任务、正文、工作流、附件、匹配任务的对话及执行详情。先确认目标、验收、风险和必要人工决定，记录当前修订。
2. 需要设置或收紧预算时，用常规令牌调用 `execution-plan --task-id --revision --proposal-file`。提案包含 `reason` 和 `budget`，其他约定字段继续由服务端校验。预算修改会增加修订、取消当前运行并重置交付关卡，之后重新读取。
3. `execution-request --task-id --revision` 使用常规令牌创建或复用当前任务的有效运行。门禁、暂停、任务结束、修订过期、预算用尽或相关历史用量未知时会被拒绝。
4. `execution-claim --task-id --run-id --supervised` 使用受限令牌领取。Token 或费用预算还需显式声明对应的 `--usage-metric total_tokens` 或 `--usage-metric cost_microusd`，可以重复该选项声明两项。只声明宿主确实能提供的能力。
5. 监督器以同一个私有状态文件启动已经获准的前台命令，按截止、任务状态和有效用量停止。自然结束后用 `execution-report` 回报 `succeeded` 或 `failed`，执行成功仍需交付证据与人工验收。
6. 停止回执或最终用量未上传成功时，保留原状态并使用 `execution-observe --retry`。宿主稍后取得最终累计用量时，用最终用量文件补交一次，不能改变已经确认退出的停止声明。
7. 用常规令牌关联当前 SHA 与 PR，按需要调用 `execution-sync`。成功运行的 `execution-review` 若返回 `next_step.action=link_target`，将同一响应中的 `report.run_id` 作为 `--reported-run-id` 传给 `execution-target`。Project 保存时会再次核对任务修订、最新报告和下一步建议。过期报告被拒绝后，重新读取摘要并核对当前目标。运行期间的目标更新可以省略此可选字段，仍按任务修订校验。新提交使旧修订或旧 SHA 证据失效，不能由本地文件自行批准或完成任务。

```bash
python3 scripts/project_api.py execution-one --task-id 123
python3 scripts/project_api.py execution-plan \
  --task-id 123 --revision 4 --proposal-file execution-plan.json
python3 scripts/project_api.py execution-request --task-id 123 --revision 5
python3 scripts/project_api.py execution-claim \
  --task-id 123 --run-id 456 --supervised --usage-metric total_tokens \
  --source-tool codex --model "<host-model-id>" --session-id "<native-session-id>"
python3 scripts/project_api.py execution-report \
  --task-id 123 --run-id 456 --status succeeded --summary "实现与验证已完成"
python3 scripts/project_api.py execution-review --task-id 123
python3 scripts/project_api.py execution-target \
  --task-id 123 --revision 5 --head-sha "<current-commit-sha>" \
  --pull-number 78 --reported-run-id 456
```

上述修订号和运行 ID 仅为示例，实际使用上一步响应。未公开模型或会话 ID 时保持缺失，不猜测。没有预算的旧流程可省略 `--supervised`，仍遵守原 TTL。预算启用后缺少截止、停止回执或对应指标能力的客户端会被服务端拒绝。

## 预算提案与累计范围

`execution-plan.json` 保存执行约定对象，示例如下。

```json
{
  "reason": "负责人设定本轮任务执行额度",
  "budget": {
    "max_runtime_seconds": 1800,
    "max_runs": 3,
    "max_total_tokens": 100000,
    "max_cost_microusd": null
  }
}
```

四项默认均为 `null`。省略字段保留原值，显式 `null` 移除上限。秒数为 1–2592000，次数为 1–1000，Token 和微美元为 1–1000000000000 的整数。一美元等于一百万微美元。字符串、布尔值、浮点数、溢出和未知字段均被拒绝。

累计范围为任务的全部历史运行。正文修订、暂停恢复、重开和重新请求不清零，未领取即取消或过期也占一次运行请求。排队不计入授权秒数。服务端返回完整用量、已知部分、未知运行数、剩余额度和阻塞原因。缺失或未最终确认保持未知，不能用零补齐。扩大或移除已有额度由用户在网页确认并留下理由，CLI 无法代行。

领取响应的 `capabilities.budget.run_limits` 是该运行可用的剩余秒数、Token 与微美元。截止取原 TTL 与任务剩余授权时间的较小值，时间包含时区，客户端结合 `server_time` 计算。服务端只约束准入和授权，客户端用量固定标为 `client_reported`、`billing_verified=false`，不能证明供应商账单或实际扣费已停止。

## 私有状态与领取恢复

领取前先将 `claim_id`、身份和能力声明写入 `.project/run-<run-id>.json`，也可用 `--state` 明确指定。状态文件权限为 `0600`，父目录应仅本人访问。响应丢失或领取密钥无法落盘时，使用原状态文件重试，服务端在运行仍有效时可返回同一组密钥。

重试沿用原 `claim_id` 和身份。首次领取被服务端明确以 `ret=0` 拒绝、且本地尚无运行密钥时，客户端会先保存拒绝标记。补齐 `--supervised` 和对应 `--usage-metric` 后可使用原状态文件修正控制能力，仍复用原领取编号和身份。修正后的能力与清除拒绝标记先落盘，再发送请求。

网络错误、HTTP 错误、响应丢失或领取已经成功时，不能改变已发送的能力。此时用原参数或省略能力选项重试，恢复原声明与密钥。修正后再次遇到不确定结果也遵守这一规则，不会沿用旧拒绝标记继续更改。不要删除原恢复文件或新建领取编号来绕过恢复。

CLI 的领取、状态回报、观察上传和监督器使用同一个运行锁，避免并发覆盖。状态文件、用量文件和锁文件不应提交 Git、上传附件或粘贴到任务讨论。运行结束后普通密钥会清理，观察凭据仍保留至补交结束或窗口关闭。

## 私有累计用量文件

Token 或费用预算要求宿主适配器提供绑定当前任务和运行的文件。监督器不读取 Codex、Claude 私有目录，不推算价格，也不替宿主编造用量。示例仅表达文件结构。

```json
{
  "task_id": 123,
  "run_id": 456,
  "usage": {"total_tokens": 12000, "cost_microusd": null},
  "final": false
}
```

- 文件必须由当前用户拥有、为普通文件、权限 `0600` 或更严格，最大 64 KiB，禁止符号链接、重复 JSON key 和未知字段。
- 两项用量为本次运行累计非负整数或 `null`，已知值不能下降或改为未知，已出现指标不能删除。配置额度的指标必须已知，缺失便停止。
- 适配器应原子替换文件并保持私有权限，避免半写入 JSON 被识别为失效。`final=false` 时需在 `--usage-timeout` 内持续刷新，默认 30 秒。初始旧文件、格式错误、超前时间戳或长期未更新都会阻止启动或停止命令。
- `final=true` 表示宿主确认最终累计用量，可在进程退出后延迟补交。最终文件不能充当运行心跳，不能用于启动命令，运行中提前出现也会停止命令。它不表示供应商账单已核验。
- 最终上传显式包含两项指标，未知项保持 `null`。服务端最终确认后仅允许同请求重试，不能随后改写最终值。

## 本机命令监督

监督器适用于 Unix 进程会话，使用下列命令启动已获准的前台工作。示例中的用量文件必须由当前宿主适配器提供。

```bash
python3 scripts/project_execution_supervisor.py \
  --task-id 123 --run-id 456 --state .project/run-456.json \
  --poll-interval 5 --control-timeout 30 --stop-grace 5 \
  --usage-file .project/usage-456.json --usage-timeout 30 \
  -- python3 -m unittest discover
```

只设置时间或次数预算且不报告用量时，可以省略两个 `usage` 选项。前端构建、真实模型、测试运行和生产命令继续按当前仓库及用户授权执行，监督器不扩大权限。

监督器为命令创建独立 session，并保存 PID、PGID、session、启动时间和命令摘要。任务暂停、修订变化、运行离开 `running`、到达固定截止、用量耗尽或失效、控制面持续不可用时，先 `SIGTERM`，宽限期后 `SIGKILL`。截止采用单调时钟，后续控制读取只能缩短。网络工作在独立线程执行，无法阻塞本地停止检查。

停止后才保存结果并上传回执。监督器重启先验证并清理旧 session，以 `recovered_stopped` 结束，不自动重放命令。进程身份不匹配时拒绝发信号，启动意图存在但缺少可核验身份时也拒绝重放。它只管理自身创建且仍在该 session 的进程，脱离 session 的后台进程和外部服务需要独立清理。

通用监督器将 `host_interrupt` 固定为 `unavailable`，尚未实现 Codex、Claude 原生会话取消。回执中的进程退出是客户端声明，Project 无法独立证明设备状态。远端请求已经发生的费用也可能晚于本机退出出现。

## 观察、最终结算与重试

监督器正常结束、达到预算或人工暂停后，会自动上传有限回执。普通写权限撤销后，原领取令牌与 `observation_secret` 可在运行截止后七天内提交观察。令牌撤销、过期、用户不可用、成员或任务操作权限失效仍会被拒绝，任务暂停或修订不会被回执恢复。

```bash
python3 scripts/project_api.py execution-observe \
  --task-id 123 --run-id 456 --state .project/run-456.json --retry
python3 scripts/project_api.py execution-observe \
  --task-id 123 --run-id 456 --state .project/run-456.json \
  --usage-file .project/usage-456-final.json
```

`--retry` 仅重发原队列，不能与新用量或停止文件组合。最终文件含 `final=true`，上传前必须已经确认退出或同时提供退出回执。需要由已验证的宿主适配器提供停止声明时，可传 `--stop-file`，文件仅包含下列字段并符合相同私有文件限制。

```json
{
  "reason": "process_completed",
  "host_interrupt": "unavailable",
  "process_group_exited": true,
  "exit_code": 0
}
```

只提交实际取得的停止结果。允许的原因包含自然结束、暂停、修订变化、取消、过期、运行状态变化、三种额度触达、本机信号、断连、监督器重启或异常、用量不可用。精确名称以 Project 契约为准。

观察先落盘再发送，最多保留两条。首条结果不确定时其序号和内容不变，后续未发送快照可合并。收到匹配运行 ID 与序号的响应并成功落盘后才移除。响应丢失、HTTP 失败或确认写盘失败均保留恢复信息。序号从 1 连续递增，同序号同内容幂等。

确认 `process_group_exited=true` 后停止声明固定，仅可再补交一次最终累计用量，停止字段省略或与原值完全一致。最终确认后只能重试同请求。缺少的最终指标仍未知，可能继续阻止相关预算的新运行。自然结束回执不代替 `execution-report` 的终态，仍须在授权期限内回报。

退出回执已经在本地待发送队列中时，即使上传结果尚未确认，也禁止重新启动命令。服务端已保存退出记录时，恢复领取密钥只能用于允许的终态或最终用量操作，监督器同样拒绝再次启动。监督器在创建子进程前接管中断信号，并在启动登记完成后处理待决停止。

## 状态回报与明确拒绝

`execution-report` 支持 `running`、`waiting`、`succeeded`、`failed`，发送前持久化事件幂等键，结果不确定时重用该键。`waiting` 保留有效运行密钥，终态成功后清除本地普通密钥。

服务端明确 `ret=0` 时，保存有界拒绝原因并清除该回报键。运行身份、任务修订或状态已经失效时清除普通密钥，可修正的内容校验错误保留有效密钥，修正后使用新事件键。输出会脱敏本地两类运行密钥。网络和 HTTP 失败保留原键，因为无法确认服务器是否完成处理。

任务修订、期限或凭据失效时停止使用原授权并重新读取 Project，有限观察不会恢复原授权。所有必需验证、PR、证据和人工决定齐备前不能把执行成功宣称为任务完成。

## API 范围

| 方法 | API | 用途 |
| --- | --- | --- |
| GET | `/api/project/task/one`、`content`、`flow`、`files`、`filedetail`、`filedown` | 读取任务上下文与附件 |
| GET | `/api/dialog/msg/list` | 仅读取 task ID 与 dialog ID 匹配的任务对话 |
| GET | `/api/project/execution/one` | 读取预算、运行、证据和生命周期事件 |
| POST | `/api/project/execution/claim` | 领取已创建的运行 |
| POST | `/api/project/execution/report` | 回报运行状态与摘要 |
| POST | `/api/project/execution/observe` | 使用原领取令牌及独立观察凭据提交有限用量和停止声明 |

Agent 令牌不能创建请求、调整预算、关联目标、修改任务或审批。相关普通操作使用常规令牌并继续受原权限约束，续额及审批由实际用户在网页完成。
