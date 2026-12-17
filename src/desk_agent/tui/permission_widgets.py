"""TUI 权限审批控件。

控件只负责收集用户决策并通过 Textual 消息上报，不直接调用 IPC；
真正的权限请求、响应和清理由 ``DeskTuiApp`` 编排。
"""

from __future__ import annotations

import logging
import time
from typing import Any

from textual import events
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.css.query import NoMatches
from textual.message import Message
from textual.timer import Timer
from textual.widgets import Static

from desk_agent.tui.formatting import countdown_markup, resolve_deadline

log = logging.getLogger(__name__)

_COUNTDOWN_INTERVAL_S = 1.0


class PermissionChoice(Static):
    """单个审批选项：支持鼠标点击，也支持键盘高亮选择。"""

    class Chosen(Message):
        def __init__(self, choice: PermissionChoice) -> None:
            self.choice = choice
            super().__init__()

    def __init__(self, decision: str, label: str, key_hint: str) -> None:
        self.decision = decision
        self._label = label
        self._key_hint = key_hint
        self._highlighted = False
        super().__init__("", classes="perm-choice")

    def on_mount(self) -> None:
        self._refresh()

    def set_highlighted(self, highlighted: bool) -> None:
        if highlighted == self._highlighted:
            return
        self._highlighted = highlighted
        self._refresh()

    def _refresh(self) -> None:
        if self._highlighted:
            self.update(
                f"[bold cyan]❯ {self._label}[/bold cyan]"
                f"  [dim]{self._key_hint}[/dim]"
            )
        else:
            self.update(f"  {self._label}  [dim]{self._key_hint}[/dim]")

    def on_click(self) -> None:
        self.post_message(self.Chosen(self))


class PermissionSelect(Vertical):
    """内联权限选择控件：挂载在日志流外的顶层，键盘焦点无需 ModalScreen。"""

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
        ("allow_once", "Allow once", "y / 1"),
        ("session_allow", "Allow for session", "a / 2"),
        ("always_allow_global", "Allow globally", "A / 3"),
        ("deny_once", "Deny", "n / 4"),
        ("session_deny", "Deny for session", "d / 5"),
        ("always_deny_global", "Deny globally", "D / 6"),
    )
    # 安全屏障命中时只允许单次决策（记忆型决策不写缓存，展示出来只会误导）
    _FORCED_CHOICES: tuple[tuple[str, str, str], ...] = (
        ("allow_once", "Allow once", "y / 1"),
        ("deny_once", "Deny", "n / 4"),
    )
    _KEY_MAP: dict[str, str] = {
        "y": "allow_once", "1": "allow_once",
        "a": "session_allow", "2": "session_allow",
        "A": "always_allow_global", "3": "always_allow_global",
        "n": "deny_once", "4": "deny_once",
        "d": "session_deny", "5": "session_deny",
        "D": "always_deny_global", "6": "always_deny_global",
    }

    class Decided(Message):
        def __init__(self, widget: PermissionSelect, tool_use_id: str, decision: str) -> None:
            self.widget = widget
            self.tool_use_id = tool_use_id
            self.decision = decision
            super().__init__()

    class PreviewRequested(Message):
        def __init__(self, widget: PermissionSelect, tool_use_id: str) -> None:
            self.widget = widget
            self.tool_use_id = tool_use_id
            super().__init__()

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
        self._deadline = resolve_deadline(expires_at, timeout_s)
        self._timer: Timer | None = None

    @property
    def tool_use_id(self) -> str:
        return self._tool_use_id

    def compose(self) -> ComposeResult:
        if self._forced:
            yield Static(
                "⚠ 安全屏障：本次仅支持单次允许 / 拒绝，不会写入缓存",
                classes="perm-header",
            )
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

    def _countdown_text(self, now: float | None = None) -> str:
        return countdown_markup(self._deadline, now)

    def _start_countdown(self) -> None:
        if self._deadline is None or self._decided:
            return
        self._refresh_countdown()
        if time.time() < self._deadline:
            self._timer = self.set_interval(_COUNTDOWN_INTERVAL_S, self._refresh_countdown)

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

    def _stop_countdown(self) -> None:
        timer = self._timer
        self._timer = None
        if timer is not None:
            timer.stop()

    def _hint_text(self) -> str:
        if self._forced:
            return "↑↓ navigate   enter confirm   p preview   （安全屏障不可记住）"
        return (
            "↑↓ navigate   enter confirm   p preview"
            "   session=当前会话   global=跨会话"
        )

    def _sync_highlight(self) -> None:
        for index, choice in enumerate(self.query(PermissionChoice)):
            choice.set_highlighted(index == self._cursor)

    def _log_deferred_focus(self) -> None:
        log.debug(
            "PermissionSelect.deferred_focus  app.focused=%r  has_focus=%s  focusable=%s",
            self.app.focused,
            self.has_focus,
            self.focusable,
        )

    def on_focus(self, event: events.Focus) -> None:
        log.debug(
            "PermissionSelect.on_focus  has_focus=%s  app.focused=%r",
            self.has_focus, self.app.focused,
        )

    def on_blur(self, event: events.Blur) -> None:
        log.debug("PermissionSelect.on_blur  app.focused=%r", self.app.focused)

    def on_key(self, event: events.Key) -> None:
        if self.handle_shortcut(event.key):
            event.stop()

    def handle_shortcut(self, key: str) -> bool:
        """处理一个权限快捷键；返回是否已消费。

        同时供控件自身和 App 的焦点兜底路径复用，避免两处维护同一份键盘语义。
        """
        if key in ("p", "?"):
            self._request_preview()
            return True
        if key in ("up", "k"):
            self._cursor = (self._cursor - 1) % len(self._choices)
            self._sync_highlight()
            return True
        if key in ("down", "j"):
            self._cursor = (self._cursor + 1) % len(self._choices)
            self._sync_highlight()
            return True
        if key == "enter":
            self._pick(self._choices[self._cursor][0])
            return True
        decision = self._KEY_MAP.get(key)
        if decision is None:
            return False
        if decision not in {choice[0] for choice in self._choices}:
            self._notify_forced()
        else:
            self._pick(decision)
        return True

    def on_permission_choice_chosen(self, msg: PermissionChoice.Chosen) -> None:
        msg.stop()
        decision = msg.choice.decision
        for index, (choice_decision, _, _) in enumerate(self._choices):
            if choice_decision == decision:
                self._cursor = index
                break
        self._sync_highlight()
        self._pick(decision)

    def _notify_forced(self) -> None:
        try:
            hint = self.query_one(".perm-hint", Static)
        except NoMatches:
            return
        hint.update("[yellow]安全屏障命中：仅支持 y/1（允许一次）或 n/4（拒绝一次）[/yellow]")

    def _pick(self, decision: str) -> None:
        if self._decided:
            return
        self._decided = True
        self._stop_countdown()
        log.debug("PermissionSelect._pick  decision=%s", decision)
        self.post_message(self.Decided(self, self._tool_use_id, decision))

    def _request_preview(self) -> None:
        log.debug("PermissionSelect._request_preview  tool_use_id=%s", self._tool_use_id)
        self.post_message(self.PreviewRequested(self, self._tool_use_id))

    def close(self) -> None:
        """停止倒计时并从界面移除；宿主决定何时调用。"""
        self._stop_countdown()
        self.remove()


class PermissionBlock(Static):
    """日志里的权限审批摘要。"""

    _LABEL_MAP: dict[str, str] = {
        "allow_once": "allowed (once)",
        "session_allow": "allowed for session",
        "always_allow_global": "allowed globally",
        "deny_once": "denied",
        "session_deny": "denied for session",
        "always_deny_global": "denied globally",
        "timeout": "⏱ timed out",
        "cancelled": "⏹ cancelled",
        "disconnected": "⚠ disconnected",
    }
    LABEL_MAP = _LABEL_MAP

    class Resolved(Message):
        def __init__(self, block: PermissionBlock, decision: str) -> None:
            self.block = block
            self.decision = decision
            super().__init__()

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
        self._deadline = resolve_deadline(expires_at, timeout_s)
        self._timer: Timer | None = None
        super().__init__(self._pending_text(), classes="log-line")

    @property
    def tool_name(self) -> str:
        return self._tool_name

    @property
    def params(self) -> dict[str, Any]:
        return self._params

    def _pending_text(self) -> str:
        preview = f"  [dim]{self._param_preview}[/dim]" if self._param_preview else ""
        reason = (
            f"\n  [dim]{self._decision_reason}[/dim]"
            if self._decision_reason else ""
        )
        countdown = countdown_markup(self._deadline)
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

    def _refresh_countdown(self) -> None:
        if self._resolved or self._deadline is None:
            return
        self.update(self._pending_text())
        if time.time() >= self._deadline:
            self._stop_countdown()

    def _stop_countdown(self) -> None:
        timer = self._timer
        self._timer = None
        if timer is not None:
            timer.stop()

    def resolve(self, decision: str) -> None:
        """将块收缩为单行摘要并发布 Resolved 消息。"""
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

    # 保留旧私有入口，兼容既有调用与测试；新代码使用 resolve()。
    def _resolve(self, decision: str) -> None:
        self.resolve(decision)
