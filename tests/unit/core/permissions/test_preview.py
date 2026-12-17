"""权限 dry-run 预览单元测试：preview_tool 的 bash 语法检查、write_file diff、
路径元数据与 _find_bash 探测回退。

所有预览均只读、不落盘；路径校验失败时不泄露外部路径元数据。
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from desk_agent.core.permissions.preview import _find_bash, preview_tool


class _FakeProcess:
    def __init__(self, returncode: int, output: bytes = b"") -> None:
        self.returncode = returncode
        self._output = output
        self.killed = False

    async def communicate(self) -> tuple[bytes, None]:
        return self._output, None

    def kill(self) -> None:
        self.killed = True


async def test_preview_bash_syntax_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """bash 预览只调用 bash -n 做语法检查，并按退出码展示通过或错误信息。"""
    calls: list[tuple[str, ...]] = []

    async def fake_exec(*args: str, **kwargs: object) -> _FakeProcess:
        calls.append(args)
        if args[-1] == "if then":
            return _FakeProcess(2, b"bash: syntax error near unexpected token `then'\n")
        return _FakeProcess(0)

    monkeypatch.setattr(
        "desk_agent.core.permissions.preview._find_bash", lambda: "fake-bash"
    )
    monkeypatch.setattr(
        "desk_agent.core.permissions.preview.asyncio.create_subprocess_exec",
        fake_exec,
    )

    ok = await preview_tool("bash", {"command": "echo ok"})
    assert "语法检查通过（bash -n，未执行）" in ok

    bad = await preview_tool("bash", {"command": "if then"})
    assert "语法错误（bash -n，未执行）" in bad
    assert "syntax error" in bad
    # -n 只做语法检查，绝不执行命令本身。
    assert calls == [
        ("fake-bash", "-n", "-c", "echo ok"),
        ("fake-bash", "-n", "-c", "if then"),
    ]


async def test_preview_write_file_diff_without_writing(working_dir: Path) -> None:
    target = working_dir / "notes.txt"
    target.write_text("line a\nline b\n", encoding="utf-8")

    text = await preview_tool(
        "write_file",
        {"path": "notes.txt", "content": "line a\nline c\n"},
    )

    assert "变更 diff" in text
    assert "-line b" in text and "+line c" in text
    # 预览绝不落盘
    assert target.read_text(encoding="utf-8") == "line a\nline b\n"


async def test_preview_write_file_new_file(working_dir: Path) -> None:
    text = await preview_tool(
        "write_file", {"path": "new.txt", "content": "hello"}
    )
    assert "新增文件" in text
    assert not (working_dir / "new.txt").exists()


async def test_preview_path_stat(working_dir: Path) -> None:
    (working_dir / "a.txt").write_text("x", encoding="utf-8")
    text = await preview_tool("read_file", {"path": "a.txt"})
    assert "类型: 文件" in text
    assert "1 字节" in text


async def test_preview_path_stat_missing(working_dir: Path) -> None:
    text = await preview_tool("read_file", {"path": "nope.txt"})
    assert "目标不存在" in text


@pytest.mark.parametrize(
    ("tool_name", "params", "expected"),
    [
        pytest.param(
            "write_file",
            {"path": "../escape.txt", "content": "x"},
            "path traversal",
            id="write_file-traversal",
        ),
        pytest.param(
            "write_file",
            {"path": str(Path("/etc/escape.txt")), "content": "x"},
            "absolute path not allowed",
            id="write_file-absolute",
        ),
        pytest.param(
            "read_file",
            {"path": str(Path("/etc/passwd"))},
            "absolute path not allowed",
            id="read_file-absolute",
        ),
    ],
)
async def test_preview_rejects_unsafe_paths(
    tool_name: str, params: dict[str, object], expected: str
) -> None:
    """真实工具拒绝的路径，dry-run 预览也同步拒绝（不泄露外部路径元数据）。"""
    text = await preview_tool(tool_name, params)
    assert expected in text


def test_find_bash_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    # DESK_BASH_PATH 指向不存在的文件、PATH 中无 bash/git 时返回 None
    monkeypatch.setenv("DESK_BASH_PATH", "C:/no/such/bash.exe")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert _find_bash() is None


def test_find_bash_via_git_exec_path(
    monkeypatch: pytest.MonkeyPatch, tmp_workdir: Path
) -> None:
    # 仅用 `git --exec-path` 推导 Git 安装根目录（如 D:\Programs\Git 这类非默认位置）
    root = tmp_workdir / "Git"
    (root / "usr" / "bin").mkdir(parents=True)
    (root / "usr" / "bin" / "bash.exe").write_bytes(b"MZ")
    (root / "mingw64" / "libexec" / "git-core").mkdir(parents=True)
    shim = tmp_workdir / "unrelated" / "git.exe"
    shim.parent.mkdir(parents=True)
    shim.write_bytes(b"MZ")

    class FakeResult:
        returncode = 0
        stdout = str(root / "mingw64" / "libexec" / "git-core")

    monkeypatch.setenv("DESK_BASH_PATH", "")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: str(shim) if name == "git" else None,
    )
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: FakeResult())
    assert _find_bash() == str(root / "usr" / "bin" / "bash.exe")
