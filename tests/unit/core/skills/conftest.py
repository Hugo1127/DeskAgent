"""Skill 测试夹具：隔离 HOME、cwd 与内置 Skill 目录。"""
from __future__ import annotations

from pathlib import Path

import pytest

from desk_agent.core.skills.loader import SkillLoader
from tests.unit.core.skills.support import SkillEnv, build_skill_env


@pytest.fixture
def skill_env(tmp_workdir: Path, monkeypatch: pytest.MonkeyPatch) -> SkillEnv:
    """隔离 HOME/cwd，并把内置 Skill 目录替换为空临时目录。"""
    return build_skill_env(tmp_workdir, monkeypatch)


@pytest.fixture
def builtin_env(tmp_workdir: Path, monkeypatch: pytest.MonkeyPatch) -> SkillEnv:
    """隔离 HOME/cwd，但保留真实内置 Skill 目录供发现测试使用。"""
    return build_skill_env(
        tmp_workdir,
        monkeypatch,
        builtin_dir=SkillLoader._BUILTIN_DIR,
    )
