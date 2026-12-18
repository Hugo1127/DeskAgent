"""模型侧 Skill 发现 / 加载工具。

`skill_catalog` 是固定流程的判断入口：每次用户请求（或任务新阶段）先调用它，
模型拿到 name + description 后自行判断是否需要用 Skill、用哪一个。
`use_skill` 只负责加载选中的那一个，并且只有在 `skill_catalog` 之后才可见、可调用。
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from desk_agent.core.bus.events import SkillInvokedEvent
from desk_agent.core.events.bus import EventBus
from desk_agent.core.skills.runtime import (
    SkillGateError,
    SkillLimitError,
    SkillNotFoundError,
    SkillRun,
    format_catalog,
    format_skill_load,
)
from desk_agent.core.tools.base import BaseTool, ToolResult
from desk_agent.core.utils.timestamps import now_utc as _now


class SkillCatalogParams(BaseModel):
    model_config = ConfigDict(extra="ignore")


class UseSkillParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str
    arguments: str = ""


class SkillCatalogTool(BaseTool):
    params_model = SkillCatalogParams
    name = "skill_catalog"
    description = (
        "Discover the installed skills. Call this FIRST on every new user request, "
        "before any other tool or answer. It returns every skill's name and one-line "
        "description so you can judge whether exactly one skill fits the current stage. "
        "If one fits, call use_skill with that single name; if none fits, continue with "
        "the regular tools. Call skill_catalog again before loading another skill later."
    )
    input_schema: dict[str, object] = {
        "type": "object",
        "properties": {},
        "required": [],
    }

    # 初始化，持有所在 run 的 Skill 状态
    def __init__(self, run: SkillRun) -> None:
        self._run = run

    # 返回 catalog 并打开（或刷新）本阶段的一次选择机会
    async def invoke(self, params: dict[str, object]) -> ToolResult:
        SkillCatalogParams.model_validate(params)
        skills = self._run.view_catalog()
        return ToolResult(content=format_catalog(self._run, skills))


class UseSkillTool(BaseTool):
    params_model = UseSkillParams
    name = "use_skill"
    description = (
        "Load the full instructions of exactly ONE installed skill by name. "
        "Only available after skill_catalog has been called for the current stage. "
        "The returned instructions are authoritative for this stage; follow them. "
        "To load another skill later, call skill_catalog again first."
    )
    input_schema: dict[str, object] = {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "Name of the single skill to load (from skill_catalog).",
            },
            "arguments": {
                "type": "string",
                "description": (
                    "Optional arguments substituted for $ARGUMENTS in the skill "
                    "instructions. Usually the user's request or target path."
                ),
            },
        },
        "required": ["name"],
    }

    # 初始化：持有 run 状态、事件总线和 run_id（用于记录 skill.invoked）
    def __init__(self, run: SkillRun, bus: EventBus, run_id: str) -> None:
        self._run = run
        self._bus = bus
        self._run_id = run_id

    # 只有 skill_catalog 之后（且未超过单 run 上限）才出现在工具清单里
    def is_available(self) -> bool:
        return self._run.can_load

    # 校验闸门后加载唯一一个 Skill，并把正文作为 tool_result 返回
    async def invoke(self, params: dict[str, object]) -> ToolResult:
        p = UseSkillParams.model_validate(params)
        try:
            skill = self._run.load(p.name)
        except SkillGateError as exc:
            return ToolResult(
                content=str(exc), is_error=True, error_type="invalid_request"
            )
        except SkillLimitError as exc:
            return ToolResult(
                content=str(exc), is_error=True, error_type="invalid_request"
            )
        except SkillNotFoundError as exc:
            available = ", ".join(exc.available) or "(none)"
            return ToolResult(
                content=(
                    f'Error: unknown skill "{exc.name}". '
                    f"Available skills: {available}. "
                    "Call skill_catalog to read their descriptions."
                ),
                is_error=True,
                error_type="invalid_request",
            )

        await self._bus.publish(
            SkillInvokedEvent(
                skill_name=skill.name,
                arguments=p.arguments,
                run_id=self._run_id,
                via="catalog",
                ts=_now(),
            )
        )
        return ToolResult(content=format_skill_load(skill, p.arguments))
