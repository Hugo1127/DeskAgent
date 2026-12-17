"""Skill 单元测试共享的隔离环境与辅助构造器。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from desk_agent.core.events.bus import EventBus
from desk_agent.core.llm.types import LlmResponse, ToolCallBlock
from desk_agent.core.skills.loader import SkillLoader

DEFAULT_SKILL_BODY = "Skill body for $ARGUMENTS"


@dataclass(frozen=True)
class SkillEnv:
    """隔离后的 Skill 根目录布局（临时目录由根 fixture 清理）。"""

    root: Path
    home: Path
    builtin: Path
    project: Path
    skills_dir: Path
    user_skills_dir: Path


def build_skill_env(
    tmp_workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    builtin_dir: Path | None = None,
) -> SkillEnv:
    """隔离 HOME/cwd；默认同时把内置 Skill 目录替换为空目录。

    传入 ``builtin_dir`` 时保留真实内置目录，只隔离 HOME 与 cwd。
    """
    home = tmp_workdir / "home"
    project = tmp_workdir / "project"
    skills_dir = project / ".desk" / "skills"
    home.mkdir(parents=True, exist_ok=True)
    skills_dir.mkdir(parents=True, exist_ok=True)
    builtin = builtin_dir or tmp_workdir / "builtin"
    if builtin_dir is None:
        builtin.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(SkillLoader, "_BUILTIN_DIR", builtin)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.chdir(project)
    return SkillEnv(
        root=tmp_workdir,
        home=home,
        builtin=builtin,
        project=project,
        skills_dir=skills_dir,
        user_skills_dir=home / ".desk" / "skills",
    )


def write_skill(
    skills_dir: Path,
    name: str,
    description: str,
    *,
    body: str = DEFAULT_SKILL_BODY,
    allowed_tools: list[str] | None = None,
) -> Path:
    """写入目录式 ``<name>/SKILL.md`` 并返回其路径。"""
    skill_dir = skills_dir / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    lines = ["---", f"name: {name}", f"description: {description}"]
    if allowed_tools:
        lines.append("allowed_tools:")
        lines.extend(f"  - {tool}" for tool in allowed_tools)
    lines.extend(["---", body])
    path = skill_dir / "SKILL.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def write_flat_skill(
    skills_dir: Path,
    name: str,
    description: str,
    *,
    body: str = DEFAULT_SKILL_BODY,
) -> Path:
    """写入扁平式 ``<name>.md`` 并返回其路径。"""
    skills_dir.mkdir(parents=True, exist_ok=True)
    path = skills_dir / f"{name}.md"
    path.write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n{body}",
        encoding="utf-8",
    )
    return path


def record_events(bus: EventBus) -> list[Any]:
    """订阅事件总线，并返回持续收集事件（按发布顺序）的列表。"""
    events: list[Any] = []

    async def collect(event: Any) -> None:
        events.append(event)

    bus.subscribe(collect)
    return events


class FakeProvider:
    """按 step 返回固定的 catalog → use_skill → end_turn 脚本。"""

    def __init__(
        self,
        *,
        skill_name: str = "alpha",
        arguments: str = "input.txt",
    ) -> None:
        self.schemas: list[list[str]] = []
        self.systems: list[str] = []
        self._skill_name = skill_name
        self._arguments = arguments

    async def chat(
        self,
        messages: list[dict[str, object]],
        tool_schemas: list[dict[str, object]],
        bus: EventBus,
        run_id: str,
        *,
        step: int = 0,
        system: str | None = None,
    ) -> LlmResponse:
        self.schemas.append([str(schema["name"]) for schema in tool_schemas])
        self.systems.append(system or "")
        if step == 1:
            return LlmResponse(
                stop_reason="tool_use",
                tool_calls=[ToolCallBlock("t1", "skill_catalog", {})],
            )
        if step == 2:
            return LlmResponse(
                stop_reason="tool_use",
                tool_calls=[
                    ToolCallBlock(
                        "t2",
                        "use_skill",
                        {"name": self._skill_name, "arguments": self._arguments},
                    )
                ],
            )
        return LlmResponse(stop_reason="end_turn", text="done")


class CaptureRunner:
    """记录 session 传给 runner 的参数，不执行真实 run。"""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def run_and_capture(self, goal: str, **kwargs: Any) -> None:
        self.calls.append({"goal": goal, **kwargs})
