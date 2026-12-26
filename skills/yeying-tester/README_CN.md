# 夜莺 Tester 技能

[English](README.md)

使用 `$yeying-tester` 汇总 Tester 发布质量、审查 E2E 用例和配置、排查运行批次、分析稳定性，以及按随附规范设计用例。新增有界维护命令，支持无交互分析，以及显式配置后的源码修复、验证与 PR 交付。

### 配置

使用支持 `/api/v1/analysis/` 的 Tester 版本。用管理员钱包登录 Tester，在 **Skill 分析 Token** 中生成只读 Token。创建 `~/.config/yeying/tester.json`，填入 Tester 站点和生成的 Token，并用 `chmod 600 ~/.config/yeying/tester.json` 限制文件权限。

```json
{
  "url": "https://tester.tidukongjian.com",
  "token": "<管理员生成的只读 Token>"
}
```

每次运行命令都会重新读取配置。本机回环地址支持 HTTP。已有脚本和 CI 可继续同时设置 `YEYING_TESTER_URL` 和 `YEYING_TESTER_TOKEN`。两个变量都有值时优先使用这对环境变量，否则从文件读取站点和 Token。显式传入 `tester.py --config <json>` 会覆盖环境变量凭证。

在技能目录执行 `python3 scripts/tester.py overview` 验证访问。管理员可在相同面板撤销 Token。报告链接使用已授权的钱包会话打开。

### 维护执行

从[配置样例](assets/maintenance.json.example)创建独立的私有 `~/.config/yeying/tester/maintenance.json`。配置模型认证、仓库范围、验证命令或 GitHub 交付前，先阅读[维护手册](references/maintenance.md)。模型阶段需要 Python 3.10 以上、Git、可用 Codex CLI 和 Linux bubblewrap。证据采集只依赖 Python 标准库。

```bash
python3 scripts/maintenance.py doctor
python3 scripts/maintenance.py run --collect-only
python3 scripts/maintenance.py verify-project warehouse
python3 scripts/maintenance.py run --project router
python3 scripts/maintenance.py status
```

命令单次执行后退出，不安装或启用调度器。默认只分析。源码修复与 GitHub 交付需要显式配置、新鲜且通过的真实服务 E2E 证据，以及独立的 `yeying-github` 凭证。模型不接收 Tester Token 或 GitHub 凭证，已有源码工作区与生产部署保持原样。

失败导出通过新增 `/failures` 分析接口读取。旧版 Tester 可以显式配置本机 `published_report_root`，兼容读取已脱敏的项目 CSV。导出缺失时保留证据不可用状态，不读取私有原始日志作为替代。`projects.<name>.repositories` 声明完整依赖，`writable_repositories` 声明允许修复的仓库。依赖仓库或共享 Tester 代码发生变更时，必须为受影响项目提供新鲜真实 E2E 验证。

`verify-project` 独立验收社区 main 的整个项目，不调用模型或发布 PR。源码验收需要批次锁、已安装的 Tester、随包浏览器、Node 和对应中间件。配置就绪后仍需实跑。Node 的临时数据库断连及真实机器人投递需要按维护手册显式启用。

执行 `python3 -m unittest discover -s tests -v` 验证维护控制器。这些框架测试不能代替社区产品真实 E2E。[开源方法来源](references/upstream-methods.md)保存了参考版本和适用边界。
