# 组件移植与许可

下表各行的链接固定到所用 Git 提交。分发文件均有本地改动，许可正文随目录保留。没有打包第三方插件的自动发现入口。

| 原始文件与版本 | 本地文件与改动 | 许可 |
| --- | --- | --- |
| [Anthropic code-review](https://github.com/anthropics/claude-plugins-official/blob/c9308d8f85c0dd11919e9c9620743e5246980241/plugins/code-review/commands/code-review.md) | [instructions.md](instructions.md) 将初筛、规范范围、逐项复核与误报过滤改为中文两阶段指令。删除固定模型、工具写入、已有评论即跳过的规则 | [Apache-2.0](licenses/Anthropic.txt) |
| [Sentry code-review](https://github.com/getsentry/skills/blob/6bc9c0e69772c3511c424a063e78f396566927dd/skills/code-review/SKILL.md) | [instructions.md](instructions.md) 将清单改写为社区项目的运行、兼容性、副作用、性能和测试检查项 | [Apache-2.0](licenses/Sentry.txt) |
| [PR-Agent git_patch_processing.py](https://github.com/qodo-ai/pr-agent/blob/dc8d4aedd95886ac6a03e567144f8dd20b6a8934/pr_agent/algo/git_patch_processing.py) 与 [tests/unittest](https://github.com/qodo-ai/pr-agent/tree/dc8d4aedd95886ac6a03e567144f8dd20b6a8934/tests/unittest) 下的 test_diff_eof_marker_literals.py、test_hunk_header_parse_guard.py、test_numbered_hunk_rendering.py | [review_core.py](../scripts/review_core.py) 提取 RE_HUNK_HEADER、split_diff_lines、extract_hunk_headers 和 EOF 标记，扩展左右行号与覆盖校验。[test_evidence.py](../tests/test_evidence.py) 将多块、EOF 字面量、异常块头用例改为 unittest，遇到损坏直接阻止批准 | [MIT · The PR Agent](licenses/PR-Agent.txt) |
| [Claude Code Action inline-comment-buffer.ts](https://github.com/anthropics/claude-code-action/blob/b4703608000d30d6a111cd21abd87d051ab75da9/src/mcp/inline-comment-buffer.ts) 与 [inline-comment-buffer.test.ts](https://github.com/anthropics/claude-code-action/blob/b4703608000d30d6a111cd21abd87d051ab75da9/test/inline-comment-buffer.test.ts) | [review_core.py](../scripts/review_core.py) 的 remaining_comments 将 removeBufferedComment 移植为 Python，保留逐字段匹配和去除所有副本，增加提交、评审、身份、差异侧和问题标记。[test_evidence.py](../tests/test_evidence.py) 验证同名不同评论及重复项 | [MIT · Anthropic](licenses/Claude-Code-Action.txt) |
| [社区 yeying-github](https://github.com/yeying-community/marketplace/blob/f51dd7da31a599c3ac205acd14b89b413f19309a/skills/yeying-github/scripts/github_review.py) | [github_api.py](../scripts/github_api.py) 与 [review_core.py](../scripts/review_core.py) 适配拒绝重定向、按连接独立分页与脱敏逻辑，移除本地 Fork 假设，用安装令牌限定单一上游 | Marketplace MIT |

升级时先核对上游许可和归属变动，再对照固定文件的差异。重跑离线测试、历史 PR 只读回放和两个隔离客户端的协议联调。变更评审策略时更新配置中的 policy。
