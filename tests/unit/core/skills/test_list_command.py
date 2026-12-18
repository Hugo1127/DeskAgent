"""skill.list 命令的单元测试。"""
from __future__ import annotations

from desk_agent.core.host.app import CoreApp
from desk_agent.core.skills.loader import Skill, SkillLoader


class _StubSkillLoader(SkillLoader):
    def list_all_skills(self) -> list[Skill]:
        return [
            Skill(
                name="alpha",
                description="First line\nSecond line",
                system_prompt_template="",
            ),
            Skill(name="beta", description="", system_prompt_template=""),
        ]


async def test_skill_list_handler_returns_first_description_line() -> None:
    app = CoreApp()
    app._skill_loader = _StubSkillLoader()
    result = await app._skill_list_handler({})
    assert [(s.name, s.description) for s in result.skills] == [
        ("alpha", "First line"),
        ("beta", ""),
    ]


async def test_skill_list_handler_returns_empty_when_loader_is_missing() -> None:
    result = await CoreApp()._skill_list_handler({})
    assert result.skills == []
