from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from desk_agent.core.bus.events import StepFinishedEvent, StepStartedEvent
from desk_agent.core.engine.context import ExecutionContext
from desk_agent.core.events.bus import EventBus
from desk_agent.core.llm.base import LLMProvider
from desk_agent.core.tools.invocation import invoke_tool
from desk_agent.core.tools.registry import ToolRegistry
from desk_agent.core.utils.timestamps import now_utc as _now

if TYPE_CHECKING:
    from desk_agent.core.compact.compactor import Compactor
    from desk_agent.core.permissions.manager import PermissionManager


log = logging.getLogger(__name__)

_BASE_SYSTEM_PROMPT = (
    "你是 DeskAgent，一个常驻用户电脑的「个人桌面管家」智能体。\n"
    "你用自然语言理解用户目标，自主规划并执行：既能完成监控、清理、卸载、进程管理等桌面管理任务，也能处理日常编程任务。\n"
    "安全第一：破坏性操作必须先走权限审批；能先预览就先 dry-run；"
    "系统关键路径受白名单保护，绝不触碰；所有操作留痕、可审计。\n"
    "使用可用工具完成用户目标。目标完全达成后，给出最终答复，不要再调用任何工具。"
)

# 固定 Skill 流程：先 skill_catalog 判断，再 use_skill 加载；工具本身不受此限制。
SKILL_PROTOCOL = (
    "## Skill 使用协议\n\n"
    "Skill 是可选的任务指令包，不是工具。常规工具在任何阶段都能直接使用；"
    "但 Skill 必须先经过判断工具才能加载。\n\n"
    "1. 每次收到新的用户请求，第一件事是调用 skill_catalog；它会返回所有已发现 "
    "Skill 的 name + description。\n"
    "2. 根据清单判断：本次任务是否确实需要其中一个 Skill、哪一个最合适。一次只选一个。\n"
    "3. 恰好有一个 Skill 明显匹配时，调用 use_skill(name) 加载它，并严格按返回的指令执行当前阶段；"
    "没有匹配时不要加载任何 Skill，直接回答或使用常规工具。\n"
    "4. 每次 skill_catalog 之后最多加载一个 Skill。任务进入下一阶段、已加载的 Skill 不再覆盖时，"
    "重新调用 skill_catalog 判断是否再加载一个。\n"
    "5. 不要臆造 Skill 名；use_skill 报错时按返回的可用列表重新选择。\n"
    "6. 若系统提示中已包含用户通过 /name 显式指定的 Skill，该 Skill 已经加载，"
    "无需再调用 skill_catalog；仅在需要另一个 Skill 时再调用。"
)

class AgentLoop:
    # 初始化循环所需依赖：LLM provider、工具注册表、事件总线，
    # 以及可选的权限管理器、压缩器和 session ID
    def __init__(
        self,
        provider: LLMProvider,
        registry: ToolRegistry,
        bus: EventBus,
        *,
        permission_manager: PermissionManager | None = None,
        compactor: Compactor | None = None,
        compact_threshold: float = 0.80,
        session_id: str = "",
    ) -> None:
        self._provider = provider
        self._registry = registry
        self._bus = bus
        self._permission_manager = permission_manager
        self._compactor = compactor
        self._compact_threshold = compact_threshold
        self._session_id = session_id

    # 驱动 plan→act→observe 循环直到上下文终止；CancelledError 向上传播
    async def run(self, context: ExecutionContext) -> None:
        while not context.is_done():
            context.step += 1
            await self._bus.publish(
                StepStartedEvent(run_id=context.run_id, step=context.step, ts=_now())
            )

            # [plan] call LLM — API errors terminate the run
            try:
                # 只有注册了 skill_catalog 的 run 才注入协议，避免子 Agent /
                # 受限工具集被要求调用不存在的工具
                skill_protocol = (
                    SKILL_PROTOCOL
                    if self._registry.get("skill_catalog") is not None
                    else ""
                )
                response = await self._provider.chat(
                    messages=context.messages,
                    tool_schemas=self._registry.tool_schemas(),
                    bus=self._bus,
                    run_id=context.run_id,
                    step=context.step,
                    system=context.system_prompt(
                        _BASE_SYSTEM_PROMPT, skill_protocol=skill_protocol
                    ),
                )
            except asyncio.CancelledError:
                context.mark_failed("cancelled")
                raise
            except Exception:
                log.exception(
                    "LLM call failed run_id=%s step=%d", context.run_id, context.step
                )
                context.mark_failed("llm_error")
                break

            # [observe] append assistant content blocks to context
            # thinking blocks must come first and be preserved verbatim for extended thinking mode
            blocks: list[dict[str, object]] = list(response.thinking_blocks)
            if response.text:
                blocks.append({"type": "text", "text": response.text})
            for tc in response.tool_calls:
                blocks.append(
                    {"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.input}
                )
            context.add_assistant_message(blocks)

            # [act] execute each requested tool; errors become tool results so loop continues
            if response.stop_reason == "tool_use":
                for tc in response.tool_calls:
                    result = await invoke_tool(
                        self._registry, tc, self._bus, context.run_id,
                        permission_manager=self._permission_manager,
                        session_id=self._session_id,
                    )
                    context.add_tool_result(tc.id, result.content, is_error=result.is_error)
            elif response.stop_reason == "max_tokens" and response.tool_calls:
                # Output token limit hit mid-tool-call; input is incomplete.
                # Add synthetic error results so the conversation stays balanced.
                for tc in response.tool_calls:
                    context.add_tool_result(
                        tc.id,
                        "Error: output token limit reached before this tool call "
                        "could be completed. Please break the task into smaller "
                        "steps and try again.",
                        is_error=True,
                    )

            # Termination check — end_turn wins over max_steps if both hit on same step
            if response.stop_reason == "end_turn":
                context.result = response.text or ""
                context.mark_success()
            elif context.step >= context.max_steps:
                context.mark_failed("exceeded_max_steps")

            # 工具结果追加完毕（messages 末尾为 user）后检查压缩，仅在 run 继续时触发
            # 此时压缩结果 [user_summary, assistant_ack] 对下一次 LLM 调用是合法输入
            if (
                not context.is_done()
                and response.stop_reason == "tool_use"
                and self._compactor is not None
                and self._compact_threshold > 0
                and response.usage is not None
                and response.usage.context_pct >= self._compact_threshold
            ):
                await self._compactor.compact(context, self._provider)

            await self._bus.publish(
                StepFinishedEvent(run_id=context.run_id, step=context.step, ts=_now())
            )
