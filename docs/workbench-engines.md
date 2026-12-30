# 工作台的模型、引擎与检查（1.0.2 起）

按 ⌘2 打开工作台。点输入框上方的「模型与推理」或通讯录旁的齿轮，选择「刷新模型清单」。刷新会重新读取已启用的引擎，包括已配置的自定义 ACP 命令。请只启用可信命令。读取时使用独立临时目录，不附加项目、文献库或任务，不发送测试问题。引擎可能访问自身的在线服务。清单在内存中保留十分钟，「不用的模型」名单即时生效。

| 引擎 | 模型来源 |
| --- | --- |
| Claude Code | 优先通过[用户安装的 Python SDK](Claude-Agent-SDK-核对.md) 获取模型及推理档位，也可使用已装的 Node.js 版 SDK。PaperMap 不打包 SDK。可自行运行 `npm install -g @anthropic-ai/claude-agent-sdk`，或用 `OPC_CLAUDE_SDK_PATH` 指向包目录或 `sdk.mjs`。读取失败时显示原因并提供 Opus、Sonnet 和 Haiku 别名。 |
| Codex | 使用实际对话所用的可执行文件运行 `codex debug models`，失败时尝试本机的 `models_cache.json`。缓存可能已过期。 |
| Antigravity | 先读 `agy models` 的模型和档位组合。连接后以 ACP 会话提供的模型及推理选项为准。 |
| DeepSeek Harness 和其他 ACP | 读取临时会话报告的选项。DeepSeek 没有官方 Key 时，优先使用可选的已登录账号线路。 |

「管理 Agent」显示本机程序路径、版本、登录状态和模型清单状态。同一工具优先使用用户安装目录中的版本。「重新检测」更新程序和登录信息，「刷新模型清单」还会重新向引擎读取模型。无法确认的登录或版本会标为未知。自定义命令不会为检测版本而额外执行。模型是否能调用、额度和计费以服务商响应为准。

沿用 [1.0.2 的操作与权限规则](releases/v1.0.2.md) 和 [1.0.1 的快照与撤销规则](releases/v1.0.1.md)。Codex 会话连续性已完成[初步评估](PaperMap-Codex-app-server-评估-2026-12-22.md)，仍使用单轮执行方式。

## 执行、核对和继续任务

- 「管理 Agent」可以选择 Claude 适配方式。已安装独立 Python SDK 时优先使用它，否则提示并使用本机命令行。「真实健康检查」每次均需确认，会向所选引擎发一条短请求并消耗额度。
- 在可信文件项目中可设完成后检查命令，检查失败会显示输出，不会自动重试。工作台还会把常见的改动声明与检查前快照差异核对。以上提示可能漏报，请以文件差异为准。
- 在「审批与项目规则」可集中处理其他任务的请求，查看或删除已保存的简单命令规则。规则只对指定项目和成员生效。请先确认项目代码可信。
- 一分钟未收到首字会提醒。上次中断的请求可恢复为草稿。已知上下文上限时，占用达到 80% 会提示新开任务。新草稿可编辑，发送前请核对引用内容和权限。
- 展开「执行记录」可查看动作、可用的计时、路径和输出摘要，并进入本轮文件差异。

**平台验证**　已在 macOS 最小 PATH 环境验证四个主要引擎。已加入 Windows 可执行文件发现、含空格路径和中文目录进程通信测试。Windows 真机尚未运行。内置交互终端当前只编译进 macOS 版。

## English

Choose **Refresh models** above the composer or in **Manage agents**. PaperMap reads public metadata in temporary directories, including from enabled custom ACP commands. No task, project or library is attached. Lists are cached in memory for ten minutes and respect excluded models. Claude uses a separately installed Agent SDK and falls back to aliases. Codex falls back to its local cache. Antigravity uses the connected ACP options during a conversation. Local diagnostics show the selected executable and report version and sign-in information when available. Permissions and undo rules are unchanged. Windows terminal behavior and engine discovery on Windows remain untested on hardware.

Use Manage Agents to select the Claude adapter or confirm a single live health check that consumes quota. Trusted projects can run checks after successful turns and compare file claims against snapshots. Review pending approvals across tasks and remove saved rules in the sidebar. Interrupted requests and context handoffs open as editable drafts. Expand individual actions for timing, output and links to file changes. The integrated interactive terminal is currently macOS-only.
