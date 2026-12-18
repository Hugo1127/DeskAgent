"""TUI 单元测试共享替身、事件工厂与辅助方法。

测试通过假 client 驱动真实 ``DeskTuiApp``，不连接 daemon，也不依赖真实终端。
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from desk_agent.core.host.config import DeskConfig
from desk_agent.tui.app import ChatTextArea, DeskTuiApp


class FakeClient:
    """最小 SocketClient 替身：记录命令，可按需挂起 / 抛错 / 返回脚本化结果。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.cancel_result: dict[str, Any] = {"cancelled": True, "run_id": "run-1"}
        self.cancel_results: list[dict[str, Any]] = []
        self.cancel_error: Exception | None = None
        self.cancel_gate: asyncio.Event | None = None
        self.cancel_started = asyncio.Event()
        self.send_gate: asyncio.Event | None = None
        self.send_error: Exception | None = None
        self.closed = False

    async def send_command(
        self, command: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        self.calls.append((command, dict(params or {})))
        if command == "session.send_message":
            gate = self.send_gate
            if gate is not None:
                await gate.wait()
            if self.send_error is not None:
                raise self.send_error
        if command == "session.cancel":
            self.cancel_started.set()
            gate = self.cancel_gate
            if gate is not None:
                await gate.wait()
            if self.cancel_error is not None:
                raise self.cancel_error
            if self.cancel_results:
                return dict(self.cancel_results.pop(0))
            return dict(self.cancel_result)
        if command == "session.close":
            self.closed = True
        return {}


class TuiHarness(DeskTuiApp):
    """不连真实 daemon：用假的 socket loop 直接注入 fake client 与会话。"""

    def __init__(self, client: FakeClient) -> None:
        super().__init__(DeskConfig())
        self.fake = client
        self.booted = False

    async def _socket_loop(self) -> None:
        # 替代真实连接循环：注入假 client，使输入框进入可用状态后立即返回
        self._client = self.fake  # type: ignore[assignment]
        self._session_id = "sess-test"
        prompt = self._prompt()
        if prompt is not None:
            prompt.disabled = False
            prompt.read_only = False
            prompt.border_title = "type a message"
            prompt.focus()
        self._update_header("ready")
        self.booted = True


async def wait_until(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    """轮询等待条件成立，超时直接让用例失败。"""
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition not met before timeout"
        await asyncio.sleep(0.01)


class TuiSession:
    """一条已启动、输入框就绪的 TUI 测试会话。"""

    def __init__(self, app: TuiHarness, pilot: Any, fake: FakeClient) -> None:
        self.app = app
        self.pilot = pilot
        self.fake = fake

    def calls(self, command: str) -> list[dict[str, Any]]:
        return [params for name, params in self.fake.calls if name == command]

    @property
    def log_text(self) -> str:
        return "\n".join(
            str(widget.render()) for widget in self.app.query("#log-view Static")
        )

    @property
    def header_text(self) -> str:
        return str(self.app.query_one("#header").render())

    def prompt(self) -> ChatTextArea:
        return self.app.query_one("#prompt", ChatTextArea)

    async def wait_for(
        self, predicate: Callable[[], bool], timeout: float = 2.0
    ) -> None:
        await wait_until(predicate, timeout)
        await self.pilot.pause()

    async def press(self, *keys: str) -> None:
        await self.pilot.press(*keys)
        await self.pilot.pause()

    async def start_run(self, *, content: str = "hello", run_id: str = "run-1") -> None:
        """通过真实提交路径进入 busy，并补发 run.started 事件。"""
        prompt = self.prompt()
        prompt.text = content
        await self.press("enter")
        await self.wait_for(lambda: len(self.calls("session.send_message")) == 1)
        assert self.app._busy is True
        self.app._handle_event(
            {
                "type": "run.started",
                "run_id": run_id,
                "goal": content,
                "session_id": "sess-test",
                "ts": "2026-01-01T00:00:00+00:00",
            }
        )
        await self.pilot.pause()
        assert self.app._current_run_id == run_id

    def handle(self, event: dict[str, Any]) -> None:
        self.app._handle_event(event)


def permission_event(
    tool_use_id: str = "toolu_1",
    *,
    run_id: str = "run-1",
    expires_in_s: float = 60.0,
    **overrides: Any,
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "type": "permission.requested",
        "run_id": run_id,
        "tool_use_id": tool_use_id,
        "tool_name": "bash",
        "params": {"command": "rm -rf /tmp/desk-demo"},
        "param_preview": "command='rm -rf /tmp/desk-demo'",
        "session_id": "sess-test",
        "ts": "2026-01-01T00:00:00+00:00",
        "tier": "tier4_default",
        "forced": False,
        "decision_reason": "test approval",
        "expires_at": (
            datetime.now(UTC) + timedelta(seconds=expires_in_s)
        ).isoformat(),
        "timeout_s": expires_in_s,
    }
    event.update(overrides)
    return event


def cancelled_finished(run_id: str = "run-1", steps: int = 1) -> dict[str, Any]:
    return {
        "type": "run.finished",
        "run_id": run_id,
        "status": "failed",
        "reason": "cancelled",
        "steps": steps,
        "ts": "2026-01-01T00:00:01+00:00",
    }


def failed_finished(
    run_id: str = "run-1", *, reason: str = "llm_error", steps: int = 2
) -> dict[str, Any]:
    return {
        "type": "run.finished",
        "run_id": run_id,
        "status": "failed",
        "reason": reason,
        "steps": steps,
        "ts": "2026-01-01T00:00:01+00:00",
    }


def waiting_event(run_id: str = "run-1") -> dict[str, Any]:
    return {
        "type": "session.waiting_for_input",
        "session_id": "sess-test",
        "last_run_id": run_id,
        "ts": "2026-01-01T00:00:02+00:00",
    }


def tool_started(
    tool_use_id: str = "toolu_tool",
    *,
    run_id: str = "run-1",
    command: str = "sleep 100",
    **overrides: Any,
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "type": "tool.call_started",
        "run_id": run_id,
        "tool_use_id": tool_use_id,
        "tool_name": "bash",
        "params": {"command": command},
        "ts": "2026-01-01T00:00:00+00:00",
    }
    event.update(overrides)
    return event


def tool_failed(
    tool_use_id: str = "toolu_tool",
    *,
    run_id: str = "run-1",
    error_class: str = "cancelled",
    error_message: str = "Cancelled by user.",
    elapsed_ms: int = 35,
    **overrides: Any,
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "type": "tool.call_failed",
        "run_id": run_id,
        "tool_use_id": tool_use_id,
        "tool_name": "bash",
        "error_class": error_class,
        "error_message": error_message,
        "elapsed_ms": elapsed_ms,
        "ts": "2026-01-01T00:00:01+00:00",
    }
    event.update(overrides)
    return event


def permission_denied(
    tool_use_id: str = "toolu_1",
    *,
    run_id: str = "run-1",
    decision: str = "timeout",
    **overrides: Any,
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "type": "permission.denied",
        "run_id": run_id,
        "tool_use_id": tool_use_id,
        "decision": decision,
        "session_id": "sess-test",
        "ts": "2026-01-01T00:00:02+00:00",
    }
    event.update(overrides)
    return event
