from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path

from desk_agent.core.bus.events import RunFinishedEvent, RunStartedEvent
from desk_agent.core.compact.compactor import Compactor
from desk_agent.core.engine.context import ExecutionContext
from desk_agent.core.engine.loop import AgentLoop
from desk_agent.core.engine.runs import RUNS_DIR, new_run_id
from desk_agent.core.events.bus import EventBus, EventHandler
from desk_agent.core.events.writer import EventWriter
from desk_agent.core.host.config import DeskConfig
from desk_agent.core.host.runtime_env import RuntimeEnvironment, detect_runtime_environment
from desk_agent.core.llm.base import LLMProvider
from desk_agent.core.llm.provider import AnthropicProvider
from desk_agent.core.mcp.server import McpServerManager
from desk_agent.core.memory.loader import load_context_file
from desk_agent.core.permissions.manager import PermissionManager
from desk_agent.core.session.model import Session
from desk_agent.core.session.store import SessionStore
from desk_agent.core.skills.loader import Skill, SkillLoader
from desk_agent.core.skills.runtime import SkillRun
from desk_agent.core.skills.tools import SkillCatalogTool, UseSkillTool
from desk_agent.core.subagent.registry import BackgroundTaskRegistry
from desk_agent.core.subagent.tool import AgentResultTool, SpawnAgentTool
from desk_agent.core.task.manager import TaskManager
from desk_agent.core.tools.builtin import (
    BashTool,
    ListDirTool,
    NoteSaveTool,
    ReadFileTool,
    ReadImageTool,
    TaskTool,
    WriteFileTool,
)
from desk_agent.core.tools.registry import ToolRegistry
from desk_agent.core.trace.provider import TracingProvider
from desk_agent.core.trace.writer import TraceWriter
from desk_agent.core.utils.timestamps import now_utc as _now

logger = logging.getLogger(__name__)


@dataclass
class RunOutcome:
    status: str
    result: str
    reason: str | None


class AgentRunner:
    # 组装所有运行时依赖，准备执行一次完整的 agent run
    def __init__(
        self,
        config: DeskConfig,
        *,
        bus: EventBus | None = None,
        provider: LLMProvider | None = None,
        extra_handlers: list[EventHandler] | None = None,
        runs_dir: Path | None = None,
        trace: TraceWriter | None = None,
        permission_manager: PermissionManager | None = None,
        mcp_manager: McpServerManager | None = None,
        skill_loader: SkillLoader | None = None,
        runtime_env: RuntimeEnvironment | None = None,
    ) -> None:
        self._config = config
        self._bus = bus
        self._provider = provider
        self._extra_handlers: list[EventHandler] = extra_handlers or []
        self._runs_dir = runs_dir or RUNS_DIR
        self._trace = trace
        self._permission_manager = permission_manager
        self._mcp_manager = mcp_manager
        self._skill_loader = skill_loader or SkillLoader()
        # 生产路径由 CoreApp 在启动时探测并传入；直接构造 AgentRunner 时兜底探测一次。
        self._runtime_env = runtime_env or detect_runtime_environment()
        # 跨 run 共享的后台 subagent 任务注册表
        self._task_registry = BackgroundTaskRegistry()

    # 构建工具注册表，注入 TaskManager（任务工具共享同一实例）；可选注入 SpawnAgentTool
    def _build_registry(
        self,
        task_manager: TaskManager,
        *,
        session: Session | None = None,
        store: SessionStore | None = None,
        run_id: str | None = None,
        provider: LLMProvider | None = None,
        bus: EventBus | None = None,
        child_runs_dir: Path | None = None,
        session_id: str = "",
        tool_whitelist: list[str] | None = None,
        skill_run: SkillRun | None = None,
    ) -> ToolRegistry:
        allowed: set[str] | None = set(tool_whitelist) if tool_whitelist else None

        def _ok(name: str) -> bool:
            return allowed is None or name in allowed

        registry = ToolRegistry()
        # Skill 判断 / 加载工具放在清单最前：固定流程的第一步就是 skill_catalog
        if skill_run is not None:
            if _ok("skill_catalog"):
                registry.register(SkillCatalogTool(skill_run))
            if _ok("use_skill") and bus is not None and run_id is not None:
                registry.register(UseSkillTool(skill_run, bus, run_id))
        for t in [
            ReadFileTool(),
            ReadImageTool(),
            BashTool(is_windows=self._runtime_env.is_windows),
            WriteFileTool(),
            ListDirTool(),
        ]:
            if _ok(t.name):
                registry.register(t)
        task_tool = TaskTool(task_manager)
        if _ok(task_tool.name):
            registry.register(task_tool)
        if session is not None and store is not None and run_id is not None:
            note_tool = NoteSaveTool(store, session.id, run_id)
            if _ok(note_tool.name):
                registry.register(note_tool)
        if provider is not None and bus is not None and run_id is not None:
            effective_runs_dir = child_runs_dir or self._runs_dir
            if _ok("spawn_agent"):
                registry.register(
                    SpawnAgentTool(
                        provider=provider,
                        parent_bus=bus,
                        parent_run_id=run_id,
                        permission_manager=self._permission_manager,
                        max_steps=self._config.agent.max_steps,
                        task_registry=self._task_registry,
                        runs_dir=effective_runs_dir,
                        session_id=session_id,
                        depth=0,
                        skill_loader=self._skill_loader,
                        runtime_env=self._runtime_env,
                    )
                )
            if _ok("agent_result"):
                registry.register(AgentResultTool(self._task_registry))
        if self._mcp_manager is not None:
            for mcp_tool in self._mcp_manager.get_tools():
                if _ok(mcp_tool.name):
                    registry.register(mcp_tool)
        return registry

    # 执行一次完整的 agent run（委托给 run_and_capture，忽略返回值）
    async def run(self, goal: str, *, run_id: str | None = None) -> None:
        await self.run_and_capture(goal, run_id=run_id)

    # 执行 agent run 并返回 RunOutcome（含最终文字结果）
    async def run_and_capture(
        self,
        goal: str,
        *,
        run_id: str | None = None,
        session: Session | None = None,
        store: SessionStore | None = None,
        system_prompt_override: str | None = None,
        system_prompt_extra: str | None = None,
        preloaded_skill: Skill | None = None,
        tool_whitelist: list[str] | None = None,
    ) -> RunOutcome:
        run_id = run_id or new_run_id()
        if session is not None and store is not None:
            run_path = store.runs_dir(session.id) / run_id
            history = store.read_messages(session.id)
            notes = store.read_notes(session.id)
        else:
            run_path = self._runs_dir / run_id
            history = [{"role": "user", "content": goal}]
            notes = ""
        run_path.mkdir(parents=True, exist_ok=True)
        session_id_str = session.id if session is not None else ""

        global_ctx = load_context_file(Path("~/.desk/context.md").expanduser())
        project_ctx = load_context_file(Path(".desk/context.md"))

        task_manager = TaskManager(run_path / ".tasks")

        # 每次 run 独立的 Skill 状态：显式 /name 直接记为已加载，隐式走 catalog 闸门
        skill_run = SkillRun(self._skill_loader)
        if preloaded_skill is not None:
            skill_run.seed(preloaded_skill)

        bus = self._bus if self._bus is not None else EventBus()
        for h in self._extra_handlers:
            bus.subscribe(h)

        context = ExecutionContext(
            run_id=run_id,
            goal=goal,
            max_steps=self._config.agent.max_steps,
            prefill_messages=history,
            session_notes=notes,
            global_context=global_ctx,
            project_context=project_ctx,
            system_prompt_override=system_prompt_override,
            system_prompt_extra=system_prompt_extra,
            runtime_environment=self._runtime_env,
        )
        prefill_len = len(history)

        async with EventWriter(run_path / "events.jsonl", run_id=run_id) as writer:
            writer.subscribe(bus)
            await bus.publish(
                RunStartedEvent(
                    run_id=run_id, goal=goal, ts=_now(), session_id=session_id_str
                )
            )

            cancelled = False
            try:
                provider: LLMProvider = self._provider or AnthropicProvider(
                    self._config.llm.default_model
                )
                if self._trace is not None:
                    provider = TracingProvider(
                        provider,
                        self._trace,
                        include_payload=self._config.trace.include_llm_payload,
                    )
                child_runs_dir = (
                    store.runs_dir(session.id)
                    if session is not None and store is not None
                    else self._runs_dir
                )
                registry = self._build_registry(
                    task_manager,
                    session=session,
                    store=store,
                    run_id=run_id,
                    provider=provider,
                    bus=bus,
                    child_runs_dir=child_runs_dir,
                    session_id=session_id_str,
                    tool_whitelist=tool_whitelist,
                    skill_run=skill_run,
                )
                session_dir = (
                    store.session_dir(session.id)
                    if session is not None and store is not None
                    else run_path
                )
                compactor = Compactor(bus, session_dir, session_id_str)
                loop = AgentLoop(
                    provider, registry, bus,
                    permission_manager=self._permission_manager,
                    compactor=compactor,
                    compact_threshold=self._config.compaction.auto_threshold,
                    session_id=session_id_str,
                )
                await loop.run(context)
            except asyncio.CancelledError:
                cancelled = True
                if not context.is_done():
                    # 工具执行到一半被取消时补全 tool_result，避免下一轮 thread 消息不合法
                    pending = context.close_pending_tool_uses()
                    if pending:
                        logger.info(
                            "agent run cancelled with %d pending tool call(s) run_id=%s",
                            pending, run_id,
                        )
                    context.mark_failed("cancelled")
            except Exception:
                logger.exception(
                    "agent run failed run_id=%s step=%d", run_id, context.step
                )
                if not context.is_done():
                    context.mark_failed("llm_error")

            await bus.publish(
                RunFinishedEvent(
                    run_id=run_id,
                    status=context.status,
                    reason=context.reason,
                    steps=context.step,
                    ts=_now(),
                )
            )

        if session is not None and store is not None:
            store.append_messages(session.id, context.messages[prefill_len:], run_id=run_id)

        if cancelled:
            raise asyncio.CancelledError()

        return RunOutcome(
            status=context.status,
            result=context.result,
            reason=context.reason,
        )
