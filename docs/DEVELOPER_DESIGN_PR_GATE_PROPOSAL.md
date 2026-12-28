# `yeying-developer` 实现前设计文档 PR 门禁方案

## 文档状态

本文档是 Project 任务 `313` 的设计方案。需求评审、方案审批和审计记录保存在 Project。本文档只描述 Marketplace 中 `yeying-developer` 与 `yeying-project` 客户端的流程约定，不替代 Project 的任务事实、审批权限或 GitHub 的 PR 状态。

本文档自身先通过独立文档 PR 审查。文档 PR 通过后，才开始实现生命周期门禁、质量检查器和测试变更。

## 背景和目标

当前 Developer 在 Project 方案批准后直接进入实现。这样会把长期设计决策、代码实现和测试混在一个功能 PR 中，造成几个问题：

- 受影响项目的设计没有固定版本，后续审查难以确认实现依据。
- Project 只能记录“方案已批准”，无法证明产品仓库已经审查了对应设计文档。
- 缺少一个机械门禁，执行者可能在设计文档 PR 通过前修改产品代码或测试代码。

目标流程是先在 Project 协作完成需求评审和方案审批，再把方案写入受影响项目的 `docs/`，提交独立文档 PR。文档 PR 通过后，才开始功能实现、测试和功能 PR 交付。

## 事实边界

| 事实 | 权威来源 |
| --- | --- |
| 需求、范围、负责人、任务修订和审批 | Project 任务、讨论和生命周期记录 |
| 设计文档内容和版本 | 受影响项目的 `docs/` 与文档 PR |
| 文档 PR 的 CI、审查、合并和 head SHA | GitHub |
| 功能代码和产品内部测试 | 产品仓库 |
| 跨产品用户流程和 E2E 用例 | 共享 `tester` 仓库 |
| 执行过程和可获得的会话信息 | Project 执行归档 |

本地生命周期文件是恢复和校验快照，不能自行授予审批，也不能把本地 PR 状态当作 GitHub 事实。

## 标准流程

```text
Project 需求评审
  -> Project 方案、验收标准和审批
  -> 更新受影响项目 docs
  -> 独立设计文档 PR
  -> 文档 PR 的适用检查通过并合并
  -> Project 记录设计 PR 通过证据
  -> implementation
  -> 产品代码、产品测试和共享 E2E
  -> 功能 PR
```

### 1. Project 需求和方案

Developer 使用 Project 记录 `analysis` 和 `solution`。方案至少写出范围、非目标、约束、风险、可行方案比较、推荐方案、稳定的验收标准、测试计划、文档影响和回退策略。需要负责人决定的事项必须列出。

方案审批由 Project 负责人完成，Developer 记录审批人和可追溯引用。聊天中的同意或本地 JSON 文件不能代替 Project 审批记录。

### 2. 设计文档 PR

方案审批后，Developer 只修改受影响项目的 `docs/` 设计文档和必要的文档索引。此阶段不得修改产品代码、产品测试、共享 E2E 或部署配置。

设计文档 PR 必须单独提交，并记录以下信息：

```json
{
  "repository": "yeying-community/example",
  "branch": "main",
  "document_paths": ["docs/example-design.md"],
  "commit_sha": "40-character-design-pr-head-sha",
  "url": "https://github.com/yeying-community/example/pull/123",
  "number": 123,
  "state": "merged",
  "ci_status": "passed",
  "review_status": "approved"
}
```

设计 PR 通过条件是 PR 已合并、适用检查通过、Project 记录的 head SHA 与 GitHub 当前记录一致。审查状态作为审计事实一并记录，由仓库合并策略决定是否需要特定审查状态。`state=open`、`ci_status=pending`、`ci_status=failed` 或证据不完整都不能通过门禁。

### 3. 实现前门禁

Project 生命周期在进入 `implementation` 前检查设计文档 PR 证据。检查内容包括：

- 设计文档 PR 记录存在且与任务绑定。
- 仓库使用 `owner/name` 格式，分支是 `main`。
- 文档路径非空，且至少包含一个 `docs/` 路径。
- `commit_sha` 是完整 SHA，PR URL、编号和仓库一致。
- PR 已合并，适用检查通过，review 状态完整记录供审计。
- Project 记录的设计 PR head SHA 与 GitHub 读取到的 PR head SHA 一致。

门禁失败时，任务停留在设计文档交付阶段。Developer 不能进入实现、测试或功能 PR。

### 4. 功能实现和测试

设计 PR 通过后，Developer 在 Project 记录设计 PR 通过证据，再进入 `implementation`。之后才允许修改产品代码、产品内部测试、共享 Tester 用例和部署相关配置。

功能实现和设计文档 PR 分开记录。功能 PR 仍需要完整的 `upstream/main...HEAD` 预检、验证证据、测试结果、commit SHA、PR URL、CI 和 review 状态。

## 失败和恢复

- 设计 PR CI 失败或 review 要求修改时，保留失败证据，回到文档修订，不进入实现。
- 设计文档内容发生实质变化时，保留旧版本并创建新的 Project 方案记录和设计 PR。
- 设计 PR 合并后代码实现前，若 Project 任务修订、范围或审批发生变化，必须重新读取 Project 并评估是否需要新的设计文档 PR。
- 文档 PR 与功能 PR 不能复用同一条记录，避免把后续实现误认为已经完成设计门禁。

## 验收

- Project 能审计需求、方案、审批、设计 PR 和功能 PR 的关联。
- 文档 PR 通过前不能进入功能实现阶段。
- 设计 PR 通过后才能执行产品开发和测试。
- 设计 PR 与功能 PR 的仓库、分支、SHA、URL、CI 和 review 状态分别可追溯。
- 任何项目范围内的实现都经过文档 PR 门禁，不存在仅由本地状态文件声明的跳过路径。
