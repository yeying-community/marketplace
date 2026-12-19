# 夜莺 Project 协作

[English](README.md)

`yeying-project` 让 Codex、Claude 等兼容 Agent Skill 的工具，按 Project 任务协作并记录分析、方案审批、验证、PR 和执行归档。

### 安装与使用

将 `skills/yeying-project/` 安装到 Agent 的 Skill 目录并重新加载。常见位置：

- Codex：`~/.codex/skills/yeying-project/`
- Claude Code：`~/.claude/skills/yeying-project/`

直接告诉 Agent 任务即可，例如：

- “使用 yeying-project 处理 Project 任务 178，先读取任务和讨论，整理方案与验收标准，等待评审通过后再开发。”
- “把当前已评审的社区文档同步到 Project 文件柜，并核对回读内容。”

### 配置

默认配置文件：`~/.yeying/skills/project/config.toml`

```toml
[project]
url = "https://project.example.com"
access_key = "yyak_..."
secret_key = "<创建时显示一次>"

[agent]
access_key = "yyak_..." # 可选的 Agent 执行令牌
secret_key = "<创建时显示一次>"

[tester]
path = "../tester" # 可选；相对当前产品项目根目录
```

配置选择优先级：命令行 `--config` → `YEYING_PROJECT_CONFIG` → 默认配置文件。`YEYING_PROJECT_URL`、`YEYING_PROJECT_AK` 和 `YEYING_PROJECT_SK` 可分别覆盖 TOML 对应字段。依赖：Python 3.9 或更高版本；Python 3.9/3.10 还需要 `tomli`。

在 Project 的“设置 → 访问令牌”创建常规令牌，并选择你已加入的项目。需要本地 Agent 领取和回报执行时，另建一个勾选“Agent 执行”的令牌并放入 `[agent]`。该令牌不能编辑任务、创建运行、变更状态、评论或访问文件柜。只有需要管理文件柜时才授予常规令牌文件柜权限。将 Access Key 和 Secret Key 保存到配置文件；Secret Key 关闭创建窗口后无法再次查看。保护凭证文件：

```bash
mkdir -p ~/.yeying/skills/project
chmod 700 ~/.yeying/skills/project
chmod 600 ~/.yeying/skills/project/config.toml
```

在 Skill 目录执行只读连通性检查：

```bash
python3 scripts/project_api.py projects
```

### 工作边界

- 方案须在 Project 留有可追溯的批准记录后才能开始实现；完成验证、PR 记录和执行归档后才能标记任务完成。
- 不要把 AK/SK 写入仓库、任务评论或执行归档；不得声称归档了 Agent 未提供的隐藏提示或推理。
- 跨产品 E2E 用例使用共享 `tester` 仓库；`[tester].path` 仅在需要时配置。

### 进阶说明

- [Skill 执行说明](SKILL.md)
- [任务生命周期](references/lifecycle.md)
- [执行归档与恢复](references/execution-archive.md)
- [文件柜文档同步](references/document-sync.md)
- [API 与认证](references/api.md)
- [本地 Agent 执行接口](references/execution-api.md)

将本机测试、构建或部署命令交给 Project 运行时，使用执行接口中记录的 `project_execution_supervisor.py`。任务暂停、修订变化或控制面连续不可用时，它会停止受监督的进程 session，并且不会自动重跑遗留命令。
