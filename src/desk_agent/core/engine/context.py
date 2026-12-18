from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from desk_agent.core.host.runtime_env import RuntimeEnvironment, detect_runtime_environment


@dataclass
class ExecutionContext:
    run_id: str
    goal: str
    max_steps: int
    prefill_messages: list[dict[str, Any]] = field(default_factory=list)
    session_notes: str = ""
    global_context: str = ""
    project_context: str = ""
    messages: list[dict[str, Any]] = field(default_factory=list)
    step: int = 0
    status: str = "running"  # "running" | "success" | "failed"
    reason: str | None = None
    result: str = ""
    # skill 或 subagent 角色可覆盖默认 system prompt
    system_prompt_override: str | None = None
    # 显式 /name 触发的 Skill 指令；追加在基础提示之后，不替换基础提示
    system_prompt_extra: str | None = None
    # core 启动时探测的运行环境；权威信息，即使角色覆盖基础提示也始终注入。
    # 直接构造 ExecutionContext（测试/独立调用）时兜底探测，生产路径由 CoreApp 启动时注入。
    runtime_environment: RuntimeEnvironment = field(default_factory=detect_runtime_environment)

    # 初始化消息历史，优先使用 session 完整回放内容
    def __post_init__(self) -> None:
        if self.prefill_messages:
            self.messages = [dict(m) for m in self.prefill_messages]
        elif not self.messages:
            self.messages.append({"role": "user", "content": self.goal})

    # 返回当前 run 的 system prompt；override 只替换基础身份段，
    # Skill 协议与显式 Skill 指令始终追加，记忆层放在最后
    def system_prompt(self, base: str, skill_protocol: str = "") -> str:
        parts = [self.system_prompt_override if self.system_prompt_override else base]
        parts.append("\n\n" + self.runtime_environment.render_prompt().strip())
        if skill_protocol:
            parts.append("\n\n" + skill_protocol.strip())
        if self.system_prompt_extra:
            parts.append("\n\n" + self.system_prompt_extra.strip())
        if self.global_context.strip():
            parts.append("\n\n## Global Context\n" + self.global_context.strip())
        if self.project_context.strip():
            parts.append("\n\n## Project Context\n" + self.project_context.strip())
        if self.session_notes.strip():
            parts.append(
                "\n\n## Session Notes\n"
                + self.session_notes.strip()
                + "\n\nRemember important durable facts by calling note_save."
            )
        return "".join(parts)

    # 将 LLM 响应的 content blocks 追加为 assistant 消息
    def add_assistant_message(self, content: list[Any]) -> None:
        self.messages.append({"role": "assistant", "content": content})

    # 将工具调用结果追加为 user 消息；同一步的多个结果共享同一条消息
    def add_tool_result(
        self, tool_use_id: str, content: str | list[dict[str, Any]], is_error: bool = False
    ) -> None:
        block: dict[str, Any] = {
            "type": "tool_result",
            "tool_use_id": tool_use_id,
            "content": content,
        }
        if is_error:
            block["is_error"] = True

        last = self.messages[-1] if self.messages else None
        if (
            last is not None
            and last["role"] == "user"
            and isinstance(last["content"], list)
            and last["content"]
            and all(b.get("type") == "tool_result" for b in last["content"])
        ):
            last["content"].append(block)
        else:
            self.messages.append({"role": "user", "content": [block]})

    # 用户提前结束 run 时，为最后一个 assistant 消息中尚未拿到结果的 tool_use
    # 补上错误 tool_result，保持 Anthropic 消息配对合法，下一轮仍可继续对话。
    # 返回补写的 tool_result 数量（0 表示当前消息序列已经平衡）。
    def close_pending_tool_uses(
        self, message: str = "Tool execution cancelled by user."
    ) -> int:
        resolved: set[str] = set()
        for msg in reversed(self.messages):
            content = msg.get("content")
            if msg.get("role") == "user" and isinstance(content, list):
                for block in content:
                    if block.get("type") == "tool_result":
                        resolved.add(str(block.get("tool_use_id", "")))
                continue
            if msg.get("role") != "assistant":
                continue
            pending: list[str] = []
            if isinstance(content, list):
                for block in content:
                    if block.get("type") == "tool_use":
                        tool_use_id = str(block.get("id", ""))
                        if tool_use_id not in resolved:
                            pending.append(tool_use_id)
            for tool_use_id in pending:
                self.add_tool_result(tool_use_id, message, is_error=True)
            return len(pending)
        return 0

    # 返回 True 表示 loop 应停止（状态不再是 running）
    def is_done(self) -> bool:
        return self.status != "running"

    # 将 run 标记为成功
    def mark_success(self) -> None:
        self.status = "success"

    # 将 run 标记为失败并记录原因
    def mark_failed(self, reason: str) -> None:
        self.status = "failed"
        self.reason = reason
