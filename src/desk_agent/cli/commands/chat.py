from __future__ import annotations

import asyncio
import sys
from typing import Any

from desk_agent.core.host.config import DeskConfig
from desk_agent.core.transport.helpers import connect_authenticated
from desk_agent.core.transport.socket_client import IpcError

_DECISION_MAP: dict[str, str] = {
    "y": "allow_once",
    "a": "session_allow",
    "A": "always_allow_global",
    "n": "deny_once",
    "d": "session_deny",
    "D": "always_deny_global",
}


class ChatPrinter:
    # 初始化 chat 模式的流式输出状态和待审批权限请求
    def __init__(self) -> None:
        self._inline = False
        self.pending_permission_id: str | None = None
        self.pending_permission: dict[str, Any] | None = None

    # 若当前 LLM token 尚未换行，则补一个换行
    def _ensure_newline(self) -> None:
        if self._inline:
            print()
            self._inline = False

    # 按事件类型打印 chat 输出、等待提示和权限审批请求
    async def handle(self, event: dict[str, Any]) -> None:
        t = event.get("type", "")
        if t == "llm.token":
            print(event.get("token", ""), end="", flush=True)
            self._inline = True
        elif t == "tool.call_started":
            self._ensure_newline()
            print(f"[tool] {event.get('tool_name', '')}")
        elif t == "permission.requested":
            self._ensure_newline()
            tool_name = str(event.get("tool_name", ""))
            param_preview = str(event.get("param_preview", ""))
            tool_use_id = str(event.get("tool_use_id", ""))
            print(f"[permission] {tool_name}  {param_preview}")
            reason = str(event.get("decision_reason", ""))
            if reason:
                print(f"  {reason}")
            tier = str(event.get("tier", ""))
            forced = bool(event.get("forced", False)) or tier in (
                "tier1_deny_pattern",
                "tier2_outside_cwd",
            )
            if forced:
                print("  ⚠ 安全屏障：黑名单 / 越界路径，需显式审批"
                      "（缓存与 policy.toml 放行不生效）")
                print("  y=allow once  n=deny once  p=preview"
                      "  （安全屏障仅支持单次审批）")
            else:
                print("  y=allow once  a=allow for session  A=allow globally")
                print("  n=deny once  d=deny for session  D=deny globally  p=preview")
            self.pending_permission_id = tool_use_id
            self.pending_permission = {
                "tool_use_id": tool_use_id,
                "tool_name": tool_name,
                "params": dict(event.get("params") or {}),
                "forced": forced,
            }
        elif t == "session.waiting_for_input":
            self._ensure_newline()
            self.pending_permission_id = None
            self.pending_permission = None
            print("[waiting for input]")
        elif t == "session.closed":
            self._ensure_newline()
            self.pending_permission_id = None
            self.pending_permission = None
            print("session closed.")


# 在线程池中读取 stdin，避免阻塞 socket event loop
async def _readline(prompt: str) -> str:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, input, prompt)


# 异步核心：创建 chat session（读 run 文件 + TLS + 令牌认证），循环读取用户输入并发送到 daemon
async def _chat_async(config: DeskConfig) -> int:
    try:
        client = await connect_authenticated(config)
    except (ConnectionRefusedError, OSError):
        print(f"error: core not running ({config.host}:{config.port})", file=sys.stderr)
        return 1

    printer = ChatPrinter()
    client.on_event(printer.handle)

    try:
        await client.send_command(
            "event.subscribe",
            {
                "topics": ["session.*", "run.*", "tool.*", "llm.token", "permission.*"],
                "scope": "global",
            },
        )
        created = await client.send_command("session.create", {"mode": "chat"})
        session_id = str(created["session_id"])
        print(f"[DeskAgent 个人桌面管家 · session: {session_id}]")

        while True:
            try:
                line = await _readline("> ")
            except (EOFError, KeyboardInterrupt):
                break
            content = line.strip()
            if not content:
                continue

            # 有待审批的权限请求时，将用户输入解释为决策或预览而非聊天消息
            if printer.pending_permission_id:
                if content.lower() in ("p", "preview"):
                    info = printer.pending_permission
                    if info is None:
                        continue
                    try:
                        result = await client.send_command(
                            "permission.preview",
                            {
                                "tool_use_id": info["tool_use_id"],
                                "tool_name": info["tool_name"],
                                "params": info["params"],
                                "session_id": session_id,
                            },
                        )
                    except IpcError as e:
                        print(f"  preview error: {e}")
                    else:
                        print(
                            f"  [preview] decision={result.get('decision', '')}  "
                            f"{result.get('tier', '')}"
                        )
                        if result.get("reason"):
                            print(f"  [preview] {result['reason']}")
                        if result.get("forced"):
                            print("  [preview] forced：本次仅支持单次允许 / 拒绝")
                        print(result.get("preview_text", "(no preview available)"))
                    continue
                # 先按原始输入匹配（区分 A/D 的 global 决策），再回退到小写匹配
                decision = _DECISION_MAP.get(content)
                if decision is None:
                    decision = _DECISION_MAP.get(content.lower())
                if decision is None:
                    print("  enter y (allow once), a/A (allow session/global), "
                          "n (deny once), d/D (deny session/global), p (preview)")
                    continue
                info = printer.pending_permission
                if info is not None and info.get("forced") and decision not in (
                    "allow_once", "deny_once"
                ):
                    print("  ⚠ 安全屏障命中：只支持 y（允许一次）或 n（拒绝一次）")
                    continue
                tool_use_id = printer.pending_permission_id
                printer.pending_permission_id = None
                printer.pending_permission = None
                await client.send_command(
                    "permission.respond",
                    {"tool_use_id": tool_use_id, "decision": decision},
                )
                continue

            await client.send_command(
                "session.send_message",
                {"session_id": session_id, "content": content},
            )

        await client.send_command("session.close", {"session_id": session_id})
    except IpcError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        await client.close()
    return 0


# 执行 desk chat 命令
def cmd_chat(config: DeskConfig) -> None:
    try:
        exit_code = asyncio.run(_chat_async(config))
    except KeyboardInterrupt:
        sys.exit(130)
    sys.exit(exit_code)
