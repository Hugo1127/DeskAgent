"""TUI 权限审批控件测试：鼠标点击、键盘快捷键、强制屏障与审批倒计时。"""
from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Static

from desk_agent.tui.app import PermissionBlock, PermissionChoice, PermissionSelect


class _Harness(App[None]):
    """只挂载一个审批控件的最小 App，记录宿主收到的决策消息。"""

    def __init__(
        self,
        *,
        tier: str = "tier4_default",
        forced: bool = False,
        expires_in_s: float | None = None,
        **select_kwargs: Any,
    ) -> None:
        super().__init__()
        self._tier = tier
        self._forced = forced
        self._expires_in_s = expires_in_s
        self._select_kwargs = select_kwargs
        self.decisions: list[tuple[str, str]] = []

    def compose(self) -> ComposeResult:
        kwargs = dict(self._select_kwargs)
        if self._expires_in_s is not None:
            # 在 compose 时计算绝对截止时间，避免测试启动耗时把期限提前耗尽
            kwargs["expires_at"] = _future_iso(self._expires_in_s)
        yield PermissionSelect("toolu_1", tier=self._tier, forced=self._forced, **kwargs)

    def on_permission_select_decided(self, msg: PermissionSelect.Decided) -> None:
        self.decisions.append((msg.tool_use_id, msg.decision))


class _BlockHarness(App[None]):
    """只挂载一个审批日志块的最小 App。"""

    def __init__(self, **block_kwargs: Any) -> None:
        super().__init__()
        self._block_kwargs = block_kwargs

    def compose(self) -> ComposeResult:
        yield PermissionBlock(
            "toolu_1",
            "bash",
            "command='ls'",
            params={"command": "ls"},
            **self._block_kwargs,
        )


def _future_iso(seconds: float) -> str:
    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat()


async def test_click_choice_posts_decision() -> None:
    app = _Harness()
    async with app.run_test() as pilot:
        await pilot.pause()
        choices = list(app.query(PermissionChoice))
        assert [c.decision for c in choices] == [
            "allow_once",
            "session_allow",
            "always_allow_global",
            "deny_once",
            "session_deny",
            "always_deny_global",
        ]
        # 点击第二行「Allow for session」应等价于键盘选择
        await pilot.click(choices[1])
        await pilot.pause()
        assert app.decisions == [("toolu_1", "session_allow")]


async def test_keyboard_shortcut_posts_decision() -> None:
    app = _Harness()
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("d")
        await pilot.pause()
        assert app.decisions == [("toolu_1", "session_deny")]


async def test_forced_only_exposes_once_choices() -> None:
    app = _Harness(tier="tier1_deny_pattern", forced=True)
    async with app.run_test() as pilot:
        await pilot.pause()
        choices = list(app.query(PermissionChoice))
        assert [c.decision for c in choices] == ["allow_once", "deny_once"]

        # 记忆型快捷键在屏障下被忽略，不会产生决策
        await pilot.press("2")
        await pilot.pause()
        assert app.decisions == []

        # 点击「Deny」仍可正常拒绝
        await pilot.click(choices[1])
        await pilot.pause()
        assert app.decisions == [("toolu_1", "deny_once")]


async def test_enter_uses_highlighted_row() -> None:
    app = _Harness()
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("down", "enter")
        await pilot.pause()
        assert app.decisions == [("toolu_1", "session_allow")]


async def test_countdown_uses_expires_at_and_warns_within_10s() -> None:
    app = _Harness(expires_at=_future_iso(45))
    async with app.run_test() as pilot:
        await pilot.pause()
        select = app.query_one(PermissionSelect)
        countdown = select.query_one(".perm-countdown", Static)
        text = str(countdown.render())
        assert "审批超时倒计时" in text
        assert select._deadline is not None
        # 45s 期限 > 10s：普通弱化样式；剩 30s 仍不算警告
        assert "yellow" not in select._countdown_text(now=select._deadline - 29.4)
        assert "30s" in select._countdown_text(now=select._deadline - 29.4)
        # <=10s：警告样式（向上取整）
        warn = select._countdown_text(now=select._deadline - 7.2)
        assert "yellow" in warn
        assert "8s" in warn
        # 到期：不再显示秒数，提示等待服务端判定
        expired = select._countdown_text(now=select._deadline + 0.2)
        assert "等待服务端判定" in expired
        assert "倒计时" not in expired
        assert select._timer is not None


async def test_countdown_falls_back_to_timeout_s_when_expires_at_missing() -> None:
    app = _Harness(timeout_s=30.0)
    async with app.run_test() as pilot:
        await pilot.pause()
        select = app.query_one(PermissionSelect)
        assert select._deadline is not None
        assert 28.0 <= select._deadline - time.time() <= 30.5
        assert "审批超时倒计时" in str(
            select.query_one(".perm-countdown", Static).render()
        )
        assert select._timer is not None


@pytest.mark.parametrize(
    "kwargs",
    [
        pytest.param({}, id="default"),
        pytest.param({"expires_at": "", "timeout_s": 0.0}, id="empty-expiry"),
        pytest.param(
            {"expires_at": "not-a-timestamp", "timeout_s": 0.0},
            id="invalid-expiry",
        ),
    ],
)
async def test_countdown_hidden_when_timeout_disabled(kwargs: dict[str, Any]) -> None:
    # timeout_s=0 / expires_at 为空 = 不超时：不显示倒计时，也不启动 timer
    app = _Harness(**kwargs)
    async with app.run_test() as pilot:
        await pilot.pause()
        select = app.query_one(PermissionSelect)
        assert select._deadline is None
        assert list(select.query(".perm-countdown")) == []
        assert select._timer is None
        assert select._countdown_text() == ""
        assert select._hint_text()  # 其余提示不受影响


async def test_countdown_timer_stops_on_removal() -> None:
    app = _Harness(expires_at=_future_iso(45))
    async with app.run_test() as pilot:
        await pilot.pause()
        select = app.query_one(PermissionSelect)
        assert select._timer is not None
        select.remove()
        await pilot.pause()
        assert select._timer is None


async def test_countdown_timer_stops_on_decision() -> None:
    app = _Harness(expires_at=_future_iso(45))
    async with app.run_test() as pilot:
        await pilot.pause()
        select = app.query_one(PermissionSelect)
        assert select._timer is not None
        await pilot.press("y")
        await pilot.pause()
        assert select._timer is None
        assert app.decisions == [("toolu_1", "allow_once")]


async def test_countdown_timer_ticks_and_switches_to_expired(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 加速 tick 并给一个很短的期限，验证每秒刷新回调到期后显示等待服务端判定并停表
    monkeypatch.setattr("desk_agent.tui.permission_widgets._COUNTDOWN_INTERVAL_S", 0.05)
    app = _Harness(expires_in_s=0.25)
    async with app.run_test() as pilot:
        await pilot.pause()
        select = app.query_one(PermissionSelect)
        countdown = select.query_one(".perm-countdown", Static)
        assert select._timer is not None
        assert "审批超时倒计时" in str(countdown.render())
        await asyncio.sleep(0.45)
        await pilot.pause()
        assert "等待服务端判定" in str(countdown.render())
        assert select._timer is None


async def test_permission_block_shows_countdown_and_stops_timer_on_resolve() -> None:
    app = _BlockHarness(expires_at=_future_iso(30), timeout_s=30.0)
    async with app.run_test() as pilot:
        await pilot.pause()
        block = app.query_one(PermissionBlock)
        text = str(block.render())
        assert "? permission" in text
        assert "审批超时倒计时" in text
        assert block._timer is not None
        block._resolve("cancelled")
        await pilot.pause()
        assert block._timer is None
        resolved = str(block.render())
        assert "cancelled" in resolved
        assert "倒计时" not in resolved


async def test_permission_block_without_timeout_has_no_countdown() -> None:
    app = _BlockHarness()
    async with app.run_test() as pilot:
        await pilot.pause()
        block = app.query_one(PermissionBlock)
        assert block._timer is None
        assert "审批超时倒计时" not in str(block.render())
