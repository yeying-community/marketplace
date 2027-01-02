# 夜莺 Router 模型目录维护

[English](README.md)

在 Router 仓库中使用 `$yeying-router`，按 [模型目录维护约定](references/router-catalog-contract.md) 核验供应商模型、价格、能力、端点和生命周期。服务器可以从本 Skill 直接运行一次巡检，由主机的 cron 定期调用。安装 Skill 本身不会创建或启用定时任务。

## 安装到服务器

用专用普通账号操作。需要 Bash、Python 3.10+、Git、符合 Router `go.mod` 的 Go 工具链、可非交互运行的 Codex CLI，以及支持搜索和读取官网的 MCP 工具。下面是首次安装示例，在已评审的 Marketplace 仓库根目录执行。已有 Skill 或配置时先核对版本，保留私有配置。

```bash
umask 077
install -d -m 700 ~/.codex/skills ~/.config/yeying/router ~/.local/state/yeying/router-catalog
chmod 700 ~/.codex
cp -R skills/yeying-router skills/yeying-github ~/.codex/skills/
cd ~/.codex/skills/yeying-router
test -e ~/.config/yeying/router/catalog.json || install -m 600 assets/catalog.json.example ~/.config/yeying/router/catalog.json
```

正式交付用 Linux bubblewrap 隔离生成的 Go 测试。以 Debian 或 Ubuntu 为例，管理员可安装 `bubblewrap`、`build-essential`（SQLite 需要 C 编译器）和 `cron`。把 Go 安装在 `/usr/local/go` 或 `/usr` 下。用运行账号检查创建隔离命名空间的权限，下面第一条命令应正常退出。只读演练无需 bubblewrap。

```bash
bwrap --unshare-all --ro-bind /usr /usr --ro-bind /lib /lib --ro-bind-try /lib64 /lib64 -- /usr/bin/true
go version
```

为此账号准备专用的 Router 本地仓库。把 `YOUR_FORK` 换成 GitHub 个人账号，并为该运行账号配置全局 Git 提交姓名和邮箱。不要使用线上服务目录或日常开发仓库。

```bash
mkdir -p ~/code
git clone --branch main https://github.com/YOUR_FORK/router.git ~/code/router-catalog
git -C ~/code/router-catalog remote add upstream https://github.com/yeying-community/router.git
git -C ~/code/router-catalog fetch upstream main
git -C ~/code/router-catalog var GIT_AUTHOR_IDENT
(cd ~/code/router-catalog && go mod download)
```

### 配置

编辑 `~/.config/yeying/router/catalog.json`。每次调用重新读取，显式 `--config <文件>` 优先。路径可以是绝对路径或以 `~/` 开头的路径，`~` 对应运行账号。模板见 [assets/catalog.json.example](assets/catalog.json.example)。

| 字段 | 含义和默认值 |
| --- | --- |
| `schema_version` | 必填，当前为 `1` |
| `router_repo` | 专用仓库根目录，要求干净的 `main`、个人 `origin` 和社区 `upstream` |
| `provider_scope` | 可选，填写非空、不重复且存在于当前 Router 目录中的规范 provider ID 列表。省略时保持全目录行为，见[供应商范围](references/provider-scope-and-dual-host.md) |
| `provider_rotation` | 默认 `all`，作用于配置范围内的供应商。设为 `weekly` 后，每次仅核验上海时间当天的一组 |
| `state_dir`、`lock_file` | 仓库外的私有回执目录和非阻塞锁。目录权限为 `0700` |
| `codex_command`、`codex_home` | 用 `command -v codex` 确认实际执行路径。私有 `CODEX_HOME` 目录权限为 `0700`，包含两个 Skill、模型认证和 MCP 设置 |
| `search_mcp_server` | 改为该账号已启用的搜索 MCP 服务名。搜索网关须能检索官方域名，还需要可读取原文的工具 |
| `github_config` | `yeying-github` 私有 TOML，权限为 `0600`。示例使用 `~/.yeying/skills/github/config.toml` |
| `timeout_seconds` | Codex 超时，默认 3600 秒，允许 60–14400 秒。样例为 7200 秒 |
| `max_log_bytes`、`retention_runs` | Codex 单个输出文件的停止阈值默认 16 MiB，允许 1–100 MiB。默认保留 60 次运行，允许 2–365 次 |
| `model`、`reasoning_effort` | 可选，省略时沿用 Codex 设置。推理强度可选 `low`、`medium`、`high`、`xhigh` |

- 以运行账号完成 Codex 登录，用 `codex login status` 验证。自定义 `codex_home` 时，安装目录、登录、MCP 设置和下方命令都要使用同一 `CODEX_HOME`。
- 在该账号的 Codex 中接入搜索网关。例如选择 Brave Search 时，从 [Brave 控制台](https://api-dashboard.search.brave.com/login) 申请密钥，配合网页抓取工具。参考[网关配置示例](references/server-runbook.md#search-gateway)。单独配置 Router 模型转发地址不能提供官网检索。
- 按已安装的 [yeying-github 配置说明](../yeying-github/references/configuration.md) 准备个人 Fork 写入和社区 PR 读写权限，以及两端的检查状态读取权限。两端 Git 还需支持非交互拉取。密钥留在私有配置中，不写入仓库、命令或 crontab。不要提供生产数据库凭据。

### 预检与演练

在已安装的 `yeying-router` 目录执行。预检会检查仓库、配置权限、Skill 文件和 MCP 启用状态，列出本地供应商数量。正式运行前确认 `missing_verification_commands` 为空。实际搜索、官网读取和证据覆盖需要通过演练复核。

```bash
cd ~/.codex/skills/yeying-router
python3 scripts/catalog_cycle.py doctor
python3 scripts/catalog_cycle.py plan
bash scripts/catalog-scheduled.sh --dry-run
python3 scripts/catalog_cycle.py status
```

演练从本地 `main` 创建临时副本，调用模型并写入私有回执，不提交或发布。正式运行会在临时副本中拉取远端，结束后清理副本，原仓库保持不变。核对 `state_dir/runs/<run_id>/receipt.json` 中的供应商清单、查询、官方链接和核验时间。检索不完整时应为 `blocked`，不得把接口缺失当成模型下线，也不得把未知价格写为零。

**下面是正式执行，可能提交代码并创建或更新 PR。** 确认账号和交付范围后，先执行一次，检查测试结果、完整差异和 PR head。

```bash
bash scripts/catalog-scheduled.sh ~/.config/yeying/router/catalog.json
python3 scripts/catalog_cycle.py status
```

这等价于直接执行 `python3 scripts/catalog_cycle.py --config ~/.config/yeying/router/catalog.json run`。有确证变更时，生成增量 JSON、唯一且幂等的 migration、测试和核验记录。通过 `go test ./internal/admin/model` 和发布预检后，用 `yeying-github` 从个人 `main` 向社区 `main` 交付 PR。无变化时不创建空 PR。不合并、不执行生产迁移，不修改人工维护的渠道价格、启停、端点和分组路由。

### 供应商范围与双机部署

`provider_scope` 可为每台主机指定 provider ID 白名单，`all` 和 `weekly` 只作用于该范围。`doctor`、`plan`、运行回执和 `status` 会显示生效范围及其摘要。两台主机的私有配置、周轮换状态、回执和锁必须独立。已有周轮换状态的主机首次启用范围时，改用新的 `state_dir`。国内与非国内初始分组、共享 Fork 调度、发布竞争保护和恢复步骤见[供应商范围与双机运行](references/provider-scope-and-dual-host.md)。

### 每周覆盖一次

在私有配置中加入 `"provider_rotation": "weekly"`。用 `plan` 查看周一到周日的分组和当天的 `selected`，无需调用模型。每家供应商每周只分配一天，每天的家数最多相差一家，同等条件下优先分散模型较多的供应商。以 22 家为例，一天核验 4 家，其余六天各 3 家。

以启动时的上海日期选组，跨午夜不换组。每周首次正式执行从更新后的目录确定本周分组，并将目录计数和生效范围写入 `state_dir/provider-week.json`。周内重试沿用原组。未配置范围时，新增供应商列入 `deferred`，下周纳入。配置范围后，新供应商需先分配到一台主机的名单。预览与演练使用本地目录，不会提前固定分组。当日供应商已移除或缺少证据时停止交付。当天的 `no_change` 仅代表当组，核对整周覆盖时要检查七天的正式回执，漏跑或失败不算完成。

### 配置定时执行

以下是运行账号的 **用户 crontab** 示例，使用 `crontab -e` 添加，不带用户名列。示例为上海时间每天 23:00，请按主机窗口调整。确认 cron 支持 `CRON_TZ`，否则按主机时区换算。把实际的 Go、Node、Codex 和 MCP 工具目录加入 `PATH`。

```cron
SHELL=/bin/bash
PATH=/usr/local/go/bin:/usr/local/bin:/usr/bin:/bin
CRON_TZ=Asia/Shanghai
0 23 * * * umask 077 && bash "$HOME/.codex/skills/yeying-router/scripts/catalog-scheduled.sh" >> "$HOME/.local/state/yeying/router-catalog/scheduler.log" 2>&1
```

每个控制器配置只添加一条任务。同一台主机上的手工运行和定时运行由本地文件锁避免重叠。两台主机共用 Fork 时，需要按[供应商范围](references/provider-scope-and-dual-host.md)配置互斥范围、错开时段并处理远端 head 冲突。用 `crontab -l` 确认条目，首次触发后检查 `scheduler.log`、`status` 和本次回执。为调度日志单独配置轮转。停用时在 `crontab -e` 中删除这一行即可。故障处理及自定义路径见[服务器手册](references/server-runbook.md)。
