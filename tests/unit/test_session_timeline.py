"""session.timeline 命令的单元测试：切回会话时补全聊天步骤。"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from _tmpdir import _TmpDir

from desk_agent.core.app import CoreApp
from desk_agent.core.events.bus import EventBus
from desk_agent.core.session.manager import SessionManager
from desk_agent.core.session.model import Session
from desk_agent.core.session.store import SessionStore


def _session(sid: str, run_ids: list[str]) -> Session:
    return Session(
        id=sid,
        mode="chat",
        status="waiting_for_input",
        title="timeline",
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
        run_ids=run_ids,
    )


def _write_events(path: Path, rows: list[dict[str, object] | str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write((row if isinstance(row, str) else json.dumps(row)) + "\n")


def test_get_timeline_reads_run_events_in_run_order_and_skips_bad_lines() -> None:
    with _TmpDir() as d:
        store = SessionStore(d)
        mgr = SessionManager(store, runner_factory=lambda: None, bus=EventBus())
        store.write_meta(_session("sess-1", ["run-b", "run-a"]))
        _write_events(
            store.runs_dir("sess-1") / "run-b" / "events.jsonl",
            [
                {"type": "run.started", "run_id": "run-b", "goal": "first", "ts": "t1"},
                "{broken json",
                {"type": "run.finished", "run_id": "run-b", "status": "success", "steps": 1, "ts": "t2"},
            ],
        )
        _write_events(
            store.runs_dir("sess-1") / "run-a" / "events.jsonl",
            [{"type": "run.started", "run_id": "run-a", "goal": "second", "ts": "t3"}],
        )

        run_ids, events = mgr.get_timeline("sess-1")
        assert run_ids == ["run-b", "run-a"]
        assert [e["type"] for e in events] == ["run.started", "run.finished", "run.started"]
        assert [e["run_id"] for e in events] == ["run-b", "run-b", "run-a"]


def test_get_timeline_skips_missing_run_file_and_returns_existing_events() -> None:
    with _TmpDir() as d:
        store = SessionStore(d)
        mgr = SessionManager(store, runner_factory=lambda: None, bus=EventBus())
        store.write_meta(_session("sess-1", ["run-missing", "run-ok"]))
        _write_events(
            store.runs_dir("sess-1") / "run-ok" / "events.jsonl",
            [{"type": "run.started", "run_id": "run-ok", "goal": "hello", "ts": "t1"}],
        )

        run_ids, events = mgr.get_timeline("sess-1")
        assert run_ids == ["run-missing", "run-ok"]
        assert [e["run_id"] for e in events] == ["run-ok"]


def test_session_timeline_handler_returns_snapshot() -> None:
    with _TmpDir() as d:
        store = SessionStore(d)
        mgr = SessionManager(store, runner_factory=lambda: None, bus=EventBus())
        store.write_meta(_session("sess-1", ["run-1"]))
        _write_events(
            store.runs_dir("sess-1") / "run-1" / "events.jsonl",
            [{"type": "step.started", "run_id": "run-1", "step": 1, "ts": "t1"}],
        )
        app = CoreApp()
        app._sessions = mgr

        result = asyncio.run(app._session_timeline_handler({"session_id": "sess-1"}))
        assert result.session_id == "sess-1"
        assert result.run_ids == ["run-1"]
        assert result.events == [
            {"type": "step.started", "run_id": "run-1", "step": 1, "ts": "t1"}
        ]
