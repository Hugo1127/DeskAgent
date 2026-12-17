from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from datetime import UTC, datetime
from typing import Any

from rich.markdown import Markdown
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.message import Message
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import Label, Static, TextArea

from desk_agent.core.config import DeskConfig
from desk_agent.core.skills.loader import SkillLoader
from desk_agent.core.transport.helpers import connect_authenticated
from desk_agent.core.transport.socket_client import IpcError, SocketClient

log = logging.getLogger(__name__)


def _preview(s: str, n: int) -> str:
    return s[:n] + "…" if len(s) > n else s


def _params_str(params: dict[str, Any]) -> str:
    return json.dumps(params, ensure_ascii=False, indent=2)


_COUNTDOWN_WARN_S = 10.0
_COUNTDOWN_INTERVAL_S = 1.0
# session.cancel 返回 cancelled=false 但 run 仍在进行时（极快取消 / run 尚未注册）重试
_CANCEL_RETRY_ATTEMPTS = 2
_CANCEL_RETRY_DELAY_S = 0.15


# 将服务端下发的 UTC ISO 8601 截止时间解析为 Unix 时间戳；空值 / 非法值返回 None
def _parse_expires_at(value: str) -> float | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


# 优先使用服务端绝对截止时间；缺失时用 timeout_s 从收到时刻兜底（0 表示不超时）
def _resolve_deadline(expires_at: str, timeout_s: float) -> float | None:
    deadline = _parse_expires_at(expires_at)
    if deadline is None and timeout_s > 0 and math.isfinite(timeout_s):
        deadline = time.time() + timeout_s
    return deadline


# 生成审批倒计时文本（Rich markup）；无截止时间返回空串，<=10s 用警告色
def _countdown_markup(deadline: float | None, now: float | None = None) -> str:
    if deadline is None:
        return ""
    remaining = deadline - (time.time() if now is None else now)
    if remaining <= 0:
        return "[bold yellow]⏱ 审批已超时，等待服务端判定…[/bold yellow]"
    seconds = math.ceil(remaining)
    if seconds <= _COUNTDOWN_WARN_S:
        return f"[bold yellow]⏱ 审批超时倒计时 {seconds}s[/bold yellow]"
    return f"[dim]⏱ 审批超时倒计时 {seconds}s[/dim]"


# 从工具参数中提取最适合摘要展示的关键字段
def _param_summary(tool_name: str, params: dict[str, Any], max_len: int = 72) -> str:
    keys_by_tool = {
        "read_file": ("path",),
        "write_file": ("path",),
        "list_dir": ("path", "max_depth"),
        "bash": ("command",),
        "note_save": ("content",),
    }
    keys = keys_by_tool.get(tool_name, ())
    parts = [f"{key}={params[key]!r}" for key in keys if key in params]
    if not parts:
        parts = [f"{key}={value!r}" for key, value in list(params.items())[:2]]
    return _preview(", ".join(parts), max_len)


class LLMStreamBlock(Static):
    """在同一个 Static widget 中累积 LLM 流式 token。"""

    DEFAULT_CSS = "LLMStreamBlock { padding: 0 2; color: $text; }"

    # 初始化为空文本块
    def __init__(self) -> None:
        super().__init__("")
        self._text = ""
        self._finalized = False

    # 追加一个 token 并刷新显示
    def append_token(self, token: str) -> None:
        if self._finalized:
            return
        self._text += token
        self.update(self._text)

    # 将累积文本渲染为 Markdown，供流式块结束后显示
    def finalize_markdown(self) -> None:
        if self._finalized:
            return
        self._finalized = True
        if self._text.strip():
            self.update(Markdown(self._text, code_theme="monokai"))


class ToolCallBlock(Widget):
    """可折叠的工具调用块：折叠时显示摘要，点击后展开完整 params 和 output。"""

    DEFAULT_CSS = """
    ToolCallBlock { height: auto; padding: 0 2; color: $text-muted; }
    ToolCallBlock > .summary { color: $text-muted; }
    ToolCallBlock > .detail { display: none; padding: 0 2 0 4; color: $text-muted; }
    ToolCallBlock.expanded > .detail { display: block; }
    """

    # 初始化工具调用信息
    def __init__(self, tool_name: str, params: dict[str, Any]) -> None:
        super().__init__()
        self._tool_name = tool_name
        self._params = params
        self._params_full = _params_str(params)
        self._output = ""
        self._elapsed_ms = 0
        self._is_error = False
        self._cancelled = False
        self._finished = False

    def compose(self) -> ComposeResult:
        yield Static(self._summary(), classes="summary")
        yield Static("", classes="detail")

    # 生成摘要行文本
    def _summary(self) -> str:
        if self._tool_name == "note_save" and self._finished and not self._is_error:
            return f"  [green]remembered[/green]  [dim]{self._elapsed_ms}ms[/dim]"

        params_pre = _param_summary(self._tool_name, self._params)
        line = f"  [dim]tool[/dim] [bold]{self._tool_name}[/bold]"
        if params_pre:
            line += f"  [dim]{params_pre}[/dim]"
        if self._finished:
            if self._cancelled:
                color, status = "yellow", "cancelled"
            else:
                color = "red" if self._is_error else "green"
                status = "failed" if self._is_error else "done"
            hint = "  [dim](click to expand)[/dim]" if self._output else ""
            line += f"  [{color}]{status}[/{color}]  [dim]{self._elapsed_ms}ms[/dim]{hint}"
        return line

    # 工具调用完成时更新结果并刷新摘要（widget 未挂载时跳过 DOM 更新）
    def set_result(
        self,
        output: str,
        elapsed_ms: int,
        *,
        is_error: bool = False,
        cancelled: bool = False,
    ) -> None:
        self._output = output
        self._elapsed_ms = elapsed_ms
        self._is_error = is_error
        self._cancelled = cancelled
        self._finished = True
        if self.children:
            self.query_one(".summary", Static).update(self._summary())

    # 点击时切换展开/折叠状态
    def on_click(self) -> None:
        if not self._finished:
            return
        if "expanded" in self.classes:
            self.remove_class("expanded")
        else:
            detail = self.query_one(".detail", Static)
            detail.update(
                f"[dim]params[/dim]\n{self._params_full}\n\n"
                f"[dim]output[/dim]\n{self._output}\n\n"
                f"[dim]elapsed:[/dim] {self._elapsed_ms}ms"
            )
            self.add_class("expanded")


class PermissionChoice(Static):
    """单个审批选项：支持鼠标点击，也支持键盘高亮选择（TUI 版的「按钮」）。"""

    class Chosen(Message):
        # 初始化消息，携带被点击的选项
        def __init__(self, choice: PermissionChoice) -> None:
            self.choice = choice
            super().__init__()

    # 初始化选项，记录决策字符串、展示文案与快捷键提示
    def __init__(self, decision: str, label: str, key_hint: str) -> None:
        self.decision = decision
        self._label = label
        self._key_hint = key_hint
        self._highlighted = False
        super().__init__("", classes="perm-choice")

    def on_mount(self) -> None:
        self._refresh()

    # 设置高亮状态（键盘光标所在行）
    def set_highlighted(self, highlighted: bool) -> None:
        if highlighted == self._highlighted:
            return
        self._highlighted = highlighted
        self._refresh()

    # 重新渲染选项文本
    def _refresh(self) -> None:
        if self._highlighted:
            self.update(
                f"[bold cyan]❯ {self._label}[/bold cyan]"
                f"  [dim]{self._key_hint}[/dim]"
            )
        else:
            self.update(f"  {self._label}  [dim]{self._key_hint}[/dim]")

    # 鼠标点击：发布 Chosen 消息，由 PermissionSelect 统一处理
    def on_click(self) -> None:
        self.post_message(self.Chosen(self))


class PermissionSelect(Vertical):
    """内联权限选择控件：挂载在日志流中，键盘焦点无需 ModalScreen。

    每个选项都是独立的可点击 widget，因此 TUI 里也能像 Web 一样「点按钮审批」；
    键盘操作（↑↓ / Enter / 数字或字母快捷键 / p 预览）保持不变。
    """

    can_focus = True

    DEFAULT_CSS = """
    PermissionSelect {
        height: auto;
        padding: 0 2;
        margin-bottom: 1;
    }
    PermissionSelect .perm-header {
        color: $error;
        text-style: bold;
    }
    PermissionSelect .perm-choice {
        height: auto;
        padding: 0 1;
    }
    PermissionSelect .perm-choice:hover {
        background: $boost;
    }
    PermissionSelect .perm-hint {
        color: $text-muted;
    }
    PermissionSelect .perm-countdown {
        padding: 0 1;
    }
    """

    _CHOICES: tuple[tuple[str, str, str], ...] = (
        ("allow_once",         "Allow once",          "y / 1"),
        ("session_allow",      "Allow for session",   "a / 2"),
        ("always_allow_global","Allow globally",      "A / 3"),
        ("deny_once",          "Deny",                "n / 4"),
        ("session_deny",       "Deny for session",    "d / 5"),
        ("always_deny_global", "Deny globally",       "D / 6"),
    )
    # 安全屏障命中时只允许单次决策（记忆型决策不写缓存，展示出来只会误导）
    _FORCED_CHOICES: tuple[tuple[str, str, str], ...] = (
        ("allow_once", "Allow once", "y / 1"),
        ("deny_once",  "Deny",       "n / 4"),
    )
    _KEY_MAP: dict[str, str] = {
        "y": "allow_once",          "1": "allow_once",
        "a": "session_allow",       "2": "session_allow",
        "A": "always_allow_global", "3": "always_allow_global",
        "n": "deny_once",           "4": "deny_once",
        "d": "session_deny",        "5": "session_deny",
        "D": "always_deny_global",  "6": "always_deny_global",
    }

    # 用户作出权限决策时发布，携带工具 ID 和决策字符串
    class Decided(Message):
        # 初始化决策消息，存储控件引用、工具 ID 和决策
        def __init__(self, widget: PermissionSelect, tool_use_id: str, decision: str) -> None:
            self.widget = widget
            self.tool_use_id = tool_use_id
            self.decision = decision
            super().__init__()

    # 用户请求 dry-run 预览时发布，携带工具 ID
    class PreviewRequested(Message):
        # 初始化预览请求消息，存储控件引用和工具 ID
        def __init__(self, widget: PermissionSelect, tool_use_id: str) -> None:
            self.widget = widget
            self.tool_use_id = tool_use_id
            super().__init__()

    # 初始化控件，存储工具 ID（用于 IPC 回复）与命中层级（用于安全屏障提示）
    def __init__(
        self,
        tool_use_id: str,
        *,
        tier: str = "",
        decision_reason: str = "",
        forced: bool = False,
        expires_at: str = "",
        timeout_s: float = 0.0,
    ) -> None:
        super().__init__()
        self._tool_use_id = tool_use_id
        self._tier = tier
        self._decision_reason = decision_reason
        self._forced = forced or tier in ("tier1_deny_pattern", "tier2_outside_cwd")
        self._choices = self._FORCED_CHOICES if self._forced else self._CHOICES
        self._cursor = 0
        self._decided = False
        # 审批截止时间：优先 expires_at；旧后端缺该字段时用 timeout_s 从收到时刻兜底
        self._deadline = _resolve_deadline(expires_at, timeout_s)
        self._timer: Timer | None = None

    # 组装标题（可选）、可点击的选项行与底部快捷键提示
    def compose(self) -> ComposeResult:
        if self._forced:
            yield Static(
                "⚠ 安全屏障：本次仅支持单次允许 / 拒绝，不会写入缓存",
                classes="perm-header",
            )
        # 仅在服务端配置了审批超时（或旧后端可回退到默认 timeout_s）时展示倒计时
        if self._deadline is not None:
            yield Static(self._countdown_text(), classes="perm-countdown")
        for decision, label, key_hint in self._choices:
            yield PermissionChoice(decision, label, key_hint)
        yield Static(self._hint_text(), classes="perm-hint")

    def on_mount(self) -> None:
        self._sync_highlight()
        self.focus()
        self._start_countdown()
        log.debug(
            "PermissionSelect.on_mount  can_focus=%s  focused_after=%r  forced=%s",
            self.can_focus,
            self.app.focused,
            self._forced,
        )
        self.app.call_after_refresh(self._log_deferred_focus)

    def on_unmount(self) -> None:
        self._stop_countdown()

    # 生成倒计时文本（Rich markup）；无超时配置时返回空串
    def _countdown_text(self, now: float | None = None) -> str:
        return _countdown_markup(self._deadline, now)

    # 启动每秒刷新的倒计时；无截止时间或已决定时不启动
    def _start_countdown(self) -> None:
        if self._deadline is None or self._decided:
            return
        self._refresh_countdown()
        if time.time() < self._deadline:
            self._timer = self.set_interval(_COUNTDOWN_INTERVAL_S, self._refresh_countdown)

    # 刷新倒计时显示；到期后改为等待服务端判定并停止 timer
    def _refresh_countdown(self) -> None:
        if self._deadline is None:
            return
        try:
            countdown = self.query_one(".perm-countdown", Static)
        except NoMatches:
            return
        countdown.update(self._countdown_text())
        if time.time() >= self._deadline:
            self._stop_countdown()

    # 停止倒计时 timer（卸载、移除或已作出决策时调用）
    def _stop_countdown(self) -> None:
        timer = self._timer
        self._timer = None
        if timer is not None:
            timer.stop()

    # 底部快捷键提示；安全屏障下明确告知不能记住
    def _hint_text(self) -> str:
        if self._forced:
            return "↑↓ navigate   enter confirm   p preview   （安全屏障不可记住）"
        return (
            "↑↓ navigate   enter confirm   p preview"
            "   session=当前会话   global=跨会话"
        )

    # 将光标行同步到各选项控件的高亮状态
    def _sync_highlight(self) -> None:
        for index, choice in enumerate(self.query(PermissionChoice)):
            choice.set_highlighted(index == self._cursor)

    # 在下一帧记录焦点是否真正转移到本控件
    def _log_deferred_focus(self) -> None:
        log.debug(
            "PermissionSelect.deferred_focus  app.focused=%r  has_focus=%s  focusable=%s",
            self.app.focused,
            self.has_focus,
            self.focusable,
        )

    # 焦点到达时记录，用于确认 focus() 是否真正生效
    def on_focus(self, event: events.Focus) -> None:
        log.debug(
            "PermissionSelect.on_focus  has_focus=%s  app.focused=%r",
            self.has_focus, self.app.focused,
        )

    # 焦点离开时记录，用于追踪是否被其他控件抢走焦点
    def on_blur(self, event: events.Blur) -> None:
        log.debug("PermissionSelect.on_blur  app.focused=%r", self.app.focused)

    # 方向键导航；快捷键直接选择；enter 确认光标位置
    def on_key(self, event: events.Key) -> None:
        log.debug("PermissionSelect.on_key  key=%r  char=%r", event.key, event.character)
        key = event.key
        if key in ("p", "?"):
            event.stop()
            self._request_preview()
        elif key in ("up", "k"):
            event.stop()
            self._cursor = (self._cursor - 1) % len(self._choices)
            self._sync_highlight()
        elif key in ("down", "j"):
            event.stop()
            self._cursor = (self._cursor + 1) % len(self._choices)
            self._sync_highlight()
        elif key == "enter":
            event.stop()
            self._pick(self._choices[self._cursor][0])
        else:
            decision = self._KEY_MAP.get(key)
            if decision is not None:
                event.stop()
                if decision not in {choice[0] for choice in self._choices}:
                    self._notify_forced()
                    return
                self._pick(decision)

    # 鼠标点击某个选项后同步光标并提交决策
    def on_permission_choice_chosen(self, msg: PermissionChoice.Chosen) -> None:
        msg.stop()
        decision = msg.choice.decision
        for index, (choice_decision, _, _) in enumerate(self._choices):
            if choice_decision == decision:
                self._cursor = index
                break
        self._sync_highlight()
        self._pick(decision)

    # 安全屏障下用户按到 always 快捷键时，在提示行说明原因
    def _notify_forced(self) -> None:
        try:
            hint = self.query_one(".perm-hint", Static)
        except NoMatches:
            return
        hint.update("[yellow]安全屏障命中：仅支持 y/1（允许一次）或 n/4（拒绝一次）[/yellow]")

    # 发布决策消息，由宿主 App 负责 IPC 回复和控件清理
    def _pick(self, decision: str) -> None:
        if self._decided:
            return
        self._decided = True
        self._stop_countdown()
        log.debug("PermissionSelect._pick  decision=%s", decision)
        self.post_message(self.Decided(self, self._tool_use_id, decision))

    # 请求 dry-run 预览：由宿主 App 负责 IPC 请求与展示
    def _request_preview(self) -> None:
        log.debug("PermissionSelect._request_preview  tool_use_id=%s", self._tool_use_id)
        self.post_message(self.PreviewRequested(self, self._tool_use_id))


class PermissionBlock(Static):
    """日志里的权限审批摘要"""

    _LABEL_MAP: dict[str, str] = {
        "allow_once":          "allowed (once)",
        "session_allow":       "allowed for session",
        "always_allow_global": "allowed globally",
        "deny_once":           "denied",
        "session_deny":        "denied for session",
        "always_deny_global":  "denied globally",
        "timeout":             "⏱ timed out",
        "cancelled":           "⏹ cancelled",
        "disconnected":        "⚠ disconnected",
    }
    LABEL_MAP = _LABEL_MAP

    # 子类提交消息：用户作出权限决策时发布
    class Resolved(Message):
        def __init__(self, block: PermissionBlock, decision: str) -> None:
            self.block = block
            self.decision = decision
            super().__init__()

    # 初始化审批块，记录工具 ID、名称、参数预览与决策原因
    def __init__(
        self,
        tool_use_id: str,
        tool_name: str,
        param_preview: str,
        params: dict[str, Any] | None = None,
        decision_reason: str = "",
        expires_at: str = "",
        timeout_s: float = 0.0,
    ) -> None:
        self._tool_use_id = tool_use_id
        self._tool_name = tool_name
        self._param_preview = param_preview
        self._params = params or {}
        self._decision_reason = decision_reason
        self._resolved = False
        self._deadline = _resolve_deadline(expires_at, timeout_s)
        self._timer: Timer | None = None
        super().__init__(self._pending_text(), classes="log-line")

    def _pending_text(self) -> str:
        preview = f"  [dim]{self._param_preview}[/dim]" if self._param_preview else ""
        reason = (
            f"\n  [dim]{self._decision_reason}[/dim]"
            if self._decision_reason else ""
        )
        countdown = _countdown_markup(self._deadline)
        countdown_line = f"\n  {countdown}" if countdown else ""
        return (
            f"[bold red]? permission[/bold red]  [bold]{self._tool_name}[/bold]"
            f"{preview}{reason}{countdown_line}"
        )

    def on_mount(self) -> None:
        if self._resolved or self._deadline is None:
            return
        self.update(self._pending_text())
        if time.time() < self._deadline:
            self._timer = self.set_interval(_COUNTDOWN_INTERVAL_S, self._refresh_countdown)

    def on_unmount(self) -> None:
        self._stop_countdown()

    # 刷新待审批块内的倒计时；到期后停止 timer（文案保留等待服务端判定）
    def _refresh_countdown(self) -> None:
        if self._resolved or self._deadline is None:
            return
        self.update(self._pending_text())
        if time.time() >= self._deadline:
            self._stop_countdown()

    # 停止倒计时 timer（已决策 / 卸载时调用）
    def _stop_countdown(self) -> None:
        timer = self._timer
        self._timer = None
        if timer is not None:
            timer.stop()

    # 将块收缩为单行摘要并发布 Resolved 消息
    def _resolve(self, decision: str) -> None:
        if self._resolved:
            return
        self._resolved = True
        self._stop_countdown()
        allowed = decision in ("allow_once", "session_allow", "always_allow_global")
        if decision == "cancelled":
            icon = "[bold yellow]⏹[/bold yellow]"
        else:
            icon = "[bold green]✓[/bold green]" if allowed else "[bold red]✗[/bold red]"
        label = self._LABEL_MAP.get(decision, decision)
        preview = f"  [dim]{self._param_preview}[/dim]" if self._param_preview else ""
        self.update(
            f"{icon} permission  [bold]{self._tool_name}[/bold]{preview}  [dim]{label}[/dim]"
        )
        self.post_message(self.Resolved(self, decision))


class SlashCompleteWidget(Static):
    """斜杠命令自动补全弹出框：输入 / 时显示可用 skill 列表并支持键盘筛选与选择。"""

    can_focus = False

    DEFAULT_CSS = """
    SlashCompleteWidget {
        height: auto;
        padding: 0 1;
        margin: 0 2;
        background: $surface;
        border: round $surface-lighten-2;
    }
    """

    # 用户选中某条命令时发布
    class Selected(Message):
        # 初始化，携带被选中的 skill 名称
        def __init__(self, skill_name: str) -> None:
            self.skill_name = skill_name
            super().__init__()

    # 初始化，接收全量 (name, description) 列表
    def __init__(self, items: list[tuple[str, str]]) -> None:
        super().__init__("")
        self._all_items = items
        self._filtered: list[tuple[str, str]] = list(items)
        self._cursor = 0

    # 根据查询字符串筛选列表，重置光标并重新渲染
    def set_query(self, query: str) -> None:
        q = query.lower()
        self._filtered = [(n, d) for n, d in self._all_items if not q or q in n.lower()]
        self._cursor = min(self._cursor, max(0, len(self._filtered) - 1))
        if self.is_attached:
            self._redraw()

    # 向上移动光标并重新渲染
    def move_up(self) -> None:
        if self._filtered:
            self._cursor = (self._cursor - 1) % len(self._filtered)
            self._redraw()

    # 向下移动光标并重新渲染
    def move_down(self) -> None:
        if self._filtered:
            self._cursor = (self._cursor + 1) % len(self._filtered)
            self._redraw()

    # 选中当前光标项并发布 Selected 消息
    def select_current(self) -> None:
        if self._filtered:
            self.post_message(self.Selected(self._filtered[self._cursor][0]))

    # 返回当前是否有可选项
    def has_selection(self) -> bool:
        return len(self._filtered) > 0

    def on_mount(self) -> None:
        self._redraw()

    # 渲染筛选后的命令列表，高亮当前光标项
    def _redraw(self) -> None:
        if not self._filtered:
            self.update("[dim]  no matching commands[/dim]")
            return
        lines: list[str] = []
        for i, (name, desc) in enumerate(self._filtered):
            desc_part = f"  [dim]{desc}[/dim]" if desc else ""
            if i == self._cursor:
                lines.append(f"  [bold cyan]❯ /{name}[/bold cyan]{desc_part}")
            else:
                lines.append(f"    [cyan]/{name}[/cyan]{desc_part}")
        lines.append("[dim]  ↑↓ navigate   tab/enter select   esc dismiss[/dim]")
        self.update("\n".join(lines))


class ChatTextArea(TextArea):
    """支持 Enter 提交、Cmd/Shift/Alt+Enter 换行的多行聊天输入框。"""

    DEFAULT_CSS = """
    ChatTextArea {
        height: auto;
        min-height: 3;
        max-height: 12;
        border: round $surface-lighten-2;
        background: $background;
        padding: 0 1;
        margin: 1 2;
        scrollbar-size-vertical: 1;
    }
    ChatTextArea:focus {
        border: round $accent;
        background: $background;
    }
    """

    # 子类自定义的提交消息，供宿主 App 监听
    class Submitted(Message):
        def __init__(self, area: ChatTextArea) -> None:
            self.text_area = area
            self.value = area.text
            super().__init__()

    # 输入内容以 / 开头且无空格时发布，query 为 / 之后的字符串（可为空串）；None 表示收起弹窗
    class SlashChanged(Message):
        def __init__(self, query: str | None) -> None:
            self.query = query
            super().__init__()

    # 文本变化时检测 / 前缀，通知宿主 App 更新自动补全弹窗
    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        text = self.text
        if text.startswith("/") and " " not in text:
            self.post_message(ChatTextArea.SlashChanged(query=text[1:]))
        else:
            self.post_message(ChatTextArea.SlashChanged(query=None))

    # Enter 提交；↑↓/Tab/Esc 路由到自动补全弹窗；Cmd/Shift/Alt+Enter 插入换行；其余键交回 TextArea
    async def _on_key(self, event: events.Key) -> None:
        key = event.key

        popup: SlashCompleteWidget | None = None
        try:
            popup = self.app.query_one(SlashCompleteWidget)
        except NoMatches:
            popup = None

        if key == "enter":
            event.stop()
            event.prevent_default()
            if popup is not None and popup.has_selection():
                popup.select_current()
                return
            if self.text.strip():
                self.post_message(self.Submitted(self))
            return
        if key in ("alt+enter", "shift+enter", "ctrl+j", "super+enter"):
            event.stop()
            event.prevent_default()
            if not self.read_only:
                self.insert("\n")
            return
        if popup is not None:
            if key == "up":
                event.stop()
                event.prevent_default()
                popup.move_up()
                return
            elif key == "down":
                event.stop()
                event.prevent_default()
                popup.move_down()
                return
            elif key == "tab":
                event.stop()
                event.prevent_default()
                popup.select_current()
                return
            elif key == "escape":
                event.stop()
                event.prevent_default()
                self.post_message(ChatTextArea.SlashChanged(query=None))
                return
        await super()._on_key(event)


class DeskTuiApp(App[None]):
    """DeskAgent TUI：终端滚屏风格，实时展示 agent 执行过程。"""

    TITLE = "DeskAgent"
    BINDINGS = [
        Binding("ctrl+q", "quit", "quit"),
        # 高优先级：焦点在 ChatTextArea / PermissionSelect 时也先由 App 拦截 Ctrl+C
        Binding("ctrl+c", "cancel_or_quit", "cancel / quit", priority=True),
    ]
    CSS = """
    Screen { background: $background; }
    #header {
        height: 1;
        background: $surface;
        color: $text;
        padding: 0 1;
    }
    #log-view {
        height: 1fr;
        scrollbar-size-vertical: 1;
        scrollbar-size-horizontal: 1;
    }
    #banner { padding: 1 2 0 2; }
    Static.user-turn { color: $text; padding: 1 2 0 2; }
    Static.run-header { color: $text-muted; padding: 1 2 0 2; }
    Static.step-divider { color: $text-muted; padding: 0 2; }
    Static.run-ok { color: green; padding: 0 2 1 2; }
    Static.run-err { color: red; padding: 0 2 1 2; }
    Static.run-stopped { color: yellow; padding: 0 2 1 2; }
    Static.usage { padding: 0 2; }
    Static.log-line { padding: 0 2; }
    """

    _BANNER = (
        "[bold cyan]______ _____ _____ _   __  ___  _____  _____ _   _ _____ [/bold cyan]\n"
        "[bold cyan]|  _  \\  ___/  ___| | / / / _ \\|  __ \\|  ___| \\ | |_   _|[/bold cyan]\n"
        "[bold cyan]| | | | |__ \\ `--.| |/ / / /_\\ \\ |  \\/| |__ |  \\| | | |  [/bold cyan]\n"
        "[bold cyan]| | | |  __| `--. \\    \\ |  _  | | __ |  __|| . ` | | |  [/bold cyan]\n"
        "[bold cyan]| |/ /| |___/\\__/ / |\\  \\| | | | |_\\ \\| |___| |\\  | | |  [/bold cyan]\n"
        "[bold cyan]|___/ \\____/\\____/\\_| \\_/\\_| |_/\\____/\\____/\\_| \\_/ \\_/  [/bold cyan]\n"  # noqa: E501
        "[bold cyan]                                                         [/bold cyan]\n"
        "[bold cyan]                                                         [/bold cyan]\n"
        "[dim]  DeskAgent 个人桌面管家  ·  输入消息开始对话  ·  键入 / 触发 skill  ·  Ctrl+C 取消当前请求 / 空闲退出[/dim]"  # noqa: E501
    )

    # 初始化连接参数和 TUI 内部状态
    def __init__(self, config: DeskConfig, replay_run_id: str | None = None) -> None:
        super().__init__()
        self._config = config
        self._host = config.host
        self._port = config.port
        self._replay_run_id = replay_run_id
        self._client: SocketClient | None = None
        self._current_llm: LLMStreamBlock | None = None
        self._pending_tool_blocks: dict[str, ToolCallBlock] = {}
        self._pending_permission_blocks: dict[str, PermissionBlock] = {}
        # tool_use_id → 内联审批控件；并发审批时按 id 精准移除，避免误删其他请求
        self._permission_selects: dict[str, PermissionSelect] = {}
        self._session_id: str | None = None
        self._busy = False
        self._cancelling = False
        self._current_run_id: str | None = None
        self._last_context_pct: float = 0.0
        self._slash_items: list[tuple[str, str]] = []
        self._subagent_run_ids: dict[str, str] = {}  # child run_id -> description
        self._subagent_start_times: dict[str, float] = {}  # child run_id -> start time

    def compose(self) -> ComposeResult:
        yield Label("[bold]DeskAgent[/bold]  [dim]connecting...[/dim]", id="header")
        yield VerticalScroll(id="log-view")
        yield ChatTextArea(id="prompt", show_line_numbers=False)

    def on_mount(self) -> None:
        self._slash_items = self._build_slash_items()
        self._append(Static(self._BANNER, id="banner"))
        self.run_worker(self._socket_loop(), exclusive=True, name="socket")
        prompt = self.query_one("#prompt", ChatTextArea)
        prompt.disabled = True
        prompt.border_title = "connecting..."

    # 构建斜杠命令候选列表：内建命令 + 所有已注册 skill
    def _build_slash_items(self) -> list[tuple[str, str]]:
        items: list[tuple[str, str]] = [("compact", "compress context window")]
        try:
            loader = SkillLoader()
            for skill in loader.list_all_skills():
                desc = skill.description.splitlines()[0] if skill.description else ""
                if len(desc) > 60:
                    desc = desc[:57] + "..."
                items.append((skill.name, desc))
        except Exception:
            pass
        return items

    # 根据 / 前缀查询字符串挂载、更新或移除自动补全弹窗
    def on_chat_text_area_slash_changed(self, event: ChatTextArea.SlashChanged) -> None:
        query = event.query
        if query is None:
            try:
                self.query_one(SlashCompleteWidget).remove()
            except NoMatches:
                pass
            return
        try:
            popup = self.query_one(SlashCompleteWidget)
            popup.set_query(query)
        except NoMatches:
            # 每次打开补全都重新扫描：用户新放入 ~/.desk/skills 的 Skill
            # 无需重启 TUI 即可出现在 / 补全里。
            self._slash_items = self._build_slash_items()
            popup = SlashCompleteWidget(self._slash_items)
            self.mount(popup, before="#prompt")
            popup.set_query(query)

    # 用户选中自动补全项后将 /{name} 填入输入框并移除弹窗
    def on_slash_complete_widget_selected(self, event: SlashCompleteWidget.Selected) -> None:
        prompt = self._prompt()
        if prompt is not None:
            prompt.text = f"/{event.skill_name} "
            prompt.move_cursor(prompt.document.end)
        try:
            self.query_one(SlashCompleteWidget).remove()
        except NoMatches:
            pass

    # 记录按键焦点；当 PermissionSelect 失去焦点后作为兜底处理权限快捷键
    def on_key(self, event: events.Key) -> None:
        log.debug("App.on_key  key=%r  focused=%r", event.key, self.focused)
        if not self._permission_selects:
            return
        select = list(self._permission_selects.values())[-1]
        if select.has_focus:
            return  # PermissionSelect 有焦点时自行处理，事件不会冒泡到这里
        key = event.key
        decision = PermissionSelect._KEY_MAP.get(key)
        if decision is not None:
            event.stop()
            if decision not in {choice[0] for choice in select._choices}:
                select._notify_forced()
            else:
                select._pick(decision)
        elif key in ("p", "?"):
            event.stop()
            select._request_preview()
        elif key in ("up", "k"):
            event.stop()
            select._cursor = (select._cursor - 1) % len(select._choices)
            select._sync_highlight()
        elif key in ("down", "j"):
            event.stop()
            select._cursor = (select._cursor + 1) % len(select._choices)
            select._sync_highlight()
        elif key == "enter":
            event.stop()
            select._pick(select._choices[select._cursor][0])

    # 退出前尽力关闭当前 session，失败也不阻塞 TUI 退出
    async def action_quit(self) -> None:
        if self._client is not None and self._session_id is not None:
            try:
                await self._client.send_command("session.close", {"session_id": self._session_id})
            except (IpcError, RuntimeError, OSError):
                self._append(Static("[yellow]warning: failed to close session[/yellow]"))
        self.exit()

    # Ctrl+C：运行中（含审批弹窗等待）取消当前 run 而非退出；空闲时沿用退出语义
    async def action_cancel_or_quit(self) -> None:
        if self._busy:
            self._request_cancel()
            return
        await self.action_quit()

    # 发起取消：同步置位 _cancelling 防重复；IPC 放到 worker，避免阻塞按键处理
    def _request_cancel(self) -> None:
        if self._cancelling:
            return
        client = self._client
        session_id = self._session_id
        if client is None or session_id is None:
            self._append(Static(
                "[yellow]cannot cancel: not connected[/yellow]", classes="log-line"
            ))
            return
        self._cancelling = True
        self._update_header("cancelling")
        self._append(Static("[dim]⏹ stopping current run…[/dim]", classes="log-line"))
        self.run_worker(self._do_cancel(client, session_id), name="cancel", exclusive=False)

    # 发送 session.cancel；成功则等待 run.finished(cancelled) / waiting 收尾
    async def _do_cancel(self, client: SocketClient, session_id: str) -> None:
        # 极快取消时 run 可能尚未注册：cancelled=false 不立即判定失败，
        # 保持取消态短暂重试，直到 cancelled=true 或 waiting / closed 事件收尾
        for attempt in range(_CANCEL_RETRY_ATTEMPTS + 1):
            try:
                result = await client.send_command(
                    "session.cancel", {"session_id": session_id}
                )
            except (IpcError, RuntimeError, OSError) as e:
                log.warning("session.cancel failed session_id=%s: %s", session_id, e)
                self._cancelling = False
                if not self._busy:
                    # 取消失败前 run 已由 waiting / closed 正常收尾，无需再报错或改动输入状态
                    return
                self._append(Static(
                    f"[red]cancel failed: {e}[/red]"
                    "  [dim]press Ctrl+C to retry[/dim]",
                    classes="log-line",
                ))
                if self._pending_permission_blocks or self._permission_selects:
                    # 运行可能仍在等待审批：保留待审批控件与禁用输入，允许继续审批 / 重试取消
                    self._update_header("running")
                    return
                self._set_idle()
                return
            cancelled = (
                bool(result.get("cancelled")) if isinstance(result, dict) else False
            )
            if cancelled:
                run_id = str(result.get("run_id") or "")
                if (
                    run_id
                    and self._current_run_id is None
                    and (self._busy or self._cancelling)
                ):
                    self._current_run_id = run_id
                log.info(
                    "session.cancel requested session_id=%s run_id=%s attempt=%d",
                    session_id, run_id, attempt + 1,
                )
                return
            if not self._cancelling or not self._busy:
                # 等待期间已收到 waiting / closed（或 run.finished），按正常收尾，不再重试
                log.info("session.cancel skipped: run already settled session_id=%s", session_id)
                return
            if attempt < _CANCEL_RETRY_ATTEMPTS:
                log.info(
                    "session.cancel returned cancelled=false, retrying session_id=%s attempt=%d",
                    session_id, attempt + 1,
                )
                await asyncio.sleep(_CANCEL_RETRY_DELAY_S)
                if not self._cancelling or not self._busy:
                    log.info(
                        "session.cancel retry skipped: run already settled session_id=%s",
                        session_id,
                    )
                    return
        # 重试耗尽仍未取消成功：解除“取消中”以允许手动重试，运行状态继续由事件收尾
        self._cancelling = False
        log.info("session.cancel: no active run after retries session_id=%s", session_id)
        self._append(Static(
            "[yellow]cancel: no active run available[/yellow]"
            "  [dim]press Ctrl+C to retry[/dim]",
            classes="log-line",
        ))
        if self._busy:
            self._update_header("running")
        else:
            self._set_idle()

    # 将输入框提交内容发送给当前 chat session；用 worker 发送，避免 await 阻塞 App 消息泵
    async def on_chat_text_area_submitted(self, event: ChatTextArea.Submitted) -> None:
        content = event.value.strip()
        if not content:
            return
        # 检测 /compact 指令
        if content == "/compact":
            event.text_area.text = ""
            if self._client is not None and self._session_id is not None and not self._busy:
                self.run_worker(self._do_compact(), name="compact", exclusive=False)
            return
        if self._client is None or self._session_id is None or self._busy:
            self._append(Static("[yellow]agent busy or disconnected[/yellow]", classes="log-line"))
            return
        self._busy = True
        self._cancelling = False
        self._current_run_id = None
        prompt = event.text_area
        prompt.text = ""
        prompt.disabled = True
        prompt.read_only = False
        prompt.border_title = "agent is working..."
        self._append(Static(f"[bold]>[/bold] {content}", classes="user-turn"))
        self._update_header("running")
        self.run_worker(self._do_send_message(content), name="send_message", exclusive=False)

    # 在 worker 中执行手动压缩命令，完成后显示结果横幅
    async def _do_compact(self) -> None:
        if self._client is None or self._session_id is None:
            return
        self._append(Static("[dim]⚡ compacting context...[/dim]", classes="log-line"))
        try:
            result = await self._client.send_command(
                "session.compact",
                {"session_id": self._session_id, "focus": ""},
            )
            summary_tokens = result.get("summary_tokens", 0)
            saved_tokens = result.get("saved_tokens", 0)
            self._last_context_pct = 0.0
            self._append(Static(
                f"[bold cyan]⚡ Context compacted[/bold cyan]"
                f"  [dim]summary={summary_tokens} tokens  saved≈{saved_tokens} tokens[/dim]",
                classes="log-line",
            ))
        except (IpcError, RuntimeError, OSError) as e:
            self._append(Static(f"[red]compact error: {e}[/red]", classes="log-line"))

    # 在 worker 中执行 IPC 发送，使 App 消息泵在 agent 运行期间仍能处理键盘/焦点等消息
    async def _do_send_message(self, content: str) -> None:
        if self._client is None:
            return
        try:
            await self._client.send_command(
                "session.send_message",
                {"session_id": self._session_id, "content": content},
            )
        except (IpcError, RuntimeError, OSError) as e:
            if self._cancelling:
                # 取消中的 send 结束失败：不再误报普通发送失败，交由收尾逻辑恢复空闲
                log.info("send_message ended during cancel: %s", e)
                self._append(Static(
                    "[dim]send request ended after cancel[/dim]", classes="log-line"
                ))
                # send 提前结束说明本次 run 已终止：挂起的审批 / 工具块不能再等 denied 事件
                self._finish_pending_tool_blocks(cancelled=True)
                self._clear_pending_permissions("cancelled")
                self._set_idle()
                return
            self._reset_run_state()
            prompt = self._prompt()
            if prompt is not None:
                prompt.disabled = False
                prompt.read_only = False
                prompt.border_title = "type a message — enter to send, ⌘/⇧/⌥+enter for newline"
            self._update_header("ready")
            self._append(Static(f"[red]send error: {e}[/red]", classes="log-line"))

    # 处理内联审批控件的用户决策：发送 IPC 响应并恢复输入框
    async def on_permission_select_decided(self, msg: PermissionSelect.Decided) -> None:
        tool_use_id = msg.tool_use_id
        decision = msg.decision
        # 重复消息（例如点击后同一帧又按了回车）只处理一次
        if tool_use_id not in self._pending_permission_blocks:
            return
        log.info("permission decided tool_use_id=%s decision=%s", tool_use_id, decision)
        try:
            # 按 tool_use_id 精准移除对应控件；并发审批时不会误删其他请求
            select = self._permission_selects.get(tool_use_id)
            if select is not None:
                del self._permission_selects[tool_use_id]
                select._stop_countdown()
                select.remove()
            else:
                msg.widget._stop_countdown()
                msg.widget.remove()
            perm_block = self._pending_permission_blocks.pop(tool_use_id, None)
            if perm_block is not None:
                perm_block._resolve(decision)
            if self._client is not None:
                try:
                    await self._client.send_command(
                        "permission.respond",
                        {"tool_use_id": tool_use_id, "decision": decision},
                    )
                except (IpcError, RuntimeError, OSError) as e:
                    log.warning(
                        "permission.respond failed tool_use_id=%s: %s", tool_use_id, e
                    )
                    self._append(Static(
                        f"[red]permission respond failed: {e}[/red]",
                        classes="log-line",
                    ))
            self._focus_next_permission()
        except Exception:
            log.exception("on_permission_select_decided failed tool_use_id=%s", tool_use_id)

    # 处理完一个审批后：还有待审批则把焦点交给剩余控件，否则恢复输入框
    def _focus_next_permission(self) -> None:
        if self._permission_selects:
            next_select = list(self._permission_selects.values())[-1]
            if next_select.is_attached:
                next_select.focus()
            return
        if self._pending_permission_blocks:
            # 控件缺失时保持输入框禁用，等待超时 / 断连事件收尾
            return
        prompt = self._prompt()
        if prompt is not None:
            prompt.disabled = False
            prompt.read_only = False
            prompt.border_title = "type a message — enter to send, ⌘/⇧/⌥+enter for newline"
            prompt.focus()

    # 清空当前 run 的忙碌 / 取消中状态（不直接操作输入框）
    def _reset_run_state(self) -> None:
        self._busy = False
        self._cancelling = False
        self._current_run_id = None

    # 回到空闲：清空运行状态并恢复输入框可用与焦点
    def _set_idle(self) -> None:
        self._reset_run_state()
        prompt = self._prompt()
        if prompt is not None:
            prompt.disabled = False
            prompt.read_only = False
            prompt.border_title = "type a message — enter to send, ⌘/⇧/⌥+enter for newline"
            prompt.focus()
        self._update_header("ready")

    # 回收全部待审批控件与块：取消 / 关闭 / 断连后服务端不会再接受这些审批
    # （取消时也不会再补发 permission.denied），必须主动移除弹窗、停 timer 并收尾日志块
    def _clear_pending_permissions(self, decision: str = "cancelled") -> None:
        if not self._pending_permission_blocks and not self._permission_selects:
            return
        # 先停 timer 并移除控件，避免移除完成前继续每秒刷新
        for tool_use_id, select in list(self._permission_selects.items()):
            self._permission_selects.pop(tool_use_id, None)
            select._stop_countdown()
            try:
                select.remove()
            except Exception:
                log.debug("remove permission select failed tool_use_id=%s", tool_use_id)
        for tool_use_id, block in list(self._pending_permission_blocks.items()):
            self._pending_permission_blocks.pop(tool_use_id, None)
            block._resolve(decision)

    # 收尾仍挂起的工具块（正常情况下取消会先收到 tool.call_failed error_class=cancelled）
    def _finish_pending_tool_blocks(self, *, cancelled: bool = True) -> None:
        if not self._pending_tool_blocks:
            return
        for tool_use_id, block in list(self._pending_tool_blocks.items()):
            self._pending_tool_blocks.pop(tool_use_id, None)
            block.set_result(
                "cancelled by user" if cancelled else "ended without result",
                0,
                is_error=True,
                cancelled=cancelled,
            )

    # 会话级事件是否属于当前 TUI 会话；旧事件 / 重放事件缺少或不同于当前 session_id 时放行
    def _event_is_for_session(self, event: dict[str, Any]) -> bool:
        sid = str(event.get("session_id") or "")
        if not sid or not self._session_id or sid == self._session_id:
            return True
        return self._replay_run_id is not None and not self._busy

    # 判断 run 级事件是否属于当前 TUI 正在等待的 run（缺少 run_id 时按当前状态兜底）
    def _is_current_run(self, run_id: str) -> bool:
        if not run_id or self._current_run_id is None:
            return True
        return run_id == self._current_run_id

    # 解析审批超时字段（与 Web 端一致）：事件自带 expires_at / timeout_s 时以事件为准；
    # 旧后端事件两个字段都没有时才回退到配置默认值（显式 timeout_s=0 / expires_at 空 = 不超时）
    def _permission_timeout_s(self, event: dict[str, Any]) -> float:
        if "expires_at" not in event and "timeout_s" not in event:
            return max(0.0, float(self._config.permission.timeout_s))
        raw = event.get("timeout_s")
        if raw is None:
            return 0.0
        try:
            return max(0.0, float(raw))
        except (TypeError, ValueError):
            return 0.0

    # 处理内联审批控件的 dry-run 预览请求：IPC 请求并把结果追加到日志流
    async def on_permission_select_preview_requested(
        self, msg: PermissionSelect.PreviewRequested
    ) -> None:
        block = self._pending_permission_blocks.get(msg.tool_use_id)
        if block is None or self._client is None:
            return
        self._append(Static("[dim]preview...[/dim]", classes="log-line"))
        try:
            result = await self._client.send_command(
                "permission.preview",
                {
                    "tool_use_id": msg.tool_use_id,
                    "tool_name": block._tool_name,
                    "params": block._params,
                    "session_id": self._session_id or "",
                },
            )
        except (IpcError, RuntimeError, OSError) as e:
            self._append(Static(f"[red]preview error: {e}[/red]", classes="log-line"))
            return
        meta = (
            f"[bold]preview[/bold]  decision={result.get('decision', '')}  "
            f"{result.get('tier', '')}"
        )
        if result.get("forced"):
            meta += "  [yellow]forced（仅单次）[/yellow]"
        if result.get("reason"):
            meta += f"  [dim]- {result['reason']}[/dim]"
        self._append(Static(meta, classes="log-line"))
        text = result.get("preview_text") or "(no preview available)"
        self._append(Static(text, markup=False, classes="log-line"))

    # 向日志视图追加一个 widget 并滚动到底部
    def _append(self, widget: Widget) -> None:
        log_view = self.query_one("#log-view", VerticalScroll)
        log_view.mount(widget)
        log_view.scroll_end(animate=False)

    # 结束当前 LLM 流式块（下一个 token 将开启新块）
    def _break_llm(self) -> None:
        if self._current_llm is not None:
            self._current_llm.finalize_markdown()
        self._current_llm = None

    # 将选择控件挂载到 Screen 顶层（#prompt 之前），避免 VerticalScroll 争抢焦点
    def _mount_permission_select(self, select: PermissionSelect) -> None:
        self.mount(select, before="#prompt")

    # 安全获取输入框，便于组件测试中未挂载时跳过 UI 操作
    def _prompt(self) -> ChatTextArea | None:
        try:
            return self.query_one("#prompt", ChatTextArea)
        except Exception:
            return None

    # 生成 context 占用率的彩色进度条字符串
    def _render_ctx_bar(self, pct: float) -> str:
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

    # 根据连接和运行状态刷新顶部标题
    def _update_header(self, state: str) -> None:
        try:
            header = self.query_one("#header", Label)
        except NoMatches:
            return
        session = f"  [dim]{self._session_id}[/dim]" if self._session_id else ""
        color = {
            "ready": "green",
            "running": "yellow",
            "cancelling": "yellow",
            "disconnected": "red",
            "connecting": "dim",
        }.get(state, "dim")
        header.update(
            f"[bold]DeskAgent[/bold]  [dim]{self._host}:{self._port}[/dim]"
            f"{session}  [{color}]{state}[/{color}]"
        )

    # 管理 SocketClient 生命周期：读 run 文件认证连接、订阅事件、断线重连
    # （每次重连重新读取 run 文件，daemon 重启后令牌/端口/证书轮换自动生效）
    async def _socket_loop(self) -> None:
        header = self.query_one("#header", Label)

        while True:
            self._client = None
            try:
                client = await connect_authenticated(self._config)
            except (ConnectionRefusedError, OSError):
                log.warning("connection refused %s:%s, retrying", self._host, self._port)
                self._update_header("disconnected")
                await asyncio.sleep(2)
                continue

            log.info("connected to %s:%s", self._host, self._port)
            self._client = client
            self._update_header("connecting")

            async def on_event(event: dict[str, Any]) -> None:
                self._handle_event(event)

            client.on_event(on_event)

            try:
                task = client.loop_task
                if task is not None:
                    task.add_done_callback(
                        lambda t: log.error("loop_task failed: %s", t.exception())
                        if not t.cancelled() and t.exception() is not None
                        else None
                    )
                params: dict[str, Any] = {
                    "topics": [
                        "session.*",
                        "run.*",
                        "step.*",
                        "tool.*",
                        "llm.token",
                        "llm.usage",
                        "log.*",
                        "permission.*",
                        "context.*",
                        "subagent.*",
                        "skill.*",
                    ],
                    "scope": "global",
                }
                if self._replay_run_id is not None:
                    params["replay_from_run"] = self._replay_run_id
                await client.send_command("event.subscribe", params)
                created = await client.send_command("session.create", {"mode": "chat"})
                self._session_id = str(created["session_id"])
                log.info("session created session_id=%s", self._session_id)
                prompt = self._prompt()
                if prompt is not None:
                    prompt.disabled = False
                    prompt.read_only = False
                    prompt.border_title = "type a message — enter to send, ⌘/⇧/⌥+enter for newline"
                    prompt.focus()
                self._update_header("ready")
                await client.wait_closed()
            except IpcError as e:
                header.update(f"[bold]DeskAgent[/bold]  [red]subscribe error: {e}[/red]")
            finally:
                self._client = None
                self._session_id = None
                # 断线后挂起的审批 / 工具调用无法再收到后续事件：统一收尾并停掉倒计时 timer
                self._finish_pending_tool_blocks(cancelled=True)
                self._clear_pending_permissions("disconnected")
                self._reset_run_state()
                prompt = self._prompt()
                if prompt is not None:
                    prompt.disabled = True
                    prompt.read_only = False
                    prompt.border_title = "disconnected, retrying..."
                self._break_llm()
                await client.close()

            self._update_header("disconnected")
            await asyncio.sleep(2)

    # 根据事件 type 路由到对应渲染逻辑；捕获异常防止 socket loop 因单个事件崩溃
    def _handle_event(self, event: dict[str, Any]) -> None:
        try:
            self._handle_event_inner(event)
        except Exception:
            log.exception("_handle_event crashed  event_type=%s", event.get("type", "?"))

    # 实际的事件路由逻辑
    def _handle_event_inner(self, event: dict[str, Any]) -> None:
        t = event.get("type", "")

        if t == "llm.token":
            token = event.get("token", "")
            if self._current_llm is None:
                llm_block = LLMStreamBlock()
                self._append(llm_block)
                self._current_llm = llm_block
            self._current_llm.append_token(token)
            return

        self._break_llm()

        if t == "session.waiting_for_input":
            if not self._event_is_for_session(event):
                return
            if self._cancelling:
                # 兜底：若 run.finished(cancelled) 未到达 / 未收尾，waiting 时统一清理挂起项
                self._finish_pending_tool_blocks(cancelled=True)
                self._clear_pending_permissions("cancelled")
            self._set_idle()

        elif t == "session.closed":
            if not self._event_is_for_session(event):
                return
            # 会话已关闭：挂起的审批控件 / 工具块都不再可能完成，必须收尾并停 timer
            self._finish_pending_tool_blocks(cancelled=True)
            self._clear_pending_permissions("cancelled")
            self._reset_run_state()
            prompt = self._prompt()
            if prompt is not None:
                prompt.disabled = True
                prompt.read_only = False
                prompt.border_title = "session closed"
            self._update_header("disconnected")

        elif t == "run.started":
            run_id = event.get("run_id", "")
            goal = event.get("goal", "")
            self._append(Static(
                f"[dim]run[/dim]  [cyan]{run_id}[/cyan]  [dim]{_preview(goal, 96)}[/dim]",
                classes="run-header",
            ))
            # 仅跟踪当前会话的 run（session_id 为后端新字段，旧事件为空时按当前状态放行）
            sid = str(event.get("session_id") or "")
            if self._busy and (not sid or not self._session_id or sid == self._session_id):
                self._current_run_id = run_id or None

        elif t == "skill.invoked":
            skill_name = event.get("skill_name", "")
            arguments = event.get("arguments", "")
            args_preview = _preview(arguments, 80) if arguments else ""
            args_part = f"  [dim]{args_preview}[/dim]" if args_preview else ""
            # via=catalog 表示模型判断后加载；via=explicit 表示用户输入 /name
            if event.get("via", "explicit") == "catalog":
                label = f"[bold cyan]skill[/bold cyan]  [cyan]{skill_name}[/cyan]"
            else:
                label = f"[bold cyan]/{skill_name}[/bold cyan]"
            self._append(Static(f"{label}{args_part}", classes="log-line"))

        elif t == "subagent.started":
            run_id = event.get("run_id", "")
            description = event.get("description", "")
            self._subagent_run_ids[run_id] = description
            self._subagent_start_times[run_id] = time.monotonic()
            short_id = run_id[:8] if len(run_id) >= 8 else run_id
            self._append(Static(
                f"[dim]┌─[/dim] [cyan]{_preview(description, 72)}[/cyan]  [dim]{short_id}[/dim]",
                classes="log-line",
            ))

        elif t == "subagent.finished":
            run_id = event.get("run_id", "")
            status = event.get("status", "")
            description = self._subagent_run_ids.pop(run_id, event.get("description", ""))
            start = self._subagent_start_times.pop(run_id, None)
            elapsed = f"  [dim]{time.monotonic() - start:.1f}s[/dim]" if start is not None else ""
            desc_part = f"[cyan]{_preview(description, 72)}[/cyan]{elapsed}"
            if status == "success":
                self._append(Static(
                    f"[dim]└─[/dim] [bold green]✓[/bold green] {desc_part}",
                    classes="log-line",
                ))
            else:
                self._append(Static(
                    f"[dim]└─[/dim] [bold red]✗[/bold red] {desc_part}",
                    classes="log-line",
                ))

        elif t == "step.started":
            run_id = event.get("run_id", "")
            if run_id in self._subagent_run_ids:
                return
            step = event.get("step", "")
            self._append(Static(
                f"[dim]step {step}[/dim]",
                classes="step-divider",
            ))

        elif t == "tool.call_started":
            tool_use_id = str(event.get("tool_use_id", ""))
            tool_name = str(event.get("tool_name", ""))
            params = event.get("params") or {}
            run_id = event.get("run_id", "")
            tc_block = ToolCallBlock(tool_name, params)
            if run_id in self._subagent_run_ids:
                tc_block.styles.padding = (0, 2, 0, 6)
            self._pending_tool_blocks[tool_use_id] = tc_block
            self._append(tc_block)

        elif t == "tool.call_finished":
            tool_use_id = str(event.get("tool_use_id", ""))
            elapsed_ms = int(event.get("elapsed_ms") or 0)
            output = str(event.get("output") or "")
            if tool_use_id in self._pending_tool_blocks:
                tc_done = self._pending_tool_blocks.pop(tool_use_id)
                tc_done.set_result(output, elapsed_ms)

        elif t == "tool.call_failed":
            tool_use_id = str(event.get("tool_use_id", ""))
            elapsed_ms = int(event.get("elapsed_ms") or 0)
            error_msg = str(event.get("error_message") or "")
            error_class = str(event.get("error_class") or "")
            if tool_use_id in self._pending_tool_blocks:
                tc_done = self._pending_tool_blocks.pop(tool_use_id)
                tc_done.set_result(
                    error_msg,
                    elapsed_ms,
                    is_error=True,
                    cancelled=error_class == "cancelled",
                )

        elif t == "run.finished":
            run_id = str(event.get("run_id") or "")
            status = event.get("status", "")
            steps = event.get("steps", 0)
            reason = event.get("reason") or ""
            if status == "success":
                self._append(Static(
                    f"[bold green]✓ completed[/bold green]  [dim]{steps} steps[/dim]",
                    classes="run-ok",
                ))
            elif reason == "cancelled":
                # 只有本次 TUI 等待的 run（或已发出取消请求）才收尾本地状态；
                # 取消是会话级的：主 run 被取消后，子 Agent 的待审批也不会再被服务端接受
                ours = self._cancelling or (self._busy and self._is_current_run(run_id))
                if ours:
                    self._finish_pending_tool_blocks(cancelled=True)
                    self._clear_pending_permissions("cancelled")
                    self._set_idle()
                self._append(Static(
                    f"[bold yellow]⏹ stopped[/bold yellow]  [dim]cancelled by user[/dim]"
                    f"  [dim]{steps} steps[/dim]",
                    classes="run-stopped",
                ))
            else:
                detail = f"  [dim]{reason}[/dim]" if reason else ""
                self._append(Static(
                    f"[bold red]✗ failed[/bold red]{detail}  [dim]{steps} steps[/dim]",
                    classes="run-err",
                ))

        elif t == "llm.usage":
            run_id = event.get("run_id", "")
            if run_id in self._subagent_run_ids:
                return
            pct = float(event.get("context_pct") or 0.0)
            self._last_context_pct = pct
            ctx_bar = self._render_ctx_bar(pct)
            self._append(Static(
                f"[dim]  tokens  "
                f"in={event.get('input_tokens')} "
                f"out={event.get('output_tokens')} "
                f"cache={event.get('cache_read_input_tokens')}[/dim]"
                f"  {ctx_bar}",
                classes="usage",
            ))

        elif t == "context.compacted":
            orig = event.get("original_tokens", 0)
            summary = event.get("summary_tokens", 0)
            self._last_context_pct = 0.0
            self._append(Static(
                f"[bold cyan]⚡ Context compacted[/bold cyan]"
                f"  [dim]original≈{orig} tokens → summary={summary} tokens[/dim]",
                classes="log-line",
            ))

        elif t == "permission.requested":
            tool_use_id = str(event.get("tool_use_id", ""))
            tool_name = str(event.get("tool_name", ""))
            param_preview = str(event.get("param_preview", ""))
            try:
                _focused_repr = repr(self.focused)
            except Exception:
                _focused_repr = "?"
            log.info(
                "permission.requested tool=%s id=%s  app.focused=%s",
                tool_name, tool_use_id, _focused_repr,
            )
            expires_at = str(event.get("expires_at") or "")
            timeout_s = self._permission_timeout_s(event)
            perm_block = PermissionBlock(
                tool_use_id,
                tool_name,
                param_preview,
                params=event.get("params") or {},
                decision_reason=str(event.get("decision_reason") or ""),
                expires_at=expires_at,
                timeout_s=timeout_s,
            )
            self._pending_permission_blocks[tool_use_id] = perm_block
            prompt = self._prompt()
            if prompt is not None:
                prompt.disabled = True
                prompt.border_title = "permission required"
            self._append(perm_block)
            tier = str(event.get("tier") or "")
            select = PermissionSelect(
                tool_use_id,
                tier=tier,
                decision_reason=str(event.get("decision_reason") or ""),
                forced=bool(event.get("forced", False)) or tier in (
                    "tier1_deny_pattern",
                    "tier2_outside_cwd",
                ),
                expires_at=expires_at,
                timeout_s=timeout_s,
            )
            self._permission_selects[tool_use_id] = select
            self._mount_permission_select(select)
            log.debug(
                "PermissionSelect mounted before #prompt  pending=%d",
                len(self._pending_permission_blocks),
            )

        elif t == "permission.denied":
            # 处理超时或断连等非用户交互触发的 deny
            # （用户主动 deny 已由 on_permission_select_decided 处理）
            tool_use_id = str(event.get("tool_use_id", ""))
            decision = str(event.get("decision", "denied"))
            if tool_use_id in self._pending_permission_blocks:
                perm_block = self._pending_permission_blocks.pop(tool_use_id)
                perm_block._resolve(decision)
                # 按 tool_use_id 精准移除，绝不能误删其他并发审批的控件
                pending_select = self._permission_selects.get(tool_use_id)
                if pending_select is not None:
                    del self._permission_selects[tool_use_id]
                    pending_select._stop_countdown()
                    pending_select.remove()
                self._focus_next_permission()

        elif t == "log.line":
            level = event.get("level", "INFO")
            color = "bold red" if level == "ERROR" else ("yellow" if level == "WARNING" else "dim")
            self._append(Static(
                f"[{color}]{level}[/{color}]  "
                f"[dim]{event.get('source', '')}[/dim]  {event.get('message', '')}",
                classes="log-line",
            ))


# TUI 入口：读取配置并启动 DeskTuiApp
def run(config: DeskConfig, replay_run_id: str | None = None) -> None:
    app = DeskTuiApp(config, replay_run_id=replay_run_id)
    app.run()
