"""统一 task 工具单元测试：action=create/update/list/get 与依赖清理。"""
from __future__ import annotations

import json

import pytest
from _tmpdir import _TmpDir
from pydantic import ValidationError

from desk_agent.core.config import DeskConfig
from desk_agent.core.permissions.policy import PermissionDecision, evaluate, param_preview
from desk_agent.core.runner import AgentRunner
from desk_agent.core.task.manager import TaskManager
from desk_agent.core.tools.builtin.task import TaskParams, TaskTool


async def test_create_get_update_list() -> None:
    with _TmpDir() as d:
        tool = TaskTool(TaskManager(d / "tasks"))

        result = await tool.invoke(
            {"action": "create", "subject": "first", "description": "do it"}
        )
        assert result.is_error is False
        assert isinstance(result.content, str)
        created = json.loads(result.content)
        assert created["id"] == 1
        assert created["subject"] == "first"
        assert created["status"] == "pending"

        result = await tool.invoke({"action": "list"})
        assert isinstance(result.content, str)
        assert "#1" in result.content
        assert "first" in result.content

        result = await tool.invoke(
            {"action": "update", "task_id": 1, "status": "in_progress"}
        )
        assert result.is_error is False
        assert isinstance(result.content, str)
        assert json.loads(result.content)["status"] == "in_progress"

        result = await tool.invoke({"action": "get", "task_id": 1})
        assert result.is_error is False
        assert isinstance(result.content, str)
        assert json.loads(result.content)["description"] == "do it"


async def test_completed_task_clears_blockers() -> None:
    with _TmpDir() as d:
        tool = TaskTool(TaskManager(d / "tasks"))
        await tool.invoke({"action": "create", "subject": "one"})
        result = await tool.invoke(
            {"action": "create", "subject": "two", "blocked_by": [1]}
        )
        assert result.is_error is False
        assert isinstance(result.content, str)
        assert json.loads(result.content)["blocked_by"] == [1]

        result = await tool.invoke(
            {"action": "update", "task_id": 1, "status": "completed"}
        )
        assert result.is_error is False

        result = await tool.invoke({"action": "get", "task_id": 2})
        assert result.is_error is False
        assert isinstance(result.content, str)
        assert json.loads(result.content)["blocked_by"] == []


async def test_invalid_requests_are_not_retryable() -> None:
    with _TmpDir() as d:
        tool = TaskTool(TaskManager(d / "tasks"))

        result = await tool.invoke({"action": "create", "subject": "   "})
        assert result.is_error is True
        assert result.error_type == "invalid_request"

        result = await tool.invoke({"action": "get"})
        assert result.is_error is True
        assert result.error_type == "invalid_request"

        result = await tool.invoke(
            {"action": "update", "task_id": 99, "status": "completed"}
        )
        assert result.is_error is True
        assert "not found" in str(result.content)


def test_params_validation() -> None:
    with pytest.raises(ValidationError):
        TaskParams.model_validate({"action": "nope"})
    with pytest.raises(ValidationError):
        TaskParams.model_validate({"action": "update", "status": "nope"})
    params = TaskParams.model_validate(
        {"action": "create", "subject": "x", "blocked_by": [1, 2]}
    )
    assert params.blocked_by == [1, 2]


def test_policy_and_preview() -> None:
    assert evaluate("task", {"action": "list"}) == PermissionDecision.ASK
    assert param_preview("task", {"action": "create"}) == "action='create'"


def test_runner_registers_task_and_removes_legacy_tools() -> None:
    with _TmpDir() as d:
        runner = AgentRunner(DeskConfig())
        registry = runner._build_registry(TaskManager(d / "tasks"))  # type: ignore[attr-defined]
        names = {str(s["name"]) for s in registry.tool_schemas()}

        assert "task" in names
        for legacy in ("task_create", "task_update", "task_list", "task_get"):
            assert legacy not in names
        assert "system_query" not in names
