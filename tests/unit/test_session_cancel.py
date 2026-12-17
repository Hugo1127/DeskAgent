"""session.cancel 与提前结束 run 的单元/集成测试。"""
from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from _tmpdir import _TmpDir

from desk_agent.core.app import CoreApp
from desk_agent.core.bus.envelope import HandlerError
from desk_agent.core.bus.events import PermissionRequestedEvent
from desk_agent.core.config import DeskConfig
from desk_agent.core.context import ExecutionContext
from desk_agent.core.events.bus import EventBus
from desk_agent.core.llm.types import LlmResponse, ToolCallBlock, UsageStats
from desk_agent.core.permissions.manager import PermissionManager
from desk_agent.core.runner import AgentRunner
from desk_agent.core.session.manager import SessionManager
from desk_agent.core.session.store import SessionStore


class _BlockingRunner:
    """模拟 run：启动后永久挂起，直到被取消。"""

    def __init__(self) -> None:
        self.started = asyncio.Event()

    async def run_and_capture(self, goal: str, **kwargs: Any) -> Any:
        self.started.set()
        await asyncio.Event().wait()


class _ToolThenFinalProvider:
    """首轮请求 bash（触发审批），后续轮直接给出最终回答。"""

    def __init__(self) -> None:
        self.calls = 0

    async def chat(
        self,
        messages: list[dict[str, object]],
        tool_schemas: list[dict[str, object]],
        bus: EventBus,
        run_id: str,
        *,
        step: int = 0,
        system: str | None = None,
    ) -> LlmResponse:
        self.calls += 1
        if self.calls == 1:
            return LlmResponse(
                stop_reason="tool_use",
                text="",
                tool_calls=[
                    ToolCallBlock(
                        id="toolu_1", name="bash", input={"command": "echo hi"}
                    )
                ],
                usage=UsageStats(input_tokens=10, output_tokens=5),
            )
        return LlmResponse(
            stop_reason="end_turn",
            text="finished",
            usage=UsageStats(input_tokens=10, output_tokens=5),
        )


def _read_events(store: SessionStore, session_id: str, run_id: str) -> list[dict[str, Any]]:
    path = store.runs_dir(session_id) / run_id / "events.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


async def test_cancel_active_run_returns_and_sets_waiting_for_input() -> None:
    with _TmpDir() as d:
        store = SessionStore(d)
        bus = EventBus()
        runner = _BlockingRunner()
        events: list[Any] = []

        async def collect(event: Any) -> None:
            events.append(event)

        bus.subscribe(collect)
        mgr = SessionManager(store, runner_factory=lambda: runner, bus=bus)  # type: ignore[arg-type,return-value]
        session = await mgr.create("chat")
        task = asyncio.create_task(mgr.send_message(session.id, "hello", run_id="run-1"))
        await asyncio.wait_for(runner.started.wait(), timeout=2)
        assert mgr.get_active_run_id(session.id) == "run-1"

        cancelled, run_id = mgr.cancel(session.id)
        assert (cancelled, run_id) == (True, "run-1")
        assert await asyncio.wait_for(task, timeout=2) == "run-1"
        assert session.status == "waiting_for_input"
        assert store.read_meta(session.id).status == "waiting_for_input"
        assert mgr.get_active_run_id(session.id) == ""
        # 重复取消 / 空闲取消都是幂等的无操作
        assert mgr.cancel(session.id) == (False, "")
        assert any(getattr(e, "type", "") == "session.waiting_for_input" for e in events)


async def test_cancel_unknown_session_raises_not_found() -> None:
    with _TmpDir() as d:
        store = SessionStore(d)
        mgr = SessionManager(store, runner_factory=lambda: None, bus=EventBus())  # type: ignore[arg-type,return-value]
        with pytest.raises(HandlerError) as exc_info:
            mgr.cancel("sess-missing")
        assert exc_info.value.code == -32010


async def test_cancel_during_permission_cleans_pending_and_keeps_thread_valid() -> None:
    """审批等待中取消：run 结束、pending 清空、工具调用补错误结果、后续对话可继续。"""
    with _TmpDir() as d:
        store = SessionStore(d)
        bus = EventBus()
        provider = _ToolThenFinalProvider()
        permission_manager = PermissionManager(timeout_s=0)
        runner = AgentRunner(
            DeskConfig(),
            bus=bus,
            provider=provider,
            permission_manager=permission_manager,
        )
        mgr = SessionManager(store, runner_factory=lambda: runner, bus=bus)

        permission_seen = asyncio.Event()
        events: list[Any] = []

        async def collect(event: Any) -> None:
            events.append(event)
            if isinstance(event, PermissionRequestedEvent):
                permission_seen.set()

        bus.subscribe(collect)
        session = await mgr.create("chat")
        task = asyncio.create_task(
            mgr.send_message(session.id, "run shell", run_id="run-tool")
        )
        await asyncio.wait_for(permission_seen.wait(), timeout=5)
        assert mgr.get_active_run_id(session.id) == "run-tool"

        # 运行中：timeline / session.list 应暴露 active_run_id，供前端恢复停止按钮
        app = CoreApp()
        app._sessions = mgr
        timeline = await app._session_timeline_handler({"session_id": session.id})
        assert timeline.active_run_id == "run-tool"
        listed = await app._session_list_handler({})
        summary = next(s for s in listed.sessions if s.id == session.id)
        assert summary.active_run_id == "run-tool"

        cancelled, run_id = mgr.cancel(session.id)
        assert (cancelled, run_id) == (True, "run-tool")
        assert await asyncio.wait_for(task, timeout=5) == "run-tool"

        # 挂起审批已回收；不会误发 permission.denied，也不会执行工具
        assert permission_manager._pending == {}
        events_in_file = _read_events(store, session.id, "run-tool")
        types = [event["type"] for event in events_in_file]
        assert "permission.requested" in types
        assert "permission.denied" not in types
        assert "tool.call_started" in types
        assert "tool.call_finished" not in types
        failed = next(event for event in events_in_file if event["type"] == "tool.call_failed")
        assert failed["error_class"] == "cancelled"
        finished = next(event for event in events_in_file if event["type"] == "run.finished")
        assert finished["status"] == "failed"
        assert finished["reason"] == "cancelled"
        started = next(event for event in events_in_file if event["type"] == "run.started")
        assert started["session_id"] == session.id
        assert session.status == "waiting_for_input"
        assert mgr.get_active_run_id(session.id) == ""

        # 取消后 active_run_id 应立即消失，前端回到发送态
        timeline_after = await app._session_timeline_handler({"session_id": session.id})
        assert timeline_after.active_run_id == ""

        # thread 仍是合法消息序列：为未完成的 tool_use 补了错误 tool_result
        messages = store.read_messages(session.id)
        assert messages[-1]["role"] == "user"
        last_blocks = messages[-1]["content"]
        assert isinstance(last_blocks, list)
        assert last_blocks[-1]["type"] == "tool_result"
        assert last_blocks[-1]["tool_use_id"] == "toolu_1"
        assert last_blocks[-1]["is_error"] is True
        assert "cancelled" in str(last_blocks[-1]["content"]).lower()

        # 取消后还能继续发送下一轮，provider 正常得到最终回答
        second = await asyncio.wait_for(
            mgr.send_message(session.id, "continue", run_id="run-next"), timeout=5
        )
        assert second == "run-next"
        assert provider.calls == 2
        messages_after = store.read_messages(session.id)
        assert messages_after[-1]["role"] == "assistant"
        assert messages_after[-1]["content"] == [{"type": "text", "text": "finished"}]


def test_close_pending_tool_uses_repairs_partial_tool_step() -> None:
    ctx = ExecutionContext(run_id="run-1", goal="goal", max_steps=5)
    ctx.add_assistant_message(
        [
            {"type": "text", "text": "working"},
            {"type": "tool_use", "id": "t1", "name": "bash", "input": {}},
            {"type": "tool_use", "id": "t2", "name": "bash", "input": {}},
        ]
    )
    ctx.add_tool_result("t1", "done")

    assert ctx.close_pending_tool_uses() == 1
    last = ctx.messages[-1]
    assert last["role"] == "user"
    content = last["content"]
    assert isinstance(content, list)
    assert [block["tool_use_id"] for block in content] == ["t1", "t2"]
    assert content[1]["is_error"] is True

    # 再调用一次不会重复补；完整步骤不受影响
    assert ctx.close_pending_tool_uses() == 0
    assert len(ctx.messages[-1]["content"]) == 2
