"""与 Textual 无关的 TUI 文本格式化。

这里只做「数据 → 展示文本」的纯转换，不持有控件、连接或会话状态，
便于事件渲染层和控件层复用，也便于单独测试。
"""

from __future__ import annotations

import json
import math
import time
from datetime import UTC, datetime
from typing import Any

COUNTDOWN_WARN_S = 10.0


def preview(text: str, limit: int) -> str:
    return text[:limit] + "…" if len(text) > limit else text


def params_str(params: dict[str, Any]) -> str:
    return json.dumps(params, ensure_ascii=False, indent=2)


def parse_expires_at(value: str) -> float | None:
    """将服务端 UTC ISO 8601 截止时间转为 Unix 时间戳；非法值返回 None。"""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


def resolve_deadline(expires_at: str, timeout_s: float) -> float | None:
    """优先用服务端绝对截止时间；缺失时用 timeout_s 兜底（0 表示不超时）。"""
    deadline = parse_expires_at(expires_at)
    if deadline is None and timeout_s > 0 and math.isfinite(timeout_s):
        deadline = time.time() + timeout_s
    return deadline


def countdown_markup(deadline: float | None, now: float | None = None) -> str:
    """生成 Rich markup 倒计时；无截止时间为空串，临近超时使用警告色。"""
    if deadline is None:
        return ""
    remaining = deadline - (time.time() if now is None else now)
    if remaining <= 0:
        return "[bold yellow]⏱ 审批已超时，等待服务端判定…[/bold yellow]"
    seconds = math.ceil(remaining)
    if seconds <= COUNTDOWN_WARN_S:
        return f"[bold yellow]⏱ 审批超时倒计时 {seconds}s[/bold yellow]"
    return f"[dim]⏱ 审批超时倒计时 {seconds}s[/dim]"


_SUMMARY_KEYS: dict[str, tuple[str, ...]] = {
    "read_file": ("path",),
    "write_file": ("path",),
    "list_dir": ("path", "max_depth"),
    "bash": ("command",),
    "note_save": ("content",),
}


def param_summary(tool_name: str, params: dict[str, Any], max_len: int = 72) -> str:
    """提取最适合放在工具调用摘要中的参数。"""
    keys = _SUMMARY_KEYS.get(tool_name, ())
    parts = [f"{key}={params[key]!r}" for key in keys if key in params]
    if not parts:
        parts = [f"{key}={value!r}" for key, value in list(params.items())[:2]]
    return preview(", ".join(parts), max_len)


def context_bar(pct: float) -> str:
    """生成 context 占用率的彩色进度条（Rich markup）。"""
    filled = int(pct * 20)
    bar = "█" * filled + "░" * (20 - filled)
    label = f"ctx:{pct * 100:.1f}%"
    if pct >= 0.85:
        color = "bold red"
    elif pct >= 0.70:
        color = "yellow"
    else:
        color = "dim"
    return f"[{color}]{label} {bar}[/{color}]"


_STATE_COLORS = {
    "ready": "green",
    "running": "yellow",
    "cancelling": "yellow",
    "disconnected": "red",
    "connecting": "dim",
}


def header_markup(host: str, port: int, session_id: str | None, state: str) -> str:
    """按连接与会话状态拼装顶部标题。"""
    session = f"  [dim]{session_id}[/dim]" if session_id else ""
    color = _STATE_COLORS.get(state, "dim")
    return (
        f"[bold]DeskAgent[/bold]  [dim]{host}:{port}[/dim]"
        f"{session}  [{color}]{state}[/{color}]"
    )
