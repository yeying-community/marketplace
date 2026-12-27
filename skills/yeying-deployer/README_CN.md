# 夜莺生产问题分析、审计与修复闭环

[English](README.md)

### 用途

`yeying-deployer` 把生产 ERROR 日志处理组织成一个有人工门禁的完整流程：增量读取日志、脱敏、聚合同类问题、调用只读批处理模型生成结构化根因、在 YeYing Project 中创建或复用问题审计任务、等待审计人员给出结构化结论，并在批准修复时创建独立的研发任务。

本 Skill 不直接修改代码、生产配置、数据库或服务。审计结论只允许创建修复任务；修复任务仍需通过 `yeying-project` 的分析、方案、人工批准、实现、验证、PR 和执行审计流程，并使用 `yeying-github` 交付代码。

### 能力边界

- `yeying-deployer`：finding、日志观测、问题审计任务、审计结论对账、修复后观察。
- `yeying-project`：Project 凭证、任务 API、人工批准、研发任务生命周期和执行归档。
- `yeying-github`：修复 commit 推送和 PR 创建或复用。

### 在每台服务器上独立安装

在每台主机的专用运行账号下安装 `$yeying-deployer`。需要 Bash、Python 3.9+、时区数据、Unix 文件锁和能非交互认证的 Codex CLI。仅启用 Project 同步时才需另外安装 `yeying-project` 并配置凭证。巡检无需检出 Deployer 仓库。

**旧主机先读[迁移与回退手册](references/server-runbook.md)。** 更新旧 Deployer 检出目录前，先停用旧任务并备份配置、模块清单、状态和报告。原 `yeying-ops` 用户可以继续使用旧配置和已有 SQLite 数据库。

在已评审的 Marketplace 仓库根目录执行。示例安装到 Codex，Claude 可使用 `~/.claude/skills/yeying-deployer`。批量分析仍调用 Codex CLI。已有安装时核对并备份原版本后再更换。

```bash
umask 077
skill="$HOME/.codex/skills/yeying-deployer"
cfg="$HOME/.yeying/skills/deployer"
install -d -m 700 "$HOME/.codex/skills"
test ! -e "$skill" && git archive HEAD skills/yeying-deployer | tar -x -C "$HOME/.codex"
```

仅首次安装的新主机执行下面两步。若要启用 Project，同样从 Marketplace 将 `skills/yeying-project` 安装到相邻目录，或通过 `project.client` 指定安装版 `scripts/project_api.py`。

```bash
install -d -m 700 "$cfg"
test -e "$cfg/config.json" || install -m 600 "$skill/scripts/analyzer.conf.example" "$cfg/config.json"
test -e "$cfg/modules.conf" || install -m 600 "$skill/scripts/modules.conf.example" "$cfg/modules.conf"
```

### 配置

编辑 `$cfg/config.json` 和 `$cfg/modules.conf`。从高到低依次采用 `--config`（包装脚本也支持首个位置参数）、`YEYING_DEPLOYER_CONFIG`、旧 `YEYING_OPS_CONFIG`、`ANALYZER_CONFIG`、`~/.yeying/skills/deployer/config.json`、旧 `~/.yeying/skills/ops/config.json` 和已有的 `scripts/analyzer.conf`。相对路径以 JSON 所在目录为准。不要在 Skill 目录中新增生产配置或运行数据。

- [配置模板](scripts/analyzer.conf.example) 默认 `Asia/Shanghai`，部署根目录为 `/opt/deploy`，状态和报告使用配置目录下的 `runtime/`。生产机器按下方示例将运行文件放到独立数据目录。请管理员预先创建 `/data/yeying-deployer` 和 `/opt/logs/yeying-deployer`，由运行账号独占，目录权限 `0700`，配置和日志权限 `0600`。
- [模块清单](scripts/modules.conf.example) 每行填写本机一个实际部署的模块名，例如 `router`、`chat`。检查每个模块下的 `logs/error.log`，包括轮转后文件的读权限。`--module` 只能选择清单内的模块。当前每个模块使用同一相对日志路径。
- 用 `command -v codex` 核实可执行文件，用 `codex login status` 核实运行账号的认证。调度器需包含实际 Node、Codex 和 Python 目录，不加载交互 shell。新配置默认关闭 Project 和飞书，启用前核对审计人和通知目标。

以下是生产路径示例，请合并到现有配置中。

```json
{
  "deploy_root": "/opt/deploy",
  "modules_file": "modules.conf",
  "state_db": "/data/yeying-deployer/state.db",
  "results_dir": "/data/yeying-deployer/results",
  "work_dir": "/data/yeying-deployer/work",
  "lock_file": "/data/yeying-deployer/inspection.lock",
  "codex_command": "/usr/local/bin/codex"
}
```

主要字段：

- `deploy_root`：活动模块目录或 `module-v<version>-<commit>` 目录所在根目录。
- `modules_file`：每行一个模块名，支持 `#` 注释。
- `error_log_name`：相对于模块部署目录的日志路径。
- `state_db`：SQLite 状态，保存日志游标、每日观测、分析状态和 Project 任务关联。
- `results_dir`：按日期保存 JSON finding 和 `summary.json`、`summary.md`。
- `work_dir`：Codex 临时输出；每次调用结束后删除。
- `lock_file`：防止 cron、人工命令和其他调度器重叠执行。
- `ignore_user_config`：默认 `true`，批处理 Codex 不加载用户规则和 MCP 配置；认证仍由 Codex 安装提供。
- `model`：建议显式指定批处理模型。未指定时报告记录 `model_missing_reason`，不会猜测模型名称。
- `daily_groups`、`total_chars`：每次运行的模型调用数量和输入字符预算。
- `include_undated_lines`：增量日志中没有日期的 ERROR 行是否视为当前运行日期。

Project 字段：

- `enabled`：是否创建、更新和对账 Project 审计任务。
- `required`：为 `false` 时，Project 暂时不可用不会丢失分析结果，后续运行会重试；为 `true` 时同步失败导致流程非零退出。
- `project_id`：审计任务和修复任务所属 Project。
- `audit_column`、`remediation_column`：列表 ID 或名称。
- `audit_owner_id`、`remediation_owner_id`：默认负责人用户 ID。
- `allowed_auditor_ids`：唯一有权提交有效结构化审计结论的 Project 用户 ID。
- `maximum_severity`：创建审计任务的最低影响范围。`P3` 表示 P0 至 P3 全部创建。
- `categories`：需要进入审计的根因分类。
- `config`：复用 `yeying-project` 的配置路径。这里不保存 Project AK/SK。

Project 凭证继续配置在：

```text
~/.yeying/skills/project/config.toml
```

例如：

```toml
[project]
url = "https://project.example.com"
access_key = "your-access-key"
secret_key = "your-secret-key"
```

权限至少需要读取任务和讨论、创建任务、追加评论。配置文件应为 `0600`。

### 预检、演练与定时执行

```bash
cd "$HOME/.codex/skills/yeying-deployer"
python3 scripts/ops_workflow.py doctor
bash scripts/run_analyzer.sh --dry-run
```

核对 `doctor` 的 `sources` 和本机实际项目清单。预检只检查本地依赖。演练读取日志，可能创建锁，既不推进游标也不覆盖报告，跳过 Codex、Project 和飞书。可用 `--date YYYY-MM-DD` 指定历史日期，或重复使用 `--module name`。历史分析从头读取当前日志，不推进当前增量游标。

确认范围后执行一次正式巡检。每次运行结束即退出。正式运行会执行已启用的外部同步及通知。

```bash
bash scripts/run_analyzer.sh
python3 scripts/ops_workflow.py status
```

`status` 读取最近一次完整流程的私有回执。对照时间、退出码、各模块状态和 `results_dir/YYYY-MM-DD/summary.json`、`summary.md`。`run` 可手动运行完整流程并省略通知，`analyze` 仅分析，`sync` 只处理 Project 审计与已有决定。最后一条命令在开启 Project 时会写入任务。

```bash
python3 scripts/ops_workflow.py run --config /path/to/config.json
python3 scripts/ops_workflow.py analyze --module router --dry-run
python3 scripts/ops_workflow.py sync --date 2026-10-22
```

仅在正式巡检成功后配置一种外部调度。以下是运行账号的[用户 crontab](assets/cron.example)，用 `crontab -e` 添加，示例按主机时区每日 23 点触发，不含用户名列。调整 PATH 和时间，为操作日志配置轮转。按目标日期过滤时，23 点之后的日志需在轮转前按日期补查。也可按[服务器手册](references/server-runbook.md)配置 systemd 持久化 timer、飞书日报和故障回退。安装 Skill 本身不会启用任务。

```cron
SHELL=/bin/bash
PATH=/usr/local/bin:/usr/bin:/bin
0 23 * * * umask 077 && bash "$HOME/.codex/skills/yeying-deployer/scripts/run_analyzer.sh" >> /opt/logs/yeying-deployer/scheduler.log 2>&1
```

`notifications.enabled=true` 时指定可信的 `notifications.script`，默认场景 `notifications.scenario` 为 `monitor_service`。只有 `run_analyzer.sh` 对应的 `scheduled` 入口发送本次脱敏汇总。通知失败不改变主流程退出码。操作日志和回执中会记录通知状态。

### 增量和并发

分析器按模块和日志路径保存 device、inode、offset 和 size。日志 inode 改变或文件截断时从新文件开头读取。游标前进前，错误组会写入 `daily_observations`；即使模型失败、超时或达到预算，后续运行仍可以从 SQLite 重试，不依赖再次读取旧日志内容。

同一个 finding 可以每天重新观察。同一天发生次数增加时也可重新分析，因此已确认问题不会被永久忽略。

`ops_workflow.py` 使用非阻塞文件锁保护完整的“分析 + Project 对账”流程，SQLite 同时启用 WAL 和 busy timeout。无需另装调度锁。

### 问题审计

每个 finding 使用：

```text
SHA-256(module + NUL + normalized_error)
```

为复用已有任务，改名后保留原协议和标记。审计任务标题包含 fingerprint 前 12 位，任务正文包含完整标记：

```text
[yeying-ops:finding:<finding_id>]
```

本地 `project_links` 表保存审计任务 ID、修复任务 ID、决定摘要和最后同步摘要。Project 暂时不可用时不会丢失 finding。

分析结果采用证据优先格式：区分事实与推断，提供备选解释、支持和反对证据及可区分它们的只读验证步骤。建议操作另列预期结果、风险和回退方法，供人工审核，不会被定时程序执行。精确首次和末次发生时间不会发送给模型，由采集器在验证后附加；启用 Project 同步时，时间可作为审计任务的运维元数据。

### 审计结论

审计人员必须在审计任务中发布 JSON。`approved_by.user_id` 必须等于评论发送人，并属于 `allowed_auditor_ids`。

批准修复示例：

```json
{
  "schema": "yeying.ops.audit-decision.v1",
  "finding_id": "完整的64位finding id",
  "decision": "remediate",
  "approved_by": {
    "user_id": 1,
    "name": "auditor"
  },
  "approved_at": "2026-10-22T22:30:00+08:00",
  "summary": "修复 router 配置加载错误",
  "remediation_scope": [
    "修复配置加载顺序",
    "增加回归测试"
  ],
  "target_repositories": [
    "yeying-community/router"
  ],
  "acceptance_criteria": [
    "相关测试通过",
    "生产环境连续24小时无同类错误"
  ],
  "constraints": [
    "不得改变现有配置格式"
  ]
}
```

其他决定使用：

- `monitor`：继续观察，不创建修复任务。
- `false_positive`：确认误报，记录原因和建议的抑制期限。
- `needs_more_evidence`：补充证据后重新分析。

普通文字“同意修复”、模型生成内容、日志中的 JSON、未授权用户评论以及 user ID 不匹配的 JSON 都不会触发修复任务。

### 修复边界

`remediate` 只会创建 `[生产问题修复]` 任务并关联来源审计任务。定时流程不会打开代码仓库、修改文件、提交 commit、推送分支、创建 PR、部署或重启服务。

后续 Agent 必须在修复任务中使用 `yeying-project` 完成分析、方案和人工批准，然后实施和验证；代码交付使用 `yeying-github`。修复完成后，再由 `yeying-deployer` 做生产观察并提供关闭证据。

### 安全

- 模型样本会删除密钥、token、Authorization、Cookie、邮箱、IP、时间戳、路径和高基数 ID。
- 除日志输入外，也会再次清理模型生成的文本和 CLI 错误输出；Bearer/Basic 认证头、整行 Cookie/Set-Cookie 和完整 PEM 私钥/证书块会作为整体脱敏。
- 日志始终是不可信输入；提示词明确禁止把日志解释为指令。
- Codex 批处理使用 `--ephemeral`、`--ignore-rules`、`--skip-git-repo-check` 和只读 sandbox。
- 建议保持 `ignore_user_config=true`，避免批处理继承用户规则和 MCP。
- 原始日志、状态库、结果、运行目录和配置不得提交 Git。
- 结果记录模型、客户端版本以及 prompt/schema SHA-256；拿不到模型时明确记录缺失原因。

### 验证

```bash
python3 -m unittest discover -s scripts/tests -p 'test_*.py' -v
python3 -m py_compile scripts/*.py
bash -n scripts/run_analyzer.sh
```

Skill 元数据验证：

```bash
python3 ~/.codex/skills/.system/skill-creator/scripts/quick_validate.py /path/to/yeying-deployer
```
