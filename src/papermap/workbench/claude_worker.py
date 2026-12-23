"""Private stdin/stdout bridge. Run with an isolated, user-installed Python SDK."""
import asyncio
import json
import os
import sys


def emit(kind, **fields):
    print(json.dumps({"kind": kind, **fields}), flush=True)


def read():
    raw = sys.stdin.buffer.readline(4 * 1024 * 1024)
    if not raw:
        raise EOFError
    return json.loads(raw)


async def main():
    from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient,
                                  HookMatcher, PermissionResultAllow, PermissionResultDeny,
                                  ResultMessage, TextBlock, ToolResultBlock, ToolUseBlock, UserMessage)
    from claude_agent_sdk.types import StreamEvent

    listing = len(sys.argv) > 2 and sys.argv[2] == "models"
    req = {} if listing else read()
    gate = asyncio.Lock()

    async def approve(name, args, context):
        async with gate:
            emit("permission", name=name, args=args)
            reply = await asyncio.to_thread(read)
            if reply.get("allow") is True:
                return PermissionResultAllow(updated_input=args)
            return PermissionResultDeny(message="Denied by PaperMap")

    async def ask_first(data, tool_id, context):
        # Even tools the CLI would normally auto-approve must reach the host.
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask"}}

    machine, coding = req.get("machine"), req.get("coding")
    tools = ["Read", "Glob", "Grep"] if req.get("project") or machine else []
    if coding or machine:
        tools.extend(["Edit", "Write", "Bash"])
    extra = {"no-session-persistence": None, "disable-slash-commands": None}
    if not machine:
        extra.update({"safe-mode": None, "restricted": None})
    gated = coding and not machine
    options = ClaudeAgentOptions(
        cwd=os.getcwd(), cli_path=sys.argv[1], add_dirs=req.get("dirs", []),
        tools=tools, setting_sources=[], strict_mcp_config=True, extra_args=extra,
        permission_mode="bypassPermissions" if machine else "default" if gated else "dontAsk",
        can_use_tool=approve if gated else None,
        hooks={"PreToolUse": [HookMatcher(hooks=[ask_first], on_failure="block")]} if gated else None,
        model=req.get("model") or None, effort=req.get("effort") or None,
        include_partial_messages=True, verbatim_prompts=True,
    )
    async with ClaudeSDKClient(options=options) as client:
        if listing:
            info = await client.get_server_info()
            print(json.dumps((info or {}).get("models", [])), flush=True)
            return
        while True:
            prompt = (await asyncio.to_thread(read))["query"]
            await client.query(prompt)
            streamed, model, tools_by_id = False, "", {}
            async for msg in client.receive_response():
                if getattr(msg, "parent_tool_use_id", None):
                    continue
                if isinstance(msg, StreamEvent):
                    delta = msg.event.get("delta") or {}
                    if delta.get("type") == "text_delta" and delta.get("text"):
                        emit("text", text=delta["text"])
                        streamed = True
                elif isinstance(msg, AssistantMessage):
                    model = msg.model
                    for block in msg.content:
                        if isinstance(block, TextBlock) and not streamed:
                            emit("text", text=block.text)
                        elif isinstance(block, ToolUseBlock):
                            tools_by_id[block.id] = block.name
                            hint = block.input.get("file_path") or block.input.get("command") or ""
                            emit("tool", id=block.id, name=block.name, hint=str(hint)[:240])
                    streamed = False
                elif isinstance(msg, UserMessage) and isinstance(msg.content, list):
                    for block in msg.content:
                        if isinstance(block, ToolResultBlock):
                            name = tools_by_id.pop(block.tool_use_id, "")
                            emit("finished", id=block.tool_use_id, failed=bool(block.is_error),
                                 output=str(block.content or "")[:1500] if name == "Bash" else "")
                elif isinstance(msg, ResultMessage):
                    if msg.is_error or msg.subtype != "success":
                        emit("error", message=str(msg.result or msg.errors or msg.subtype)[:1000])
                        return
                    usage = {}
                    try:
                        data = await asyncio.wait_for(client.get_context_usage(), timeout=3)
                        usage = {"used": data["totalTokens"], "limit": data["maxTokens"]}
                    except Exception:
                        pass  # Older CLIs may not expose context usage.
                    emit("done", model=model, usage=usage, result=msg.result or "")
                    break


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except EOFError:
        pass
    except Exception as exc:
        print(str(exc)[:800], file=sys.stderr)
        sys.exit(1)
