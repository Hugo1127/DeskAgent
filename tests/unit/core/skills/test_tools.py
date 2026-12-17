"""SkillCatalogTool / UseSkillTool 的调用、错误返回与动态可见性测试。"""
from __future__ import annotations

from desk_agent.core.bus.events import SkillInvokedEvent
from desk_agent.core.events.bus import EventBus
from desk_agent.core.permissions.policy import PermissionDecision, evaluate
from desk_agent.core.skills.loader import SkillLoader
from desk_agent.core.skills.runtime import SkillRun
from desk_agent.core.skills.tools import SkillCatalogTool, UseSkillTool
from desk_agent.core.tools.registry import ToolRegistry
from tests.unit.core.skills.support import SkillEnv, record_events, write_skill


async def test_catalog_tool_opens_gate_and_use_skill_emits_event(
    skill_env: SkillEnv,
) -> None:
    write_skill(skill_env.skills_dir, "alpha", "Alpha skill")
    run = SkillRun(SkillLoader())
    bus = EventBus()
    events = record_events(bus)
    catalog_tool = SkillCatalogTool(run)
    use_tool = UseSkillTool(run, bus, "run-1")

    assert use_tool.is_available() is False
    result = await catalog_tool.invoke({})
    assert result.is_error is False
    assert "alpha" in str(result.content)
    assert use_tool.is_available() is True

    result = await use_tool.invoke({"name": "alpha", "arguments": "target.md"})
    assert result.is_error is False
    assert "Skill body for target.md" in str(result.content)
    assert use_tool.is_available() is False

    invoked = [event for event in events if isinstance(event, SkillInvokedEvent)]
    assert len(invoked) == 1
    assert invoked[0].skill_name == "alpha"
    assert invoked[0].arguments == "target.md"
    assert invoked[0].via == "catalog"
    assert invoked[0].run_id == "run-1"


async def test_use_skill_before_catalog_returns_gate_error(skill_env: SkillEnv) -> None:
    write_skill(skill_env.skills_dir, "alpha", "Alpha")
    run = SkillRun(SkillLoader())
    tool = UseSkillTool(run, EventBus(), "run-2")

    result = await tool.invoke({"name": "alpha"})
    assert result.is_error is True
    assert result.error_type == "invalid_request"
    assert "skill_catalog" in str(result.content)


async def test_use_skill_unknown_name_lists_available(skill_env: SkillEnv) -> None:
    write_skill(skill_env.skills_dir, "alpha", "Alpha")
    run = SkillRun(SkillLoader())
    run.view_catalog()
    tool = UseSkillTool(run, EventBus(), "run-3")

    result = await tool.invoke({"name": "nope"})
    assert result.is_error is True
    assert result.error_type == "invalid_request"
    assert "Available skills: alpha" in str(result.content)


async def test_registry_hides_use_skill_until_catalog(skill_env: SkillEnv) -> None:
    write_skill(skill_env.skills_dir, "alpha", "Alpha")
    run = SkillRun(SkillLoader())
    registry = ToolRegistry()
    use_tool = UseSkillTool(run, EventBus(), "run-4")
    registry.register(SkillCatalogTool(run))
    registry.register(use_tool)

    def names() -> list[str]:
        return [str(schema["name"]) for schema in registry.tool_schemas()]

    assert names() == ["skill_catalog"]
    run.view_catalog()
    assert names() == ["skill_catalog", "use_skill"]
    await use_tool.invoke({"name": "alpha"})
    assert names() == ["skill_catalog"]


def test_skill_tools_are_auto_allowed() -> None:
    assert evaluate("skill_catalog", {}) == PermissionDecision.ALLOW
    assert evaluate("use_skill", {"name": "alpha"}) == PermissionDecision.ALLOW
