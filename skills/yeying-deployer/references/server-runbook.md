# 单机巡检安装、调度和迁移

每台机器独立安装 `yeying-deployer`，只读本机登记项目的日志。巡检本身无需 Deployer。新主机先按 [中文说明](../README_CN.md) 或 [English](../README.md) 安装。已有任务的主机先完成下方迁移。每台机器分别保留配置、状态和报告，不共享可写 SQLite 文件。

## 从 yeying-ops 改名升级

停用原调度并等待运行结束。安装 `yeying-deployer` 后，把调度命令改到新 Skill 的 `scripts/run_analyzer.sh`。原有 `ops_workflow.py` 子命令不变。旧配置已独立保存在 `~/.yeying/skills/ops/config.json` 时可以直接复用，跳过下方旧仓库迁移。不要复制空模板覆盖现有配置。显式指定 `YEYING_DEPLOYER_CONFIG` 可避免主机同时存在两套配置时选错库。旧 `YEYING_OPS_CONFIG`、`YEYING_OPS_NOTIFY_SCRIPT`、`YEYING_OPS_NOTIFY_SCENARIO` 继续兼容，同名的 `YEYING_DEPLOYER_*` 优先。验证原游标、数据库和任务关联后再移除旧版 Skill 链接。

## 从 Deployer 旧目录迁移

**更新旧主机的 Deployer 检出目录之前先备份。** 原来的 `operator/analyer` 包含 Git 跟踪的配置、清单和入口。直接更新可能删除这些文件，主机上的 cron 也会失去调用目标。

1. 确认当前调度用户、`ANALYZER_CONFIG` 或实际 `analyzer.conf`、其中的 `modules_file` 和各个运行路径。清单可能叫 `modules.conf` 或 `analyzer-modules.conf`。保存原 crontab 或 unit、脚本版本和非交互认证设置。先停用旧调度，等待在途任务退出。
2. 在仓库外的私有备份目录保存原配置、实际清单、报告和 SQLite 一致性备份。使用 SQLite 的 `.backup` 或 Python `Connection.backup`，避免只复制主库而遗漏 WAL 已提交记录。确认可恢复。安装新版 Skill 代码，暂不创建新配置、运行目录或调度。采用原运行账号或安排受控的权限交接，保持部署路径与日志挂载不变。
3. 在旧主机执行下列命令。将 `old` 换成原配置路径。`dest` 必须尚不存在，父目录由当前运行账号私有管理。示例假定管理员已准备 `/data/yeying-deployer`。

```bash
umask 077
ops="$HOME/.codex/skills/yeying-deployer/scripts"
old=/path/to/old/analyzer.conf
dest=/data/yeying-deployer/imported
python3 "$ops/migrate_ops.py" "$old" "$dest"
python3 "$ops/migrate_ops.py" "$old" "$dest" --apply
```

首次只检查迁移来源并打印路径。加 `--apply` 后获取旧工作流锁，在目标父目录暂存副本，通过 SQLite 备份 API 复制状态库，校验完整性，将数据库和各日 `summary.json` 中的 `result_path` 改为新路径。脚本保留原数据、游标、观测、审计及修复任务关联，复制自定义 prompt/schema 和清单，重新设置工作目录与锁。出现缺失结果、越界引用、报告符号链接或目标已存在时先核实原因。无历史状态的新机器按首次安装流程配置。

4. 核对 `$dest/config.json` 中的部署目录、时区、模型、Node 和 Codex 路径、Project 客户端和私有凭证路径。迁移沿用旧 Project 开关，核实实际审计人。旧脚本默认的飞书相对路径和交互 Bash 不再自动加载，按下文显式配置。先演练，再做一次授权的完整运行。

```bash
python3 "$ops/ops_workflow.py" doctor --config "$dest/config.json"
bash "$ops/run_analyzer.sh" "$dest/config.json" --dry-run
bash "$ops/run_analyzer.sh" "$dest/config.json"
python3 "$ops/ops_workflow.py" status --config "$dest/config.json"
```

5. 新调度必须使用刚验证的配置。迁移示例可以在 cron 文件里设置 `YEYING_DEPLOYER_CONFIG=/data/yeying-deployer/imported/config.json`，或在 service 的 `[Service]` 下添加 `Environment=YEYING_DEPLOYER_CONFIG=/data/yeying-deployer/imported/config.json`。确认新入口、路径、任务关联、通知和第一次定时回执后，再逐台更新 Deployer。清理旧备份遵守各机保留策略。

## 运行环境与通知

- 以专用普通账号运行。日志目录只授予读取和遍历权限，轮转后的文件也要可读。在运行账号下确认 `command -v codex`、`codex login status` 和 `codex exec --help`。使用支持 `--ephemeral`、`--ignore-user-config`、`--ignore-rules` 和只读沙箱的版本。通过 NVM 安装时把实际 Node 目录加入调度器的 PATH。旧版依赖交互式 `.bashrc` 的环境需要迁移到该账号的非交互认证或主机凭证管理器。不要在定时命令、Git 或操作日志里写密钥。
- 新装默认不调用 Project，也不发送通知。仅在需要时安装 `yeying-project`、配置其私有凭证和授权审计人。即使配置了 Project，`run --dry-run` 和包装脚本演练也只在本机采集。单独的 `sync --dry-run` 会读取线上 Project 以预览对账结果。
- 若已有通用飞书客户端，可在同一 Python 环境安装它需要的 `requests`，把客户端放在受信任的只读路径，并在它的私有 `.env` 设置 `MONITOR_SERVICE_WEBHOOK_URL` 和可选的 `MONITOR_SERVICE_SECRET`、`MONITOR_SERVICE_PREFIX`。用前缀标识本机，避免发送 IP、主机名或凭证。也可使用接受相同参数的自有 Python 客户端。以下为配置片段。

```json
{
  "notifications": {
    "enabled": true,
    "script": "/opt/operator/feishu-notify/feishu_reminder.py",
    "scenario": "monitor_service"
  }
}
```

`YEYING_DEPLOYER_NOTIFY_SCRIPT`、`YEYING_DEPLOYER_NOTIFY_SCENARIO` 分别覆盖脚本与场景。旧配置缺少 `notifications.enabled` 时，显式提供脚本环境变量也会开启日报。显式 `false` 始终关闭。定时入口只在本次正式报告写完后调用 `python3 <script> <scenario> --message <摘要>`，包括项目覆盖数、错误分组、分类、次数、最多五条脱敏摘要和流程退出码。通知失败或超过 20 秒会记录 `notification=failed`，保留主流程退出码。不要依靠返回码判断是否送达。

## 两种调度方式选一

管理员预先为实际运行账号准备 `/data/yeying-deployer` 和 `/opt/logs/yeying-deployer`，权限 `0700`。创建私有 `scheduler.log`，权限 `0600`，保留已有日志。在主机 logrotate 中配置约 1 MB 的轮转阈值和保留期。模板默认每日 23 点，按实际时区以及应用日志轮转窗口调整，日任务建议至少错开两小时。当前分析器按配置时区的目标日期过滤日志。23 点的运行只覆盖截至当时的当天日志，跨日后不会自动补前一天尾段。需要补查时，在轮转前用 `--date YYYY-MM-DD` 指定日期，先演练再执行。轮转归档不会自动读取。

### 用户 cron

以运行账号用 `crontab -e` 合并 [cron 示例](../assets/cron.example)。使用主机时区，用户 crontab 中没有用户名列。避免覆盖其他条目或改变它们的环境。用 `crontab -l` 核对，检查主机 cron 服务和第一次定时运行记录。暂停时仅移除本任务条目。

### Linux systemd

[service](../assets/yeying-deployer.service) 默认使用 `yeying-deployer` 账号及其 HOME，[timer](../assets/yeying-deployer.timer) 使用上海时区。按机器修改账号、PATH、配置路径和时间。若定时器在计划时刻未运行，`Persistent=true` 可能在启用时触发一次任务，参数仍以执行时的当前日期为准。管理员在已安装 Skill 的 `assets` 目录下操作，已有 unit 先备份，先停止旧任务。

```bash
systemd-analyze verify ./yeying-deployer.service ./yeying-deployer.timer
sudo install -m 644 yeying-deployer.service yeying-deployer.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl start yeying-deployer.service
sudo systemctl show yeying-deployer.service -p Result -p ExecMainStatus
```

手动启动会执行正式巡检和已启用的外部操作。核对日志、回执和报告后，再启用周期运行。

```bash
sudo systemctl enable --now yeying-deployer.timer
systemctl list-timers --all yeying-deployer.timer
```

## 验收和回退

- `doctor` 检查本机日志、执行文件、目录和已启用依赖，无法验证远端授权或证明清单完整。首次执行后核对 `status` 中的 `started_at`、`finished_at`、日期、各模块 `sources`、`exit_code`、Project 重试和通知状态。`status` 读取状态库旁的 `<库名>.last-run.json`。演练、锁冲突或写报告前中断时，上次完成的回执保持不变，需对照调度日志和时间。
- 退出码 0 表示主流程完成，仍应检查预算跳过、非必需 Project 的重试和日报发送状态。1 表示存在分析失败或未覆盖日志。2 表示配置、锁、运行环境或必需的 Project 同步错误。先检查本机 `scheduler.log` 和 `results/YYYY-MM-DD/summary.md`。修复依赖后可用 `ops_workflow.py sync --date YYYY-MM-DD` 重试指定日期的 Project 对账。
- 回退时移除本任务的 cron 或执行 `sudo systemctl disable --now yeying-deployer.timer`，等待正在运行的 service 或进程完成。保留最新状态库和报告，恢复已验证的 Skill 和配置，使用相同数据路径和锁。若已产生新观测或任务关联，先核对数据差异，避免用旧备份覆盖或重复建单。演练和单次验证通过后再恢复一种调度方式。无需修改或重启业务服务。
