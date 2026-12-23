# Claude Agent SDK 接入核对（2026-12-22）

## 接口与实测

对照 [Anthropic Python 参考](https://code.claude.com/docs/en/agent-sdk/python) 和本机 Python SDK 0.2.201、Claude Code 2.1.353。只开临时会话、未发送任务时，`get_server_info()` 的原始响应有 `models` 和每项的 `supportedEffortLevels`。只保留 HOME 和系统 PATH 的隔离实验返回 5 个别名。按 PaperMap 的环境白名单、模拟访达最小 PATH 启动，返回 13 个选项，与本机 TypeScript SDK 一致。原始响应含账号字段，工作台只取模型。Python 读取失败时再尝试已装的 TypeScript SDK，最后明确提示并回退别名。

持续会话使用 `ClaudeSDKClient`，启用流式文本和逐字传递（最低 CLI 2.1.248），忽略推理块。编码项目用 PreToolUse 强制询问，再由 can_use_tool 交给工作台。临时目录实测允许和拒绝一次无文件写入的 printf 命令，下一轮均能回答上一轮指定的代号。中断由进程监督器关闭进程树。保留会话仅限同一个在运行的客户端，切换权限、改项目或模型、附资料、多人任务结束、全权限轮结束、停止或超时会回收。禁止写入 CLI 会话文件，进程退出后按工作台保存的有限对话回顾续接。未开启落盘 resume 或 fork_session。

## 许可与身份

- [Python 仓库许可](https://github.com/anthropics/claude-agent-sdk-python/blob/main/LICENSE) 与安装包 LICENSE 均为 MIT。[SDK 仓库说明](https://github.com/anthropics/claude-agent-sdk-python#license-and-terms) 另列服务条款，wheel 带有 Claude Code。没有查到将 CLI 视作 MIT 代码任意再分发的授权。[Claude Code 法律说明](https://code.claude.com/docs/en/legal-and-compliance) 对在产品中运行或预装有独立条件。安装包排除整个第三方 SDK 和 CLI，桥接脚本只指定本机原版 CLI。
- **作者本人使用。** [官方订阅说明](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan) 说明自行登录计划时 SDK 和命令行使用可计入订阅限额。用户可在本机原版 Claude Code 官方流程自行登录。未查到个人开发者因此有权提取或转交 OAuth 凭据的例外。PaperMap 不提供 Claude.ai 登录、提取令牌或代理认证。
- **分享给朋友。** [认证与凭据规则](https://code.claude.com/docs/en/legal-and-compliance#authentication-and-credential-use) 区分用户自行登录原版程序和第三方代用户路由。开发产品应使用 Claude Console API Key 或受支持的云服务，第三方不能在应用内提供 Claude.ai 登录、收集凭据、共享订阅、代付或转售。朋友自行安装并认证原版程序，按自己的协议和额度使用。未查到免费分享可豁免商业条款的规定。发布前应核对适用的[商业条款](https://www.anthropic.com/legal/commercial-terms)及品牌要求，有疑问请向 Anthropic 核实。
