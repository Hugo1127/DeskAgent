"""运行环境探测、system prompt 注入与 AgentLoop 接线测试。"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

from desk_agent.core.engine.context import ExecutionContext
from desk_agent.core.engine.loop import AgentLoop
from desk_agent.core.engine.runner import AgentRunner
from desk_agent.core.events.bus import EventBus
from desk_agent.core.host import runtime_env as runtime_env_module
from desk_agent.core.host.config import DeskConfig
from desk_agent.core.host.runtime_env import (
    RuntimeEnvironment,
    detect_runtime_environment,
    parse_os_release,
)
from desk_agent.core.llm.types import LlmResponse
from desk_agent.core.skills.loader import SkillLoader
from desk_agent.core.tools.registry import ToolRegistry

_WINDOWS_ENV = RuntimeEnvironment(
    os_family="windows",
    os_version="Windows 11 Home China 25H2 (build 26200.8875)",
    architecture="x86_64 (AMD64)",
    shell="cmd.exe",
    python_version="3.12.8",
)

_LINUX_ENV = RuntimeEnvironment(
    os_family="linux",
    os_version="Ubuntu 22.04.4 LTS",
    architecture="x86_64",
    shell="/bin/sh",
    kernel_version="5.15.0-101-generic",
    python_version="3.12.8",
)


def test_parse_os_release_handles_quoted_values() -> None:
    data = parse_os_release(
        'NAME="Ubuntu"\nVERSION_ID="22.04"\nPRETTY_NAME="Ubuntu 22.04.4 LTS"\n'
        "# comment\nEMPTY=\n"
    )
    assert data == {
        "NAME": "Ubuntu",
        "VERSION_ID": "22.04",
        "PRETTY_NAME": "Ubuntu 22.04.4 LTS",
        "EMPTY": "",
    }


def test_windows_prompt_is_detailed_and_enforces_cmd_rules() -> None:
    text = _WINDOWS_ENV.render_prompt()
    assert "Windows 11 Home China 25H2 (build 26200.8875)" in text
    assert "cmd.exe" in text
    assert "PowerShell" in text
    assert "powershell/pwsh" in text
    assert "ASCII" in text
    assert "中文" in text
    assert "不要" in text and "探测" in text
    assert _WINDOWS_ENV.is_windows is True


def test_linux_prompt_reports_distro_and_does_not_claim_cmd() -> None:
    text = _LINUX_ENV.render_prompt()
    assert "Ubuntu 22.04.4 LTS" in text
    assert "/bin/sh" in text
    assert "5.15.0-101-generic" in text
    assert "cmd.exe" not in text
    assert "PowerShell" not in text
    assert "ASCII" in text
    assert _LINUX_ENV.is_windows is False


def test_detect_runtime_environment_returns_current_host_details() -> None:
    env = detect_runtime_environment()
    assert env.os_version
    assert env.architecture
    assert env.shell
    assert env.python_version
    if sys.platform.startswith("win"):
        assert env.is_windows is True
        assert "Windows" in env.os_version
        assert env.shell == "cmd.exe"
        assert re.search(r"\b(build \d+)", env.os_version)
    else:
        assert env.is_windows is False


def test_detect_windows_environment_formats_edition_and_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runtime_env_module.platform, "system", lambda: "Windows")
    monkeypatch.setattr(runtime_env_module.platform, "release", lambda: "11")
    monkeypatch.setattr(runtime_env_module.platform, "machine", lambda: "AMD64")
    monkeypatch.setattr(
        runtime_env_module,
        "_read_windows_registry",
        lambda: {
            "ProductName": "Windows 10 Home China",
            "DisplayVersion": "25H2",
            "CurrentBuildNumber": "26200",
            "UBR": "8875",
        },
    )
    env = detect_runtime_environment()
    assert env.os_family == "windows"
    assert env.is_windows is True
    assert env.os_version == "Windows 11 Home China 25H2 (build 26200.8875)"
    assert env.shell == "cmd.exe"
    assert env.architecture == "x86_64 (AMD64)"


def test_detect_linux_environment_reads_os_release(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runtime_env_module.platform, "system", lambda: "Linux")
    monkeypatch.setattr(runtime_env_module.platform, "release", lambda: "5.15.0-101-generic")
    monkeypatch.setattr(runtime_env_module.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(
        runtime_env_module,
        "_read_linux_os_release",
        lambda: {"PRETTY_NAME": "Ubuntu 22.04.4 LTS"},
    )
    env = detect_runtime_environment()
    assert env.os_family == "linux"
    assert env.os_version == "Ubuntu 22.04.4 LTS"
    assert env.shell == "/bin/sh"
    assert env.kernel_version == "5.15.0-101-generic"
    assert env.architecture == "x86_64"


def test_context_injects_runtime_environment_before_skills() -> None:
    ctx = ExecutionContext(
        run_id="run-env",
        goal="check port",
        max_steps=3,
        runtime_environment=_WINDOWS_ENV,
        system_prompt_extra="ACTIVE SKILL BODY",
    )
    text = ctx.system_prompt("BASE PROMPT", skill_protocol="SKILL PROTOCOL")
    assert text.index("BASE PROMPT") < text.index("Runtime Environment")
    assert text.index("Runtime Environment") < text.index("SKILL PROTOCOL")
    assert text.index("SKILL PROTOCOL") < text.index("ACTIVE SKILL BODY")
    assert "cmd.exe" in text
    assert "PowerShell" in text


def test_context_detects_environment_when_not_explicitly_injected() -> None:
    ctx = ExecutionContext(run_id="run-env-default", goal="goal", max_steps=3)
    text = ctx.system_prompt("BASE PROMPT")
    assert "Runtime Environment" in text
    assert ctx.runtime_environment.os_version in text
    assert ctx.runtime_environment.shell in text


def test_context_override_keeps_runtime_environment() -> None:
    ctx = ExecutionContext(
        run_id="run-env-override",
        goal="goal",
        max_steps=3,
        system_prompt_override="ROLE PROMPT",
        runtime_environment=_WINDOWS_ENV,
    )
    text = ctx.system_prompt("BASE PROMPT")
    assert "BASE PROMPT" not in text
    assert "ROLE PROMPT" in text
    assert "Windows 11 Home China" in text
    assert "cmd.exe" in text


class _CaptureProvider:
    def __init__(self) -> None:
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
        self.systems.append(system or "")
        return LlmResponse(stop_reason="end_turn", text="done")


async def test_agent_loop_sends_runtime_environment_to_model() -> None:
    provider = _CaptureProvider()
    loop = AgentLoop(provider, ToolRegistry(), EventBus())  # type: ignore[arg-type]
    ctx = ExecutionContext(
        run_id="run-loop-env",
        goal="check port",
        max_steps=2,
        runtime_environment=_WINDOWS_ENV,
    )
    await loop.run(ctx)
    assert ctx.status == "success"
    assert provider.systems
    assert "Windows 11 Home China 25H2" in provider.systems[0]
    assert "cmd.exe" in provider.systems[0]
    assert "PowerShell" in provider.systems[0]


async def test_agent_runner_wires_injected_environment(tmp_workdir: Path) -> None:
    provider = _CaptureProvider()
    runner = AgentRunner(
        DeskConfig(),
        provider=provider,  # type: ignore[arg-type]
        runs_dir=tmp_workdir / "runs",
        skill_loader=SkillLoader(),
        runtime_env=_LINUX_ENV,
    )
    outcome = await runner.run_and_capture("hello")
    assert outcome.status == "success"
    assert provider.systems
    assert "Ubuntu 22.04.4 LTS" in provider.systems[0]
    assert "/bin/sh" in provider.systems[0]
