"""bash 工具命令前置校验：禁止中文/非 ASCII，Windows 禁止 PowerShell。"""
from __future__ import annotations

import sys

import pytest

from desk_agent.core.tools.builtin import bash as bash_module
from desk_agent.core.tools.builtin.bash import (
    BashTool,
    _decode_output,
    validate_bash_command,
)


def test_ascii_cmd_commands_are_allowed() -> None:
    commands = [
        "echo hello",
        'netstat -ano | findstr /C:":9987 "',
        'tasklist /FI "PID eq 6216" /FO LIST',
        'reg query "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall" /s /v DisplayName',
        'typeperf "\\Processor(_Total)\\% Processor Time" -sc 1',
        'ver && echo done',
    ]
    for command in commands:
        assert validate_bash_command(command, is_windows=True) is None, command


@pytest.mark.parametrize(
    "command",
    [
        "echo 你好",
        "echo 中文测试",
        "echo 你好，世界。",
        "tasklist /FI \"PID eq 6216\" # 注释",
        "echo ＡＢＣ",
        "echo café",
        "echo 😀",
    ],
)
def test_chinese_and_non_ascii_commands_are_rejected_on_all_platforms(command: str) -> None:
    for is_windows in (True, False):
        reason = validate_bash_command(command, is_windows=is_windows)
        assert reason is not None
        assert "ASCII" in reason
        assert "Chinese/CJK" in reason


@pytest.mark.parametrize(
    "command",
    [
        'powershell -NoProfile -Command "$env:OS"',
        "powershell.exe -NoProfile -Command Get-Date",
        "pwsh -c Get-Date",
        "& powershell -Command Get-Process",
        "Get-Process | Select-Object Id,ProcessName",
        'Invoke-WebRequest -Uri "http://127.0.0.1:9987/"',
        "Get-NetTCPConnection -LocalPort 9987",
        "Get-ChildItem C:\\",
        'Select-String -Pattern "foo" .\\file.txt',
        "Where-Object { $_ -ne $null }",
        'cmd /c "powershell -NoProfile -Command Get-Date"',
    ],
)
def test_windows_rejects_powershell_invocations_and_cmdlets(command: str) -> None:
    reason = validate_bash_command(command, is_windows=True)
    assert reason is not None
    assert "PowerShell" in reason
    assert "cmd.exe" in reason


def test_powershell_is_only_blocked_on_windows() -> None:
    assert validate_bash_command("powershell -Command Get-Date", is_windows=False) is None


def test_bash_tool_description_states_both_rules() -> None:
    # 类属性也可直接读取，避免仅实例化后才带约束。
    assert "cmd.exe" in BashTool.description
    assert "PowerShell" in BashTool.description
    assert "ASCII" in BashTool.description
    win_tool = BashTool(is_windows=True)
    assert "cmd.exe" in win_tool.description
    assert "PowerShell" in win_tool.description
    assert "forbidden" in win_tool.description.lower()
    assert "Chinese" in win_tool.description
    assert "ASCII" in win_tool.description
    schema = win_tool.input_schema
    assert isinstance(schema, dict)
    properties = schema["properties"]
    assert isinstance(properties, dict)
    cmd_desc = properties["command"]["description"]  # type: ignore[index]
    assert "ASCII" in cmd_desc
    assert "cmd.exe" in cmd_desc
    assert "PowerShell" in cmd_desc

    posix_tool = BashTool(is_windows=False)
    assert "ASCII" in posix_tool.description
    assert "Chinese" in posix_tool.description
    assert "cmd.exe" not in posix_tool.description


async def test_bash_tool_rejects_before_spawning(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fail_spawn(*args: object, **kwargs: object) -> None:
        raise AssertionError("create_subprocess_shell must not be called for rejected commands")

    monkeypatch.setattr(bash_module.asyncio, "create_subprocess_shell", fail_spawn)

    chinese = await BashTool(is_windows=True).invoke({"command": "echo 你好"})
    assert chinese.is_error is True
    assert chinese.error_type == "invalid_request"
    assert "ASCII" in str(chinese.content)

    powershell = await BashTool(is_windows=True).invoke(
        {"command": "powershell -NoProfile -Command Get-Date"}
    )
    assert powershell.is_error is True
    assert powershell.error_type == "invalid_request"
    assert "PowerShell" in str(powershell.content)


@pytest.mark.skipif(not sys.platform.startswith("win"), reason="Windows code-page fallback")
def test_decode_output_falls_back_to_windows_codepage() -> None:
    gbk = "系统找不到指定的路径".encode("gbk")
    assert _decode_output(gbk) == "系统找不到指定的路径"
    assert _decode_output(b"ok") == "ok"
