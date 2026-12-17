"""路径安全单元测试：read_file / read_image / list_dir / write_file 拒绝绝对路径与路径遍历。

工具文档约定 path 必须相对当前工作目录；早期实现只拦截 ".."，
不拦截绝对路径（含 Windows "/x" 盘根相对路径）会构成路径遍历漏洞。
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from desk_agent.core.tools.base import BaseTool
from desk_agent.core.tools.builtin.list_dir import ListDirTool
from desk_agent.core.tools.builtin.read_file import ReadFileTool
from desk_agent.core.tools.builtin.read_image import ReadImageTool
from desk_agent.core.tools.builtin.write_file import WriteFileTool


@pytest.mark.parametrize(
    ("tool_cls", "params", "message"),
    [
        pytest.param(
            ReadFileTool,
            {"path": str(Path("/etc/passwd"))},
            "absolute path not allowed",
            id="read_file-absolute",
        ),
        pytest.param(
            ReadFileTool,
            {"path": "../secret.txt"},
            "path traversal not allowed",
            id="read_file-traversal",
        ),
        pytest.param(
            ListDirTool,
            {"path": str(Path("/etc"))},
            "absolute path not allowed",
            id="list_dir-absolute",
        ),
        pytest.param(
            ListDirTool,
            {"path": ".."},
            "path traversal not allowed",
            id="list_dir-traversal",
        ),
        pytest.param(
            WriteFileTool,
            {"path": str(Path("/etc/x.txt")), "content": "x"},
            "absolute path not allowed",
            id="write_file-absolute",
        ),
        pytest.param(
            WriteFileTool,
            {"path": "../escape.txt", "content": "x"},
            "path traversal not allowed",
            id="write_file-traversal",
        ),
    ],
)
async def test_file_tools_reject_unsafe_paths(
    tool_cls: Callable[[], BaseTool], params: dict[str, object], message: str
) -> None:
    # read_file / list_dir / write_file 由工具直接抛 PermissionError
    with pytest.raises(PermissionError, match=message):
        await tool_cls().invoke(params)


@pytest.mark.parametrize(
    ("path", "message"),
    [
        pytest.param(str(Path("/etc/secret.jpg")), "absolute path not allowed", id="absolute"),
        pytest.param("../secret.jpg", "path traversal not allowed", id="parent-traversal"),
        pytest.param("~/secret.jpg", "absolute path not allowed", id="tilde-home"),
    ],
)
async def test_read_image_rejects_unsafe_paths(path: str, message: str) -> None:
    # read_image 不抛异常，返回 error_type=permission_denied 的 ToolResult；
    # ~ 展开后是绝对路径，同样逃逸当前工作目录，应被拒绝
    result = await ReadImageTool().invoke({"path": path})
    assert result.is_error is True
    assert isinstance(result.content, str)
    assert message in result.content
    assert result.error_type == "permission_denied"


async def test_write_file_relative_path_still_works(working_dir: Path) -> None:
    result = await WriteFileTool().invoke({"path": "sub/new.txt", "content": "hi"})
    assert result.is_error is False
    assert (working_dir / "sub" / "new.txt").read_text(encoding="utf-8") == "hi"


async def test_relative_paths_still_work(working_dir: Path) -> None:
    (working_dir / "a.txt").write_text("hello", encoding="utf-8")
    (working_dir / "sub").mkdir()

    result = await ReadFileTool().invoke({"path": "a.txt"})
    assert result.is_error is False
    assert result.content == "hello"

    result = await ListDirTool().invoke({"path": "."})
    assert result.is_error is False
    assert "a.txt" in result.content
