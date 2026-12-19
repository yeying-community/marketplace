# Project 本地 Agent 执行接口

自动化任务使用 Project 服务端任务修订号、审核关卡和运行记录作为当前事实。本地 `.project/` 仅保存恢复所需的运行密钥和归档元数据。Project 负责授权与审计，不运行模型、shell、测试或部署命令。

## 凭据

- `[project]` 是常规用户范围令牌，用于读取和维护任务、创建执行请求、关联 PR 和请求 GitHub 核验。它沿用签发用户的项目权限。
- `[agent]` 是单独创建并选择「Agent 执行」范围的令牌，只能读取任务和执行上下文、领取已有运行、回报运行状态。服务端会拒绝任务编辑、建运行、状态推进、评论和文件柜请求。
- 两个令牌都绑定项目和签发用户。Agent 令牌还受项目成员、任务可见性及任务负责人权限检查。
- Project 审批必须由网页登录的实际用户完成。AK/SK 请求本身按 Agent 身份处理，不能批准项目配置或交付关卡。

## 执行顺序

1. `execution-one --task-id` 通过 Agent 令牌读取任务详情、描述、工作流、附件、任务对话和自动化信息，包括任务修订号、当前执行、证据和缺失项。对话读取必须同时绑定匹配的 task ID 和 dialog ID。开始前需确认目标、验收条件和必需审核已由 Project 记录。
2. `execution-request --task-id --revision` 使用 `[project]` 为当前修订号创建或复用一个限时运行。Project 可能因未满足门禁、任务已结束、自动化暂停或版本过期而拒绝。
3. `execution-claim --task-id --run-id` 使用 `[agent]` 领取运行。skill 会先在 `.project/run-<run-id>.json` 或明确指定的状态文件中安全写入领取请求 ID，再发送请求。传入宿主提供的客户端名、模型 ID 和 session ID。模型没有由宿主公开时不要猜测，服务端会保留模型缺失原因。
4. Project 返回的一次性 `run_secret` 写入上述状态文件，文件权限设为 `0600`。如果响应丢失或密钥无法落盘，重新执行相同的领取命令会读取已保存的请求 ID，并向 Project 取回同一密钥。命令输出不包含密钥。不要将状态文件提交 Git、上传附件或复制到任务评论。
5. 用 `execution-report` 回报 `running`、`waiting`、`succeeded` 或 `failed`。发送前，skill 会把本次回报的幂等键写入权限为 `0600` 的状态文件。请求结果不确定时重试相同状态和摘要会复用该键，收到成功响应后会清除待处理键。之后再次提交内容相同的新回报会使用新键。`waiting` 保留运行密钥以便恢复，终态回报成功后清除本地密钥。

### 本机命令监督

需要把本地测试、构建或部署命令绑定到运行生命周期时，使用监督器启动一个前台命令。它会为命令建立独立的 session，并把进程身份写入同一个运行状态文件。

```bash
python3 scripts/project_execution_supervisor.py \
  --task-id 123 --run-id 456 --state .project/run-456.json \
  --poll-interval 5 --control-timeout 30 --stop-grace 5 \
  -- python3 -m unittest discover
```

监督器每次轮询都用 Agent 令牌读取 Project 的暂停标记、任务修订号和运行状态。任务暂停、修订号变化、运行进入终态或控制面连续不可用达到 30 秒默认上限时，先发送 `SIGTERM`，宽限期后发送 `SIGKILL`，并把原因写入状态文件。每个运行有文件锁，已有监督器遗留的进程会先按已保存的 PID、session、启动时间和命令摘要停止，监督器不会自动重新执行命令。

监督器只负责它创建的进程 session。命令自行脱离 session 或把工作转移到外部服务时，操作系统无法保证这些后台进程随 session 停止。监督器异常退出后，下一次使用同一状态文件会先执行恢复清理。停止成功还会回收直接子进程，避免宿主留下未回收的子进程。

Project 返回明确的业务拒绝（`ret=0`）时，客户端会把拒绝原因写入 `last_report_rejection` 并清除该回报的待处理键。若拒绝说明运行身份、任务版本或执行状态已失效，也会清除本地运行密钥。其他可修正的回报校验错误保留运行密钥，修正回报时会使用新事件键。拒绝文本如果意外包含运行密钥，会在错误输出和状态文件中脱敏。网络中断或 HTTP 失败会保留恢复信息，因为服务器是否完成处理尚不确定。

客户端先持久化领取请求 ID 或回报事件键，再发送对应请求。如果这一步落盘失败，请求不会发送到 Project。Project 已接受领取但运行密钥落盘失败时，重试会使用同一领取请求 ID 取回原密钥。Project 已接受回报但最终状态落盘失败时，重试会使用已保存的同一事件键，服务端按幂等规则处理。请保留状态文件及其父目录的当前用户访问权限，磁盘持续不可写时停止重试并先恢复本地存储。
6. `succeeded` 仅表示 Agent 已完成本次执行，不代表任务已验收或关闭。随后使用常规用户令牌按需要关联目标 SHA 和 PR，等待 GitHub、Tester、Deployer 与人工关卡满足 Project 当前验收策略。
7. PR 有新的提交时，刷新 Project 的目标 SHA，并通过 `execution-sync` 重新核验 GitHub。旧修订或旧 SHA 的通过证据不能用于当前任务。

```bash
python3 scripts/project_api.py execution-one --task-id 123
python3 scripts/project_api.py execution-request --task-id 123 --revision 4
python3 scripts/project_api.py execution-claim \
  --task-id 123 --run-id 456 --source-tool codex \
  --model "<host-model-id>" --session-id "<native-session-id>"
python3 scripts/project_api.py execution-report \
  --task-id 123 --run-id 456 --status waiting \
  --summary "等待负责人确认兼容性方案"
```

默认运行密钥路径位于当前工作区 `.project/`。若用户指定其他状态目录，使用 `--state` 显式传入。任务修订号变化、运行过期、自动化暂停或令牌被禁用时，停止使用原运行并重新读取 Project。不要在本地文件中自行批准或完成任务。

## API 范围

Agent 执行令牌的服务端 allowlist 包括以下请求。

| 方法 | API | 用途 |
| --- | --- | --- |
| GET | `/api/project/task/one`、`content`、`flow`、`files`、`filedetail`、`filedown` | 读取任务上下文及附件 |
| GET | `/api/dialog/msg/list` | 仅读取与请求 task ID 匹配的任务对话 |
| GET | `/api/project/execution/one` | 读取运行、证据和生命周期事件 |
| POST | `/api/project/execution/claim` | 领取 Project 已创建的运行 |
| POST | `/api/project/execution/report` | 回报运行状态和摘要 |

接口之外的请求会被令牌授权中间件拒绝。Agent 令牌不能创建运行请求，也不能关联提交、修改任务或审批。上述操作需要常规 Project 用户令牌，并仍受原有业务权限校验。
