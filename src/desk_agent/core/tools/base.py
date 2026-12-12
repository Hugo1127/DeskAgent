from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, ClassVar

from pydantic import BaseModel


@dataclass
class ToolResult:
    # str：纯文本结果；list：多 content blocks（如 text + image，见 read_image）
    # 约定：is_error=True 时 content 恒为 str
    content: str | list[dict[str, Any]]
    is_error: bool = False
    # "runtime_error" | "timeout" | "schema_error" | "permission_denied" | "invalid_request"
    # 其中 invalid_request 表示确定性失败（参数/状态不合法），invoke_tool 不会重试
    error_type: str | None = None


class BaseTool(ABC):
    name: str
    description: str
    input_schema: dict[str, object]
    params_model: ClassVar[type[BaseModel] | None] = None

    # 是否出现在本轮 LLM 的工具清单里；默认常驻，Skill 加载工具会按状态动态隐藏
    def is_available(self) -> bool:
        return True

    # 执行工具调用，返回结果或错误
    @abstractmethod
    async def invoke(self, params: dict[str, object]) -> ToolResult: ...
