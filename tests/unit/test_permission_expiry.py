"""审批事件倒计时字段与取消清理的单元测试。"""
from __future__ import annotations

import asyncio
import datetime

import pytest

from desk_agent.core.permissions.manager import PermissionManager


async def _wait_for_event(events: list[dict], seen: asyncio.Event) -> None:
    await asyncio.wait_for(seen.wait(), timeout=2)
    assert events


async def test_requested_event_carries_absolute_deadline_and_timeout() -> None:
    mgr = PermissionManager(timeout_s=30)
    events: list[dict] = []
    seen = asyncio.Event()

    async def emit(raw: dict) -> None:
        events.append(raw)
        seen.set()

    task = asyncio.create_task(
        mgr.check_and_wait("toolu_1", "bash", {"command": "echo hi"}, "sess-1", emit)
    )
    await _wait_for_event(events, seen)
    raw = events[0]
    ts = datetime.datetime.fromisoformat(raw["ts"])
    expires_at = datetime.datetime.fromisoformat(raw["expires_at"])
    assert raw["timeout_s"] == 30
    assert (expires_at - ts).total_seconds() == pytest.approx(30.0, abs=0.01)

    mgr.respond("toolu_1", "deny_once")
    assert await task == (False, "deny_once")


async def test_requested_event_without_timeout_has_empty_deadline() -> None:
    mgr = PermissionManager(timeout_s=0)
    events: list[dict] = []
    seen = asyncio.Event()

    async def emit(raw: dict) -> None:
        events.append(raw)
        seen.set()

    task = asyncio.create_task(
        mgr.check_and_wait("toolu_1", "bash", {"command": "echo hi"}, "sess-1", emit)
    )
    await _wait_for_event(events, seen)
    assert events[0]["expires_at"] == ""
    assert events[0]["timeout_s"] == 0

    mgr.respond("toolu_1", "deny_once")
    await task


async def test_timeout_still_auto_denies() -> None:
    mgr = PermissionManager(timeout_s=0.02)
    events: list[dict] = []
    seen = asyncio.Event()

    async def emit(raw: dict) -> None:
        events.append(raw)
        seen.set()

    allowed, decision = await mgr.check_and_wait(
        "toolu_1", "bash", {"command": "echo hi"}, "sess-1", emit
    )
    assert (allowed, decision) == (False, "timeout")
    assert events[0]["expires_at"]
    assert mgr._pending == {}


async def test_cancel_pending_permission_cleans_up_future() -> None:
    mgr = PermissionManager(timeout_s=0)
    events: list[dict] = []
    seen = asyncio.Event()

    async def emit(raw: dict) -> None:
        events.append(raw)
        seen.set()

    task = asyncio.create_task(
        mgr.check_and_wait("toolu_1", "bash", {"command": "echo hi"}, "sess-1", emit)
    )
    await _wait_for_event(events, seen)
    assert "toolu_1" in mgr._pending

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert mgr._pending == {}
    # 迟到的审批响应应被安全忽略
    mgr.respond("toolu_1", "allow_once")
    assert mgr._pending == {}
