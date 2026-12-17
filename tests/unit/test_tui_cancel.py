"""TUI Ctrl+C 取消当前请求测试：使用假 client，不依赖真实 daemon。"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from textual.widgets import Static

from desk_agent.core.config import DeskConfig
from desk_agent.core.transport.socket_client import IpcError
from desk_agent.tui.app import (
    ChatTextArea,
    DeskTuiApp,
    PermissionBlock,
    PermissionSelect,
    ToolCallBlock,
)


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


def _calls(fake: FakeClient, command: str) -> list[dict[str, Any]]:
    return [params for name, params in fake.calls if name == command]


def _log_text(app: DeskTuiApp) -> str:
    return "\n".join(str(widget.render()) for widget in app.query("#log-view Static"))


def _header_text(app: DeskTuiApp) -> str:
    return str(app.query_one("#header").render())


async def _wait_for(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition not met before timeout"
        await asyncio.sleep(0.01)


async def _ready(app: TuiHarness, pilot: Any) -> None:
    """等待假 socket loop 完成注入、输入框就绪。"""
    await pilot.pause()
    await _wait_for(lambda: app.booted)
    await pilot.pause()
    await _wait_for(lambda: app.query_one("#prompt", ChatTextArea).disabled is False)


def _permission_event(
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


def _cancelled_finished(run_id: str = "run-1", steps: int = 1) -> dict[str, Any]:
    return {
        "type": "run.finished",
        "run_id": run_id,
        "status": "failed",
        "reason": "cancelled",
        "steps": steps,
        "ts": "2026-01-01T00:00:01+00:00",
    }


def _waiting(run_id: str = "run-1") -> dict[str, Any]:
    return {
        "type": "session.waiting_for_input",
        "session_id": "sess-test",
        "last_run_id": run_id,
        "ts": "2026-01-01T00:00:02+00:00",
    }


async def _start_run(
    app: TuiHarness,
    pilot: Any,
    fake: FakeClient,
    *,
    content: str = "hello",
    run_id: str = "run-1",
) -> None:
    """通过真实提交路径进入 busy，并补发 run.started 事件。"""
    prompt = app.query_one("#prompt", ChatTextArea)
    prompt.text = content
    await pilot.press("enter")
    await pilot.pause()
    await _wait_for(lambda: len(_calls(fake, "session.send_message")) == 1)
    assert app._busy is True
    app._handle_event(
        {
            "type": "run.started",
            "run_id": run_id,
            "goal": content,
            "session_id": "sess-test",
            "ts": "2026-01-01T00:00:00+00:00",
        }
    )
    await pilot.pause()
    assert app._current_run_id == run_id


async def test_ctrl_c_while_running_sends_session_cancel() -> None:
    fake = FakeClient()
    app = TuiHarness(fake)
    async with app.run_test() as pilot:
        await _ready(app, pilot)
        await _start_run(app, pilot, fake)
        await pilot.press("ctrl+c")
        await pilot.pause()
        await _wait_for(lambda: len(_calls(fake, "session.cancel")) == 1)
        assert _calls(fake, "session.cancel") == [{"session_id": "sess-test"}]
        # 运行中 Ctrl+C 是取消，不是退出（不关闭 session）
        assert _calls(fake, "session.close") == []
        assert app.is_running
        assert app._busy is True
        assert app._cancelling is True
        assert "cancelling" in _header_text(app)
        assert "stopping current run" in _log_text(app)


async def test_ctrl_c_during_permission_wait_cancels_and_cleans_up() -> None:
    fake = FakeClient()
    app = TuiHarness(fake)
    async with app.run_test() as pilot:
        await _ready(app, pilot)
        await _start_run(app, pilot, fake)
        app._handle_event(_permission_event())
        await pilot.pause()
        select = app.query_one(PermissionSelect)
        assert select.has_focus
        assert select._timer is not None

        # PermissionSelect 持有焦点时 Ctrl+C 也必须被 App 高优先级 binding 拦截
        await pilot.press("ctrl+c")
        await pilot.pause()
        await _wait_for(lambda: len(_calls(fake, "session.cancel")) == 1)
        assert _calls(fake, "session.cancel") == [{"session_id": "sess-test"}]
        assert app.is_running
        assert app._busy is True
        # 取消确认前不撤弹窗，等待 run.finished(cancelled) 收尾
        assert list(app.query(PermissionSelect)) == [select]

        app._handle_event(_cancelled_finished(steps=2))
        await pilot.pause()
        assert list(app.query(PermissionSelect)) == []
        assert app._pending_permission_blocks == {}
        assert app._permission_selects == {}
        assert select._timer is None
        prompt = app.query_one("#prompt", ChatTextArea)
        assert prompt.disabled is False
        assert app._busy is False
        assert app._cancelling is False
        assert app._current_run_id is None
        assert "ready" in _header_text(app)
        log_text = _log_text(app)
        assert "stopped" in log_text
        assert "cancelled" in log_text
        assert "failed" not in log_text
        # 日志中的审批块被收尾为 cancelled，不会遗留待审批状态
        blocks = list(app.query(PermissionBlock))
        assert len(blocks) == 1
        block_text = str(blocks[0].render())
        assert "cancelled" in block_text
        assert "倒计时" not in block_text
        assert blocks[0]._timer is None

        # 取消后后端可能不再补发 permission.denied：迟到的 denied / waiting 都应安全幂等
        app._handle_event(
            {
                "type": "permission.denied",
                "run_id": "run-1",
                "tool_use_id": "toolu_1",
                "decision": "deny_once",
                "ts": "2026-01-01T00:00:01+00:00",
            }
        )
        app._handle_event(_waiting())
        await pilot.pause()
        assert list(app.query(PermissionSelect)) == []
        assert prompt.disabled is False
        assert app._busy is False

        # 取消收尾后输入框真的可用：可以立即发送下一条消息
        prompt.text = "next message"
        await pilot.press("enter")
        await pilot.pause()
        await _wait_for(lambda: len(_calls(fake, "session.send_message")) == 2)
        assert _calls(fake, "session.send_message")[-1] == {
            "session_id": "sess-test",
            "content": "next message",
        }
        assert app._busy is True


async def test_full_cancel_event_sequence_from_permission_wait() -> None:
    """按后端真实事件顺序：tool.call_failed(cancelled) → run.finished(cancelled) → waiting。"""
    fake = FakeClient()
    app = TuiHarness(fake)
    async with app.run_test() as pilot:
        await _ready(app, pilot)
        await _start_run(app, pilot, fake)
        app._handle_event(
            {
                "type": "tool.call_started",
                "run_id": "run-1",
                "tool_use_id": "toolu_1",
                "tool_name": "bash",
                "params": {"command": "sleep 100"},
                "ts": "2026-01-01T00:00:00+00:00",
            }
        )
        app._handle_event(_permission_event("toolu_1"))
        await pilot.pause()
        select = app.query_one(PermissionSelect)
        tool_block = app.query_one(ToolCallBlock)
        assert select.has_focus
        assert select._timer is not None

        await pilot.press("ctrl+c")
        await pilot.pause()
        await _wait_for(lambda: len(_calls(fake, "session.cancel")) == 1)

        app._handle_event(
            {
                "type": "tool.call_failed",
                "run_id": "run-1",
                "tool_use_id": "toolu_1",
                "tool_name": "bash",
                "error_class": "cancelled",
                "error_message": "Cancelled by user.",
                "elapsed_ms": 35,
                "ts": "2026-01-01T00:00:01+00:00",
            }
        )
        app._handle_event(_cancelled_finished(steps=1))
        app._handle_event(_waiting())
        await pilot.pause()

        assert app._busy is False
        assert app._cancelling is False
        assert app._current_run_id is None
        assert list(app.query(PermissionSelect)) == []
        assert select._timer is None
        assert app._pending_permission_blocks == {}
        assert app._permission_selects == {}
        assert app._pending_tool_blocks == {}
        tool_summary = str(tool_block.query_one(".summary", Static).render())
        assert "cancelled" in tool_summary
        assert "failed" not in tool_summary
        log_text = _log_text(app)
        assert "stopped" in log_text
        assert "failed" not in log_text
        assert "ready" in _header_text(app)
        prompt = app.query_one("#prompt", ChatTextArea)
        assert prompt.disabled is False
        assert app.focused is prompt
        assert _calls(fake, "session.close") == []


async def test_ctrl_c_is_deduplicated_while_cancel_in_flight() -> None:
    fake = FakeClient()
    fake.cancel_gate = asyncio.Event()
    app = TuiHarness(fake)
    async with app.run_test() as pilot:
        await _ready(app, pilot)
        await _start_run(app, pilot, fake)
        await pilot.press("ctrl+c")
        await asyncio.wait_for(fake.cancel_started.wait(), timeout=2.0)
        await pilot.pause()
        assert app._cancelling is True
        assert app._busy is True

        # 第一个取消请求仍在途：再次 Ctrl+C 不得重复发送，也不能退出
        await pilot.press("ctrl+c")
        await pilot.pause()
        assert len(_calls(fake, "session.cancel")) == 1
        assert app.is_running
        assert app._busy is True

        fake.cancel_gate.set()
        await _wait_for(lambda: not app._cancelling or app._current_run_id == "run-1")
        await pilot.pause()
        assert len(_calls(fake, "session.cancel")) == 1
        assert app._cancelling is True
        assert app._current_run_id == "run-1"

        app._handle_event(_cancelled_finished())
        await pilot.pause()
        assert app._busy is False
        assert app._cancelling is False
        assert app.query_one("#prompt", ChatTextArea).disabled is False


async def test_ctrl_c_is_not_swallowed_by_focused_chat_textarea() -> None:
    fake = FakeClient()
    app = TuiHarness(fake)
    async with app.run_test() as pilot:
        await _ready(app, pilot)
        prompt = app.query_one("#prompt", ChatTextArea)
        prompt.focus()
        await pilot.pause()
        assert app.focused is prompt
        # 运行中（例如禁用切换的瞬间）输入框仍持焦点时，App 的 priority binding 也要先拦截；
        # 否则 TextArea 默认把 Ctrl+C 当作 copy 吞掉，无法取消请求。
        app._busy = True
        app._current_run_id = "run-1"
        await pilot.press("ctrl+c")
        await pilot.pause()
        await _wait_for(lambda: len(_calls(fake, "session.cancel")) == 1)
        assert _calls(fake, "session.cancel") == [{"session_id": "sess-test"}]
        assert _calls(fake, "session.close") == []
        assert app.is_running
        assert app._cancelling is True
        assert prompt.text == ""


async def test_fast_cancel_retries_until_confirmed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("desk_agent.tui.app._CANCEL_RETRY_DELAY_S", 0.01)
    fake = FakeClient()
    # 极快取消：前两次 run 尚未注册，第三次才真正取消成功
    fake.cancel_results = [
        {"cancelled": False, "run_id": ""},
        {"cancelled": False, "run_id": ""},
        {"cancelled": True, "run_id": "run-1"},
    ]
    app = TuiHarness(fake)
    async with app.run_test() as pilot:
        await _ready(app, pilot)
        await _start_run(app, pilot, fake)
        await pilot.press("ctrl+c")
        await _wait_for(lambda: len(_calls(fake, "session.cancel")) == 3)
        await pilot.pause()
        assert _calls(fake, "session.cancel") == [{"session_id": "sess-test"}] * 3
        # 中间 cancelled=false 不判定失败：保持取消态，最终确认后等待事件收尾
        assert app.is_running
        assert app._busy is True
        assert app._cancelling is True
        assert app._current_run_id == "run-1"
        assert "cancel failed" not in _log_text(app)

        app._handle_event(_cancelled_finished())
        await pilot.pause()
        assert app._busy is False
        assert app._cancelling is False
        assert "stopped" in _log_text(app)


async def test_waiting_event_stops_cancel_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 拉长重试间隔，保证能在重试等待窗口内注入 waiting 事件
    monkeypatch.setattr("desk_agent.tui.app._CANCEL_RETRY_DELAY_S", 0.3)
    fake = FakeClient()
    fake.cancel_result = {"cancelled": False, "run_id": ""}
    app = TuiHarness(fake)
    async with app.run_test() as pilot:
        await _ready(app, pilot)
        await _start_run(app, pilot, fake)
        await pilot.press("ctrl+c")
        await _wait_for(lambda: len(_calls(fake, "session.cancel")) >= 1)
        # 取消返回 false 后、重试前，run 自然结束并收到 waiting
        app._handle_event(_waiting())
        await pilot.pause()
        assert app._busy is False
        assert app._cancelling is False
        assert app.query_one("#prompt", ChatTextArea).disabled is False
        await asyncio.sleep(0.45)
        await pilot.pause()
        assert len(_calls(fake, "session.cancel")) == 1
        assert "cancel failed" not in _log_text(app)


async def test_cancel_retry_exhausted_allows_manual_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("desk_agent.tui.app._CANCEL_RETRY_DELAY_S", 0.01)
    fake = FakeClient()
    fake.cancel_result = {"cancelled": False, "run_id": ""}
    app = TuiHarness(fake)
    async with app.run_test() as pilot:
        await _ready(app, pilot)
        await _start_run(app, pilot, fake)
        await pilot.press("ctrl+c")
        await _wait_for(lambda: len(_calls(fake, "session.cancel")) == 3)
        await pilot.pause()
        assert app._busy is True
        assert app._cancelling is False
        assert "no active run" in _log_text(app)
        # 解除“取消中”后允许用户再次 Ctrl+C 手动重试
        fake.cancel_result = {"cancelled": True, "run_id": "run-1"}
        await pilot.press("ctrl+c")
        await pilot.pause()
        await _wait_for(lambda: len(_calls(fake, "session.cancel")) == 4)
        assert app._cancelling is True
        app._handle_event(_cancelled_finished())
        await pilot.pause()
        assert app._busy is False
        assert app._cancelling is False


async def test_cancel_failure_shows_error_and_restores_interaction() -> None:
    fake = FakeClient()
    fake.cancel_error = IpcError(-32000, "cancel boom")
    app = TuiHarness(fake)
    async with app.run_test() as pilot:
        await _ready(app, pilot)
        await _start_run(app, pilot, fake)
        await pilot.press("ctrl+c")
        await pilot.pause()
        await _wait_for(lambda: app._cancelling is False)
        await pilot.pause()
        log_text = _log_text(app)
        assert "cancel failed" in log_text
        assert "cancel boom" in log_text
        assert app._busy is False
        assert app._cancelling is False
        assert app._current_run_id is None
        assert "ready" in _header_text(app)
        prompt = app.query_one("#prompt", ChatTextArea)
        assert prompt.disabled is False
        assert app.focused is prompt

        # 失败后恢复可交互：能重新输入并发送
        prompt.text = "retry after failure"
        await pilot.press("enter")
        await pilot.pause()
        await _wait_for(lambda: len(_calls(fake, "session.send_message")) == 2)
        assert _calls(fake, "session.send_message")[-1]["content"] == "retry after failure"
        assert app._busy is True


async def test_cancel_failure_keeps_pending_permission_interactive() -> None:
    fake = FakeClient()
    fake.cancel_error = IpcError(-32000, "cancel boom")
    app = TuiHarness(fake)
    async with app.run_test() as pilot:
        await _ready(app, pilot)
        await _start_run(app, pilot, fake)
        app._handle_event(_permission_event())
        await pilot.pause()
        select = app.query_one(PermissionSelect)
        assert select.has_focus

        await pilot.press("ctrl+c")
        await _wait_for(lambda: app._cancelling is False)
        await pilot.pause()
        assert "cancel failed" in _log_text(app)
        # 运行可能仍在等待审批：保留审批控件，仍可用键盘继续决策或再次按 Ctrl+C
        assert app._busy is True
        assert app.focused is select
        assert list(app.query(PermissionSelect)) == [select]
        await pilot.press("y")
        await pilot.pause()
        await _wait_for(lambda: len(_calls(fake, "permission.respond")) == 1)
        assert _calls(fake, "permission.respond") == [
            {"tool_use_id": "toolu_1", "decision": "allow_once"}
        ]
        assert app._pending_permission_blocks == {}
        assert list(app.query(PermissionSelect)) == []


async def test_send_failure_during_cancel_still_cleans_pending_permissions() -> None:
    fake = FakeClient()
    fake.send_gate = asyncio.Event()
    app = TuiHarness(fake)
    async with app.run_test() as pilot:
        await _ready(app, pilot)
        await _start_run(app, pilot, fake)
        app._handle_event(_permission_event("toolu_1"))
        await pilot.pause()
        select = app.query_one(PermissionSelect)
        assert app._pending_permission_blocks.keys() == {"toolu_1"}

        await pilot.press("ctrl+c")
        await pilot.pause()
        await _wait_for(lambda: len(_calls(fake, "session.cancel")) == 1)
        assert app._cancelling is True
        # 兜底路径：阻塞中的 send_message 以错误结束（而非正常返回），也要回收挂起审批
        fake.send_error = IpcError(-32000, "send aborted")
        fake.send_gate.set()
        await _wait_for(lambda: app._busy is False)
        await pilot.pause()
        assert app._cancelling is False
        assert app._current_run_id is None
        assert list(app.query(PermissionSelect)) == []
        assert select._timer is None
        assert app._pending_permission_blocks == {}
        assert app._permission_selects == {}
        prompt = app.query_one("#prompt", ChatTextArea)
        assert prompt.disabled is False
        log_text = _log_text(app)
        assert "send request ended after cancel" in log_text
        assert "send error" not in log_text


async def test_cancelled_run_finishes_pending_tool_and_permission_blocks() -> None:
    fake = FakeClient()
    app = TuiHarness(fake)
    async with app.run_test() as pilot:
        await _ready(app, pilot)
        await _start_run(app, pilot, fake)
        # 工具块挂起 + 审批弹窗挂起（模拟取消时 tool.call_failed / permission.denied 均未到达）
        app._handle_event(
            {
                "type": "tool.call_started",
                "run_id": "run-1",
                "tool_use_id": "toolu_tool",
                "tool_name": "bash",
                "params": {"command": "sleep 100"},
                "ts": "2026-01-01T00:00:00+00:00",
            }
        )
        app._handle_event(_permission_event("toolu_perm"))
        await pilot.pause()
        tool_block = app.query_one(ToolCallBlock)
        assert app._pending_tool_blocks == {"toolu_tool": tool_block}
        tool_summary = str(tool_block.query_one(".summary", Static).render())
        assert "done" not in tool_summary
        assert "failed" not in tool_summary

        app._handle_event(_cancelled_finished(steps=3))
        await pilot.pause()
        assert app._pending_tool_blocks == {}
        assert app._pending_permission_blocks == {}
        assert list(app.query(PermissionSelect)) == []
        tool_summary = str(tool_block.query_one(".summary", Static).render())
        assert "cancelled" in tool_summary
        assert "failed" not in tool_summary
        assert app.query_one("#prompt", ChatTextArea).disabled is False
        assert app._busy is False
        assert app._cancelling is False
        assert "stopped" in _log_text(app)
        # 关闭 / 断连前不会再遗留倒计时 timer
        block = app.query_one(PermissionBlock)
        assert block._timer is None


async def test_concurrent_approvals_keep_remaining_control_then_cancel_cleans_all() -> None:
    fake = FakeClient()
    app = TuiHarness(fake)
    async with app.run_test() as pilot:
        await _ready(app, pilot)
        await _start_run(app, pilot, fake)
        app._handle_event(_permission_event("toolu_1"))
        app._handle_event(_permission_event("toolu_2"))
        await pilot.pause()
        selects = list(app.query(PermissionSelect))
        assert [select._tool_use_id for select in selects] == ["toolu_1", "toolu_2"]
        latest = selects[-1]
        assert latest.has_focus

        # 键盘决策只处理当前焦点控件，另一个并发审批与倒计时不受影响
        await pilot.press("y")
        await pilot.pause()
        await _wait_for(lambda: len(_calls(fake, "permission.respond")) == 1)
        assert _calls(fake, "permission.respond") == [
            {"tool_use_id": "toolu_2", "decision": "allow_once"}
        ]
        remaining = list(app.query(PermissionSelect))
        assert len(remaining) == 1
        assert remaining[0]._tool_use_id == "toolu_1"
        assert remaining[0].has_focus
        assert remaining[0]._timer is not None
        assert set(app._pending_permission_blocks) == {"toolu_1"}

        # 此时取消：剩余的待审批控件与日志块一并回收，timer 停止，焦点回到输入框
        await pilot.press("ctrl+c")
        await pilot.pause()
        await _wait_for(lambda: len(_calls(fake, "session.cancel")) == 1)
        app._handle_event(_cancelled_finished())
        await pilot.pause()
        assert list(app.query(PermissionSelect)) == []
        assert remaining[0]._timer is None
        assert app._pending_permission_blocks == {}
        assert app._permission_selects == {}
        prompt = app.query_one("#prompt", ChatTextArea)
        assert prompt.disabled is False
        assert app.focused is prompt


async def test_permission_denied_removes_control_and_stops_countdown() -> None:
    fake = FakeClient()
    app = TuiHarness(fake)
    async with app.run_test() as pilot:
        await _ready(app, pilot)
        await _start_run(app, pilot, fake)
        app._handle_event(_permission_event("toolu_1"))
        await pilot.pause()
        select = app.query_one(PermissionSelect)
        block = app.query_one(PermissionBlock)
        assert select._timer is not None
        assert block._timer is not None

        # 服务端超时判定：permission.denied(decision=timeout) 收尾控件与块，timer 全部停止
        app._handle_event(
            {
                "type": "permission.denied",
                "run_id": "run-1",
                "tool_use_id": "toolu_1",
                "decision": "timeout",
                "session_id": "sess-test",
                "ts": "2026-01-01T00:00:02+00:00",
            }
        )
        await pilot.pause()
        assert list(app.query(PermissionSelect)) == []
        assert select._timer is None
        assert block._timer is None
        text = str(block.render())
        assert "timed out" in text
        assert "倒计时" not in text
        assert app._pending_permission_blocks == {}
        assert app._permission_selects == {}
        prompt = app.query_one("#prompt", ChatTextArea)
        assert prompt.disabled is False
        assert app.focused is prompt


async def test_permission_timeout_fields_match_protocol_and_config_fallback() -> None:
    fake = FakeClient()
    app = TuiHarness(fake)
    async with app.run_test() as pilot:
        await _ready(app, pilot)
        await _start_run(app, pilot, fake)
        # 旧后端：两个字段都没有 -> 用 config.permission.timeout_s（默认 60）从收到时刻兜底
        legacy = _permission_event("toolu_legacy")
        legacy.pop("expires_at")
        legacy.pop("timeout_s")
        app._handle_event(legacy)
        await pilot.pause()
        legacy_select = next(
            select
            for select in app.query(PermissionSelect)
            if select._tool_use_id == "toolu_legacy"
        )
        assert legacy_select._deadline is not None
        assert 55.0 <= legacy_select._deadline - time.time() <= 60.5
        assert "审批超时倒计时" in str(
            legacy_select.query_one(".perm-countdown", Static).render()
        )
        assert legacy_select._timer is not None

        # 新协议显式不超时：expires_at 为空 + timeout_s=0 -> 不显示倒计时，也不启动 timer
        app._handle_event(
            _permission_event("toolu_disabled", expires_at="", timeout_s=0.0)
        )
        await pilot.pause()
        disabled_select = next(
            select
            for select in app.query(PermissionSelect)
            if select._tool_use_id == "toolu_disabled"
        )
        assert disabled_select._deadline is None
        assert disabled_select._timer is None
        assert list(disabled_select.query(".perm-countdown")) == []


async def test_regular_run_failure_still_shows_failed() -> None:
    fake = FakeClient()
    app = TuiHarness(fake)
    async with app.run_test() as pilot:
        await _ready(app, pilot)
        await _start_run(app, pilot, fake)
        app._handle_event(
            {
                "type": "run.finished",
                "run_id": "run-1",
                "status": "failed",
                "reason": "llm_error",
                "steps": 2,
                "ts": "2026-01-01T00:00:01+00:00",
            }
        )
        await pilot.pause()
        log_text = _log_text(app)
        assert "failed" in log_text
        assert "llm_error" in log_text
        assert "stopped" not in log_text
        # 普通失败沿用原有收尾：由随后的 waiting 事件恢复空闲
        assert app._busy is True
        app._handle_event(_waiting())
        await pilot.pause()
        assert app._busy is False
        assert app.query_one("#prompt", ChatTextArea).disabled is False


async def test_tool_failed_with_cancelled_error_class_is_shown_as_cancelled() -> None:
    fake = FakeClient()
    app = TuiHarness(fake)
    async with app.run_test() as pilot:
        await _ready(app, pilot)
        await _start_run(app, pilot, fake)
        app._handle_event(
            {
                "type": "tool.call_started",
                "run_id": "run-1",
                "tool_use_id": "toolu_tool",
                "tool_name": "bash",
                "params": {"command": "sleep 100"},
                "ts": "2026-01-01T00:00:00+00:00",
            }
        )
        await pilot.pause()
        tool_block = app.query_one(ToolCallBlock)
        app._handle_event(
            {
                "type": "tool.call_failed",
                "run_id": "run-1",
                "tool_use_id": "toolu_tool",
                "tool_name": "bash",
                "error_class": "cancelled",
                "error_message": "Tool execution cancelled by user.",
                "elapsed_ms": 120,
                "ts": "2026-01-01T00:00:01+00:00",
            }
        )
        await pilot.pause()
        summary = str(tool_block.query_one(".summary", Static).render())
        assert "cancelled" in summary
        assert "failed" not in summary
        assert app._pending_tool_blocks == {}
        # 普通工具失败仍显示 failed
        app._handle_event(
            {
                "type": "tool.call_started",
                "run_id": "run-1",
                "tool_use_id": "toolu_tool2",
                "tool_name": "bash",
                "params": {"command": "false"},
                "ts": "2026-01-01T00:00:01+00:00",
            }
        )
        await pilot.pause()
        app._handle_event(
            {
                "type": "tool.call_failed",
                "run_id": "run-1",
                "tool_use_id": "toolu_tool2",
                "tool_name": "bash",
                "error_class": "runtime_error",
                "error_message": "boom",
                "elapsed_ms": 10,
                "ts": "2026-01-01T00:00:02+00:00",
            }
        )
        await pilot.pause()
        second = list(app.query(ToolCallBlock))[-1]
        second_summary = str(second.query_one(".summary", Static).render())
        assert "failed" in second_summary


async def test_ctrl_c_when_idle_quits_and_closes_session() -> None:
    fake = FakeClient()
    app = TuiHarness(fake)
    async with app.run_test() as pilot:
        await _ready(app, pilot)
        prompt = app.query_one("#prompt", ChatTextArea)
        prompt.focus()
        await pilot.press("ctrl+c")
        await _wait_for(lambda: fake.closed)
        assert _calls(fake, "session.close") == [{"session_id": "sess-test"}]
        assert _calls(fake, "session.cancel") == []
    assert not app.is_running


async def test_ctrl_c_when_idle_and_disconnected_does_not_crash() -> None:
    fake = FakeClient()
    app = TuiHarness(fake)
    async with app.run_test() as pilot:
        await _ready(app, pilot)
        app._client = None
        app._session_id = None
        await pilot.press("ctrl+c")
        await _wait_for(lambda: not app.is_running)
        assert _calls(fake, "session.close") == []
        assert _calls(fake, "session.cancel") == []


async def test_disconnect_clears_pending_permissions_and_timer() -> None:
    fake = FakeClient()
    app = TuiHarness(fake)
    async with app.run_test() as pilot:
        await _ready(app, pilot)
        await _start_run(app, pilot, fake)
        app._handle_event(_permission_event())
        await pilot.pause()
        select = app.query_one(PermissionSelect)
        assert select._timer is not None
        # 模拟 socket loop finally 的断连收尾逻辑
        app._finish_pending_tool_blocks(cancelled=True)
        app._clear_pending_permissions("disconnected")
        app._reset_run_state()
        await pilot.pause()
        assert list(app.query(PermissionSelect)) == []
        assert select._timer is None
        assert app._pending_permission_blocks == {}
        assert app._permission_selects == {}
        block = app.query_one(PermissionBlock)
        assert block._timer is None
        assert "disconnected" in str(block.render())
