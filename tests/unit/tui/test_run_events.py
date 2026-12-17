"""TUI 运行事件收尾测试：取消事件链、审批并发/超时、失败展示与断连清理。"""
from __future__ import annotations

import time

from textual.widgets import Static

from desk_agent.tui.app import PermissionBlock, PermissionSelect, ToolCallBlock

from .support import (
    TuiSession,
    cancelled_finished,
    failed_finished,
    permission_denied,
    permission_event,
    tool_failed,
    tool_started,
    waiting_event,
)


async def test_full_cancel_event_sequence_from_permission_wait(
    tui: TuiSession,
) -> None:
    """按后端真实事件顺序：tool.call_failed(cancelled) → run.finished(cancelled) → waiting。"""
    await tui.start_run()
    tui.handle(tool_started("toolu_1", command="sleep 100"))
    tui.handle(permission_event("toolu_1"))
    await tui.pilot.pause()
    select = tui.app.query_one(PermissionSelect)
    tool_block = tui.app.query_one(ToolCallBlock)
    assert select.has_focus
    assert select._timer is not None

    await tui.press("ctrl+c")
    await tui.wait_for(lambda: len(tui.calls("session.cancel")) == 1)

    tui.handle(
        tool_failed(
            "toolu_1",
            error_class="cancelled",
            error_message="Cancelled by user.",
            elapsed_ms=35,
        )
    )
    tui.handle(cancelled_finished(steps=1))
    tui.handle(waiting_event())
    await tui.pilot.pause()

    assert tui.app._busy is False
    assert tui.app._cancelling is False
    assert tui.app._current_run_id is None
    assert list(tui.app.query(PermissionSelect)) == []
    assert select._timer is None
    assert tui.app._pending_permission_blocks == {}
    assert tui.app._permission_selects == {}
    assert tui.app._pending_tool_blocks == {}
    tool_summary = str(tool_block.query_one(".summary", Static).render())
    assert "cancelled" in tool_summary
    assert "failed" not in tool_summary
    log_text = tui.log_text
    assert "stopped" in log_text
    assert "failed" not in log_text
    assert "ready" in tui.header_text
    prompt = tui.prompt()
    assert prompt.disabled is False
    assert tui.app.focused is prompt
    assert tui.calls("session.close") == []


async def test_cancelled_run_finishes_pending_tool_and_permission_blocks(
    tui: TuiSession,
) -> None:
    await tui.start_run()
    # 工具块挂起 + 审批弹窗挂起（模拟取消时 tool.call_failed / permission.denied 均未到达）
    tui.handle(tool_started("toolu_tool", command="sleep 100"))
    tui.handle(permission_event("toolu_perm"))
    await tui.pilot.pause()
    tool_block = tui.app.query_one(ToolCallBlock)
    assert tui.app._pending_tool_blocks == {"toolu_tool": tool_block}
    tool_summary = str(tool_block.query_one(".summary", Static).render())
    assert "done" not in tool_summary
    assert "failed" not in tool_summary

    tui.handle(cancelled_finished(steps=3))
    await tui.pilot.pause()
    assert tui.app._pending_tool_blocks == {}
    assert tui.app._pending_permission_blocks == {}
    assert list(tui.app.query(PermissionSelect)) == []
    tool_summary = str(tool_block.query_one(".summary", Static).render())
    assert "cancelled" in tool_summary
    assert "failed" not in tool_summary
    assert tui.prompt().disabled is False
    assert tui.app._busy is False
    assert tui.app._cancelling is False
    assert "stopped" in tui.log_text
    # 关闭 / 断连前不会再遗留倒计时 timer
    block = tui.app.query_one(PermissionBlock)
    assert block._timer is None


async def test_concurrent_approvals_keep_remaining_control_then_cancel_cleans_all(
    tui: TuiSession,
) -> None:
    await tui.start_run()
    tui.handle(permission_event("toolu_1"))
    tui.handle(permission_event("toolu_2"))
    await tui.pilot.pause()
    selects = list(tui.app.query(PermissionSelect))
    assert [select._tool_use_id for select in selects] == ["toolu_1", "toolu_2"]
    latest = selects[-1]
    assert latest.has_focus

    # 键盘决策只处理当前焦点控件，另一个并发审批与倒计时不受影响
    await tui.press("y")
    await tui.wait_for(lambda: len(tui.calls("permission.respond")) == 1)
    assert tui.calls("permission.respond") == [
        {"tool_use_id": "toolu_2", "decision": "allow_once"}
    ]
    remaining = list(tui.app.query(PermissionSelect))
    assert len(remaining) == 1
    assert remaining[0]._tool_use_id == "toolu_1"
    assert remaining[0].has_focus
    assert remaining[0]._timer is not None
    assert set(tui.app._pending_permission_blocks) == {"toolu_1"}

    # 此时取消：剩余的待审批控件与日志块一并回收，timer 停止，焦点回到输入框
    await tui.press("ctrl+c")
    await tui.wait_for(lambda: len(tui.calls("session.cancel")) == 1)
    tui.handle(cancelled_finished())
    await tui.pilot.pause()
    assert list(tui.app.query(PermissionSelect)) == []
    assert remaining[0]._timer is None
    assert tui.app._pending_permission_blocks == {}
    assert tui.app._permission_selects == {}
    prompt = tui.prompt()
    assert prompt.disabled is False
    assert tui.app.focused is prompt


async def test_permission_denied_removes_control_and_stops_countdown(
    tui: TuiSession,
) -> None:
    await tui.start_run()
    tui.handle(permission_event("toolu_1"))
    await tui.pilot.pause()
    select = tui.app.query_one(PermissionSelect)
    block = tui.app.query_one(PermissionBlock)
    assert select._timer is not None
    assert block._timer is not None

    # 服务端超时判定：permission.denied(decision=timeout) 收尾控件与块，timer 全部停止
    tui.handle(permission_denied("toolu_1", decision="timeout"))
    await tui.pilot.pause()
    assert list(tui.app.query(PermissionSelect)) == []
    assert select._timer is None
    assert block._timer is None
    text = str(block.render())
    assert "timed out" in text
    assert "倒计时" not in text
    assert tui.app._pending_permission_blocks == {}
    assert tui.app._permission_selects == {}
    prompt = tui.prompt()
    assert prompt.disabled is False
    assert tui.app.focused is prompt


async def test_permission_timeout_fields_match_protocol_and_config_fallback(
    tui: TuiSession,
) -> None:
    await tui.start_run()
    # 旧后端：两个字段都没有 -> 用 config.permission.timeout_s（默认 60）从收到时刻兜底
    legacy = permission_event("toolu_legacy")
    legacy.pop("expires_at")
    legacy.pop("timeout_s")
    tui.handle(legacy)
    await tui.pilot.pause()
    legacy_select = next(
        select
        for select in tui.app.query(PermissionSelect)
        if select._tool_use_id == "toolu_legacy"
    )
    assert legacy_select._deadline is not None
    assert 55.0 <= legacy_select._deadline - time.time() <= 60.5
    assert "审批超时倒计时" in str(
        legacy_select.query_one(".perm-countdown", Static).render()
    )
    assert legacy_select._timer is not None

    # 新协议显式不超时：expires_at 为空 + timeout_s=0 -> 不显示倒计时，也不启动 timer
    tui.handle(permission_event("toolu_disabled", expires_at="", timeout_s=0.0))
    await tui.pilot.pause()
    disabled_select = next(
        select
        for select in tui.app.query(PermissionSelect)
        if select._tool_use_id == "toolu_disabled"
    )
    assert disabled_select._deadline is None
    assert disabled_select._timer is None
    assert list(disabled_select.query(".perm-countdown")) == []


async def test_regular_run_failure_still_shows_failed(tui: TuiSession) -> None:
    await tui.start_run()
    tui.handle(failed_finished(reason="llm_error", steps=2))
    await tui.pilot.pause()
    log_text = tui.log_text
    assert "failed" in log_text
    assert "llm_error" in log_text
    assert "stopped" not in log_text
    # 普通失败沿用原有收尾：由随后的 waiting 事件恢复空闲
    assert tui.app._busy is True
    tui.handle(waiting_event())
    await tui.pilot.pause()
    assert tui.app._busy is False
    assert tui.prompt().disabled is False


async def test_tool_failed_with_cancelled_error_class_is_shown_as_cancelled(
    tui: TuiSession,
) -> None:
    await tui.start_run()
    tui.handle(tool_started("toolu_tool", command="sleep 100"))
    await tui.pilot.pause()
    tool_block = tui.app.query_one(ToolCallBlock)
    tui.handle(
        tool_failed(
            "toolu_tool",
            error_class="cancelled",
            error_message="Tool execution cancelled by user.",
            elapsed_ms=120,
        )
    )
    await tui.pilot.pause()
    summary = str(tool_block.query_one(".summary", Static).render())
    assert "cancelled" in summary
    assert "failed" not in summary
    assert tui.app._pending_tool_blocks == {}
    # 普通工具失败仍显示 failed
    tui.handle(tool_started("toolu_tool2", command="false", ts="2026-01-01T00:00:01+00:00"))
    await tui.pilot.pause()
    tui.handle(
        tool_failed(
            "toolu_tool2",
            error_class="runtime_error",
            error_message="boom",
            elapsed_ms=10,
            ts="2026-01-01T00:00:02+00:00",
        )
    )
    await tui.pilot.pause()
    second = list(tui.app.query(ToolCallBlock))[-1]
    second_summary = str(second.query_one(".summary", Static).render())
    assert "failed" in second_summary


async def test_disconnect_clears_pending_permissions_and_timer(tui: TuiSession) -> None:
    await tui.start_run()
    tui.handle(permission_event())
    await tui.pilot.pause()
    select = tui.app.query_one(PermissionSelect)
    assert select._timer is not None
    # 模拟 socket loop finally 的断连收尾逻辑
    tui.app._finish_pending_tool_blocks(cancelled=True)
    tui.app._clear_pending_permissions("disconnected")
    tui.app._reset_run_state()
    await tui.pilot.pause()
    assert list(tui.app.query(PermissionSelect)) == []
    assert select._timer is None
    assert tui.app._pending_permission_blocks == {}
    assert tui.app._permission_selects == {}
    block = tui.app.query_one(PermissionBlock)
    assert block._timer is None
    assert "disconnected" in str(block.render())
