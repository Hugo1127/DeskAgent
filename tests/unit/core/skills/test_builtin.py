"""内置 Skill 的结构、白名单与保护条件测试。"""
from __future__ import annotations

import pytest

from desk_agent.core.skills.loader import SkillLoader, _parse_skill_file
from tests.unit.core.skills.support import SkillEnv

BUILTIN_DIR = SkillLoader._BUILTIN_DIR
BUILTIN_NAMES = (
    "init",
    "orchestrate",
    "review",
    "summarize",
    "port-inspector",
    "installed-software",
    "system-health",
)
SYSTEM_BASH_SKILLS = {
    "port-inspector": "端口",
    "installed-software": "已安装",
    "system-health": "CPU",
}


@pytest.mark.parametrize("name", BUILTIN_NAMES)
def test_builtin_skills_use_directory_layout(name: str) -> None:
    skill_path = BUILTIN_DIR / name / "SKILL.md"
    assert skill_path.is_file()
    assert not (BUILTIN_DIR / f"{name}.md").exists()

    skill = _parse_skill_file(skill_path)
    assert skill.name == name
    assert skill.description
    assert skill.system_prompt_template

    # 3 个系统查询 Skill 只申请 bash；其描述仍带各自领域关键词。
    keyword = SYSTEM_BASH_SKILLS.get(name)
    if keyword is not None:
        assert keyword in skill.description
        assert skill.allowed_tools == ["bash"]


def test_loader_discovers_builtin_directory_skills(builtin_env: SkillEnv) -> None:
    names = {skill.name for skill in SkillLoader().list_all_skills()}
    assert set(BUILTIN_NAMES) <= names


def test_port_inspector_keeps_self_process_guard() -> None:
    skill = _parse_skill_file(BUILTIN_DIR / "port-inspector" / "SKILL.md")
    body = skill.system_prompt_template
    assert "DeskAgent" in body
    assert "daemon.json" in body
    assert "do NOT kill" in body or "绝不杀" in body


def test_orchestrate_uses_unified_task_tool() -> None:
    skill = _parse_skill_file(BUILTIN_DIR / "orchestrate" / "SKILL.md")
    assert "task" in skill.allowed_tools
    for legacy in ("task_create", "task_update", "task_list", "task_get"):
        assert legacy not in skill.allowed_tools


def test_removed_system_query_tool_has_no_builtin_skill() -> None:
    # system_query 是工具名，不应再以 Skill 形式保留旧名字。
    assert not (BUILTIN_DIR / "system_query" / "SKILL.md").exists()
    assert not (BUILTIN_DIR / "system_query.md").exists()
