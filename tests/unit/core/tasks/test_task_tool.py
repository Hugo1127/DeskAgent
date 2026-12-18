"""统一 task 工具单元测试：action=create/update/list/get 与依赖清理。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from desk_agent.core.engine.runner import AgentRunner
from desk_agent.core.host.config import DeskConfig
from desk_agent.core.permissions.policy import PermissionDecision, evaluate, param_preview
from desk_agent.core.task.manager import TaskManager
from desk_agent.core.tools.base import ToolResult
from desk_agent.core.tools.builtin.task import TaskParams, TaskTool


@pytest.fixture
def task_tool(tmp_workdir: Path) -> TaskTool:
    return TaskTool(TaskManager(tmp_workdir / "tasks"))


def _ok_json(result: ToolResult) -> dict[str, Any]:
    """成功结果应带文本 content，且内容为合法任务 JSON。"""
    assert result.is_error is False
    assert isinstance(result.content, str)
    payload: dict[str, Any] = json.loads(result.content)
    return payload


async def test_create_get_update_list(task_tool: TaskTool) -> None:
    created = _ok_json(
        await task_tool.invoke(
            {"action": "create", "subject": "first", "description": "do it"}
        )
    )
    assert created["id"] == 1
    assert created["subject"] == "first"
    assert created["status"] == "pending"

    listed = await task_tool.invoke({"action": "list"})
    assert listed.is_error is False
    assert isinstance(listed.content, str)
    assert "#1" in listed.content
    assert "first" in listed.content

    updated = _ok_json(
        await task_tool.invoke(
            {"action": "update", "task_id": 1, "status": "in_progress"}
        )
    )
    assert updated["status"] == "in_progress"

    fetched = _ok_json(await task_tool.invoke({"action": "get", "task_id": 1}))
    assert fetched["description"] == "do it"


async def test_completed_task_clears_blockers(task_tool: TaskTool) -> None:
    first = await task_tool.invoke({"action": "create", "subject": "one"})
    assert first.is_error is False

    blocked = _ok_json(
        await task_tool.invoke({"action": "create", "subject": "two", "blocked_by": [1]})
    )
    assert blocked["blocked_by"] == [1]

    completed = await task_tool.invoke(
        {"action": "update", "task_id": 1, "status": "completed"}
    )
    assert completed.is_error is False

    reloaded = _ok_json(await task_tool.invoke({"action": "get", "task_id": 2}))
    assert reloaded["blocked_by"] == []


async def test_invalid_requests_are_not_retryable(task_tool: TaskTool) -> None:
    # 空白 subject、缺 task_id 都是确定性参数错误，error_type 标记为 invalid_request
    for params in (
        {"action": "create", "subject": "   "},
        {"action": "get"},
    ):
        result = await task_tool.invoke(params)
        assert result.is_error is True
        assert result.error_type == "invalid_request"

    result = await task_tool.invoke(
        {"action": "update", "task_id": 99, "status": "completed"}
    )
    assert result.is_error is True
    assert "not found" in str(result.content)


def test_params_validation() -> None:
    for payload in ({"action": "nope"}, {"action": "update", "status": "nope"}):
        with pytest.raises(ValidationError):
            TaskParams.model_validate(payload)
    params = TaskParams.model_validate(
        {"action": "create", "subject": "x", "blocked_by": [1, 2]}
    )
    assert params.blocked_by == [1, 2]


def test_policy_and_preview() -> None:
    assert evaluate("task", {"action": "list"}) == PermissionDecision.ASK
    assert param_preview("task", {"action": "create"}) == "action='create'"


def test_runner_registers_task_and_removes_legacy_tools(tmp_workdir: Path) -> None:
    runner = AgentRunner(DeskConfig())
    registry = runner._build_registry(TaskManager(tmp_workdir / "tasks"))  # type: ignore[attr-defined]
    names = {str(s["name"]) for s in registry.tool_schemas()}

    assert "task" in names
    for legacy in ("task_create", "task_update", "task_list", "task_get"):
        assert legacy not in names
    assert "system_query" not in names
