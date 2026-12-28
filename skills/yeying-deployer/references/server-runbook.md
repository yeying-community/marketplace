# 单机巡检安装与调度

在每台生产机器上独立安装 `yeying-deployer`，只检查该机项目清单中登记的日志。巡检不依赖 Deployer 仓库。先按[安装与配置说明](../README_CN.md)安装 Skill，并由管理员确认本机项目清单、日志路径和运行账号。每台机器分别保留配置、状态和报告，不共享可写 SQLite 文件。

安装后先检查依赖，再做只读演练。演练会读取当前配置指向的日志并尝试创建本机文件锁，不调用 Codex 或 Project，不发送通知，也不推进游标。

```bash
skill="$HOME/.codex/skills/yeying-deployer"
cfg="$HOME/.yeying/skills/deployer/config.json"
python3 "$skill/scripts/deployer_workflow.py" doctor --config "$cfg"
bash "$skill/scripts/run_inspection.sh" "$cfg" --dry-run
```

核对每个登记项目的来源状态、日志读取权限和覆盖范围。确认后运行一次正式巡检并查看回执和日报。正式运行会执行配置启用的 Project 同步和通知。

```bash
bash "$skill/scripts/run_inspection.sh" "$cfg"
python3 "$skill/scripts/deployer_workflow.py" status --config "$cfg"
```

## 运行环境与通知

- 以专用普通账号运行。日志目录只授予读取和遍历权限，轮转后的文件也要可读。在运行账号下确认 `command -v codex`、`codex login status` 和 `codex exec --help`。使用支持 `--ephemeral`、`--ignore-user-config`、`--ignore-rules` 和只读沙箱的版本。通过 NVM 安装时把实际 Node 目录加入调度器的 PATH。使用该账号可访问的非交互认证或主机凭证管理器。不要在定时命令、Git 或操作日志里写密钥。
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

配置 `notifications.enabled=true` 并提供可信客户端后，定时入口只在本次正式报告写完后调用 `python3 <script> <scenario> --message <摘要>`，包括项目覆盖数、错误分组、分类、次数、最多五条脱敏摘要和流程退出码。`YEYING_DEPLOYER_NOTIFY_SCRIPT`、`YEYING_DEPLOYER_NOTIFY_SCENARIO` 分别覆盖脚本与场景。显式 `false` 始终关闭。通知失败或超过 20 秒会记录 `notification=failed`，保留主流程退出码。不要依靠返回码判断是否送达。

## 两种调度方式选一

管理员预先为实际运行账号准备 `/data/yeying-deployer` 和 `/opt/logs/yeying-deployer`，权限 `0700`。创建私有 `scheduler.log`，权限 `0600`。在主机 logrotate 中配置操作日志轮转阈值和保留期。模板默认每日 23 点，按实际时区以及应用日志轮转窗口调整，日任务建议至少错开两小时。巡检按配置时区的目标日期过滤日志。23 点的运行只覆盖截至当时的当天日志，跨日后不会自动补前一天尾段。需要补查时，在轮转前用 `--date YYYY-MM-DD` 指定日期，先演练再执行。轮转归档不会自动读取。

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
- 退出码 0 表示主流程完成，仍应检查预算跳过、非必需 Project 的重试和日报发送状态。1 表示存在分析失败或未覆盖日志。2 表示配置、锁、运行环境或必需的 Project 同步错误。先检查本机 `scheduler.log` 和 `results/YYYY-MM-DD/summary.md`。修复依赖后可用 `deployer_workflow.py sync --date YYYY-MM-DD` 重试指定日期的 Project 对账。
- 回退时移除本任务的 cron 或执行 `sudo systemctl disable --now yeying-deployer.timer`，等待正在运行的 service 或进程完成。保留最新状态库和报告，恢复已验证的 Skill 和配置，使用相同数据路径和锁。若已产生新观测或任务关联，先核对数据差异，避免用旧备份覆盖或重复建单。演练和单次验证通过后再恢复一种调度方式。无需修改或重启业务服务。
