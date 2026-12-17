"""read_image 工具与 read_file 图片定位提示的单元测试。"""
from __future__ import annotations

import base64
from pathlib import Path

import pytest

import desk_agent.core.llm.image_blocks as image_blocks_mod
from desk_agent.core.tools.builtin.read_file import ReadFileTool
from desk_agent.core.tools.builtin.read_image import ReadImageTool
from tests.unit.core.tools.support import JPEG_BYTES, PNG_BYTES


# 夹具：隔离目录内生成 1.jpg / 1.png，并把 cwd 切到该目录
@pytest.fixture
def image_dir(tmp_workdir: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_workdir / "1.jpg").write_bytes(JPEG_BYTES)
    (tmp_workdir / "1.png").write_bytes(PNG_BYTES)
    monkeypatch.chdir(tmp_workdir)
    return tmp_workdir


# ---------- read_image 工具 ----------


async def test_read_image_returns_image_block(image_dir: Path) -> None:
    result = await ReadImageTool().invoke({"path": "1.jpg"})

    assert result.is_error is False
    assert isinstance(result.content, list)
    assert len(result.content) == 2
    text_block, image_block = result.content
    assert text_block["type"] == "text"
    assert "1.jpg" in text_block["text"]
    assert image_block["type"] == "image"
    source = image_block["source"]
    assert source["type"] == "base64"
    assert source["media_type"] == "image/jpeg"
    assert base64.b64decode(source["data"]) == JPEG_BYTES


async def test_read_image_missing_file(image_dir: Path) -> None:
    result = await ReadImageTool().invoke({"path": "nope.png"})
    assert result.is_error is True
    assert isinstance(result.content, str)
    assert "不存在" in result.content


async def test_read_image_unsupported_format(image_dir: Path) -> None:
    # 存在的非图片文件（.toml）
    (image_dir / "notes.toml").write_text("x = 1", encoding="utf-8")
    result = await ReadImageTool().invoke({"path": "notes.toml"})
    assert result.is_error is True
    assert isinstance(result.content, str)
    assert "不支持的图片格式" in result.content


async def test_read_image_oversize(
    image_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 不写大文件：把大小上限临时调小，用内联小图片触发超限
    (image_dir / "big.jpg").write_bytes(b"x" * 100)
    monkeypatch.setattr(image_blocks_mod, "MAX_IMAGE_BYTES", 10)
    result = await ReadImageTool().invoke({"path": "big.jpg"})
    assert result.is_error is True
    assert isinstance(result.content, str)
    assert "大小上限" in result.content


async def test_read_image_ignores_extra_params(image_dir: Path) -> None:
    # extra="ignore"：多余参数不报 schema 错，仍走路径校验
    result = await ReadImageTool().invoke({"path": "nope.png", "extra": 1})
    assert result.is_error is True
    assert "不存在" in result.content


# ---------- read_file 定位：图片提示 ----------


async def test_read_file_hints_read_image_for_images(image_dir: Path) -> None:
    result = await ReadFileTool().invoke({"path": "1.jpg"})
    assert result.is_error is True
    assert "read_image" in result.content


async def test_read_file_still_reads_text(image_dir: Path) -> None:
    (image_dir / "app.toml").write_text(
        'name = "desk-agent"\nrequires = ["hatchling"]\n', encoding="utf-8"
    )
    result = await ReadFileTool().invoke({"path": "app.toml"})
    assert result.is_error is False
    assert isinstance(result.content, str)
    assert "hatchling" in result.content
