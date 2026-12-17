"""SkillRun 闸门、catalog 文本与 Skill 正文格式化测试。"""
from __future__ import annotations

import pytest

from desk_agent.core.skills.loader import SkillLoader
from desk_agent.core.skills.runtime import (
    SkillGateError,
    SkillLimitError,
    SkillNotFoundError,
    SkillRun,
    format_catalog,
    format_skill_load,
)
from tests.unit.core.skills.support import SkillEnv, write_skill


def test_catalog_lists_sorted_skills_and_opens_selection_gate(
    skill_env: SkillEnv,
) -> None:
    write_skill(skill_env.skills_dir, "beta", "Beta description")
    write_skill(skill_env.skills_dir, "alpha", "Alpha description")
    run = SkillRun(SkillLoader())

    assert run.can_load is False
    skills = run.view_catalog()

    assert [skill.name for skill in skills] == ["alpha", "beta"]
    assert run.can_load is True
    text = format_catalog(run, skills)
    assert "- alpha: Alpha description" in text
    assert "- beta: Beta description" in text


def test_one_skill_per_catalog_call_and_reopen_gate(skill_env: SkillEnv) -> None:
    write_skill(skill_env.skills_dir, "alpha", "Alpha")
    write_skill(skill_env.skills_dir, "beta", "Beta")
    run = SkillRun(SkillLoader())

    with pytest.raises(SkillGateError):
        run.load("alpha")

    run.view_catalog()
    assert run.load("alpha").name == "alpha"
    assert run.can_load is False
    with pytest.raises(SkillGateError):
        run.load("beta")

    # 下一阶段重新判断后，才能加载第二个。
    run.view_catalog()
    assert run.load("beta").name == "beta"
    assert set(run.loaded) == {"alpha", "beta"}


def test_unknown_skill_reports_available_names(skill_env: SkillEnv) -> None:
    write_skill(skill_env.skills_dir, "alpha", "Alpha")
    run = SkillRun(SkillLoader())
    run.view_catalog()

    with pytest.raises(SkillNotFoundError) as exc:
        run.load("nope")
    assert exc.value.available == ["alpha"]


def test_load_limit_blocks_further_loads_and_catalog_shows_hint(
    skill_env: SkillEnv,
) -> None:
    for index in range(6):
        write_skill(skill_env.skills_dir, f"s{index}", f"Skill {index}")
    run = SkillRun(SkillLoader(), max_loaded=5)

    for index in range(5):
        assert run.view_catalog()
        run.load(f"s{index}")

    assert len(run.loaded) == 5
    assert run.can_load is False
    text = format_catalog(run, run.view_catalog())
    assert "load limit reached" in text.lower()
    with pytest.raises(SkillLimitError):
        run.load("s5")


def test_empty_catalog_keeps_gate_closed(skill_env: SkillEnv) -> None:
    run = SkillRun(SkillLoader())

    assert run.view_catalog() == []
    assert run.can_load is False
    assert "No skills are installed" in format_catalog(run, [])


def test_explicit_seed_counts_as_loaded(skill_env: SkillEnv) -> None:
    write_skill(skill_env.skills_dir, "alpha", "Alpha")
    skill = SkillLoader().resolve("alpha")
    assert skill is not None
    run = SkillRun(SkillLoader())
    run.seed(skill)

    assert run.can_load is False
    assert set(run.loaded) == {"alpha"}


def test_format_skill_load_replaces_arguments(skill_env: SkillEnv) -> None:
    write_skill(skill_env.skills_dir, "alpha", "Alpha", body="Do $ARGUMENTS now")
    skill = SkillLoader().resolve("alpha")
    assert skill is not None
    text = format_skill_load(skill, "the thing")
    assert "Do the thing now" in text
    assert "BEGIN SKILL alpha" in text
    assert "END SKILL alpha" in text
