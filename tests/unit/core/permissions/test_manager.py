"""PermissionManager 单元测试：审批流、缓存分级、屏障降级与生命周期清理。

覆盖权限审批相关行为：自动放行、ASK 事件（trace / deadline）、超时与取消、session 与
policy.toml 缓存的作用域和优先级、安全屏障降级、非法响应回退、preview 与
release_session。纯策略评估见 test_policy.py，预览文本见 test_preview.py，
policy.toml 读写容错见 test_storage.py。
"""
from __future__ import annotations

import asyncio
import datetime
from pathlib import Path
from typing import Any

import pytest

from desk_agent.core.permissions.manager import PermissionManager
from desk_agent.core.permissions.policy import PermissionDecision, ToolPolicy
from desk_agent.core.permissions.storage import load_policy_file


class EventRecorder:
    """记录 check_and_wait 发出的事件，并提供等待首个事件的异步原语。"""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self._first = asyncio.Event()

    async def emit(self, raw: dict[str, Any]) -> None:
        self.events.append(raw)
        self._first.set()

    async def wait_first(self) -> dict[str, Any]:
        await asyncio.wait_for(self._first.wait(), timeout=2)
        assert self.events
        return self.events[0]


@pytest.fixture
def recorder() -> EventRecorder:
    return EventRecorder()


def _start_ask(
    manager: PermissionManager,
    recorder: EventRecorder,
    *,
    tool_use_id: str = "t1",
    params: dict[str, Any] | None = None,
    session_id: str = "s1",
) -> asyncio.Task[tuple[bool, str]]:
    """启动一次会进入 ASK 的 check_and_wait，并返回可 await 的任务。"""
    return asyncio.create_task(
        manager.check_and_wait(
            tool_use_id,
            "bash",
            params if params is not None else {"command": "echo hi"},
            session_id,
            recorder.emit,
        )
    )


# ---------- 自动放行与审批事件载荷 ----------


@pytest.mark.parametrize(
    ("tool_name", "params"),
    [
        pytest.param("read_file", {"path": "x"}, id="default-allow-read_file"),
        pytest.param(
            "agent_result",
            {"run_id": "child-run-id"},
            id="default-allow-agent_result",
        ),
    ],
)
async def test_check_and_wait_auto_allows_without_emitting(
    recorder: EventRecorder,
    tool_name: str,
    params: dict[str, Any],
) -> None:
    """默认 allow 的工具（read_file / agent_result）直接放行，不弹事件、不挂 pending。"""
    mgr = PermissionManager()

    allowed, decision = await mgr.check_and_wait(
        "t1", tool_name, params, "s", recorder.emit
    )

    assert (allowed, decision) == (True, "auto_allow")
    assert recorder.events == []
    assert mgr._pending == {}


async def test_requested_event_carries_trace_without_timeout(
    recorder: EventRecorder,
) -> None:
    """ASK 事件携带 trace 字段；timeout_s=0 时 deadline 为空串且不超时。"""
    mgr = PermissionManager(timeout_s=0)
    task = _start_ask(mgr, recorder, tool_use_id="t1", params={"command": "ls"})

    raw = await recorder.wait_first()
    assert raw["type"] == "permission.requested"
    assert raw["tier"] == "tier4_default"
    assert raw["decision_reason"]
    assert raw["expires_at"] == ""
    assert raw["timeout_s"] == 0

    mgr.respond("t1", "deny_once")
    assert await task == (False, "deny_once")


async def test_requested_event_carries_absolute_deadline(
    recorder: EventRecorder,
) -> None:
    """timeout_s>0 时事件给出 ts / expires_at 绝对时间，二者差值等于 timeout_s。"""
    mgr = PermissionManager(timeout_s=30)
    task = _start_ask(mgr, recorder, tool_use_id="toolu_1")

    raw = await recorder.wait_first()
    ts = datetime.datetime.fromisoformat(raw["ts"])
    expires_at = datetime.datetime.fromisoformat(raw["expires_at"])
    assert raw["timeout_s"] == 30
    assert (expires_at - ts).total_seconds() == pytest.approx(30.0, abs=0.01)

    mgr.respond("toolu_1", "deny_once")
    assert await task == (False, "deny_once")


# ---------- 超时、取消与 session 生命周期 ----------


async def test_timeout_still_auto_denies(recorder: EventRecorder) -> None:
    mgr = PermissionManager(timeout_s=0.02)

    allowed, decision = await mgr.check_and_wait(
        "toolu_1",
        "bash",
        {"command": "echo hi"},
        "sess-1",
        recorder.emit,
    )

    assert (allowed, decision) == (False, "timeout")
    assert recorder.events[0]["expires_at"]
    assert mgr._pending == {}


async def test_cancel_pending_permission_cleans_up_future(
    recorder: EventRecorder,
) -> None:
    mgr = PermissionManager(timeout_s=0)
    task = _start_ask(
        mgr,
        recorder,
        tool_use_id="toolu_1",
        params={"command": "echo hi"},
        session_id="sess-1",
    )
    await recorder.wait_first()
    assert "toolu_1" in mgr._pending

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert mgr._pending == {}
    # 迟到的审批响应应被安全忽略
    mgr.respond("toolu_1", "allow_once")
    assert mgr._pending == {}


async def test_release_session_clears_session_cache_and_cancels_pending(
    recorder: EventRecorder,
) -> None:
    mgr = PermissionManager(timeout_s=0)
    mgr._apply_response("session_allow", "s2", "bash")
    task = _start_ask(mgr, recorder, tool_use_id="t1", session_id="s1")
    await recorder.wait_first()
    mgr._apply_response("session_allow", "s1", "bash")

    mgr.release_session("s1")

    assert await task == (False, "deny_once")
    assert ("s1", "bash") not in mgr._session_cache
    assert mgr._session_cache[("s2", "bash")] == "allow"


# ---------- 安全屏障：强制降级且不写任何缓存 ----------


@pytest.mark.parametrize(
    ("command", "response", "expected_allowed", "expected_effective", "expected_tier"),
    [
        pytest.param(
            "rm -rf build",
            "always_allow_global",
            True,
            "allow_once",
            "tier1_deny_pattern",
            id="deny_pattern-always_allow_global",
        ),
        pytest.param(
            "rm -rf build",
            "session_allow",
            True,
            "allow_once",
            "tier1_deny_pattern",
            id="deny_pattern-session_allow",
        ),
        pytest.param(
            "cat /etc/passwd",
            "always_deny_global",
            False,
            "deny_once",
            "tier2_outside_cwd",
            id="outside_cwd-always_deny_global",
        ),
        pytest.param(
            "cat /etc/passwd",
            "session_deny",
            False,
            "deny_once",
            "tier2_outside_cwd",
            id="outside_cwd-session_deny",
        ),
    ],
)
async def test_barrier_memory_decisions_downgrade_without_cache_write(
    tmp_workdir: Path,
    recorder: EventRecorder,
    command: str,
    response: str,
    expected_allowed: bool,
    expected_effective: str,
    expected_tier: str,
) -> None:
    """安全屏障弹窗上的记忆型决策必须降级为单次决策，绝不写 session / policy.toml。

    deny_pattern 与 outside_cwd 两种屏障 × allow/deny 记忆型决策都要覆盖；
    降级后事件仍标记 forced，后续非屏障 bash 调用仍需审批。
    """
    policy_file = tmp_workdir / "policy.toml"
    mgr = PermissionManager(policy_file=policy_file)
    task = _start_ask(
        mgr,
        recorder,
        tool_use_id="t1",
        params={"command": command},
        session_id="s1",
    )

    raw = await recorder.wait_first()
    assert raw["forced"] is True
    assert raw["tier"] == expected_tier

    mgr.respond("t1", response)
    allowed, effective = await task
    assert (allowed, effective) == (expected_allowed, expected_effective)
    assert mgr._persistent_always == {}
    assert ("s1", "bash") not in mgr._session_cache
    assert not policy_file.exists()
    assert mgr._pending == {}
    # 安全屏障上的记忆型选择不会预授权整个工具。
    assert (
        mgr._trace("bash", {"command": "echo hi"}, "s1").decision
        == PermissionDecision.ASK
    )


async def test_invalid_decision_falls_back_to_deny_once(
    tmp_workdir: Path, recorder: EventRecorder
) -> None:
    policy_file = tmp_workdir / "policy.toml"
    mgr = PermissionManager(policy_file=policy_file, timeout_s=0)
    task = _start_ask(mgr, recorder, tool_use_id="t1", session_id="s1")
    await recorder.wait_first()

    mgr.respond("t1", "allow_everything")
    allowed, decision = await task

    assert (allowed, decision) == (False, "deny_once")
    assert mgr._persistent_always == {}
    assert mgr._session_cache == {}
    assert not policy_file.exists()
    assert mgr._pending == {}


# ---------- preview ----------


async def test_preview_reflects_session_cache() -> None:
    mgr = PermissionManager()
    # 无缓存：bash 默认 ask
    result = await mgr.preview("toolu_1", "bash", {"command": "echo hi"}, "sess-1")
    assert result["decision"] == "ask"
    assert result["tier"] == "tier4_default"
    assert result["ok"] is True
    assert "命令（不执行" in result["preview_text"]

    # session_allow 后：预览应反映真实决策链
    mgr._apply_response("session_allow", "sess-1", "bash")
    result = await mgr.preview("toolu_1", "bash", {"command": "echo hi"}, "sess-1")
    assert result["decision"] == "allow"
    assert result["tier"] == "cache.session"
    # 预览不注册 pending，不影响后续真实审批
    assert mgr._pending == {}


async def test_preview_reports_forced_flag() -> None:
    mgr = PermissionManager()
    forced = await mgr.preview("t1", "bash", {"command": "cat /etc/passwd"}, "s1")
    assert forced["forced"] is True
    assert forced["tier"] == "tier2_outside_cwd"

    safe = await mgr.preview("t1", "bash", {"command": "echo hi"}, "s1")
    assert safe["forced"] is False


# ---------- 缓存作用域、隔离与优先级 ----------


@pytest.mark.parametrize(
    ("response", "expected_allowed", "expected_session", "expected_global", "expects_file"),
    [
        pytest.param("allow_once", True, None, None, False, id="allow_once"),
        pytest.param("deny_once", False, None, None, False, id="deny_once"),
        pytest.param("session_allow", True, "allow", None, False, id="session_allow"),
        pytest.param("session_deny", False, "deny", None, False, id="session_deny"),
        pytest.param(
            "always_allow_global", True, None, "allow", True, id="always_allow_global"
        ),
        pytest.param(
            "always_deny_global", False, None, "deny", True, id="always_deny_global"
        ),
    ],
)
def test_apply_response_writes_cache_by_scope(
    tmp_workdir: Path,
    response: str,
    expected_allowed: bool,
    expected_session: str | None,
    expected_global: str | None,
    expects_file: bool,
) -> None:
    """单次决策不落缓存；session 决策只进内存；global 决策写 policy.toml 但不写 session。"""
    policy_file = tmp_workdir / "policy.toml"
    mgr = PermissionManager(policy_file=policy_file)

    allowed, effective = mgr._apply_response(response, "sess-1", "bash")

    assert (allowed, effective) == (expected_allowed, response)
    expected_cache = (
        {} if expected_session is None else {("sess-1", "bash"): expected_session}
    )
    assert mgr._session_cache == expected_cache
    expected_persistent = {} if expected_global is None else {"bash": expected_global}
    assert mgr._persistent_always == expected_persistent
    if expects_file:
        assert policy_file.exists()
        assert load_policy_file(policy_file) == expected_persistent
    else:
        assert not policy_file.exists()


@pytest.mark.parametrize(
    ("response", "expected_decision"),
    [
        pytest.param("always_allow_global", PermissionDecision.ALLOW, id="global-allow"),
        pytest.param("always_deny_global", PermissionDecision.DENY, id="global-deny"),
    ],
)
def test_global_decision_applies_across_sessions_and_after_restart(
    tmp_workdir: Path,
    response: str,
    expected_decision: PermissionDecision,
) -> None:
    """global 决策跨 session 生效，并从 policy.toml 重新加载后继续生效。"""
    policy_file = tmp_workdir / "policy.toml"
    mgr = PermissionManager(policy_file=policy_file)
    mgr._apply_response(response, "sess-1", "bash")

    other_session = mgr._trace("bash", {"command": "ls"}, "sess-2")
    assert other_session.decision == expected_decision
    assert other_session.tier == "cache.global"

    restarted = PermissionManager(policy_file=policy_file)
    reloaded = restarted._trace("bash", {"command": "ls"}, "sess-3")
    assert reloaded.decision == expected_decision
    assert reloaded.tier == "cache.global"


def test_session_allow_does_not_leak_to_other_session() -> None:
    mgr = PermissionManager(
        policies={"bash": ToolPolicy(default=PermissionDecision.ASK)}
    )
    mgr._apply_response("session_allow", "sess-a", "bash")
    a = mgr._trace("bash", {"command": "ls"}, "sess-a")
    b = mgr._trace("bash", {"command": "ls"}, "sess-b")
    assert (a.decision, a.tier) == (PermissionDecision.ALLOW, "cache.session")
    assert (b.decision, b.tier) == (PermissionDecision.ASK, "tier4_default")


def test_session_deny_overrides_global_allow() -> None:
    mgr = PermissionManager(
        policies={"bash": ToolPolicy(default=PermissionDecision.ASK)}
    )
    mgr._persistent_always["bash"] = "allow"
    mgr._apply_response("session_deny", "sess-x", "bash")
    trace = mgr._trace("bash", {"command": "ls"}, "sess-x")
    assert trace.decision == PermissionDecision.DENY
    assert trace.tier == "cache.session"


def test_default_deny_overridden_by_session_allow() -> None:
    mgr = PermissionManager(
        policies={"bash": ToolPolicy(default=PermissionDecision.DENY)}
    )
    assert (
        mgr._trace("bash", {"command": "ls"}, "s").decision
        == PermissionDecision.DENY
    )
    mgr._apply_response("session_allow", "s", "bash")
    trace = mgr._trace("bash", {"command": "ls"}, "s")
    assert trace.decision == PermissionDecision.ALLOW
    assert trace.tier == "cache.session"


@pytest.mark.parametrize(
    ("command", "expected_tier", "policy"),
    [
        pytest.param(
            "rm -rf /tmp/x",
            "tier1_deny_pattern",
            ToolPolicy(default=PermissionDecision.ASK, deny_patterns=[r"rm\s+-rf"]),
            id="deny_pattern",
        ),
        pytest.param(
            "cat /etc/passwd",
            "tier2_outside_cwd",
            ToolPolicy(default=PermissionDecision.ASK),
            id="outside_cwd",
        ),
    ],
)
def test_safety_barrier_overrides_global_allow(
    command: str, expected_tier: str, policy: ToolPolicy
) -> None:
    """deny_pattern / outside_cwd 是强制屏障：即使 policy.toml 已全局 allow 也必须 ASK。"""
    mgr = PermissionManager(policies={"bash": policy})
    mgr._persistent_always["bash"] = "allow"

    trace = mgr._trace("bash", {"command": command}, "s")

    assert trace.decision == PermissionDecision.ASK
    assert trace.tier == expected_tier
    assert trace.bypassable_by_cache is False
    assert trace.forced is True


def test_safe_command_toml_allow() -> None:
    mgr = PermissionManager(
        policies={
            "bash": ToolPolicy(
                default=PermissionDecision.ASK, deny_patterns=[r"rm\s+-rf"]
            )
        }
    )
    mgr._persistent_always["bash"] = "allow"
    trace = mgr._trace("bash", {"command": "echo hi"}, "s")
    assert trace.decision == PermissionDecision.ALLOW
    assert trace.tier == "cache.global"
