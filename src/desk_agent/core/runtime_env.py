"""运行环境探测：core 启动时执行一次，结果注入 system prompt。

模型不再需要通过 bash 猜测操作系统、版本、架构或 Shell；这里的结果是权威事实。
Windows 上 bash 工具实际通过 cmd.exe 执行，因此提示同时约束：禁止 PowerShell、
禁止 Unix 命令、`bash` 命令只能使用 ASCII（禁止中文/CJK 字符）。
"""

from __future__ import annotations

import importlib
import os
import platform
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_OS_RELEASE_PATHS = (Path("/etc/os-release"), Path("/usr/lib/os-release"))


def _normalize_arch(raw: str) -> str:
    """把各平台常见的架构别名归一为易读值。"""
    key = raw.strip().lower()
    mapping = {
        "amd64": "x86_64",
        "x64": "x86_64",
        "x86_64": "x86_64",
        "arm64": "arm64",
        "aarch64": "arm64",
        "x86": "x86",
        "i386": "x86",
        "i686": "x86",
    }
    return mapping.get(key, raw.strip() or "unknown")


def _platform_arch() -> str:
    raw = platform.machine() or ""
    normalized = _normalize_arch(raw)
    if raw and normalized != raw and normalized != "unknown":
        return f"{normalized} ({raw})"
    return normalized


def _clean_os_release_value(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def parse_os_release(text: str) -> dict[str, str]:
    """解析 /etc/os-release 的 KEY=VALUE 文本（只做本场景需要的轻量解析）。"""
    data: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        data[key.strip()] = _clean_os_release_value(value)
    return data


def _read_linux_os_release() -> dict[str, str]:
    for path in _OS_RELEASE_PATHS:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        parsed = parse_os_release(text)
        if parsed:
            return parsed
    return {}


def _read_windows_registry() -> dict[str, str]:
    """读取 Windows 当前版本注册表信息；任何失败都静默降级。"""
    if sys.platform != "win32":
        return {}
    try:
        winreg: Any = importlib.import_module("winreg")
        key_path = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as key:
            result: dict[str, str] = {}
            for name in (
                "ProductName",
                "EditionID",
                "DisplayVersion",
                "ReleaseId",
                "CurrentBuildNumber",
                "CurrentBuild",
                "UBR",
            ):
                try:
                    value, _ = winreg.QueryValueEx(key, name)
                except OSError:
                    continue
                if value is not None:
                    result[name] = str(value)
            return result
    except (ImportError, OSError):
        return {}


def _windows_version() -> str:
    """生成尽量详细的 Windows 版本描述，如 'Windows 11 Home China 25H2 (build 26200.8875)'。"""
    info = _read_windows_registry()
    product = info.get("ProductName", "").strip()
    display = info.get("DisplayVersion", "").strip() or info.get("ReleaseId", "").strip()
    build = info.get("CurrentBuildNumber", "").strip() or info.get("CurrentBuild", "").strip()
    ubr = info.get("UBR", "").strip()

    build_num = 0
    try:
        wv = getattr(sys, "getwindowsversion", None)
        if callable(wv):
            winver = wv()
            build_num = int(getattr(winver, "build", 0) or 0)
    except (OSError, ValueError):
        build_num = 0
    if not build:
        build = str(build_num or platform.version().split(".")[-1])
    if not build_num:
        try:
            build_num = int(build.split(".")[0])
        except ValueError:
            build_num = 0

    # Windows 11 从 build 22000 开始；部分机器注册表 ProductName 仍写 Windows 10。
    is_win11 = build_num >= 22000
    if product:
        if is_win11 and re.match(r"(?i)^windows 10\b", product):
            product = re.sub(r"(?i)^windows 10\b", "Windows 11", product, count=1)
        elif not is_win11 and re.match(r"(?i)^windows 11\b", product):
            product = re.sub(r"(?i)^windows 11\b", "Windows 10", product, count=1)
    else:
        product = f"Windows {platform.release()}".strip()

    suffix_parts: list[str] = []
    if display:
        suffix_parts.append(display)
    if build:
        suffix_parts.append(f"(build {build}.{ubr})" if ubr else f"(build {build})")
    return " ".join([product, *suffix_parts]).strip()


def _posix_shell() -> str:
    # asyncio.create_subprocess_shell 在 POSIX 上默认执行 /bin/sh -c，
    # 而不是用户交互 shell（$SHELL）；这里告诉模型工具的真实行为。
    return "/bin/sh"


@dataclass(frozen=True)
class RuntimeEnvironment:
    """一次 core 启动周期内固定的本机运行环境。"""

    os_family: str  # "windows" | "linux" | "macos" | "other"
    os_version: str
    architecture: str
    shell: str
    kernel_version: str = ""
    python_version: str = ""

    @property
    def is_windows(self) -> bool:
        return self.os_family == "windows"

    def log_summary(self) -> str:
        """用于 core 启动日志的一行摘要（不包含任何凭据）。"""
        parts = [
            f"os={self.os_version!r}",
            f"family={self.os_family}",
            f"arch={self.architecture}",
            f"shell={self.shell}",
        ]
        if self.kernel_version:
            parts.append(f"kernel={self.kernel_version!r}")
        if self.python_version:
            parts.append(f"python={self.python_version}")
        return " ".join(parts)

    def render_prompt(self) -> str:
        """生成注入 system prompt 的运行环境与命令约束段。"""
        lines = [
            "## 运行环境 Runtime Environment（core 启动时探测，权威信息）",
            "",
            "以下信息由 DeskAgent core 在启动时统一探测，是权威事实。不要为了完成用户任务"
            "而调用命令自行探测操作系统、版本、架构或 Shell；直接按下方环境选择命令。",
            "",
            f"- 操作系统 / OS: {self.os_version}",
            f"- 架构 / Architecture: {self.architecture}",
            f"- `bash` 工具实际使用的 Shell: {self.shell}",
        ]
        if self.kernel_version:
            lines.append(f"- 内核 / Kernel: {self.kernel_version}")
        if self.python_version:
            lines.append(f"- Python: {self.python_version}")
        lines.append("")
        if self.is_windows:
            lines.extend(
                [
                    "- 当前为 Windows 环境；`bash` 工具实际通过 cmd.exe（Windows 命令提示符）"
                    "执行，只允许 cmd 内置命令和 Windows 原生可执行程序。",
                    "- 禁止使用 PowerShell：不得调用 powershell/pwsh，也不得使用 PowerShell "
                    "cmdlet（如 Get-*、Invoke-*、Select-Object、$env: 等）。`bash` 工具会在执行前"
                    "拒绝此类命令。",
                ]
            )
        else:
            lines.append(
                "Shell 约束：只使用上述 Shell 支持的 POSIX 语法，"
            )
        lines.extend(
            [
                "- 所有 `bash` 命令只能包含 ASCII 字符；禁止中文/CJK 及其他非 ASCII 字符，"
                "`bash` 工具会在执行前拒绝。",
            ]
        )
        return "\n".join(lines)


def detect_runtime_environment() -> RuntimeEnvironment:
    """探测本机运行环境；任何子探测失败都回退到安全默认值，绝不抛出异常。"""
    system = platform.system() or "Unknown"
    arch = _platform_arch()
    python_version = platform.python_version()

    if system == "Windows":
        return RuntimeEnvironment(
            os_family="windows",
            os_version=_windows_version(),
            architecture=arch,
            shell="cmd.exe",
            python_version=python_version,
        )

    if system == "Linux":
        info = _read_linux_os_release()
        pretty = info.get("PRETTY_NAME", "").strip()
        if not pretty:
            name = info.get("NAME", "").strip() or "Linux"
            version = info.get("VERSION_ID", "").strip()
            pretty = f"{name} {version}".strip() if version else name
        if not pretty:
            pretty = platform.platform() or "Linux"
        return RuntimeEnvironment(
            os_family="linux",
            os_version=pretty,
            architecture=arch,
            shell=_posix_shell(),
            kernel_version=platform.release(),
            python_version=python_version,
        )

    if system == "Darwin":
        mac_version = platform.mac_ver()[0].strip()
        label = f"macOS {mac_version}".strip() if mac_version else "macOS"
        return RuntimeEnvironment(
            os_family="macos",
            os_version=label,
            architecture=arch,
            shell=_posix_shell(),
            kernel_version=platform.release(),
            python_version=python_version,
        )

    return RuntimeEnvironment(
        os_family="other",
        os_version=f"{system} {platform.release()}".strip(),
        architecture=arch,
        shell=_posix_shell() if os.name != "nt" else "cmd.exe",
        kernel_version=platform.release(),
        python_version=python_version,
    )
