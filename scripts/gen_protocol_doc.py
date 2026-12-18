#!/usr/bin/env python3
"""从 desk_agent.core.bus 中的 pydantic 模型生成 WIRE_PROTOCOL.md（中文版协议文档）。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from desk_agent.core.bus.commands import (
    AgentRunCommand,
    AgentRunResult,
    EventSubscribeCommand,
    EventSubscribeResult,
    HelloCommand,
    HelloResult,
    PermissionPreviewCommand,
    PermissionPreviewResult,
    PermissionRespondCommand,
    PermissionRespondResult,
    PingCommand,
    PongResult,
    SessionCancelCommand,
    SessionCancelResult,
    SessionCloseCommand,
    SessionCloseResult,
    SessionCreateCommand,
    SessionCreateResult,
    SessionGetHistoryCommand,
    SessionGetHistoryResult,
    SessionListCommand,
    SessionListResult,
    SessionSendMessageCommand,
    SessionSendMessageResult,
    SessionSummary,
    SessionTimelineCommand,
    SessionTimelineResult,
    SkillListCommand,
    SkillListResult,
    SkillSummary,
)
from desk_agent.core.bus.envelope import EventPushEnvelope
from desk_agent.core.bus.events import (
    CoreStartedEvent,
    LlmModelSelectedEvent,
    LlmTokenEvent,
    LlmUsageEvent,
    LogLineEvent,
    PermissionDeniedEvent,
    PermissionGrantedEvent,
    PermissionRequestedEvent,
    RunFinishedEvent,
    RunStartedEvent,
    SessionClosedEvent,
    SessionCreatedEvent,
    SessionMessageReceivedEvent,
    SessionResumedEvent,
    SessionWaitingForInputEvent,
    StepFinishedEvent,
    StepStartedEvent,
    ToolCallFailedEvent,
    ToolCallFinishedEvent,
    ToolCallStartedEvent,
)

_OUTPUT_PATH = Path(__file__).parent.parent / "docs" / "WIRE_PROTOCOL.md"


# 字段名 → 中文标题：把 pydantic 自动生成的英文 title（如 "Run Id"）翻译为中文
_FIELD_TITLES_ZH: dict[str, str] = {
    "type": "类型",
    "client": "客户端标识",
    "id": "会话 ID",
    "sessions": "会话摘要列表",
    "run_count": "运行次数",
    "created_at": "创建时间",
    "updated_at": "更新时间",
    "server_version": "服务端版本",
    "uptime_ms": "运行时长（毫秒）",
    "received_at": "接收时间",
    "goal": "目标",
    "run_id": "运行 ID",
    "topics": "订阅主题",
    "scope": "作用域",
    "replay_from_run": "回放来源运行 ID",
    "subscription_id": "订阅 ID",
    "replayed_count": "回放事件数",
    "mode": "会话模式",
    "title": "标题",
    "session_id": "会话 ID",
    "status": "状态",
    "content": "内容",
    "messages": "消息列表",
    "kind": "信封类型",
    "event": "事件对象",
    "listen_addr": "监听地址",
    "version": "版本",
    "ts": "时间戳",
    "reason": "原因说明",
    "steps": "总步数",
    "step": "步号",
    "tool_use_id": "工具调用 ID",
    "tool_name": "工具名称",
    "params": "参数",
    "elapsed_ms": "耗时（毫秒）",
    "output": "输出内容",
    "error_class": "错误类别",
    "error_message": "错误信息",
    "attempt": "尝试次数",
    "model": "模型",
    "strategy": "选择策略",
    "token": "令牌",
    "input_tokens": "输入令牌数",
    "output_tokens": "输出令牌数",
    "cache_read_input_tokens": "缓存读取输入令牌数",
    "cache_creation_input_tokens": "缓存创建输入令牌数",
    "context_pct": "上下文占用百分比",
    "level": "级别",
    "source": "来源",
    "message": "消息",
    "last_run_id": "最近一次运行 ID",
    "decision": "决策结果",
    "tier": "命中决策层级",
    "matched_rule": "命中规则",
    "preview_text": "预览文本",
    "safe": "是否安全",
    "skills": "可用 Skill 列表",
    "name": "名称",
    "description": "描述",
    "run_ids": "运行 ID 列表",
    "events": "事件列表",
    "active_run_id": "运行中的 run ID（空闲为空）",
    "cancelled": "是否已取消活跃 run",
    "expires_at": "审批截止时间（UTC ISO 8601；空表示不超时）",
    "timeout_s": "审批超时秒数（0 表示不超时）",
    "forced": "是否命中强制审批屏障",
    "decision_reason": "审批原因",
    "param_preview": "参数预览",
}


# 从 pydantic 模型生成一个带字段表（类型/必填/说明）和可选示例的 Markdown 小节（中文版）。
# 字段表已包含 const / 枚举 / 默认值信息，不再输出重复的 JSON Schema 块，以精简文档。
def _model_section(name: str, model: type, example: dict | None = None) -> str:  # type: ignore[type-arg]
    schema = model.model_json_schema()  # type: ignore[attr-defined]
    props = schema.get("properties", {})
    required: set[str] = set(schema.get("required", []))

    table = ""
    if props:
        table = "\n| 字段 | 类型 | 必填 | 说明 |\n|---|---|---|---|\n"
        for field_name, field_info in props.items():
            if isinstance(field_info, dict):
                if "const" in field_info:
                    ftype = f"`{field_info['const']}`"
                else:
                    raw_type = field_info.get("type", "object")
                    if "anyOf" in field_info:
                        raw_type = " | ".join(
                            t.get("type", "?") for t in field_info["anyOf"]
                        )
                    ftype = f"`{raw_type}`"
                extra: list[str] = []
                enum = field_info.get("enum")
                if enum:
                    extra.append("枚举: " + " / ".join(str(e) for e in enum))
                default = field_info.get("default")
                if "const" not in field_info and default is not None:
                    extra.append(
                        "默认: " + json.dumps(default, ensure_ascii=False)
                    )
                if extra:
                    ftype += "（" + "；".join(extra) + "）"
                desc = _FIELD_TITLES_ZH.get(
                    field_name, field_info.get("title", "")
                )
            else:
                ftype = "`?`"
                desc = ""
            req = "是" if field_name in required else "否"
            table += f"| `{field_name}` | {ftype} | {req} | {desc} |\n"

    example_block = ""
    if example:
        example_block = f"\n**示例：**\n\n```json\n{json.dumps(example, indent=2, ensure_ascii=False)}\n```\n"

    return f"### {name}\n{table}{example_block}"


# 生成完整的 WIRE_PROTOCOL.md 文档字符串
def generate() -> str:
    run_id = "20260516-100000-abc123"
    ts = "2026-05-16T10:00:00.001Z"

    ping_req_example = {
        "jsonrpc": "2.0",
        "id": "u-1",
        "method": "core.ping",
        "params": {"client": "cli/0.0.1"},
    }
    hello_req_example = {
        "jsonrpc": "2.0",
        "id": "u-0",
        "method": "core.hello",
        "params": {"token": "<来自 ~/.desk/run/daemon.json>", "client": "tui/0.0.1"},
        "seq": 1,
        "ts": 1786782000,
    }
    hello_resp_example = {
        "jsonrpc": "2.0",
        "id": "u-0",
        "result": {
            "protocol_version": 1,
            "server_version": "0.0.1",
            "client_id": "3f2a9c1e8b7d4a6f",
        },
    }
    pong_resp_example = {
        "jsonrpc": "2.0",
        "id": "u-1",
        "result": {
            "server_version": "0.0.1",
            "uptime_ms": 12,
            "received_at": ts,
        },
    }
    agent_run_req_example = {
        "jsonrpc": "2.0",
        "id": "u-2",
        "method": "agent.run",
        "params": {"goal": "总结 README.md 的主要章节"},
    }
    agent_run_resp_example = {
        "jsonrpc": "2.0",
        "id": "u-2",
        "result": {"run_id": run_id},
    }
    subscribe_req_example = {
        "jsonrpc": "2.0",
        "id": "u-3",
        "method": "event.subscribe",
        "params": {
            "topics": ["run.*", "step.*", "tool.*", "llm.token"],
            "scope": "global",
            "replay_from_run": None,
        },
    }
    subscribe_resp_example = {
        "jsonrpc": "2.0",
        "id": "u-3",
        "result": {"subscription_id": "sub-abc123", "replayed_count": 0},
    }
    session_id = "sess-abc123def456"
    session_create_req_example = {
        "jsonrpc": "2.0",
        "id": "u-4",
        "method": "session.create",
        "params": {"mode": "chat", "title": ""},
    }
    session_create_resp_example = {
        "jsonrpc": "2.0",
        "id": "u-4",
        "result": {"session_id": session_id, "status": "active"},
    }
    session_send_req_example = {
        "jsonrpc": "2.0",
        "id": "u-5",
        "method": "session.send_message",
        "params": {"session_id": session_id, "content": "总结 README.md"},
    }
    session_send_resp_example = {
        "jsonrpc": "2.0",
        "id": "u-5",
        "result": {"run_id": run_id},
    }
    session_cancel_req_example = {
        "jsonrpc": "2.0",
        "id": "u-6",
        "method": "session.cancel",
        "params": {"session_id": session_id},
    }
    session_cancel_resp_example = {
        "jsonrpc": "2.0",
        "id": "u-6",
        "result": {"cancelled": True, "run_id": run_id},
    }
    event_push_example = {
        "kind": "event",
        "event": {
            "type": "step.started",
            "run_id": run_id,
            "step": 1,
            "ts": ts,
        },
    }
    permission_preview_req_example = {
        "jsonrpc": "2.0",
        "id": "u-8",
        "method": "permission.preview",
        "params": {
            "tool_use_id": "toolu_01",
            "tool_name": "bash",
            "params": {"command": "rm -rf build/", "timeout": 30},
            "session_id": session_id,
        },
    }
    permission_preview_resp_example = {
        "jsonrpc": "2.0",
        "id": "u-8",
        "result": {
            "ok": True,
            "tool_use_id": "toolu_01",
            "decision": "ask",
            "tier": "tier2_outside_cwd",
            "matched_rule": "outside-cwd heuristic",
            "reason": "bash 命令疑似操作工作目录之外路径，强制询问，不可被缓存绕过",
            "preview_text": "命令（不执行，仅静态预览）:...",
            "safe": True,
        },
    }
    permission_respond_req_example = {
        "jsonrpc": "2.0",
        "id": "u-7",
        "method": "permission.respond",
        "params": {"tool_use_id": "toolu_01", "decision": "allow_once"},
    }
    permission_respond_resp_example = {
        "jsonrpc": "2.0",
        "id": "u-7",
        "result": {"ok": True},
    }

    sections = [
        "# 通信协议（Wire Protocol）\n\n",
        "> DeskAgent 个人桌面管家 · 由 `scripts/gen_protocol_doc.py` 自动生成。**请勿手动编辑。**\n\n",
        "## 传输层（Transport）\n\n",
        "- TCP 回环地址 `127.0.0.1:9986`（可通过 `DESK_HOST` / `DESK_PORT` 覆盖）\n",
        "- **传输安全**：默认启用 TLS（自签证书 + 证书固定，见 docs/FEATURES.md）\n",
        "- 每条消息为一行以 `\\n` 结尾的 JSON（NDJSON）\n",
        "- 每条请求携带 `seq`（每连接单调递增，防重放）与 `ts`（epoch 秒时间戳，防过期重放）\n",
        "- 连接后必须先 `core.hello` 提交令牌完成认证，未认证连接只能调用 `core.hello`\n",
        "- 命令使用 JSON-RPC 2.0（客户端 → 服务端）；事件使用 `kind=event` 信封（服务端 → 客户端）\n\n",
        "## 命令（Commands）\n\n",
        "所有命令均以 JSON-RPC 2.0 请求发送，通过 `params` 内的 `type` 字段进行路由。\n\n",
        _model_section("HelloCommand", HelloCommand, hello_req_example),
        "\n",
        _model_section("HelloResult", HelloResult, hello_resp_example),
        "\n",
        _model_section("PingCommand", PingCommand, ping_req_example),
        "\n",
        _model_section("PongResult", PongResult, pong_resp_example),
        "\n",
        _model_section("AgentRunCommand", AgentRunCommand, agent_run_req_example),
        "\n",
        _model_section("AgentRunResult", AgentRunResult, agent_run_resp_example),
        "\n",
        _model_section("EventSubscribeCommand", EventSubscribeCommand, subscribe_req_example),
        "\n",
        _model_section("EventSubscribeResult", EventSubscribeResult, subscribe_resp_example),
        "\n",
        _model_section("SessionCreateCommand", SessionCreateCommand, session_create_req_example),
        "\n",
        _model_section("SessionCreateResult", SessionCreateResult, session_create_resp_example),
        "\n",
        _model_section("SessionSendMessageCommand", SessionSendMessageCommand, session_send_req_example),
        "\n",
        _model_section("SessionSendMessageResult", SessionSendMessageResult, session_send_resp_example),
        "\n",
        _model_section("SessionCancelCommand", SessionCancelCommand, session_cancel_req_example),
        "\n",
        _model_section("SessionCancelResult", SessionCancelResult, session_cancel_resp_example),
        "\n",
        _model_section("SessionGetHistoryCommand", SessionGetHistoryCommand),
        "\n",
        _model_section("SessionGetHistoryResult", SessionGetHistoryResult),
        "\n",
        _model_section("SessionTimelineCommand", SessionTimelineCommand),
        "\n",
        _model_section("SessionTimelineResult", SessionTimelineResult),
        "\n",
        _model_section("SessionCloseCommand", SessionCloseCommand),
        "\n",
        _model_section("SessionCloseResult", SessionCloseResult),
        "\n",
        _model_section("SessionListCommand", SessionListCommand),
        "\n",
        _model_section("SessionListResult", SessionListResult),
        "\n",
        _model_section("SessionSummary", SessionSummary),
        "\n",
        _model_section("SkillListCommand", SkillListCommand),
        "\n",
        _model_section("SkillListResult", SkillListResult),
        "\n",
        _model_section("SkillSummary", SkillSummary),
        "\n",
        _model_section("PermissionRespondCommand", PermissionRespondCommand,
            permission_respond_req_example),
        "\n",
        _model_section("PermissionRespondResult", PermissionRespondResult,
            permission_respond_resp_example),
        "\n",
        _model_section("PermissionPreviewCommand", PermissionPreviewCommand,
            permission_preview_req_example),
        "\n",
        _model_section("PermissionPreviewResult", PermissionPreviewResult,
            permission_preview_resp_example),
        "\n## 服务端推送（Server Push）\n\n",
        "守护进程通过同一 TCP 连接向已订阅的客户端推送事件。\n\n",
        _model_section("EventPushEnvelope", EventPushEnvelope, event_push_example),
        "\n## IPC 事件（IPC Events）\n\n",
        "通过 IPC 套接字发送的事件（守护进程 → 客户端）。\n\n",
        _model_section("CoreStartedEvent", CoreStartedEvent),
        "\n## 运行事件（Run Events）\n\n",
        "写入 `runs/<run_id>/events.jsonl` 并通过 IPC 转发给已订阅客户端的事件。\n\n",
        _model_section("RunStartedEvent", RunStartedEvent,
            {"type": "run.started", "run_id": run_id, "goal": "总结 README.md",
             "session_id": session_id, "ts": ts}),
        "\n",
        _model_section("RunFinishedEvent", RunFinishedEvent, {
            "type": "run.finished", "run_id": run_id,
            "status": "success", "reason": None, "steps": 2, "ts": ts}),
        "\n",
        _model_section("StepStartedEvent", StepStartedEvent,
            {"type": "step.started", "run_id": run_id, "step": 1, "ts": ts}),
        "\n",
        _model_section("StepFinishedEvent", StepFinishedEvent,
            {"type": "step.finished", "run_id": run_id, "step": 1, "ts": ts}),
        "\n",
        _model_section("ToolCallStartedEvent", ToolCallStartedEvent,
            {"type": "tool.call_started", "run_id": run_id, "tool_use_id": "toolu_01",
             "tool_name": "read_file", "params": {"path": "README.md"}, "ts": ts}),
        "\n",
        _model_section("ToolCallFinishedEvent", ToolCallFinishedEvent,
            {"type": "tool.call_finished", "run_id": run_id, "tool_use_id": "toolu_01",
             "tool_name": "read_file", "elapsed_ms": 3, "ts": ts}),
        "\n",
        _model_section("ToolCallFailedEvent", ToolCallFailedEvent,
            {"type": "tool.call_failed", "run_id": run_id, "tool_use_id": "toolu_02",
             "tool_name": "read_file", "error_class": "runtime_error",
             "error_message": "file not found", "elapsed_ms": 1, "attempt": 1, "ts": ts}),
        "\n",
        _model_section("LlmModelSelectedEvent", LlmModelSelectedEvent,
            {"type": "llm.model_selected", "run_id": run_id,
             "model": "claude-sonnet-4-6", "strategy": "static", "ts": ts}),
        "\n",
        _model_section("LlmTokenEvent", LlmTokenEvent,
            {"type": "llm.token", "run_id": run_id, "token": "The ", "ts": ts}),
        "\n",
        _model_section("LlmUsageEvent", LlmUsageEvent,
            {"type": "llm.usage", "run_id": run_id, "input_tokens": 512, "output_tokens": 48,
             "cache_read_input_tokens": 490, "cache_creation_input_tokens": 0, "ts": ts}),
        "\n",
        _model_section("LogLineEvent", LogLineEvent,
            {"type": "log.line", "run_id": run_id, "level": "INFO",
             "source": "desk_agent.core.engine.loop", "message": "step 1 started", "ts": ts}),
        "\n## 会话事件（Session Events）\n\n",
        _model_section("SessionCreatedEvent", SessionCreatedEvent,
            {"type": "session.created", "session_id": session_id, "mode": "chat", "ts": ts}),
        "\n",
        _model_section("SessionMessageReceivedEvent", SessionMessageReceivedEvent,
            {"type": "session.message_received", "session_id": session_id,
             "content": "总结 README.md", "ts": ts}),
        "\n",
        _model_section("SessionWaitingForInputEvent", SessionWaitingForInputEvent,
            {"type": "session.waiting_for_input", "session_id": session_id,
             "last_run_id": run_id, "ts": ts}),
        "\n",
        _model_section("SessionResumedEvent", SessionResumedEvent,
            {"type": "session.resumed", "session_id": session_id, "ts": ts}),
        "\n",
        _model_section("SessionClosedEvent", SessionClosedEvent,
            {"type": "session.closed", "session_id": session_id, "ts": ts}),
        "\n## 权限事件（Permission Events）\n\n",
        _model_section("PermissionRequestedEvent", PermissionRequestedEvent, {
            "type": "permission.requested",
            "run_id": run_id,
            "tool_use_id": "toolu_01",
            "tool_name": "bash",
            "params": {"command": "echo hi"},
            "param_preview": "command='echo hi'",
            "session_id": session_id,
            "ts": ts,
            "tier": "tier4_default",
            "forced": False,
            "decision_reason": "工具未登记策略，按默认 ask 处理",
            "expires_at": "2026-05-16T10:01:00.001+00:00",
            "timeout_s": 60.0,
        }),
        "\n",
        _model_section("PermissionGrantedEvent", PermissionGrantedEvent, {
            "type": "permission.granted",
            "run_id": run_id,
            "tool_use_id": "toolu_01",
            "decision": "allow_once",
            "session_id": session_id,
            "ts": ts,
        }),
        "\n",
        _model_section("PermissionDeniedEvent", PermissionDeniedEvent, {
            "type": "permission.denied",
            "run_id": run_id,
            "tool_use_id": "toolu_01",
            "decision": "timeout",
            "session_id": session_id,
            "ts": ts,
        }),
        "\n## 错误码（Error Codes）\n\n",
        "| 代码 | 名称 | 含义 |\n",
        "|------|------|------|\n",
        "| -32700 | 解析错误 | 收到的 JSON 无效 |\n",
        "| -32600 | 无效请求 | 缺少 JSON-RPC 必填字段 |\n",
        "| -32601 | 方法不存在 | 未知的方法 |\n",
        "| -32602 | 参数无效 | 参数校验失败 |\n",
        "| -32603 | 内部错误 | 处理器抛出未处理异常 |\n",
        "| -32000 | 应用错误 | 例如已有另一个运行正在进行中 |\n",
        "| -32001 | 未认证 | 未认证连接或令牌错误 |\n",
        "| -32002 | 无权操作 session | 未持有该 session |\n",
        "| -32003 | 超出速率限制 | 触发速率限制 |\n",
        "| -32004 | 令牌失效 | daemon 重启后旧连接 |\n",
        "| -32005 | 报文过期/重放 | seq 重复或时间戳超出窗口 |\n",
    ]
    return "".join(sections)


# 解析命令行参数，写出或校验 WIRE_PROTOCOL.md
def main() -> None:
    parser = argparse.ArgumentParser(description="生成中文版 WIRE_PROTOCOL.md")
    parser.add_argument("--check", action="store_true", help="校验文件与生成的输出是否一致")
    parser.add_argument("--output", default=str(_OUTPUT_PATH))
    args = parser.parse_args()

    content = generate()

    if args.check:
        output_path = Path(args.output)
        if not output_path.exists():
            print(
                f"错误：未找到 {output_path} —— 请先运行："
                "uv run python scripts/gen_protocol_doc.py",
                file=sys.stderr,
            )
            sys.exit(1)
        if output_path.read_text(encoding="utf-8") != content:
            print(
                f"错误：{output_path} 与代码不同步 —— 请运行："
                "uv run python scripts/gen_protocol_doc.py",
                file=sys.stderr,
            )
            sys.exit(1)
        print(f"OK：{output_path} 已是最新。")
    else:
        output_path = Path(args.output)
        output_path.write_text(content, encoding="utf-8")
        print(f"已生成 {output_path}")


if __name__ == "__main__":
    main()
