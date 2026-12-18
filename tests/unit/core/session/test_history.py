"""session 磁盘历史单元测试：会话列表、重启后历史读取与时间线快照。"""
from __future__ import annotations

from pathlib import Path

import pytest

from desk_agent.core.bus.envelope import HandlerError
from desk_agent.core.host.app import CoreApp
from desk_agent.core.session.manager import SessionManager
from desk_agent.core.session.store import SessionStore
from tests.unit.core.session.support import make_session, write_events


def test_store_list_sessions_sorted_by_updated_at(store: SessionStore) -> None:
    store.write_meta(
        make_session("sess-old", updated_at="2026-01-01T00:00:00Z", run_ids=["r1", "r2"])
    )
    store.write_meta(
        make_session("sess-new", updated_at="2026-02-01T00:00:00Z", run_ids=["r1", "r2"])
    )
    sessions = store.list_sessions()
    assert [s.id for s in sessions] == ["sess-new", "sess-old"]
    assert len(sessions[0].run_ids) == 2  # run_count 由 handler 推导


def test_store_list_sessions_skips_broken_meta(
    store: SessionStore, tmp_workdir: Path
) -> None:
    store.write_meta(make_session("sess-ok"))
    broken = tmp_workdir / "sess-broken"
    broken.mkdir()
    (broken / "meta.json").write_text("{bad json", encoding="utf-8")
    assert [s.id for s in store.list_sessions()] == ["sess-ok"]


def test_manager_list_sessions_delegates_to_store(
    store: SessionStore, manager: SessionManager
) -> None:
    store.write_meta(make_session("sess-a"))
    assert [s.id for s in manager.list_sessions()] == ["sess-a"]


async def test_get_history_loads_from_disk_after_restart(
    store: SessionStore, manager: SessionManager
) -> None:
    """session 不在内存（模拟 daemon 重启）时，get_history 仍能按磁盘 meta.json 读取历史。"""
    sid = "sess-abc"
    store.write_meta(make_session(sid))
    store.append_message(sid, "user", "hello")
    store.append_message(sid, "assistant", "hi")

    messages = await manager.get_history(sid)
    assert [m["content"] for m in messages] == ["hello", "hi"]
    # 加载后进入内存缓存，可直接取到
    assert manager._get_session(sid).id == sid  # type: ignore[attr-defined]


async def test_get_history_missing_session_raises_not_found(
    manager: SessionManager,
) -> None:
    with pytest.raises(HandlerError) as exc_info:
        await manager.get_history("sess-missing")
    assert exc_info.value.code == -32010  # SESSION_NOT_FOUND


# ---------- session.timeline ----------


async def test_get_timeline_reads_run_events_in_run_order_and_skips_bad_lines(
    store: SessionStore, manager: SessionManager
) -> None:
    store.write_meta(make_session("sess-1", run_ids=["run-b", "run-a"]))
    write_events(
        store.runs_dir("sess-1") / "run-b" / "events.jsonl",
        [
            {"type": "run.started", "run_id": "run-b", "goal": "first", "ts": "t1"},
            "{broken json",
            {
                "type": "run.finished",
                "run_id": "run-b",
                "status": "success",
                "steps": 1,
                "ts": "t2",
            },
        ],
    )
    write_events(
        store.runs_dir("sess-1") / "run-a" / "events.jsonl",
        [{"type": "run.started", "run_id": "run-a", "goal": "second", "ts": "t3"}],
    )

    run_ids, events = manager.get_timeline("sess-1")
    assert run_ids == ["run-b", "run-a"]
    assert [e["type"] for e in events] == ["run.started", "run.finished", "run.started"]
    assert [e["run_id"] for e in events] == ["run-b", "run-b", "run-a"]


async def test_get_timeline_skips_missing_run_file_and_returns_existing_events(
    store: SessionStore, manager: SessionManager
) -> None:
    store.write_meta(make_session("sess-1", run_ids=["run-missing", "run-ok"]))
    write_events(
        store.runs_dir("sess-1") / "run-ok" / "events.jsonl",
        [{"type": "run.started", "run_id": "run-ok", "goal": "hello", "ts": "t1"}],
    )

    run_ids, events = manager.get_timeline("sess-1")
    assert run_ids == ["run-missing", "run-ok"]
    assert [e["run_id"] for e in events] == ["run-ok"]


async def test_session_timeline_handler_returns_snapshot(
    store: SessionStore, manager: SessionManager
) -> None:
    store.write_meta(make_session("sess-1", run_ids=["run-1"]))
    write_events(
        store.runs_dir("sess-1") / "run-1" / "events.jsonl",
        [{"type": "step.started", "run_id": "run-1", "step": 1, "ts": "t1"}],
    )
    app = CoreApp()
    app._sessions = manager

    result = await app._session_timeline_handler({"session_id": "sess-1"})
    assert result.session_id == "sess-1"
    assert result.run_ids == ["run-1"]
    assert result.events == [
        {"type": "step.started", "run_id": "run-1", "step": 1, "ts": "t1"}
    ]
