from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from desk_agent.core.bus.envelope import HandlerError
from desk_agent.core.bus.events import (
    SessionClosedEvent,
    SessionCreatedEvent,
    SessionMessageReceivedEvent,
    SessionResumedEvent,
    SessionWaitingForInputEvent,
    SkillInvokedEvent,
)
from desk_agent.core.engine.runs import new_run_id
from desk_agent.core.events.bus import EventBus
from desk_agent.core.session.model import Session, SessionMode
from desk_agent.core.session.store import SessionStore
from desk_agent.core.skills.loader import Skill, SkillLoader
from desk_agent.core.skills.runtime import format_active_skill
from desk_agent.core.utils.timestamps import now_utc as _now

if TYPE_CHECKING:
    from desk_agent.core.engine.runner import AgentRunner
    from desk_agent.core.llm.base import LLMProvider

SESSION_NOT_FOUND = -32010
SESSION_CLOSED = -32011
SESSION_BUSY = -32012

logger = logging.getLogger(__name__)


@dataclass
class _ActiveRun:
    """一个 session 当前正在执行的 run；task 为阻塞中的 session.send_message 协程。"""

    run_id: str
    task: asyncio.Task[Any]


class SessionManager:
    # 初始化会话管理器，接入文件存储、runner 工厂、事件总线和可选的 LLM provider（用于手动压缩）
    def __init__(
        self,
        store: SessionStore,
        runner_factory: Callable[[], AgentRunner],
        bus: EventBus,
        provider: LLMProvider | None = None,
        skill_loader: SkillLoader | None = None,
    ) -> None:
        self._store = store
        self._runner_factory = runner_factory
        self._bus = bus
        self._provider = provider
        self._sessions: dict[str, Session] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._active_runs: dict[str, _ActiveRun] = {}
        self._skill_loader = skill_loader or SkillLoader()

    # 创建新 session 并写入 meta.json
    async def create(self, mode: SessionMode, title: str = "") -> Session:
        sid = f"sess-{uuid.uuid4().hex[:12]}"
        ts = _now()
        session = Session(
            id=sid,
            mode=mode,
            status="active",
            title=title,
            created_at=ts,
            updated_at=ts,
            run_ids=[],
        )
        self._sessions[sid] = session
        self._locks[sid] = asyncio.Lock()
        self._store.write_meta(session)
        await self._bus.publish(SessionCreatedEvent(session_id=sid, mode=mode, ts=ts))
        return session

    # 处理用户消息，追加 thread 并启动一次 agent run
    async def send_message(self, sid: str, content: str, *, run_id: str | None = None) -> str:
        session = self._get_session(sid)
        lock = self._locks[sid]
        if lock.locked():
            raise HandlerError(SESSION_BUSY, "session busy")

        async with lock:
            if session.status == "closed":
                raise HandlerError(SESSION_CLOSED, "session already closed")

            if session.status == "waiting_for_input":
                await self._bus.publish(SessionResumedEvent(session_id=sid, ts=_now()))

            self._store.append_message(sid, "user", content)
            await self._bus.publish(
                SessionMessageReceivedEvent(session_id=sid, content=content, ts=_now())
            )

            if not session.title:
                session.title = content[:40]

            run_id = run_id or new_run_id()
            session.run_ids.append(run_id)
            session.updated_at = _now()
            self._store.write_meta(session)

            # 显式 /name：用户已经完成选择，直接加载该 Skill（绕过 catalog 闸门），
            # 但其指令以 system_prompt_extra 追加，保留基础系统提示
            goal = content
            system_prompt_extra: str | None = None
            preloaded_skill: Skill | None = None
            tool_whitelist: list[str] | None = None
            if content.startswith("/"):
                parts = content[1:].split(None, 1)
                skill_name = parts[0]
                arguments = parts[1] if len(parts) > 1 else ""
                skill = self._skill_loader.resolve(skill_name)
                if skill is not None:
                    system_prompt_extra = format_active_skill(skill, arguments)
                    preloaded_skill = skill
                    tool_whitelist = skill.allowed_tools or None
                    await self._bus.publish(
                        SkillInvokedEvent(
                            skill_name=skill.name,
                            arguments=arguments,
                            run_id=run_id,
                            via="explicit",
                            ts=_now(),
                        )
                    )

            runner = self._runner_factory()
            # 记录阻塞中的 send_message 任务：session.cancel 只取消该 run 任务，
            # 不取消 socket 命令处理协程，因此 send_message 仍能正常返回 run_id。
            current_task = asyncio.current_task()
            if current_task is not None:
                self._active_runs[sid] = _ActiveRun(run_id=run_id, task=current_task)
            try:
                await runner.run_and_capture(
                    goal,
                    run_id=run_id,
                    session=session,
                    store=self._store,
                    system_prompt_extra=system_prompt_extra,
                    preloaded_skill=preloaded_skill,
                    tool_whitelist=tool_whitelist,
                )
            except asyncio.CancelledError:
                # run 被 session.cancel 提前结束：AgentRunner 已发布 run.finished 并落盘消息。
                # 这里吞掉取消以让阻塞中的 session.send_message 返回，再走正常的收尾状态迁移。
                logger.info("session run cancelled session_id=%s run_id=%s", sid, run_id)
            finally:
                active = self._active_runs.get(sid)
                if active is not None and active.run_id == run_id:
                    self._active_runs.pop(sid, None)

            session.updated_at = _now()
            if session.mode == "one_shot":
                session.status = "closed"
                await self._bus.publish(SessionClosedEvent(session_id=sid, ts=session.updated_at))
            else:
                session.status = "waiting_for_input"
                await self._bus.publish(
                    SessionWaitingForInputEvent(
                        session_id=sid,
                        last_run_id=run_id,
                        ts=session.updated_at,
                    )
                )
            self._store.write_meta(session)
            return run_id

    # 取消指定 session 当前活跃的 run；返回 (是否发出取消, run_id)。
    # 只取消一次：从映射移除后再 cancel，重复请求返回 False，避免打断收尾流程。
    def cancel(self, sid: str) -> tuple[bool, str]:
        self._get_session(sid)
        active = self._active_runs.get(sid)
        if active is None or active.task.done():
            return False, ""
        self._active_runs.pop(sid, None)
        active.task.cancel()
        logger.info("session cancel requested session_id=%s run_id=%s", sid, active.run_id)
        return True, active.run_id

    # 当前仍在执行的 run_id；Web / TUI 重连后恢复停止状态用
    def get_active_run_id(self, sid: str) -> str:
        active = self._active_runs.get(sid)
        if active is None or active.task.done():
            return ""
        return active.run_id

    # 关闭指定 session 并更新 meta.json
    async def close(self, sid: str) -> None:
        session = self._get_session(sid)
        lock = self._locks[sid]
        if lock.locked():
            raise HandlerError(SESSION_BUSY, "session busy")
        async with lock:
            session.status = "closed"
            session.updated_at = _now()
            self._store.write_meta(session)
            await self._bus.publish(SessionClosedEvent(session_id=sid, ts=session.updated_at))

    # 手动压缩指定 session 的 thread，将摘要持久化写入 thread.jsonl
    async def compact(self, sid: str, focus: str = "") -> Any:
        self._get_session(sid)
        lock = self._locks[sid]
        if lock.locked():
            raise HandlerError(SESSION_BUSY, "session busy")
        if self._provider is None:
            raise HandlerError(-32020, "provider not available for compaction")
        async with lock:
            from desk_agent.core.bus.commands import SessionCompactResult
            from desk_agent.core.compact.compactor import Compactor
            messages = self._store.read_messages(sid)
            session_dir = self._store.session_dir(sid)
            compactor = Compactor(self._bus, session_dir, sid)
            result = await compactor.compact_messages(messages, self._provider, focus=focus)
            if result is None:
                raise HandlerError(-32021, "compaction failed or not beneficial")
            self._store.write_compacted(sid, [
                {"role": "user", "content": result.summary_text},
                {"role": "assistant", "content": "Understood, I'll continue from this summary."},
            ])
            return SessionCompactResult(
                summary_tokens=result.summary_tokens,
                saved_tokens=max(0, result.original_token_estimate - result.summary_tokens),
            )

    # 读取指定 session 的完整 thread 历史
    async def get_history(self, sid: str) -> list[dict[str, Any]]:
        self._get_session(sid)
        return self._store.read_messages(sid)

    # 按 run 顺序读取 session 的事件流快照，供 Web 聊天在切回会话时恢复步骤与工具卡片。
    # events.jsonl 在 run 执行期间逐条 flush，因此运行中的 run 也能立即读到已发生的事件。
    def get_timeline(self, sid: str) -> tuple[list[str], list[dict[str, Any]]]:
        session = self._get_session(sid)
        run_ids = list(session.run_ids)
        events: list[dict[str, Any]] = []
        runs_dir = self._store.runs_dir(sid)
        for run_id in run_ids:
            path = runs_dir / run_id / "events.jsonl"
            if not path.exists():
                continue
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            for line in lines:
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(event, dict):
                    events.append(event)
        return run_ids, events

    # 扫描磁盘返回所有历史会话摘要（按 updated_at 倒序），供 Web 仪表盘/侧栏展示
    def list_sessions(self) -> list[Session]:
        return self._store.list_sessions()

    # 从内存索引取 session；不在内存时按磁盘 meta.json 加载（daemon 重启后历史会话仍可读）
    def _get_session(self, sid: str) -> Session:
        session = self._sessions.get(sid)
        if session is not None:
            return session
        try:
            session = self._store.read_meta(sid)
        except (OSError, ValueError, KeyError, TypeError):
            raise HandlerError(SESSION_NOT_FOUND, "session not found")
        self._sessions[sid] = session
        self._locks.setdefault(sid, asyncio.Lock())
        return session
