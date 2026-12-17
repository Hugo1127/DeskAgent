"""EventWriter 并发隔离测试：并行 run 的事件不能互相写入对方的 events.jsonl。"""
from __future__ import annotations

import json

from _tmpdir import _TmpDir

from desk_agent.core.bus.events import (
    RunFinishedEvent,
    RunStartedEvent,
    SessionMessageReceivedEvent,
    StepStartedEvent,
    SubagentFinishedEvent,
    SubagentStartedEvent,
)
from desk_agent.core.events.bus import EventBus
from desk_agent.core.events.writer import EventWriter


def _types(path) -> list[str]:
    return [
        json.loads(line)["type"]
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


async def test_concurrent_writers_only_persist_own_run_events() -> None:
    with _TmpDir() as d:
        path_a = d / "run-a" / "events.jsonl"
        path_b = d / "run-b" / "events.jsonl"
        path_a.parent.mkdir(parents=True)
        path_b.parent.mkdir(parents=True)
        bus = EventBus()

        async with EventWriter(path_a, run_id="run-a") as writer_a, EventWriter(
            path_b, run_id="run-b"
        ) as writer_b:
            writer_a.subscribe(bus)
            writer_b.subscribe(bus)
            await bus.publish(
                RunStartedEvent(run_id="run-a", goal="a", ts="t", session_id="s1")
            )
            await bus.publish(
                RunStartedEvent(run_id="run-b", goal="b", ts="t", session_id="s2")
            )
            await bus.publish(
                SessionMessageReceivedEvent(session_id="s1", content="hi", ts="t")
            )
            await bus.publish(StepStartedEvent(run_id="run-a", step=1, ts="t"))
            await bus.publish(StepStartedEvent(run_id="run-b", step=1, ts="t"))
            await bus.publish(
                RunFinishedEvent(run_id="run-a", status="success", steps=1, ts="t")
            )
            await bus.publish(
                RunFinishedEvent(run_id="run-b", status="success", steps=1, ts="t")
            )

        assert _types(path_a) == ["run.started", "step.started", "run.finished"]
        assert _types(path_b) == ["run.started", "step.started", "run.finished"]
        assert json.loads(path_a.read_text(encoding="utf-8").splitlines()[0])["run_id"] == "run-a"
        assert json.loads(path_b.read_text(encoding="utf-8").splitlines()[0])["run_id"] == "run-b"


async def test_writer_archives_direct_and_nested_subagent_events_of_own_run() -> None:
    with _TmpDir() as d:
        path = d / "events.jsonl"
        async with EventWriter(path, run_id="run-a") as writer:
            await writer.handle(
                SubagentStartedEvent(
                    run_id="child-a", parent_run_id="run-a", description="child", ts="t"
                )
            )
            await writer.handle(StepStartedEvent(run_id="child-a", step=1, ts="t"))
            await writer.handle(
                SubagentStartedEvent(
                    run_id="grand-a", parent_run_id="child-a", description="grand", ts="t"
                )
            )
            await writer.handle(StepStartedEvent(run_id="grand-a", step=1, ts="t"))
            await writer.handle(
                SubagentFinishedEvent(
                    run_id="grand-a", parent_run_id="child-a", status="success", ts="t"
                )
            )
            await writer.handle(
                SubagentFinishedEvent(
                    run_id="child-a", parent_run_id="run-a", status="success", ts="t"
                )
            )
            # 其他 run 的子 Agent 不属于本 run
            await writer.handle(
                SubagentStartedEvent(
                    run_id="child-b", parent_run_id="run-b", description="other", ts="t"
                )
            )
            await writer.handle(StepStartedEvent(run_id="child-b", step=1, ts="t"))

        assert _types(path) == [
            "subagent.started",
            "step.started",
            "subagent.started",
            "step.started",
            "subagent.finished",
            "subagent.finished",
        ]
        run_ids = [
            json.loads(line).get("run_id")
            for line in path.read_text(encoding="utf-8").splitlines()
        ]
        assert run_ids == ["child-a", "child-a", "grand-a", "grand-a", "grand-a", "child-a"]
