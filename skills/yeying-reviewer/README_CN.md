# yeying-reviewer

[English](README.md) · [设计](../../docs/REVIEWER_PROPOSAL.md) · [源码移植与许可](references/upstreams.md)

在一台受信任的主机上定期巡检 GitHub 上游仓库的开放 PR，包括未邀请机器人的 Fork PR。每个仓库选用 Codex 或 Claude 初审，可另配复核客户端。控制器核对完整差异，跟踪上次 P0/P1，独立复核候选问题，并决定 GitHub 操作。默认只读。

| 完整评审结果 | 正式评审与检查 | 后续 |
| --- | --- | --- |
| 已独立复现并经复核确认的 P0 或 P1 | REQUEST_CHANGES、failure | 禁止合并，等新提交 |
| 无待核实项，且仅 P2 或无问题 | APPROVE、success | 保留建议，合并模式另查仓库条件 |
| 证据不足、模型失败或无法确定 | 不批准。允许写入且版本仍有效时提交 action_required | 人工核实或下一轮重试 |

P0 指严重资金、数据、权限或可用性事故。P1 包括重要错误、回归或明确缺失的关键验证。P2 是非阻断建议。意见包含位置、触发条件、证据、影响和建议。要求解决所有讨论或未授权读取保护规则时，P2 放在评审摘要并链接代码。

### 配置

把本目录独立安装在 `$HOME/skills/yeying-reviewer`。需要 Linux 或 macOS、Python 3.11+、OpenSSL、Docker、正式评审使用的独立 [GitHub App](https://docs.github.com/apps/creating-github-apps) 和受控模型网关。运行用户须能操作 Docker，请使用隔离的专用主机。无需克隆被审项目。

```sh
cd "$HOME/skills/yeying-reviewer"
umask 077
mkdir -p "$HOME/.config/yeying-reviewer"
cp -n assets/reviewer.toml.example "$HOME/.config/yeying-reviewer/reviewer.toml"
docker build -t reviewer-client:local assets
docker image inspect reviewer-client:local --format '{{.Id}}'
docker network create --driver bridge --internal --subnet 172.28.0.0/24 reviewer-internal
docker network connect --ip 172.28.0.2 reviewer-internal reviewer-gateway
```

最后一条命令假定已运行名为 `reviewer-gateway` 的受信任网关。选择不冲突的私有子网。只允许这个网关接入专用网络，限制主机端口访问。网关必须仅转发获准的模型和接口，替换占位凭据，在出口启用 TLS，禁用请求正文日志和任意转发。Codex 使用 `POST /v1/responses`，Claude 使用 `POST /v1/messages?beta=true`，需支持流式响应和结构化输出。配置模型服务密钥只在网关完成。客户端不挂载主机目录，使用只读根文件系统、临时工作区和非特权用户，每轮限时 300 秒。禁止加载未经检查的镜像。

`--config PATH` 优先于 `~/.config/yeying-reviewer/reviewer.toml`。不读取个人 GitHub 或客户端登录配置。配置文件和 App 私钥权限设为 600。将私钥从 App 设置下载到示例指定的位置，替换[模板](assets/reviewer.toml.example)全部示例值。每个 `[[repositories]]` 对应一个明确的仓库和目标分支。

| 字段 | 来源与默认值 |
| --- | --- |
| name、id、base_branch | 上游 owner/repo、数字仓库 ID 和准确分支。必填。通过 GitHub 仓库 API 核对 |
| auth | 默认 app。公开仓库可显式选择 public，强制匿名 GET 和 dry_run，禁止提供 App 字段或访问保护规则 |
| app_id、installation_id、bot_id、key | app 模式必填。App 设置、仓库安装记录、`GET /users/APP-SLUG[bot]` 的数字 ID 和私钥路径，支持 `~` |
| mode、read_protection | 默认 dry_run、false。review 提交评审和检查，merge 另行授权合并。读取保护规则需 Administration 只读 |
| engine、model、image | 必填。codex 或 claude、已授权模型名称和构建得到的 sha256 镜像 ID。失败不切换供应商 |
| network、gateway_name、gateway_ip、gateway_port | 必填。专用内部桥接网络、网关容器名、静态 IPv4 地址和 HTTP 端口 |
| policy、rules、max_bytes | 必填的策略版本、从基线 SHA 读取的规范路径列表，默认空列表，完整输入上限默认 96000 字节 |
| checks、merge_method | 检查名称到 GitHub App 数字 ID 的映射，默认空。合并要求非空且覆盖仓库必需检查。机器人自身检查自动加入。默认 squash，也可用 merge 或 rebase |

App 仅安装到获准仓库，禁用绕过保护。最低读取 Metadata、Contents、Pull requests、Checks、Commit statuses。review 增加 Pull requests 和 Checks 写入。merge 还需 Contents 写入和 `read_protection = true`，控制器仅在准备合并时另取内容写令牌。不得使用贡献者身份自审。

#### 公开仓库试运行

使用配置模板时，为对应仓库设置 `auth = "public"`，删除 app_id、installation_id、bot_id 和 key。保留 `mode = "dry_run"` 及 `read_protection = false`。此模式只读取公开仓库，不使用个人 GitHub 凭据，也不能执行 GraphQL 或写操作。匿名请求配额按出口 IP 共享，建议从单仓每 15 分钟一次开始，按 PR 数量和限流记录调整。需要评审私有仓库或发布结果时，换用独立 App 并重新核对授权。

如已获准使用社区 Router，可使用 [Codex 转发示例](assets/router_gateway.py)。在专用网关容器内运行 `python3 -I router_gateway.py INTERNAL_IP PORT MODEL`，通过标准输入第一行提供 Router 专用密钥。使用只读文件系统，绑定客户端内部网络地址，不映射主机端口。仅网关容器另接受控出口网络。它固定转发至 `https://router.yeying.pub/v1/responses`，只接收配置模型的文本流请求，剔除客户端工具声明。不要把密钥放进启动参数、镜像或评审容器。该示例仅用于 Codex。运行前通过模型目录确认账号可以使用该模型。

### 复核和人工处理

复核时必须给出反例和证据。即使两次模型判断相同，缺少独立复现的 P0/P1 也只进人工核实清单。没有已证实的阻断问题时，待核实项使评审保持 `PENDING`，不提交正式 Review，也不合并。若另有已证实的阻断问题，只发布已确认的意见，保留待核实清单。

| 可选配置 | 用途 |
| --- | --- |
| `[repositories.verifier]` | 默认使用初审客户端新开会话。独立复核必须显式指定 engine、model、image、network、gateway_name、gateway_ip 和 gateway_port。可使用第二个 Codex 模型或 Claude。先确认两个服务均获准处理代码，任一调用失败都暂停 |
| `batch_bytes` | 默认 0，整份提交一组。正数按文件 JSON 字节数顺序分组，最多 8 组，文件不拆分。每组的规则、文件清单、差异和复核信息合计仍受 max_bytes 限制。缺组、缺少关键跨文件材料或版本不符均不通过 |
| `contracts` | 默认空。最多 20 条由维护者指定的本地配置约束。每条包含 path、嵌套键名数组 key、标量 equals 和 severity。只使用公开的非敏感期望值。参见[模板](assets/reviewer.toml.example) |

当前程序可独立复现 JSON/TOML 配置回归。它按固定 SHA 读取共同祖先和当前提交，检查指定路径的原值是否符合约定、现值或类型是否变化、文件或字段是否被删除。只对原本满足约束的回归生成独立证据。约束与模型意见不一致时转人工。程序不会运行 PR 里的代码或模型指定的命令。其他业务逻辑问题需要人工复现，未配置约束时模型提出的 P0/P1 均需人工核实。

`status` 中的 counts 只统计已确认的问题，manual_count 单独记录待核实数。使用 status 返回的完整 version 在本机检查回执。核对待核实原因、触发条件、反例与实际证据后，由维护者在原 PR 独立处理。推送修复提交后重新评审，并复查历史问题。单纯重复调度不会发布待核实意见。资料不全的诊断与有效回执分开存储。

```sh
python3 scripts/reviewer.py explain --repo example-org/sample --number 7 --version "$VERSION"
```

### 单个 PR 试运行

首次写入用独立私有配置目录，避免定时任务加载试验配置。只给测试仓库安装 Reviewer App，不复用贡献者凭据。在对应 `[[repositories]]` 内、任何子表之前，填写维护者指定的 PR 编号、目标分支当前 SHA 和 Fork 提交 SHA。两者都取自 GitHub PR 详情，均为 40 位小写十六进制值。

```toml
trial = { number = 7, base = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", head = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb" }
```

保留 `mode = "dry_run"`，先检查 App、隔离客户端和试运行范围。把下列示例仓库、编号和配置路径换成实际值。

```sh
cfg="$HOME/.config/yeying-reviewer-trial/reviewer.toml"
python3 scripts/reviewer.py --config "$cfg" doctor --dry-run
python3 scripts/reviewer.py --config "$cfg" preflight --repo example-org/sample --number 7 --target review
python3 scripts/reviewer.py --config "$cfg" preview --repo example-org/sample --number 7
```

`preflight` 强制使用只读令牌，不调用模型。它核对 App 安装权限、PR 范围、当前提交和评审及检查的读取能力。缺少的授权见 `missing_permissions`。预检成功只表明这些前提满足，不能证明 GitHub 接受写入。试运行期间自动发现只选择指定 PR，手动指定另一编号或版本变化均停止新写入。若存在待对账记录，先用原试运行编号和版本执行只读对账。

1. 取得测试评审授权后，在独立配置中切换到 `review`，保留 `trial`，执行 `python3 scripts/reviewer.py --config "$cfg" run --repo example-org/sample --number 7`。核对 Review 作者、提交、行内评论、Check Run 所属仓库及结论。重复执行应复用回执。单行配置回归可行内定位，位置不唯一或差异经过重建时放入摘要。
2. 推送修复后确认原配置停止写入，检查 GitHub 的旧审批处理，再确认新版本并更新 `trial`。正式合并另需授权。先用同一条预检命令改为 `--target merge`，核对 Contents 写权限、受信任 CI、基线和保护规则。要求审批的分支需启用撤销过期审批或要求最近推送获批。机器人发起的未解决讨论一旦有回复也会阻止合并。
3. 仅在获准合并该版本时改为 `merge` 并执行同一条 `run`。普通合并方法须同时满足仓库与分支规则。队列要求本机器人检查时暂停入队，因为控制器尚未提供合并组检查。核对实际合并时间与提交，入队后继续跟踪。结束时恢复 `dry_run`。删除 `trial` 会把配置模式扩展到该分支的所有符合条件的 PR，须单独确认部署范围。

### 运行与恢复

```sh
python3 scripts/reviewer.py doctor --dry-run
python3 scripts/reviewer.py preview --repo example-org/sample --number 7
python3 scripts/reviewer.py run --dry-run
python3 scripts/reviewer.py status
python3 scripts/reviewer.py recover --repo example-org/sample --number 7
python3 -m unittest discover -s tests -v
```

`doctor` 核验 App、目标、列表和客户端版本。`preview` 展示单个 PR 的评审草稿，`run` 按配置执行一轮。两种演练都会向授权模型发送差异。`--dry-run` 只能收紧权限。退出码 0 表示本轮处理完成，1 表示仍有阻断或失败，2 表示配置或初始化错误。

确认授权后可将以下一行加入该用户的 crontab。确保 cron 的 PATH 包含 Python、OpenSSL 和 Docker，日志文件位于私有目录并定期轮转。

```cron
*/5 * * * * umask 077 && cd "$HOME/skills/yeying-reviewer" && python3 scripts/reviewer.py run >> "$HOME/.config/yeying-reviewer/run.log" 2>&1
```

- 配置旁的 `state/receipts.sqlite` 保存私有回执、写入意图和审计。每个仓库和 PR 在单机加锁。`status` 展示最近 100 条中的匹配项，包含提交、模型、可获得的原生会话、问题数量、检查和合并结果。严禁公开回执或私有代码。
- 版本包含基线、源提交、共同祖先、差异摘要、策略、客户端和模型。变更后重新评审，单纯 CI 变化复用完整结果。超时后自动回读，`recover` 也可只读对账。不能确认远端结果时暂停，保留数据库并由维护者核实。明确拒绝后修复权限再运行。限流遵守服务端等待时间。
- 完整检查全部分组，超预算不抽样。尝试按固定版本从 GitHub 文件内容补全缺失文本。二进制、纯重命名、无法还原或统计不符的变更交人工。合并要求检查来源、审批、代码所有者、讨论、冲突和保护规则全部通过。普通合并需要严格同步且基线为共同祖先。队列交 GitHub 原生验收合并组，入队后继续查合并回执。无法识别来源的传统状态检查、未配置的额外要求或同名冲突会阻止自动合并。
- 上线按仓库依次验证演练、正式评审、自动合并。先在获准测试仓库验证真实模型质量、跨 Fork 审批与检查可见性、新提交使旧审批失效、突发并发和队列必需检查。不要将只在 PR 上运行的检查设为合并组必需检查。停止时暂停 cron，切回只读，撤销授权并保留审计。已入队项目由维护者单独核对和处理。
