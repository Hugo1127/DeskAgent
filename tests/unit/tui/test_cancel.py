"""TUI Ctrl+C 取消当前请求测试：使用假 client，不依赖真实 daemon。"""
from __future__ import annotations

import asyncio

import pytest

from desk_agent.core.transport.socket_client import IpcError
from desk_agent.tui.app import PermissionBlock, PermissionSelect

from .support import TuiSession, cancelled_finished, permission_event, wait_until, waiting_event


async def test_ctrl_c_while_running_sends_session_cancel(tui: TuiSession) -> None:
    await tui.start_run()
    await tui.press("ctrl+c")
    await tui.wait_for(lambda: len(tui.calls("session.cancel")) == 1)
    assert tui.calls("session.cancel") == [{"session_id": "sess-test"}]
    # 运行中 Ctrl+C 是取消，不是退出（不关闭 session）
    assert tui.calls("session.close") == []
    assert tui.app.is_running
    assert tui.app._busy is True
    assert tui.app._cancelling is True
    assert "cancelling" in tui.header_text
    assert "stopping current run" in tui.log_text


async def test_ctrl_c_during_permission_wait_cancels_and_cleans_up(
    tui: TuiSession,
) -> None:
    await tui.start_run()
    tui.handle(permission_event())
    await tui.pilot.pause()
    select = tui.app.query_one(PermissionSelect)
    assert select.has_focus
    assert select._timer is not None

    # PermissionSelect 持有焦点时 Ctrl+C 也必须被 App 高优先级 binding 拦截
    await tui.press("ctrl+c")
    await tui.wait_for(lambda: len(tui.calls("session.cancel")) == 1)
    assert tui.calls("session.cancel") == [{"session_id": "sess-test"}]
    assert tui.app.is_running
    assert tui.app._busy is True
    # 取消确认前不撤弹窗，等待 run.finished(cancelled) 收尾
    assert list(tui.app.query(PermissionSelect)) == [select]

    tui.handle(cancelled_finished(steps=2))
    await tui.pilot.pause()
    assert list(tui.app.query(PermissionSelect)) == []
    assert tui.app._pending_permission_blocks == {}
    assert tui.app._permission_selects == {}
    assert select._timer is None
    prompt = tui.prompt()
    assert prompt.disabled is False
    assert tui.app._busy is False
    assert tui.app._cancelling is False
    assert tui.app._current_run_id is None
    assert "ready" in tui.header_text
    log_text = tui.log_text
    assert "stopped" in log_text
    assert "cancelled" in log_text
    assert "failed" not in log_text
    # 日志中的审批块被收尾为 cancelled，不会遗留待审批状态
    blocks = list(tui.app.query(PermissionBlock))
    assert len(blocks) == 1
    block_text = str(blocks[0].render())
    assert "cancelled" in block_text
    assert "倒计时" not in block_text
    assert blocks[0]._timer is None

    # 取消后后端可能不再补发 permission.denied：迟到的 denied / waiting 都应安全幂等
    tui.handle(
        {
            "type": "permission.denied",
            "run_id": "run-1",
            "tool_use_id": "toolu_1",
            "decision": "deny_once",
            "ts": "2026-01-01T00:00:01+00:00",
        }
    )
    tui.handle(waiting_event())
    await tui.pilot.pause()
    assert list(tui.app.query(PermissionSelect)) == []
    assert prompt.disabled is False
    assert tui.app._busy is False

    # 取消收尾后输入框真的可用：可以立即发送下一条消息
    prompt.text = "next message"
    await tui.press("enter")
    await tui.wait_for(lambda: len(tui.calls("session.send_message")) == 2)
    assert tui.calls("session.send_message")[-1] == {
        "session_id": "sess-test",
        "content": "next message",
    }
    assert tui.app._busy is True


async def test_ctrl_c_is_deduplicated_while_cancel_in_flight(tui: TuiSession) -> None:
    tui.fake.cancel_gate = asyncio.Event()
    await tui.start_run()
    await tui.press("ctrl+c")
    await asyncio.wait_for(tui.fake.cancel_started.wait(), timeout=2.0)
    await tui.pilot.pause()
    assert tui.app._cancelling is True
    assert tui.app._busy is True

    # 第一个取消请求仍在途：再次 Ctrl+C 不得重复发送，也不能退出
    await tui.press("ctrl+c")
    assert len(tui.calls("session.cancel")) == 1
    assert tui.app.is_running
    assert tui.app._busy is True

    tui.fake.cancel_gate.set()
    await tui.wait_for(
        lambda: not tui.app._cancelling or tui.app._current_run_id == "run-1"
    )
    assert len(tui.calls("session.cancel")) == 1
    assert tui.app._cancelling is True
    assert tui.app._current_run_id == "run-1"

    tui.handle(cancelled_finished())
    await tui.pilot.pause()
    assert tui.app._busy is False
    assert tui.app._cancelling is False
    assert tui.prompt().disabled is False


async def test_ctrl_c_is_not_swallowed_by_focused_chat_textarea(
    tui: TuiSession,
) -> None:
    prompt = tui.prompt()
    prompt.focus()
    await tui.pilot.pause()
    assert tui.app.focused is prompt
    # 运行中（例如禁用切换的瞬间）输入框仍持焦点时，App 的 priority binding 也要先拦截；
    # 否则 TextArea 默认把 Ctrl+C 当作 copy 吞掉，无法取消请求。
    tui.app._busy = True
    tui.app._current_run_id = "run-1"
    await tui.press("ctrl+c")
    await tui.wait_for(lambda: len(tui.calls("session.cancel")) == 1)
    assert tui.calls("session.cancel") == [{"session_id": "sess-test"}]
    assert tui.calls("session.close") == []
    assert tui.app._cancelling is True
    assert prompt.text == ""


async def test_fast_cancel_retries_until_confirmed(
    tui: TuiSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("desk_agent.tui.app._CANCEL_RETRY_DELAY_S", 0.01)
    # 极快取消：前两次 run 尚未注册，第三次才真正取消成功
    tui.fake.cancel_results = [
        {"cancelled": False, "run_id": ""},
        {"cancelled": False, "run_id": ""},
        {"cancelled": True, "run_id": "run-1"},
    ]
    await tui.start_run()
    await tui.press("ctrl+c")
    await tui.wait_for(lambda: len(tui.calls("session.cancel")) == 3)
    assert tui.calls("session.cancel") == [{"session_id": "sess-test"}] * 3
    # 中间 cancelled=false 不判定失败：保持取消态，最终确认后等待事件收尾
    assert tui.app.is_running
    assert tui.app._busy is True
    assert tui.app._cancelling is True
    assert tui.app._current_run_id == "run-1"
    assert "cancel failed" not in tui.log_text

    tui.handle(cancelled_finished())
    await tui.pilot.pause()
    assert tui.app._busy is False
    assert tui.app._cancelling is False
    assert "stopped" in tui.log_text


async def test_waiting_event_stops_cancel_retries(
    tui: TuiSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 拉长重试间隔，保证能在重试等待窗口内注入 waiting 事件
    monkeypatch.setattr("desk_agent.tui.app._CANCEL_RETRY_DELAY_S", 0.3)
    tui.fake.cancel_result = {"cancelled": False, "run_id": ""}
    await tui.start_run()
    await tui.press("ctrl+c")
    await tui.wait_for(lambda: len(tui.calls("session.cancel")) >= 1)
    # 取消返回 false 后、重试前，run 自然结束并收到 waiting
    tui.handle(waiting_event())
    await tui.pilot.pause()
    assert tui.app._busy is False
    assert tui.app._cancelling is False
    assert tui.prompt().disabled is False
    await asyncio.sleep(0.45)
    await tui.pilot.pause()
    assert len(tui.calls("session.cancel")) == 1
    assert "cancel failed" not in tui.log_text


async def test_cancel_retry_exhausted_allows_manual_retry(
    tui: TuiSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("desk_agent.tui.app._CANCEL_RETRY_DELAY_S", 0.01)
    tui.fake.cancel_result = {"cancelled": False, "run_id": ""}
    await tui.start_run()
    await tui.press("ctrl+c")
    await tui.wait_for(lambda: len(tui.calls("session.cancel")) == 3)
    assert tui.app._busy is True
    assert tui.app._cancelling is False
    assert "no active run" in tui.log_text
    # 解除“取消中”后允许用户再次 Ctrl+C 手动重试
    tui.fake.cancel_result = {"cancelled": True, "run_id": "run-1"}
    await tui.press("ctrl+c")
    await tui.wait_for(lambda: len(tui.calls("session.cancel")) == 4)
    assert tui.app._cancelling is True
    tui.handle(cancelled_finished())
    await tui.pilot.pause()
    assert tui.app._busy is False
    assert tui.app._cancelling is False


async def test_cancel_failure_shows_error_and_restores_interaction(
    tui: TuiSession,
) -> None:
    tui.fake.cancel_error = IpcError(-32000, "cancel boom")
    await tui.start_run()
    await tui.press("ctrl+c")
    await tui.wait_for(lambda: tui.app._cancelling is False)
    log_text = tui.log_text
    assert "cancel failed" in log_text
    assert "cancel boom" in log_text
    assert tui.app._busy is False
    assert tui.app._cancelling is False
    assert tui.app._current_run_id is None
    assert "ready" in tui.header_text
    prompt = tui.prompt()
    assert prompt.disabled is False
    assert tui.app.focused is prompt

    # 失败后恢复可交互：能重新输入并发送
    prompt.text = "retry after failure"
    await tui.press("enter")
    await tui.wait_for(lambda: len(tui.calls("session.send_message")) == 2)
    assert tui.calls("session.send_message")[-1]["content"] == "retry after failure"
    assert tui.app._busy is True


async def test_cancel_failure_keeps_pending_permission_interactive(
    tui: TuiSession,
) -> None:
    tui.fake.cancel_error = IpcError(-32000, "cancel boom")
    await tui.start_run()
    tui.handle(permission_event())
    await tui.pilot.pause()
    select = tui.app.query_one(PermissionSelect)
    assert select.has_focus

    await tui.press("ctrl+c")
    await tui.wait_for(lambda: tui.app._cancelling is False)
    assert "cancel failed" in tui.log_text
    # 运行可能仍在等待审批：保留审批控件，仍可用键盘继续决策或再次按 Ctrl+C
    assert tui.app._busy is True
    assert tui.app.focused is select
    assert list(tui.app.query(PermissionSelect)) == [select]
    await tui.press("y")
    await tui.wait_for(lambda: len(tui.calls("permission.respond")) == 1)
    assert tui.calls("permission.respond") == [
        {"tool_use_id": "toolu_1", "decision": "allow_once"}
    ]
    assert tui.app._pending_permission_blocks == {}
    assert list(tui.app.query(PermissionSelect)) == []


async def test_send_failure_during_cancel_still_cleans_pending_permissions(
    tui: TuiSession,
) -> None:
    tui.fake.send_gate = asyncio.Event()
    await tui.start_run()
    tui.handle(permission_event("toolu_1"))
    await tui.pilot.pause()
    select = tui.app.query_one(PermissionSelect)
    assert tui.app._pending_permission_blocks.keys() == {"toolu_1"}

    await tui.press("ctrl+c")
    await tui.wait_for(lambda: len(tui.calls("session.cancel")) == 1)
    assert tui.app._cancelling is True
    # 兜底路径：阻塞中的 send_message 以错误结束（而非正常返回），也要回收挂起审批
    tui.fake.send_error = IpcError(-32000, "send aborted")
    tui.fake.send_gate.set()
    await tui.wait_for(lambda: tui.app._busy is False)
    assert tui.app._cancelling is False
    assert tui.app._current_run_id is None
    assert list(tui.app.query(PermissionSelect)) == []
    assert select._timer is None
    assert tui.app._pending_permission_blocks == {}
    assert tui.app._permission_selects == {}
    assert tui.prompt().disabled is False
    log_text = tui.log_text
    assert "send request ended after cancel" in log_text
    assert "send error" not in log_text


async def test_ctrl_c_when_idle_quits_and_closes_session(tui: TuiSession) -> None:
    prompt = tui.prompt()
    prompt.focus()
    await tui.pilot.pause()
    await tui.pilot.press("ctrl+c")
    await wait_until(lambda: tui.fake.closed)
    assert tui.calls("session.close") == [{"session_id": "sess-test"}]
    assert tui.calls("session.cancel") == []
    await wait_until(lambda: not tui.app.is_running)


async def test_ctrl_c_when_idle_and_disconnected_does_not_crash(
    tui: TuiSession,
) -> None:
    tui.app._client = None
    tui.app._session_id = None
    await tui.pilot.press("ctrl+c")
    await wait_until(lambda: not tui.app.is_running)
    assert tui.calls("session.close") == []
    assert tui.calls("session.cancel") == []
