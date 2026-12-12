from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from desk_agent.core.task.manager import TaskManager
from desk_agent.core.task.model import TaskStatus
from desk_agent.core.tools.base import BaseTool, ToolResult

TaskAction = Literal["create", "update", "list", "get"]


class TaskParams(BaseModel):
    model_config = ConfigDict(extra="ignore")

    # 用 action 区分四类操作，避免为每个操作单独注册一个工具
    action: TaskAction

    # ---- action='create' ----
    subject: str = ""
    description: str = ""
    blocked_by: list[int] = Field(default_factory=list)

    # ---- action='update' / 'get' ----
    task_id: int | None = None
    status: TaskStatus | None = None
    add_blocked_by: list[int] = Field(default_factory=list)
    remove_blocked_by: list[int] = Field(default_factory=list)


# 统一的子任务工具：create / update / list / get 四种 action 共享同一个 TaskManager
class TaskTool(BaseTool):
    params_model = TaskParams
    name = "task"
    description = (
        "Manage the task list for a complex goal with one tool. "
        "action='create' (subject, optional description/blocked_by) creates a task; "
        "action='update' (task_id, optional status/add_blocked_by/remove_blocked_by) "
        "updates it; action='list' shows all tasks and blockers; "
        "action='get' (task_id) returns full task JSON. "
        "Set status='in_progress' when starting and 'completed' when finished."
    )
    input_schema: dict[str, object] = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["create", "update", "list", "get"],
                "description": "Operation to perform.",
            },
            "subject": {
                "type": "string",
                "description": "Short task title (action='create').",
            },
            "description": {
                "type": "string",
                "description": "Optional longer task description (action='create').",
            },
            "blocked_by": {
                "type": "array",
                "items": {"type": "integer"},
                "description": "Task IDs that must complete first (action='create').",
            },
            "task_id": {
                "type": "integer",
                "description": "Target task ID (action='update' / 'get').",
            },
            "status": {
                "type": "string",
                "enum": ["pending", "in_progress", "completed"],
                "description": "New status (action='update').",
            },
            "add_blocked_by": {
                "type": "array",
                "items": {"type": "integer"},
                "description": "Task IDs to add as blockers (action='update').",
            },
            "remove_blocked_by": {
                "type": "array",
                "items": {"type": "integer"},
                "description": "Task IDs to remove from blockers (action='update').",
            },
        },
        "required": ["action"],
    }

    # 持有 TaskManager 实例，供各 action 复用
    def __init__(self, task_manager: TaskManager) -> None:
        self._manager = task_manager

    # 按 action 分发；参数/状态错误统一返回 invalid_request（invoke_tool 不会重试）
    async def invoke(self, params: dict[str, object]) -> ToolResult:
        p = TaskParams.model_validate(params)
        try:
            if p.action == "create":
                subject = p.subject.strip()
                if not subject:
                    return _invalid("create requires a non-empty subject")
                task = self._manager.create(
                    subject, p.description, p.blocked_by or None
                )
                return ToolResult(content=json.dumps(task.to_dict(), ensure_ascii=False))

            if p.action == "update":
                if p.task_id is None:
                    return _invalid("update requires task_id")
                task = self._manager.update(
                    p.task_id,
                    status=p.status,
                    add_blocked_by=p.add_blocked_by or None,
                    remove_blocked_by=p.remove_blocked_by or None,
                )
                return ToolResult(content=json.dumps(task.to_dict(), ensure_ascii=False))

            if p.action == "get":
                if p.task_id is None:
                    return _invalid("get requires task_id")
                task = self._manager.get(p.task_id)
                return ToolResult(content=json.dumps(task.to_dict(), ensure_ascii=False))

            return ToolResult(content=self._manager.format_list())
        except ValueError as exc:
            return _invalid(str(exc))


# 确定性参数错误：不触发 invoke_tool 的 runtime_error 重试
def _invalid(message: str) -> ToolResult:
    return ToolResult(content=message, is_error=True, error_type="invalid_request")
