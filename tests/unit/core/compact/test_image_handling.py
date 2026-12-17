"""compact 下游图片处理单元测试：截断保留 image、摘要文本脱敏、token 固定估算。"""
from __future__ import annotations

from desk_agent.core.compact.budget import truncate_tool_results
from desk_agent.core.compact.compactor import _estimate_tokens, _messages_to_text
from desk_agent.core.llm.image_blocks import IMAGE_TOKEN_ESTIMATE


def _fake_image_block(
    data: str = "QUJDREU=", media_type: str = "image/png"
) -> dict[str, object]:
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": media_type, "data": data},
    }


def test_truncate_tool_results_keeps_list_content() -> None:
    messages = [
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_1",
                    "content": [
                        {"type": "text", "text": "hello" * 100},
                        _fake_image_block(data="AAAA"),
                    ],
                }
            ],
        }
    ]
    result = truncate_tool_results(messages)
    tool_result = result[0]["content"][0]
    assert isinstance(tool_result["content"], list)
    assert tool_result["content"][1]["type"] == "image"


def test_messages_to_text_redacts_image_blocks() -> None:
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "see this"},
                _fake_image_block(data="QUJDREU="),
            ],
        }
    ]
    text = _messages_to_text(messages)
    assert "[image:" in text
    assert "QUJDREU=" not in text  # base64 不泄露


def test_estimate_tokens_counts_image_as_fixed() -> None:
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "hi"},
                _fake_image_block(data="A" * 1_000_000),
            ],
        }
    ]
    estimate = _estimate_tokens(messages)
    assert estimate <= IMAGE_TOKEN_ESTIMATE + 16  # 1M 字符 base64 不再算成天量
    assert estimate >= IMAGE_TOKEN_ESTIMATE
