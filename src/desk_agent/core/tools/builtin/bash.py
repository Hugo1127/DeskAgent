from __future__ import annotations

import asyncio
import locale
import re
import sys

import psutil
from pydantic import BaseModel, ConfigDict, Field

from desk_agent.core.tools.base import BaseTool, ToolResult

_MAX_OUTPUT_BYTES = 64 * 1024  # 64 KB
_DEFAULT_TIMEOUT = 60

# bash 命令不允许任何非 ASCII 字符（中文/CJK 自然包含在内）；仅允许制表/换行/CR 与可打印 ASCII。
_NON_ASCII_RE = re.compile(r"[^\x09\x0a\x0d\x20-\x7e]")

# Windows 上禁止 PowerShell：既检查解释器调用，也检查常见 PowerShell 语法/cmdlet。
_POWERSHELL_RE = re.compile(
    r"(?i)(?:^|[^a-z0-9_])(?:powershell|pwsh)(?:\.exe)?(?:[^a-z0-9_]|$)"
)
_POWERSHELL_CMDLET_RE = re.compile(
    r"(?i)\b(?:Get|Set|New|Remove|Start|Stop|Restart|Invoke|Select|Where|ForEach|Sort|"
    r"Measure|ConvertTo|ConvertFrom|Write|Read|Test|Out|Import|Export|Add|Clear|Copy|Move|"
    r"Rename|Format|Compare|Group|Join|Split|Resolve|Enable|Disable|Register|Unregister|"
    r"Wait|Receive|Send|Enter|Exit|Push|Pop|Install|Uninstall|Update|Find|Resume|Suspend|"
    r"Block|Unblock|Save|Show|Debug|Trace|Use)-[A-Za-z]+\b"
)
_POWERSHELL_SYNTAX_RE = re.compile(r"(?i)(?:\$env:|\$_|\$PSVersionTable\b)")

_ASCII_HINT = (
    "Commands must be ASCII-only: Chinese/中文/CJK and all other non-ASCII characters are "
    "forbidden and rejected before execution."
)


# 校验 bash 命令文本；返回拒绝原因，合法时返回 None。纯函数，便于单测且在任何执行前调用。
def validate_bash_command(command: str, *, is_windows: bool) -> str | None:
    if _NON_ASCII_RE.search(command):
        return (
            "Rejected: bash commands must be ASCII-only; Chinese/CJK or other non-ASCII "
            "characters are not allowed."
        )
    if is_windows and (
        _POWERSHELL_RE.search(command)
        or _POWERSHELL_CMDLET_RE.search(command)
        or _POWERSHELL_SYNTAX_RE.search(command)
    ):
        return (
            "Rejected: PowerShell is not allowed on Windows. This bash tool runs through "
            "cmd.exe; use cmd-native commands only."
        )
    return None


def _build_description(is_windows: bool) -> str:
    parts = [
        "Execute a shell command and return its output (stdout + stderr combined). ",
        "Non-interactive only — commands requiring user input will hang and time out. ",
        "Prefer short, focused commands. Output is truncated at 64 KB. ",
        _ASCII_HINT,
    ]
    if is_windows:
        parts.append(
            " On Windows this tool executes commands through cmd.exe (Command Prompt), NOT "
            "bash or PowerShell. PowerShell is forbidden: never invoke powershell/pwsh or use "
            "PowerShell cmdlets (Get-*, Invoke-*, Select-Object, $env:, etc.); use cmd built-ins "
            "and native Windows executables only. Do not use Unix/POSIX commands or syntax such "
            "as uname, head, /dev/null, or 2>/dev/null."
        )
    return "".join(parts)


def _build_input_schema(is_windows: bool) -> dict[str, object]:
    command_description = (
        "Shell command to execute. Must be ASCII-only (no Chinese/中文/CJK or other non-ASCII "
        "characters)."
    )
    if is_windows:
        command_description += (
            " On Windows this runs through cmd.exe; PowerShell is forbidden (no powershell/pwsh "
            "or PowerShell cmdlets)."
        )
    return {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": command_description,
            },
            "timeout": {
                "type": "integer",
                "description": f"Maximum seconds to wait (default {_DEFAULT_TIMEOUT}, max 120).",
            },
        },
        "required": ["command"],
    }


# 输出优先按 UTF-8 解码；失败后在 Windows 上回退系统代码页（常见 CP936），减少中文报错乱码。
def _decode_output(data: bytes) -> str:
    if not data:
        return ""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    if sys.platform == "win32":
        encoding = locale.getpreferredencoding(False) or "mbcs"
        try:
            return data.decode(encoding, errors="replace")
        except (LookupError, UnicodeDecodeError):
            pass
    return data.decode("utf-8", errors="replace")


# 尽最大努力终止 shell 及其子进程树（用户提前结束请求时调用）。
# psutil 不可用或进程已退出时退回 proc.kill()，不向调用方抛异常。
async def _kill_process_tree(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    try:
        parent = psutil.Process(proc.pid)
        for child in parent.children(recursive=True):
            try:
                child.kill()
            except psutil.Error:
                pass
        parent.kill()
        return
    except psutil.Error:
        pass
    try:
        proc.kill()
    except (ProcessLookupError, OSError):
        pass


class BashParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    command: str
    timeout: int = Field(default=_DEFAULT_TIMEOUT, ge=1, le=120)


class BashTool(BaseTool):
    params_model = BashParams
    name = "bash"
    # 类属性保留完整的 Windows/ASCII 约束，便于直接读取 schema 的调用方；
    # 实例会按 is_windows 重新生成，非 Windows 环境不必看到 cmd 约束。
    description = _build_description(True)
    input_schema: dict[str, object] = _build_input_schema(True)

    # is_windows 可显式注入以便跨平台单测；缺省按当前解释器平台判断。
    def __init__(self, *, is_windows: bool | None = None) -> None:
        self._is_windows = sys.platform.startswith("win") if is_windows is None else is_windows
        self.description = _build_description(self._is_windows)
        self.input_schema = _build_input_schema(self._is_windows)

    # 在子进程中执行 shell 命令，合并 stdout/stderr，超时或非零退出码时返回错误
    async def invoke(self, params: dict[str, object]) -> ToolResult:
        p = BashParams.model_validate(params)
        command = p.command
        timeout = p.timeout

        rejection = validate_bash_command(command, is_windows=self._is_windows)
        if rejection is not None:
            # invalid_request 是确定性拒绝，invoke_tool 不会重试，也不会启动子进程。
            return ToolResult(content=rejection, is_error=True, error_type="invalid_request")

        try:
            proc = await asyncio.create_subprocess_shell(
                command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
        except Exception as exc:
            return ToolResult(content=str(exc), is_error=True, error_type="runtime_error")

        try:
            try:
                stdout_bytes, _ = await asyncio.wait_for(
                    proc.communicate(), timeout=timeout
                )
            except TimeoutError:
                proc.kill()
                await proc.communicate()
                return ToolResult(
                    content=f"[timeout after {timeout}s]",
                    is_error=True,
                    error_type="timeout",
                )
            except asyncio.CancelledError:
                # run 被提前结束：杀掉仍在执行的命令，别让子进程在后台继续跑
                await _kill_process_tree(proc)
                await proc.communicate()
                raise
        except Exception as exc:
            return ToolResult(content=str(exc), is_error=True, error_type="runtime_error")

        output = _decode_output(stdout_bytes)
        truncated = len(stdout_bytes) > _MAX_OUTPUT_BYTES
        if truncated:
            output = output[:_MAX_OUTPUT_BYTES] + "\n[truncated]"

        returncode = proc.returncode or 0
        if returncode != 0:
            return ToolResult(
                content=f"[exit {returncode}]\n{output}",
                is_error=True,
                error_type="runtime_error",
            )
        return ToolResult(content=output or "[no output]")
