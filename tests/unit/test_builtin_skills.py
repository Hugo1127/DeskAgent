"""内置 Skill 的结构测试：目录式 name/SKILL.md 布局与 system_query 拆分。"""
from __future__ import annotations

import pytest

from desk_agent.core.skills.loader import SkillLoader, _parse_skill_file

_BUILTIN = SkillLoader._BUILTIN_DIR
_BUILTIN_NAMES = [
    "init",
    "orchestrate",
    "review",
    "summarize",
    "port-inspector",
    "installed-software",
    "system-health",
]


@pytest.mark.parametrize("name", _BUILTIN_NAMES)
def test_builtin_skills_use_directory_layout(name: str) -> None:
    assert (_BUILTIN / name / "SKILL.md").is_file()
    assert not (_BUILTIN / f"{name}.md").exists()
    skill = _parse_skill_file(_BUILTIN / name / "SKILL.md")
    assert skill.name == name
    assert skill.description


def test_loader_discovers_builtin_directory_skills() -> None:
    names = {skill.name for skill in SkillLoader().list_all_skills()}
    assert set(_BUILTIN_NAMES) <= names


@pytest.mark.parametrize(
    ("name", "keyword"),
    [
        ("port-inspector", "端口"),
        ("installed-software", "已安装"),
        ("system-health", "CPU"),
    ],
)
def test_system_skills_parse_with_bash_whitelist(name: str, keyword: str) -> None:
    skill = _parse_skill_file(_BUILTIN / name / "SKILL.md")
    assert skill.name == name
    assert keyword in skill.description
    assert skill.allowed_tools == ["bash"]
    assert skill.system_prompt_template


def test_port_inspector_keeps_self_process_guard() -> None:
    skill = _parse_skill_file(_BUILTIN / "port-inspector" / "SKILL.md")
    body = skill.system_prompt_template
    assert "DeskAgent" in body
    assert "daemon.json" in body
    assert "do NOT kill" in body or "绝不杀" in body


def test_orchestrate_uses_unified_task_tool() -> None:
    skill = _parse_skill_file(_BUILTIN / "orchestrate" / "SKILL.md")
    assert "task" in skill.allowed_tools
    for legacy in ("task_create", "task_update", "task_list", "task_get"):
        assert legacy not in skill.allowed_tools


def test_removed_system_query_tool_has_no_builtin_skill() -> None:
    # system_query 是工具名，不应再以 Skill 形式保留旧名字
    assert not (_BUILTIN / "system_query" / "SKILL.md").exists()
    assert not (_BUILTIN / "system_query.md").exists()
