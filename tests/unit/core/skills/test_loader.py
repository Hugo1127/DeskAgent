"""SkillLoader 的发现、解析与优先级测试。"""
from __future__ import annotations

from pathlib import Path

import pytest

from desk_agent.core.skills.loader import SkillLoader
from desk_agent.core.skills.runtime import SkillRun
from tests.unit.core.skills.support import (
    SkillEnv,
    write_flat_skill,
    write_skill,
)


def _body_of(loader: SkillLoader, name: str) -> str:
    skill = loader.resolve(name)
    assert skill is not None
    return skill.system_prompt_template


@pytest.mark.parametrize("layout", ["directory", "flat"])
def test_user_global_skill_layouts_are_discovered_and_loadable(
    skill_env: SkillEnv, layout: str
) -> None:
    """~/.desk/skills 下的目录式与扁平式 Skill 都能被发现并通过 catalog 加载。"""
    name = f"user-{layout}"
    description = f"User global {layout} skill"
    if layout == "directory":
        write_skill(skill_env.user_skills_dir, name, description)
    else:
        write_flat_skill(skill_env.user_skills_dir, name, description)

    loader = SkillLoader()
    assert name in loader.list_all()
    skill = loader.resolve(name)
    assert skill is not None
    assert skill.description == description
    assert "Skill body" in skill.system_prompt_template

    run = SkillRun(loader)
    assert name in [candidate.name for candidate in run.view_catalog()]
    loaded = run.load(name)
    assert loaded.name == name
    assert "Skill body" in loaded.system_prompt_template


def test_declared_frontmatter_name_wins_over_directory_name(skill_env: SkillEnv) -> None:
    skill_dir = skill_env.user_skills_dir / "folder-name"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: declared-name\ndescription: Declared name\n---\nBody",
        encoding="utf-8",
    )

    loader = SkillLoader()
    # catalog 与 use_skill 都使用 frontmatter 的 name，不能只认目录名。
    assert "declared-name" in loader.list_all()
    assert "folder-name" not in loader.list_all()
    skill = loader.resolve("declared-name")
    assert skill is not None
    assert skill.name == "declared-name"


def test_project_overrides_user_which_overrides_builtin(skill_env: SkillEnv) -> None:
    loader = SkillLoader()

    write_skill(skill_env.builtin, "same", "Builtin version", body="BUILTIN")
    assert "BUILTIN" in _body_of(loader, "same")

    write_skill(skill_env.user_skills_dir, "same", "User version", body="USER")
    assert "USER" in _body_of(loader, "same")

    write_skill(skill_env.skills_dir, "same", "Project version", body="PROJECT")
    assert "PROJECT" in _body_of(loader, "same")
    listed = {skill.name: skill for skill in loader.list_all_skills()}
    assert listed["same"].description == "Project version"


def test_ensure_user_skills_dir_creates_global_directory(skill_env: SkillEnv) -> None:
    path = SkillLoader.ensure_user_skills_dir()
    assert path == Path("~/.desk/skills").expanduser()
    assert path == skill_env.user_skills_dir
    assert path.is_dir()


@pytest.mark.parametrize(
    ("encoding", "name", "description"),
    [
        pytest.param("utf-8-sig", "bom", "BOM skill", id="utf8-bom"),
        pytest.param("utf-16", "utf16", "UTF-16 skill", id="utf16"),
    ],
)
def test_bom_prefixed_skill_files_are_parsed(
    skill_env: SkillEnv, encoding: str, name: str, description: str
) -> None:
    skill_dir = skill_env.skills_dir / name
    skill_dir.mkdir()
    text = (
        "---\n"
        f"name: {name}\n"
        f"description: {description}\n"
        "allowed_tools: [read_file]\n"
        "---\n"
        f"{name.upper()} body"
    )
    (skill_dir / "SKILL.md").write_bytes(text.encode(encoding))

    skill = SkillLoader().resolve(name)
    assert skill is not None
    assert skill.description == description
    assert skill.allowed_tools == ["read_file"]
    assert f"{name.upper()} body" in skill.system_prompt_template


def test_allowed_tools_ignores_unrelated_frontmatter_lists(skill_env: SkillEnv) -> None:
    skill_dir = skill_env.skills_dir / "metadata"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: metadata\n"
        "description: Metadata lists\n"
        "allowed_tools:\n"
        "  - read_file  # 读取文件\n"
        "  - bash\n"
        "metadata:\n"
        "  tags:\n"
        "    - not-a-tool\n"
        "---\n"
        "Body",
        encoding="utf-8",
    )

    skill = SkillLoader().resolve("metadata")
    assert skill is not None
    assert skill.allowed_tools == ["read_file", "bash"]


def test_unsafe_skill_names_are_rejected(skill_env: SkillEnv) -> None:
    loader = SkillLoader()
    assert loader.resolve("../outside") is None
    assert loader.resolve(r"..\outside") is None

    skill_dir = skill_env.skills_dir / "evil"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\nname: ../evil\ndescription: Unsafe\n---\nBody",
        encoding="utf-8",
    )
    assert loader.resolve("evil") is None


def test_root_readme_is_not_listed_as_skill(skill_env: SkillEnv) -> None:
    (skill_env.skills_dir / "README.md").write_text("# Skills\n", encoding="utf-8")
    assert "README" not in SkillLoader().list_all()


def test_directory_skill_without_name_uses_parent_directory(skill_env: SkillEnv) -> None:
    skill_dir = skill_env.skills_dir / "plain"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\ndescription: Plain description\n---\nPlain body",
        encoding="utf-8",
    )

    skill = SkillLoader().resolve("plain")
    assert skill is not None
    assert skill.name == "plain"
    assert skill.description == "Plain description"


def test_project_flat_skill_is_loadable(skill_env: SkillEnv) -> None:
    write_flat_skill(
        skill_env.skills_dir, "flat", "Flat layout", body="Flat body"
    )

    skill = SkillLoader().resolve("flat")
    assert skill is not None
    assert skill.name == "flat"
    assert "Flat body" in skill.system_prompt_template


def test_directory_layout_wins_over_flat_file(skill_env: SkillEnv) -> None:
    write_skill(
        skill_env.skills_dir, "alpha", "Directory layout", body="DIRECTORY BODY"
    )
    write_flat_skill(skill_env.skills_dir, "alpha", "Flat layout", body="FLAT BODY")

    loader = SkillLoader()
    skill = loader.resolve("alpha")
    assert skill is not None
    assert "DIRECTORY BODY" in skill.system_prompt_template
    listed = {candidate.name: candidate for candidate in loader.list_all_skills()}
    assert listed["alpha"].description == "Directory layout"
