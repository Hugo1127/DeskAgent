"""ExecutionContext 单元测试：取消时补全未完成 tool_use 的结果。"""
from __future__ import annotations

from desk_agent.core.engine.context import ExecutionContext


def test_close_pending_tool_uses_repairs_partial_tool_step() -> None:
    ctx = ExecutionContext(run_id="run-1", goal="goal", max_steps=5)
    ctx.add_assistant_message(
        [
            {"type": "text", "text": "working"},
            {"type": "tool_use", "id": "t1", "name": "bash", "input": {}},
            {"type": "tool_use", "id": "t2", "name": "bash", "input": {}},
        ]
    )
    ctx.add_tool_result("t1", "done")

    assert ctx.close_pending_tool_uses() == 1
    last = ctx.messages[-1]
    assert last["role"] == "user"
    content = last["content"]
    assert isinstance(content, list)
    assert [block["tool_use_id"] for block in content] == ["t1", "t2"]
    assert content[1]["is_error"] is True

    # 再调用一次不会重复补；完整步骤不受影响
    assert ctx.close_pending_tool_uses() == 0
    assert len(ctx.messages[-1]["content"]) == 2
