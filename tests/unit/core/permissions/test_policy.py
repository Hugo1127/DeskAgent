"""纯策略评估单元测试：trace_evaluate / evaluate 的四层决策链。

覆盖默认策略、bash deny_patterns 黑名单、outside_cwd 跨平台启发式、allow_patterns、
默认 allow/deny/ask、未知工具兜底，以及 agent_result / spawn_agent 的默认权限。
PermissionManager 的缓存与审批流见 test_manager.py。
"""
from __future__ import annotations

from typing import Any

import pytest

from desk_agent.core.permissions.policy import (
    DEFAULT_POLICIES,
    PermissionDecision,
    ToolPolicy,
    evaluate,
    trace_evaluate,
)


def test_trace_evaluate_default_ask_bash() -> None:
    trace = trace_evaluate("bash", {"command": "ls"})
    assert trace.decision == PermissionDecision.ASK
    assert trace.tier == "tier4_default"
    assert "ask" in trace.reason
    assert trace.bypassable_by_cache is True
    assert trace.forced is False


@pytest.mark.parametrize(
    ("command", "policy"),
    [
        pytest.param("rm -rf build", None, id="default-policy"),
        pytest.param(
            "rm -rf /tmp/x",
            ToolPolicy(default=PermissionDecision.ASK, deny_patterns=[r"rm\s+-rf"]),
            id="custom-policy",
        ),
    ],
)
def test_bash_deny_patterns_force_ask(
    command: str, policy: ToolPolicy | None
) -> None:
    """默认 bash 策略带跨平台黑名单示例；命中 deny_patterns 强制 ASK 且不可被缓存绕过。"""
    if policy is None:
        assert DEFAULT_POLICIES["bash"].deny_patterns
    trace = trace_evaluate("bash", {"command": command}, policy)
    assert trace.decision == PermissionDecision.ASK
    assert trace.tier == "tier1_deny_pattern"
    assert "rm" in trace.matched_rule
    assert trace.bypassable_by_cache is False
    assert trace.forced is True


@pytest.mark.parametrize(
    "command",
    [
        "cat /etc/passwd",          # Unix 绝对路径
        "type C:\\secret.txt",      # Windows 盘符绝对路径
        "dir D:/secret",            # Windows 盘符绝对路径（正斜杠）
        "type \\\\server\\share",   # UNC 共享路径
        "cat ~/secret.txt",         # tilde home
        "cat ../secret.txt",        # 父目录穿越（/）
        "type ..\\secret.txt",      # 父目录穿越（\）
        "echo $HOME",               # Unix 环境变量
        "echo %USERPROFILE%",       # Windows 环境变量
        "cd /tmp",                  # 显式 cd 到外部
    ],
)
def test_outside_cwd_forced_ask_cross_platform(command: str) -> None:
    """跨平台越界路径启发式全部强制 ASK，且不可被缓存绕过。"""
    trace = trace_evaluate("bash", {"command": command})
    assert trace.decision == PermissionDecision.ASK
    assert trace.tier == "tier2_outside_cwd"
    assert trace.bypassable_by_cache is False
    assert trace.forced is True


def test_outside_cwd_does_not_flag_date_format() -> None:
    # Windows 环境变量启发式不应把 `date +%H%M%S` 这类格式串误判为越界路径
    trace = trace_evaluate("bash", {"command": "date +%H%M%S"})
    assert trace.tier != "tier2_outside_cwd"


def test_trace_evaluate_unknown_tool_asks() -> None:
    trace = trace_evaluate("some_mcp_tool", {})
    assert trace.decision == PermissionDecision.ASK
    assert "未登记" in trace.reason
    assert trace.bypassable_by_cache is True


def test_trace_evaluate_allow_pattern_tier() -> None:
    policy = ToolPolicy(default=PermissionDecision.ASK, allow_patterns=[r"^echo\b"])
    trace = trace_evaluate("bash", {"command": "echo hi"}, policy)
    assert trace.decision == PermissionDecision.ALLOW
    assert trace.tier == "tier3_allow_pattern"
    assert trace.bypassable_by_cache is True


@pytest.mark.parametrize(
    ("tool_name", "params", "policy", "expected"),
    [
        pytest.param(
            "bash",
            {"command": "cat /etc/passwd"},
            None,
            PermissionDecision.ASK,
            id="ask",
        ),
        pytest.param(
            "read_file", {"path": "README.md"}, None, PermissionDecision.ALLOW, id="allow"
        ),
        pytest.param(
            "bash",
            {"command": "ls"},
            ToolPolicy(default=PermissionDecision.DENY),
            PermissionDecision.DENY,
            id="deny",
        ),
    ],
)
def test_evaluate_returns_trace_decision(
    tool_name: str,
    params: dict[str, Any],
    policy: ToolPolicy | None,
    expected: PermissionDecision,
) -> None:
    """evaluate 是 trace_evaluate 的薄封装：ALLOW / ASK / DENY 均返回 trace.decision。"""
    assert evaluate(tool_name, params, policy) == expected


def test_agent_result_default_allow_while_spawn_agent_still_asks() -> None:
    trace = trace_evaluate("agent_result", {"run_id": "child-run-id"})
    assert trace.decision == PermissionDecision.ALLOW
    assert trace.tier == "tier4_default"
    assert trace.matched_rule == "tool default: allow"
    assert trace.forced is False
    assert evaluate("spawn_agent", {"description": "x", "prompt": "y"}) == (
        PermissionDecision.ASK
    )
