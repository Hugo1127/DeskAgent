"""Skill 固定加载流程的单元测试。

覆盖：
- SkillRun 闸门：catalog 前不可加载、每次 catalog 只加载一个、单 run 上限
- skill_catalog / use_skill 工具输出与 skill.invoked 事件
- 工具清单动态隐藏 use_skill
- 基础 system prompt 保留 + Skill 协议 / 显式 Skill 追加
- AgentLoop 中「先 catalog、再 load、再继续」的真实工具调用序列
- SessionManager 显式 /name 的注入语义（不再覆盖基础提示）
"""
from __future__ import annotations

import asyncio
import os
import shutil
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from _tmpdir import _TmpDir

from desk_agent.core.bus.events import SkillInvokedEvent
from desk_agent.core.config import DeskConfig
from desk_agent.core.context import ExecutionContext
from desk_agent.core.events.bus import EventBus
from desk_agent.core.llm.types import LlmResponse, ToolCallBlock
from desk_agent.core.loop import AgentLoop
from desk_agent.core.permissions.policy import PermissionDecision, evaluate
from desk_agent.core.runner import AgentRunner
from desk_agent.core.session.manager import SessionManager
from desk_agent.core.session.store import SessionStore
from desk_agent.core.skills.loader import SkillLoader
from desk_agent.core.skills.runtime import (
    SkillGateError,
    SkillLimitError,
    SkillNotFoundError,
    SkillRun,
    format_catalog,
    format_skill_load,
)
from desk_agent.core.skills.tools import SkillCatalogTool, UseSkillTool
from desk_agent.core.task.manager import TaskManager
from desk_agent.core.tools.registry import ToolRegistry


def _write_skill(
    skills_dir: Path,
    name: str,
    description: str,
    *,
    body: str = "Skill body for $ARGUMENTS",
    allowed_tools: list[str] | None = None,
) -> None:
    skill_dir = skills_dir / name
    skill_dir.mkdir(parents=True)
    lines = ["---", f"name: {name}", f"description: {description}"]
    if allowed_tools:
        lines.append("allowed_tools:")
        lines.extend(f"  - {tool}" for tool in allowed_tools)
    lines.extend(["---", body])
    (skill_dir / "SKILL.md").write_text("\n".join(lines), encoding="utf-8")


@contextmanager
def _skill_env(monkeypatch: pytest.MonkeyPatch):
    """在项目内建临时目录，隔离 cwd 与 HOME，避免污染真实 Skill。"""
    original = Path.cwd()
    tmp = _TmpDir()
    root = tmp.path.resolve()
    home = root / "home"
    home.mkdir()
    builtin = root / "builtin"
    builtin.mkdir()
    project = root / "project"
    skills_dir = project / ".desk" / "skills"
    skills_dir.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(SkillLoader, "_BUILTIN_DIR", builtin)
    monkeypatch.chdir(project)
    try:
        yield project, skills_dir
    finally:
        os.chdir(original)
        shutil.rmtree(root, ignore_errors=True)


def _loader() -> SkillLoader:
    return SkillLoader()


def test_user_global_directory_skill_is_discovered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _skill_env(monkeypatch) as (_, _project_skills):
        global_dir = Path("~/.desk/skills").expanduser()
        global_dir.mkdir(parents=True)
        _write_skill(global_dir, "user-only", "From user home")

        loader = _loader()
        assert "user-only" in loader.list_all()
        skill = loader.resolve("user-only")
        assert skill is not None
        assert skill.description == "From user home"
        assert "Skill body" in skill.system_prompt_template


def test_user_global_skill_can_be_loaded_through_catalog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _skill_env(monkeypatch) as (_, _project_skills):
        global_dir = Path("~/.desk/skills").expanduser()
        global_dir.mkdir(parents=True)
        _write_skill(global_dir, "user-loadable", "Loadable global skill")

        run = SkillRun(_loader())
        names = [s.name for s in run.view_catalog()]
        assert "user-loadable" in names
        skill = run.load("user-loadable")
        assert skill.name == "user-loadable"
        assert "Skill body" in skill.system_prompt_template


def test_user_global_flat_skill_is_discovered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _skill_env(monkeypatch) as (_, _project_skills):
        global_dir = Path("~/.desk/skills").expanduser()
        global_dir.mkdir(parents=True)
        (global_dir / "flat-user.md").write_text(
            "---\nname: flat-user\ndescription: Flat global skill\n---\nFlat body",
            encoding="utf-8",
        )

        skill = _loader().resolve("flat-user")
        assert skill is not None
        assert skill.description == "Flat global skill"


def test_user_global_skill_name_can_differ_from_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _skill_env(monkeypatch) as (_, _project_skills):
        global_dir = Path("~/.desk/skills").expanduser()
        skill_dir = global_dir / "folder-name"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            "---\nname: declared-name\ndescription: Declared name\n---\nBody",
            encoding="utf-8",
        )

        loader = _loader()
        # catalog 与 use_skill 都使用 frontmatter 的 name，不能只认目录名。
        assert "declared-name" in loader.list_all()
        skill = loader.resolve("declared-name")
        assert skill is not None
        assert skill.name == "declared-name"


def test_project_skill_overrides_user_global(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _skill_env(monkeypatch) as (_, project_skills):
        global_dir = Path("~/.desk/skills").expanduser()
        global_dir.mkdir(parents=True)
        _write_skill(global_dir, "same", "Global version", body="GLOBAL")
        _write_skill(project_skills, "same", "Project version", body="PROJECT")

        loader = _loader()
        skill = loader.resolve("same")
        assert skill is not None
        assert "PROJECT" in skill.system_prompt_template
        listed = {s.name: s for s in loader.list_all_skills()}
        assert listed["same"].description == "Project version"


def test_ensure_user_skills_dir_creates_global_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _skill_env(monkeypatch) as (_, _project_skills):
        path = SkillLoader.ensure_user_skills_dir()
        assert path == Path("~/.desk/skills").expanduser()
        assert path.is_dir()


def test_bom_prefixed_skill_file_is_parsed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _skill_env(monkeypatch) as (_, skills_dir):
        skill_dir = skills_dir / "bom"
        skill_dir.mkdir()
        (skill_dir / "SKILL.md").write_bytes(
            (
                "\ufeff---\n"
                "name: bom\n"
                "description: BOM skill\n"
                "allowed_tools: [read_file]\n"
                "---\n"
                "BOM body"
            ).encode("utf-8")
        )

        skill = _loader().resolve("bom")
        assert skill is not None
        assert skill.description == "BOM skill"
        assert skill.allowed_tools == ["read_file"]
        assert "BOM body" in skill.system_prompt_template


def test_utf16_skill_file_is_parsed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _skill_env(monkeypatch) as (_, skills_dir):
        skill_dir = skills_dir / "utf16"
        skill_dir.mkdir()
        (skill_dir / "SKILL.md").write_bytes(
            (
                "---\n"
                "name: utf16\n"
                "description: UTF-16 skill\n"
                "---\n"
                "UTF16 body"
            ).encode("utf-16")
        )

        skill = _loader().resolve("utf16")
        assert skill is not None
        assert skill.description == "UTF-16 skill"
        assert "UTF16 body" in skill.system_prompt_template


def test_allowed_tools_ignores_unrelated_frontmatter_lists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _skill_env(monkeypatch) as (_, skills_dir):
        skill_dir = skills_dir / "metadata"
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

        skill = _loader().resolve("metadata")
        assert skill is not None
        assert skill.allowed_tools == ["read_file", "bash"]


def test_unsafe_skill_name_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _skill_env(monkeypatch) as (_, skills_dir):
        assert _loader().resolve("../outside") is None
        assert _loader().resolve(r"..\outside") is None
        skill_dir = skills_dir / "evil"
        skill_dir.mkdir()
        (skill_dir / "SKILL.md").write_text(
            "---\nname: ../evil\ndescription: Unsafe\n---\nBody",
            encoding="utf-8",
        )
        assert _loader().resolve("evil") is None


def test_root_readme_is_not_listed_as_skill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _skill_env(monkeypatch) as (_, skills_dir):
        (skills_dir / "README.md").write_text("# Skills\n", encoding="utf-8")
        assert "README" not in _loader().list_all()


def test_directory_skill_defaults_name_to_parent(monkeypatch: pytest.MonkeyPatch) -> None:
    with _skill_env(monkeypatch) as (_, skills_dir):
        skill_dir = skills_dir / "plain"
        skill_dir.mkdir()
        (skill_dir / "SKILL.md").write_text(
            "---\ndescription: Plain description\n---\nPlain body",
            encoding="utf-8",
        )

        skill = _loader().resolve("plain")
        assert skill is not None
        assert skill.name == "plain"
        assert skill.description == "Plain description"


def test_flat_skill_layout_still_supported(monkeypatch: pytest.MonkeyPatch) -> None:
    with _skill_env(monkeypatch) as (_, skills_dir):
        (skills_dir / "flat.md").write_text(
            "---\nname: flat\ndescription: Flat layout\n---\nFlat body",
            encoding="utf-8",
        )

        skill = _loader().resolve("flat")
        assert skill is not None
        assert skill.name == "flat"
        assert "Flat body" in skill.system_prompt_template


def test_directory_layout_wins_over_flat(monkeypatch: pytest.MonkeyPatch) -> None:
    with _skill_env(monkeypatch) as (_, skills_dir):
        _write_skill(skills_dir, "alpha", "Directory layout", body="DIRECTORY BODY")
        (skills_dir / "alpha.md").write_text(
            "---\nname: alpha\ndescription: Flat layout\n---\nFLAT BODY",
            encoding="utf-8",
        )

        skill = _loader().resolve("alpha")
        assert skill is not None
        assert "DIRECTORY BODY" in skill.system_prompt_template
        listed = {s.name: s for s in _loader().list_all_skills()}
        assert listed["alpha"].description == "Directory layout"


def test_catalog_requires_names_and_descriptions(monkeypatch: pytest.MonkeyPatch) -> None:
    with _skill_env(monkeypatch) as (_, skills_dir):
        _write_skill(skills_dir, "beta", "Beta description")
        _write_skill(skills_dir, "alpha", "Alpha description")
        run = SkillRun(_loader())

        assert run.can_load is False
        skills = run.view_catalog()

        assert [s.name for s in skills] == ["alpha", "beta"]
        assert run.can_load is True
        text = format_catalog(run, skills)
        assert "- alpha: Alpha description" in text
        assert "- beta: Beta description" in text


def test_one_skill_per_catalog_and_reopen(monkeypatch: pytest.MonkeyPatch) -> None:
    with _skill_env(monkeypatch) as (_, skills_dir):
        _write_skill(skills_dir, "alpha", "Alpha")
        _write_skill(skills_dir, "beta", "Beta")
        run = SkillRun(_loader())

        with pytest.raises(SkillGateError):
            run.load("alpha")

        run.view_catalog()
        assert run.load("alpha").name == "alpha"
        assert run.can_load is False
        with pytest.raises(SkillGateError):
            run.load("beta")

        # 下一阶段重新判断后，才能加载第二个
        run.view_catalog()
        assert run.load("beta").name == "beta"
        assert set(run.loaded) == {"alpha", "beta"}


def test_unknown_skill_reports_available_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _skill_env(monkeypatch) as (_, skills_dir):
        _write_skill(skills_dir, "alpha", "Alpha")
        run = SkillRun(_loader())
        run.view_catalog()

        with pytest.raises(SkillNotFoundError) as exc:
            run.load("nope")
        assert exc.value.available == ["alpha"]


def test_load_limit_and_catalog_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    with _skill_env(monkeypatch) as (_, skills_dir):
        for i in range(6):
            _write_skill(skills_dir, f"s{i}", f"Skill {i}")
        run = SkillRun(_loader(), max_loaded=5)

        for i in range(5):
            assert run.view_catalog()
            run.load(f"s{i}")

        assert len(run.loaded) == 5
        assert run.can_load is False
        text = format_catalog(run, run.view_catalog())
        assert "load limit reached" in text.lower()
        with pytest.raises(SkillLimitError):
            run.load("s5")


def test_empty_catalog_keeps_gate_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    with _skill_env(monkeypatch) as (_, _skills_dir):
        run = SkillRun(_loader())

        assert run.view_catalog() == []
        assert run.can_load is False
        assert "No skills are installed" in format_catalog(run, [])


def test_explicit_seed_counts_as_loaded(monkeypatch: pytest.MonkeyPatch) -> None:
    with _skill_env(monkeypatch) as (_, skills_dir):
        _write_skill(skills_dir, "alpha", "Alpha")
        skill = _loader().resolve("alpha")
        assert skill is not None
        run = SkillRun(_loader())
        run.seed(skill)

        assert run.can_load is False
        assert set(run.loaded) == {"alpha"}


async def test_catalog_tool_opens_gate_and_event_has_via(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _skill_env(monkeypatch) as (_, skills_dir):
        _write_skill(skills_dir, "alpha", "Alpha skill")
        run = SkillRun(_loader())
        bus = EventBus()
        events: list[Any] = []

        async def collect(event: Any) -> None:
            events.append(event)

        bus.subscribe(collect)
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
        invoked = [e for e in events if isinstance(e, SkillInvokedEvent)]
        assert len(invoked) == 1
        assert invoked[0].skill_name == "alpha"
        assert invoked[0].via == "catalog"
        assert invoked[0].run_id == "run-1"


async def test_use_skill_before_catalog_returns_gate_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _skill_env(monkeypatch) as (_, skills_dir):
        _write_skill(skills_dir, "alpha", "Alpha")
        run = SkillRun(_loader())
        tool = UseSkillTool(run, EventBus(), "run-2")

        result = await tool.invoke({"name": "alpha"})
        assert result.is_error is True
        assert "skill_catalog" in str(result.content)


async def test_use_skill_unknown_name_lists_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _skill_env(monkeypatch) as (_, skills_dir):
        _write_skill(skills_dir, "alpha", "Alpha")
        run = SkillRun(_loader())
        run.view_catalog()
        tool = UseSkillTool(run, EventBus(), "run-3")

        result = await tool.invoke({"name": "nope"})
        assert result.is_error is True
        assert "Available skills: alpha" in str(result.content)


def test_registry_hides_use_skill_until_catalog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _skill_env(monkeypatch) as (_, skills_dir):
        _write_skill(skills_dir, "alpha", "Alpha")
        run = SkillRun(_loader())
        registry = ToolRegistry()
        registry.register(SkillCatalogTool(run))
        registry.register(UseSkillTool(run, EventBus(), "run-4"))

        def names() -> list[str]:
            return [str(s["name"]) for s in registry.tool_schemas()]

        assert names() == ["skill_catalog"]
        run.view_catalog()
        assert names() == ["skill_catalog", "use_skill"]
        asyncio.run(UseSkillTool(run, EventBus(), "run-4").invoke({"name": "alpha"}))
        assert names() == ["skill_catalog"]


def test_runner_wires_skill_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    with _skill_env(monkeypatch) as (project, skills_dir):
        _write_skill(skills_dir, "alpha", "Alpha")
        runner = AgentRunner(DeskConfig(), skill_loader=_loader())
        run = SkillRun(_loader())
        registry = runner._build_registry(  # type: ignore[attr-defined]
            TaskManager(project / "tasks"),
            bus=EventBus(),
            run_id="run-wire",
            skill_run=run,
        )

        def names() -> list[str]:
            return [str(s["name"]) for s in registry.tool_schemas()]

        # catalog 排在最前，use_skill 在闸门打开前不出现
        assert names()[0] == "skill_catalog"
        assert "use_skill" not in names()
        run.view_catalog()
        assert "use_skill" in names()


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


def test_skill_tools_are_auto_allowed() -> None:
    assert evaluate("skill_catalog", {}) == PermissionDecision.ALLOW
    assert evaluate("use_skill", {"name": "alpha"}) == PermissionDecision.ALLOW


def test_format_skill_load_replaces_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    with _skill_env(monkeypatch) as (_, skills_dir):
        _write_skill(skills_dir, "alpha", "Alpha", body="Do $ARGUMENTS now")
        skill = _loader().resolve("alpha")
        assert skill is not None
        text = format_skill_load(skill, "the thing")
        assert "Do the thing now" in text
        assert "BEGIN SKILL alpha" in text


class _FakeProvider:
    """按 step 返回预置响应，并记录每步可见的工具清单与 system prompt。"""

    def __init__(self) -> None:
        self.schemas: list[list[str]] = []
        self.systems: list[str] = []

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
        self.schemas.append([str(s["name"]) for s in tool_schemas])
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
                        {"name": "alpha", "arguments": "input.txt"},
                    )
                ],
            )
        return LlmResponse(stop_reason="end_turn", text="done")


async def test_loop_flow_catalog_then_load_then_continue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _skill_env(monkeypatch) as (_, skills_dir):
        _write_skill(skills_dir, "alpha", "Alpha", body="Handle $ARGUMENTS")
        run = SkillRun(_loader())
        bus = EventBus()
        registry = ToolRegistry()
        registry.register(SkillCatalogTool(run))
        registry.register(UseSkillTool(run, bus, "run-loop"))
        provider = _FakeProvider()
        loop = AgentLoop(provider, registry, bus)
        context = ExecutionContext(run_id="run-loop", goal="do it", max_steps=10)

        await loop.run(context)

        assert context.status == "success"
        assert context.result == "done"
        assert "skill_catalog" in provider.schemas[0]
        assert "use_skill" not in provider.schemas[0]
        assert "use_skill" in provider.schemas[1]
        assert "use_skill" not in provider.schemas[2]
        assert "Skill 使用协议" in provider.systems[0]
        assert run.loaded.keys() == {"alpha"}
        flattened = [
            block
            for message in context.messages
            if isinstance(message["content"], list)
            for block in message["content"]
            if isinstance(block, dict) and block.get("type") == "tool_result"
        ]
        assert any("Handle input.txt" in str(block.get("content")) for block in flattened)


async def test_runner_end_to_end_with_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    with _skill_env(monkeypatch) as (project, skills_dir):
        _write_skill(skills_dir, "alpha", "Alpha", body="Handle $ARGUMENTS")
        provider = _FakeProvider()
        runner = AgentRunner(
            DeskConfig(),
            provider=provider,
            runs_dir=project / "runs",
            skill_loader=_loader(),
        )

        outcome = await runner.run_and_capture("do it")

        assert outcome.status == "success"
        assert "use_skill" not in provider.schemas[0]
        assert "use_skill" in provider.schemas[1]
        assert "Skill 使用协议" in provider.systems[0]
        assert (project / "runs").exists()


class _CaptureRunner:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def run_and_capture(self, goal: str, **kwargs: Any) -> None:
        self.calls.append({"goal": goal, **kwargs})


async def test_session_explicit_skill_keeps_base_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _skill_env(monkeypatch) as (_, skills_dir):
        _write_skill(
            skills_dir,
            "alpha",
            "Alpha",
            body="Explicit $ARGUMENTS",
            allowed_tools=["read_file"],
        )
        runner = _CaptureRunner()
        bus = EventBus()
        store = SessionStore(Path("sessions"))
        manager = SessionManager(
            store,
            runner_factory=lambda: runner,  # type: ignore[arg-type,return-value]
            bus=bus,
            skill_loader=_loader(),
        )
        session = await manager.create(mode="chat")
        await manager.send_message(session.id, "/alpha TARGET")

        assert runner.calls
        call = runner.calls[0]
        assert call["goal"] == "/alpha TARGET"
        assert call["preloaded_skill"].name == "alpha"
        assert call["tool_whitelist"] == ["read_file"]
        assert "Explicit TARGET" in call["system_prompt_extra"]
        # 显式 Skill 走 system_prompt_extra，不再整体覆盖基础 system prompt
        assert "system_prompt_override" not in call
