"""session 领域测试共享的会话工厂、manager 构造与 JSONL 读写 helper。"""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from desk_agent.core.events.bus import EventBus
from desk_agent.core.session.manager import SessionManager
from desk_agent.core.session.model import Session
from desk_agent.core.session.store import SessionStore


def make_session(
    sid: str,
    *,
    updated_at: str = "2026-01-01T00:00:00Z",
    run_ids: list[str] | None = None,
    title: str = "t",
) -> Session:
    """构造磁盘历史测试用 Session；默认值对应等待用户输入的历史会话。"""
    return Session(
        id=sid,
        mode="chat",
        status="waiting_for_input",
        title=title,
        created_at="2026-01-01T00:00:00Z",
        updated_at=updated_at,
        run_ids=list(run_ids or []),
    )


def make_manager(
    store: SessionStore,
    *,
    runner_factory: Callable[[], Any] | None = None,
    bus: EventBus | None = None,
) -> SessionManager:
    """基于同一个 store 构造 SessionManager；未指定 runner 时返回 None 的假工厂。"""
    return SessionManager(
        store,
        runner_factory=runner_factory if runner_factory is not None else (lambda: None),
        bus=bus if bus is not None else EventBus(),
    )


def write_events(path: Path, rows: list[dict[str, object] | str]) -> None:
    """将事件行（dict 或原样字符串，用于构造坏行）写入 JSONL 文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write((row if isinstance(row, str) else json.dumps(row)) + "\n")


def read_events(path: Path) -> list[dict[str, Any]]:
    """读取 JSONL 事件文件为 dict 列表。"""
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line
    ]
