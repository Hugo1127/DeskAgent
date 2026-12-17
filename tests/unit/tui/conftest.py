"""TUI 测试共享 fixture。"""
from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from .support import FakeClient, TuiHarness, TuiSession, wait_until


@pytest.fixture
async def tui() -> AsyncIterator[TuiSession]:
    """启动只注入假 client 的 TUI，等待输入框就绪后交给用例。"""
    fake = FakeClient()
    app = TuiHarness(fake)
    async with app.run_test() as pilot:
        await pilot.pause()
        await wait_until(lambda: app.booted)
        await pilot.pause()
        await wait_until(lambda: not app.query_one("#prompt").disabled)
        yield TuiSession(app, pilot, fake)
