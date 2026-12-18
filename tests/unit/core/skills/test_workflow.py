"""Skill 在 system prompt、AgentLoop、AgentRunner 与 Session 中的接线测试。"""
from __future__ import annotations

import json

from desk_agent.core.bus.events import SkillInvokedEvent
from desk_agent.core.engine.context import ExecutionContext
from desk_agent.core.engine.loop import AgentLoop
from desk_agent.core.engine.runner import AgentRunner
from desk_agent.core.events.bus import EventBus
from desk_agent.core.host.config import DeskConfig
from desk_agent.core.session.manager import SessionManager
from desk_agent.core.session.store import SessionStore
from desk_agent.core.skills.loader import SkillLoader
from desk_agent.core.skills.runtime import SkillRun
from desk_agent.core.skills.tools import SkillCatalogTool, UseSkillTool
from desk_agent.core.task.manager import TaskManager
from desk_agent.core.tools.registry import ToolRegistry
from tests.unit.core.skills.support import (
    CaptureRunner,
    FakeProvider,
    SkillEnv,
    record_events,
    write_skill,
)


def _tool_result_contents(context: ExecutionContext) -> list[str]:
    contents: list[str] = []
    for message in context.messages:
        content = message["content"]
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                contents.append(str(block.get("content", "")))
    return contents


def test_context_keeps_base_prompt_and_appends_skill_protocol() -> None:
    ctx = ExecutionContext(
        run_id="run-5",
        goal="goal",
        max_steps=3,
        system_prompt_extra="## Active Skill: alpha\nACTIVE BODY",
    )
    text = ctx.system_prompt("BASE PROMPT", skill_protocol="SKILL PROTOCOL")
    assert text.index("BASE PROMPT") < text.index("SKILL PROTOCOL")
    assert text.index("SKILL PROTOCOL") < text.index("ACTIVE BODY")
    assert "BASE PROMPT" in text


def test_context_override_does_not_drop_skill_sections() -> None:
    ctx = ExecutionContext(
        run_id="run-6",
        goal="goal",
        max_steps=3,
        system_prompt_override="ROLE PROMPT",
        system_prompt_extra="ACTIVE BODY",
    )
    text = ctx.system_prompt("BASE PROMPT", skill_protocol="SKILL PROTOCOL")
    assert "BASE PROMPT" not in text
    assert "ROLE PROMPT" in text
    assert "SKILL PROTOCOL" in text
    assert "ACTIVE BODY" in text


async def test_loop_schedules_catalog_then_load_then_continue(
    skill_env: SkillEnv,
) -> None:
    write_skill(skill_env.skills_dir, "alpha", "Alpha", body="Handle $ARGUMENTS")
    run = SkillRun(SkillLoader())
    bus = EventBus()
    registry = ToolRegistry()
    registry.register(SkillCatalogTool(run))
    registry.register(UseSkillTool(run, bus, "run-loop"))
    provider = FakeProvider()
    loop = AgentLoop(provider, registry, bus)
    context = ExecutionContext(run_id="run-loop", goal="do it", max_steps=10)

    await loop.run(context)

    assert context.status == "success"
    assert context.result == "done"
    # loop 负责调度：use_skill 只在 catalog 之后出现，加载后再次隐藏。
    assert provider.schemas == [
        ["skill_catalog"],
        ["skill_catalog", "use_skill"],
        ["skill_catalog"],
    ]
    assert "Skill 使用协议" in provider.systems[0]
    assert run.loaded.keys() == {"alpha"}
    assert any("Handle input.txt" in text for text in _tool_result_contents(context))


def test_runner_wires_skill_tools_at_front_of_registry(skill_env: SkillEnv) -> None:
    write_skill(skill_env.skills_dir, "alpha", "Alpha")
    runner = AgentRunner(DeskConfig(), skill_loader=SkillLoader())
    run = SkillRun(SkillLoader())
    registry = runner._build_registry(  # type: ignore[attr-defined]
        TaskManager(skill_env.project / "tasks"),
        bus=EventBus(),
        run_id="run-wire",
        skill_run=run,
    )

    def names() -> list[str]:
        return [str(schema["name"]) for schema in registry.tool_schemas()]

    # catalog 排在最前，闸门打开前 use_skill 不可见，打开后才被模型看到。
    assert names()[0] == "skill_catalog"
    assert "use_skill" not in names()
    run.view_catalog()
    assert names()[:2] == ["skill_catalog", "use_skill"]


async def test_runner_end_to_end_persists_skill_invocation(
    skill_env: SkillEnv,
) -> None:
    write_skill(skill_env.skills_dir, "alpha", "Alpha", body="Handle $ARGUMENTS")
    provider = FakeProvider()
    runner = AgentRunner(
        DeskConfig(),
        provider=provider,
        runs_dir=skill_env.project / "runs",
        skill_loader=SkillLoader(),
    )

    outcome = await runner.run_and_capture("do it")

    assert outcome.status == "success"
    assert outcome.result == "done"
    # runner 负责接线与落盘：真实执行了 use_skill，事件写入 runs/<run_id>/events.jsonl。
    run_dirs = list((skill_env.project / "runs").iterdir())
    assert len(run_dirs) == 1
    events_path = run_dirs[0] / "events.jsonl"
    assert events_path.is_file()
    events = [
        json.loads(line)
        for line in events_path.read_text(encoding="utf-8").splitlines()
        if line
    ]
    event_types = [event["type"] for event in events]
    assert "run.started" in event_types
    assert "run.finished" in event_types
    finished = next(event for event in events if event["type"] == "run.finished")
    assert finished["status"] == "success"
    invoked = next(event for event in events if event["type"] == "skill.invoked")
    assert invoked["skill_name"] == "alpha"
    assert invoked["arguments"] == "input.txt"
    assert invoked["via"] == "catalog"


async def test_session_explicit_skill_keeps_base_prompt(skill_env: SkillEnv) -> None:
    write_skill(
        skill_env.skills_dir,
        "alpha",
        "Alpha",
        body="Explicit $ARGUMENTS",
        allowed_tools=["read_file"],
    )
    runner = CaptureRunner()
    bus = EventBus()
    events = record_events(bus)
    store = SessionStore(skill_env.project / "sessions")
    manager = SessionManager(
        store,
        runner_factory=lambda: runner,  # type: ignore[arg-type, return-value]
        bus=bus,
        skill_loader=SkillLoader(),
    )
    session = await manager.create(mode="chat")
    await manager.send_message(session.id, "/alpha TARGET")

    assert runner.calls
    call = runner.calls[0]
    assert call["goal"] == "/alpha TARGET"
    assert call["preloaded_skill"].name == "alpha"
    assert call["tool_whitelist"] == ["read_file"]
    assert "## Active Skill: alpha" in call["system_prompt_extra"]
    assert "Explicit TARGET" in call["system_prompt_extra"]
    # 显式 Skill 走 system_prompt_extra，不再整体覆盖基础 system prompt。
    assert "system_prompt_override" not in call

    invoked = [event for event in events if isinstance(event, SkillInvokedEvent)]
    assert len(invoked) == 1
    assert invoked[0].skill_name == "alpha"
    assert invoked[0].arguments == "TARGET"
    assert invoked[0].via == "explicit"
    assert invoked[0].run_id == call["run_id"]
