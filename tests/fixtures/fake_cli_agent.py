"""Offline one-shot Codex / Claude Code stand-in. Never reads a real library or calls a provider."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def emit(kind, **fields):
    print(json.dumps({"type": kind, **fields}, ensure_ascii=False), flush=True)


def main():
    claude = "-p" in sys.argv
    controlled = "--input-format" in sys.argv and claude
    prompt = json.loads(sys.stdin.readline())["message"]["content"] if controlled else sys.stdin.read()
    task = prompt.rsplit("\n---\n\n", 1)[-1].strip()
    if task == "SLOW":
        time.sleep(20)
    if task == "SPAWN":
        helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        Path("helper.pid").write_text(str(helper.pid))
        time.sleep(30)
    if task == "FAIL":
        print("Authorization: Bearer sk-secret-test-value", file=sys.stderr)
        emit("turn.failed", error={"message": "offline test error"})
        sys.exit(1)
    if task == "TRUNCATE":
        emit("item.completed", item={"type": "agent_message", "text": "partial"})
        return
    if task == "WRONG":
        emit("error", message="no complete reply")
        return
    if controlled and task.startswith("SHELL "):
        assert "--restricted" in sys.argv and "manual" in sys.argv and "stdio" in sys.argv
        command = task[6:]
        args = {"command": command}
        emit("assistant", message={"content": [{"type": "tool_use", "name": "Bash", "input": args, "id": "tool"}]})
        emit("control_request", request_id="q1", request={"subtype": "can_use_tool", "tool_name": "Bash", "input": args})
        packet = json.loads(sys.stdin.readline())
        assert packet["type"] == "control_response" and packet["response"]["request_id"] == "q1"
        allowed = packet["response"]["response"]["behavior"] == "allow"
        if allowed:
            assert command == "fixture-only"
            Path("checked.txt").write_text("ok")
        answer = "approved" if allowed else "declined"
        emit("user", message={"content": [{"type": "tool_result", "tool_use_id": "tool", "is_error": not allowed,
                                           "content": "offline output\npassword=test-token"}]})
    elif task.startswith("CHECK "):
        answer = json.dumps({"cwd": os.getcwd(), "argv": sys.argv[1:], "prompt": prompt,
                             "config": os.environ.get("PAPERMAP_CONFIG"),
                             "secret": os.environ.get("PAPERMAP_TEST_SECRET")})
    elif task.startswith("ECHO "):
        answer = task[5:]
    elif task == "COMMAND" and not claude:
        emit("item.started", item={"id": "sh", "type": "command_execution", "command": "run an offline test"})
        emit("item.completed", item={"id": "sh", "type": "command_execution", "command": "run an offline test",
                                     "exit_code": 13, "aggregated_output": "one failed. token=secret-here"})
        answer = "reported failure"
    elif task.startswith("WRITE ") and not claude:
        assert "workspace-write" in sys.argv and "read-only" not in sys.argv
        Path("response.md").write_text(task[6:], "utf-8")
        answer = "response.md"
    else:
        answer = ("**建议保留一处限定。** 两组样本来自不同区域，现有材料不足以排除取样偏差。\n"
                  "建议在讨论中区分观察与推断，再补一项独立样本复核。" if claude else
                  "**先核对取样。** 我会把样本来源、纳入标准和各组样本量列成一张对照表。\n"
                  "当前最值得复核的是两组取样密度是否一致。请 @Claude 检查结论边界。")
    if claude:
        emit("system", subtype="init", model="fixture")
        for text in (answer[:12], answer[12:]):
            emit("stream_event", event={"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}})
        emit("assistant", message={"content": [{"type": "text", "text": answer}]})
        emit("result", subtype="success", is_error=False, result=answer)
    else:
        emit("item.completed", item={"id": "p", "type": "reasoning", "text": "INTERNAL-HIDDEN"})
        emit("item.completed", item={"id": "plan", "type": "todo_list",
                                    "items": [{"text": "检查取样条件与结论", "completed": True}]})
        emit("item.completed", item={"id": "a", "type": "agent_message", "text": answer})
        emit("turn.completed", usage={"output_tokens": 25})


if __name__ == "__main__":
    main()
