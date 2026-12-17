"""LLM 图片内容块单元测试：构造、脱敏占位与 token 估算扩展点。"""
from __future__ import annotations

import base64
from pathlib import Path

from desk_agent.core.llm.image_blocks import (
    IMAGE_TOKEN_ESTIMATE,
    estimate_image_tokens,
    image_block_placeholder,
    image_content_block,
)


def _fake_image_block(
    data: str = "QUJDREU=", media_type: str = "image/png"
) -> dict[str, object]:
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": media_type, "data": data},
    }


def test_image_content_block_roundtrip(working_dir: Path) -> None:
    payload = b"\xff\xd8\xff\xe0fake-jpeg-bytes"
    (working_dir / "1.jpg").write_bytes(payload)

    block = image_content_block("1.jpg")
    assert block["type"] == "image"
    source = block["source"]
    assert isinstance(source, dict)
    assert source["type"] == "base64"
    assert source["media_type"] == "image/jpeg"
    assert base64.b64decode(source["data"]) == payload


def test_image_block_placeholder_no_base64_leak() -> None:
    block = _fake_image_block(data=base64.b64encode(b"x" * 2048).decode())
    placeholder = image_block_placeholder(block)
    assert "[image: image/png" in placeholder
    assert "base64" not in placeholder


def test_estimate_image_tokens_extension_point() -> None:
    # 未来按尺寸精确估算的扩展点：当前返回固定占位值
    block = _fake_image_block(data="AAAA")
    assert estimate_image_tokens(block) == IMAGE_TOKEN_ESTIMATE
