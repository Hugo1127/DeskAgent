"""内置 Skill 的结构、白名单与保护条件测试。"""
from __future__ import annotations

import re

import pytest

from desk_agent.core.skills.loader import SkillLoader, _parse_skill_file
from desk_agent.core.tools.builtin.bash import validate_bash_command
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

# 这些旧写法在 Windows cmd-only + 禁中文命令的新约束下不再允许出现在内置 Skill 中。
FORBIDDEN_SKILL_PATTERNS = (
    "powershell",
    "pwsh",
    "get-",
    "invoke-",
    "$env:",
    "uname -s",
    "识别平台",
    "第一步：识别平台",
    "port_query",
    "port_inspect",
    "system_query",
)


def _shell_blocks(body: str) -> list[str]:
    return [
        match.group(1).strip()
        for match in re.finditer(r"```(?:bash|cmd|sh|shell)\n(.*?)```", body, re.S)
        if match.group(1).strip()
    ]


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
    assert "do NOT kill" in body or "绝不杀" in body
    # 新流程不再通过读取运行状态/令牌文件识别自身；只依据进程名与已有信息。
    assert "daemon.json" not in body
    assert "Runtime Environment" in body
    assert "netstat -ano" in body
    assert "tasklist" in body
    assert "NO_MATCH" in body
    assert "$ARGUMENTS" in body


@pytest.mark.parametrize("name", ("port-inspector", "system-health", "installed-software"))
def test_system_skills_are_cmd_only_and_have_stop_rules(name: str) -> None:
    skill = _parse_skill_file(BUILTIN_DIR / name / "SKILL.md")
    body = skill.system_prompt_template
    lowered = body.lower()
    for pattern in FORBIDDEN_SKILL_PATTERNS:
        assert pattern.lower() not in lowered, f"{name}: forbidden pattern {pattern!r}"
    assert "Runtime Environment" in body
    assert "停止" in body
    assert "不要自行探测" in body or "不要自行探测平台" in body


@pytest.mark.parametrize("name", BUILTIN_NAMES)
def test_builtin_skill_shell_blocks_are_ascii_and_cmd_safe(name: str) -> None:
    skill = _parse_skill_file(BUILTIN_DIR / name / "SKILL.md")
    for block in _shell_blocks(skill.system_prompt_template):
        assert block.isascii(), f"{name}: non-ASCII shell block:\n{block}"
        assert validate_bash_command(block, is_windows=True) is None, block
        assert validate_bash_command(block, is_windows=False) is None, block


def test_orchestrate_uses_unified_task_tool() -> None:
    skill = _parse_skill_file(BUILTIN_DIR / "orchestrate" / "SKILL.md")
    assert "task" in skill.allowed_tools
    for legacy in ("task_create", "task_update", "task_list", "task_get"):
        assert legacy not in skill.allowed_tools


def test_removed_system_query_tool_has_no_builtin_skill() -> None:
    # system_query 是工具名，不应再以 Skill 形式保留旧名字。
    assert not (BUILTIN_DIR / "system_query" / "SKILL.md").exists()
    assert not (BUILTIN_DIR / "system_query.md").exists()
