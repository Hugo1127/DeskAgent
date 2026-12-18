"""DeskAgent TUI 的组合根与会话编排。

该模块只负责需要协调多个边界的动作：Socket 生命周期、发送 / 取消、
权限决策的 IPC 往返以及输入框可用性。纯展示、控件和文本格式化分别在
``transcript_presenter``、``*_widgets``、``formatting`` 中实现。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.css.query import NoMatches
from textual.widget import Widget
from textual.widgets import Label, Static

from desk_agent.core.host.config import DeskConfig
from desk_agent.core.skills.loader import SkillLoader
from desk_agent.core.transport.helpers import connect_authenticated
from desk_agent.core.transport.socket_client import IpcError, SocketClient
from desk_agent.tui.completion_widgets import ChatTextArea, SlashCompleteWidget
from desk_agent.tui.formatting import (
    context_bar,
    header_markup,
)
from desk_agent.tui.permission_widgets import (
    PermissionBlock,
    PermissionChoice,
    PermissionSelect,
)
from desk_agent.tui.transcript_presenter import TuiTranscriptPresenter
from desk_agent.tui.transcript_widgets import LLMStreamBlock, ToolCallBlock

log = logging.getLogger(__name__)

__all__ = [
    "ChatTextArea",
    "DeskTuiApp",
    "LLMStreamBlock",
    "PermissionBlock",
    "PermissionChoice",
    "PermissionSelect",
    "SlashCompleteWidget",
    "ToolCallBlock",
    "run",
]

# session.cancel 返回 cancelled=false 但 run 仍在进行时（极快取消 / run 尚未注册）重试
_CANCEL_RETRY_ATTEMPTS = 2
_CANCEL_RETRY_DELAY_S = 0.15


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

    def __init__(self, config: DeskConfig, replay_run_id: str | None = None) -> None:
        super().__init__()
        self._config = config
        self._host = config.host
        self._port = config.port
        self._replay_run_id = replay_run_id
        self._client: SocketClient | None = None
        self._transcript = TuiTranscriptPresenter(self._append)
        self._pending_permission_blocks: dict[str, PermissionBlock] = {}
        # tool_use_id → 内联审批控件；并发审批时按 id 精准移除，避免误删其他请求
        self._permission_selects: dict[str, PermissionSelect] = {}
        self._session_id: str | None = None
        self._busy = False
        self._cancelling = False
        self._current_run_id: str | None = None
        self._slash_items: list[tuple[str, str]] = []

    @property
    def _pending_tool_blocks(self) -> dict[str, ToolCallBlock]:
        """兼容旧调用方：未完成工具块由展示器维护。"""
        return self._transcript.pending_tool_blocks

    @property
    def _last_context_pct(self) -> float:
        return self._transcript.last_context_pct

    @_last_context_pct.setter
    def _last_context_pct(self, value: float) -> None:
        self._transcript.last_context_pct = value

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

    # ---- 斜杠补全 ----

    def _build_slash_items(self) -> list[tuple[str, str]]:
        """构建斜杠命令候选列表：内建命令 + 所有已注册 skill。"""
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
            # 每次打开补全都重新扫描：用户新放入 ~/.desk/skills 的 Skill 无需重启 TUI。
            self._slash_items = self._build_slash_items()
            popup = SlashCompleteWidget(self._slash_items)
            self.mount(popup, before="#prompt")
            popup.set_query(query)

    def on_slash_complete_widget_selected(self, event: SlashCompleteWidget.Selected) -> None:
        prompt = self._prompt()
        if prompt is not None:
            prompt.text = f"/{event.skill_name} "
            prompt.move_cursor(prompt.document.end)
        try:
            self.query_one(SlashCompleteWidget).remove()
        except NoMatches:
            pass

    # ---- 退出与取消 ----

    def on_key(self, event: events.Key) -> None:
        """权限控件失去焦点时，仍让最近一个待审批控件响应快捷键。"""
        log.debug("App.on_key  key=%r  focused=%r", event.key, self.focused)
        if not self._permission_selects:
            return
        select = list(self._permission_selects.values())[-1]
        if select.has_focus:
            return
        if select.handle_shortcut(event.key):
            event.stop()

    async def action_quit(self) -> None:
        """退出前尽力关闭当前 session，失败也不阻塞 TUI 退出。"""
        if self._client is not None and self._session_id is not None:
            try:
                await self._client.send_command("session.close", {"session_id": self._session_id})
            except (IpcError, RuntimeError, OSError):
                self._append(Static("[yellow]warning: failed to close session[/yellow]"))
        self.exit()

    async def action_cancel_or_quit(self) -> None:
        """运行中 Ctrl+C 取消当前 run；空闲时沿用退出语义。"""
        if self._busy:
            self._request_cancel()
            return
        await self.action_quit()

    def _request_cancel(self) -> None:
        """同步置位防重复，把 IPC 调用放到 worker，避免阻塞消息泵。"""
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

    async def _do_cancel(self, client: SocketClient, session_id: str) -> None:
        # 极快取消时 run 可能尚未注册：cancelled=false 时保持取消态短暂重试，
        # 直到 cancelled=true 或 waiting / closed 事件收尾。
        for attempt in range(_CANCEL_RETRY_ATTEMPTS + 1):
            try:
                result = await client.send_command(
                    "session.cancel", {"session_id": session_id}
                )
            except (IpcError, RuntimeError, OSError) as e:
                log.warning("session.cancel failed session_id=%s: %s", session_id, e)
                self._cancelling = False
                if not self._busy:
                    # 取消失败前 run 已由 waiting / closed 正常收尾，无需再报错。
                    return
                self._append(Static(
                    f"[red]cancel failed: {e}[/red]"
                    "  [dim]press Ctrl+C to retry[/dim]",
                    classes="log-line",
                ))
                if self._pending_permission_blocks or self._permission_selects:
                    # 运行可能仍在等待审批：保留控件与禁用输入，允许审批 / 重试取消。
                    self._update_header("running")
                    return
                self._set_idle()
                return
            cancelled = bool(result.get("cancelled")) if isinstance(result, dict) else False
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

    # ---- 发送与压缩 ----

    async def on_chat_text_area_submitted(self, event: ChatTextArea.Submitted) -> None:
        content = event.value.strip()
        if not content:
            return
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
                log.info("send_message ended during cancel: %s", e)
                self._append(Static(
                    "[dim]send request ended after cancel[/dim]", classes="log-line"
                ))
                self._finish_pending_tool_blocks(cancelled=True)
                self._clear_pending_permissions("cancelled")
                self._set_idle()
                return
            self._reset_run_state()
            self._enable_prompt(
                "type a message — enter to send, ⌘/⇧/⌥+enter for newline",
                focus=False,
            )
            self._update_header("ready")
            self._append(Static(f"[red]send error: {e}[/red]", classes="log-line"))

    # ---- 权限决策 ----

    async def on_permission_select_decided(self, msg: PermissionSelect.Decided) -> None:
        tool_use_id = msg.tool_use_id
        decision = msg.decision
        # 重复消息（例如点击后同一帧又按了回车）只处理一次
        if tool_use_id not in self._pending_permission_blocks:
            return
        log.info("permission decided tool_use_id=%s decision=%s", tool_use_id, decision)
        try:
            select = self._permission_selects.pop(tool_use_id, None)
            (select or msg.widget).close()
            perm_block = self._pending_permission_blocks.pop(tool_use_id, None)
            if perm_block is not None:
                perm_block.resolve(decision)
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

    def _focus_next_permission(self) -> None:
        """处理完一个审批后：还有待审批则交还焦点，否则恢复输入框。"""
        if self._permission_selects:
            next_select = list(self._permission_selects.values())[-1]
            if next_select.is_attached:
                next_select.focus()
            return
        if self._pending_permission_blocks:
            # 控件缺失时保持输入框禁用，等待超时 / 断连事件收尾
            return
        self._enable_prompt(
            "type a message — enter to send, ⌘/⇧/⌥+enter for newline",
            focus=True,
        )

    def _permission_timeout_s(self, event: dict[str, Any]) -> float:
        """解析审批超时字段：事件字段优先，两者都缺失才回退配置默认值。"""
        if "expires_at" not in event and "timeout_s" not in event:
            return max(0.0, float(self._config.permission.timeout_s))
        raw = event.get("timeout_s")
        if raw is None:
            return 0.0
        try:
            return max(0.0, float(raw))
        except (TypeError, ValueError):
            return 0.0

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
                    "tool_name": block.tool_name,
                    "params": block.params,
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

    def _handle_permission_requested(self, event: dict[str, Any]) -> None:
        tool_use_id = str(event.get("tool_use_id", ""))
        tool_name = str(event.get("tool_name", ""))
        param_preview = str(event.get("param_preview", ""))
        try:
            focused_repr = repr(self.focused)
        except Exception:
            focused_repr = "?"
        log.info(
            "permission.requested tool=%s id=%s  app.focused=%s",
            tool_name, tool_use_id, focused_repr,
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

    def _handle_server_permission_denied(self, event: dict[str, Any]) -> None:
        """处理超时或断连等非用户交互触发的 deny。"""
        tool_use_id = str(event.get("tool_use_id", ""))
        decision = str(event.get("decision", "denied"))
        if tool_use_id not in self._pending_permission_blocks:
            return
        perm_block = self._pending_permission_blocks.pop(tool_use_id)
        perm_block.resolve(decision)
        # 按 tool_use_id 精准移除，绝不能误删其他并发审批的控件
        pending_select = self._permission_selects.pop(tool_use_id, None)
        if pending_select is not None:
            pending_select.close()
        self._focus_next_permission()

    # ---- 运行态与输入框 ----

    def _reset_run_state(self) -> None:
        """清空当前 run 的忙碌 / 取消中状态（不直接操作输入框）。"""
        self._busy = False
        self._cancelling = False
        self._current_run_id = None

    def _enable_prompt(self, title: str, *, focus: bool) -> None:
        prompt = self._prompt()
        if prompt is None:
            return
        prompt.disabled = False
        prompt.read_only = False
        prompt.border_title = title
        if focus:
            prompt.focus()

    def _set_idle(self) -> None:
        """回到空闲：清空运行状态并恢复输入框可用与焦点。"""
        self._reset_run_state()
        self._enable_prompt(
            "type a message — enter to send, ⌘/⇧/⌥+enter for newline",
            focus=True,
        )
        self._update_header("ready")

    def _clear_pending_permissions(self, decision: str = "cancelled") -> None:
        """回收全部待审批控件与块（取消 / 关闭 / 断连后服务端不会再接受决策）。"""
        if not self._pending_permission_blocks and not self._permission_selects:
            return
        for tool_use_id, select in list(self._permission_selects.items()):
            self._permission_selects.pop(tool_use_id, None)
            try:
                select.close()
            except Exception:
                log.debug("remove permission select failed tool_use_id=%s", tool_use_id)
        for tool_use_id, block in list(self._pending_permission_blocks.items()):
            self._pending_permission_blocks.pop(tool_use_id, None)
            block.resolve(decision)

    def _finish_pending_tool_blocks(self, *, cancelled: bool = True) -> None:
        self._transcript.finish_pending_tools(cancelled=cancelled)

    def _break_llm(self) -> None:
        self._transcript.finish_stream()

    def _event_is_for_session(self, event: dict[str, Any]) -> bool:
        """旧事件 / 重放事件缺少或不同于当前 session_id 时放行，其余只接受当前会话。"""
        sid = str(event.get("session_id") or "")
        if not sid or not self._session_id or sid == self._session_id:
            return True
        return self._replay_run_id is not None and not self._busy

    def _is_current_run(self, run_id: str) -> bool:
        """缺少 run_id 时按当前状态兜底；未知 run 不匹配正在等待的 run。"""
        if not run_id or self._current_run_id is None:
            return True
        return run_id == self._current_run_id

    # ---- 视图辅助 ----

    def _append(self, widget: Widget) -> None:
        log_view = self.query_one("#log-view", VerticalScroll)
        log_view.mount(widget)
        log_view.scroll_end(animate=False)

    def _mount_permission_select(self, select: PermissionSelect) -> None:
        # 挂载到 Screen 顶层（#prompt 之前），避免 VerticalScroll 争抢焦点。
        self.mount(select, before="#prompt")

    def _prompt(self) -> ChatTextArea | None:
        """安全获取输入框，便于组件测试中未挂载时跳过 UI 操作。"""
        try:
            return self.query_one("#prompt", ChatTextArea)
        except Exception:
            return None

    def _render_ctx_bar(self, pct: float) -> str:
        """兼容旧入口：context 占用率进度条。"""
        return context_bar(pct)

    def _update_header(self, state: str) -> None:
        try:
            header = self.query_one("#header", Label)
        except NoMatches:
            return
        header.update(header_markup(self._host, self._port, self._session_id, state))

    # ---- Socket 生命周期 ----

    async def _socket_loop(self) -> None:
        """读 run 文件认证、订阅事件、断线重连；每次重连重新读取连接信息。"""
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
                self._enable_prompt(
                    "type a message — enter to send, ⌘/⇧/⌥+enter for newline",
                    focus=True,
                )
                self._update_header("ready")
                await client.wait_closed()
            except IpcError as e:
                header.update(f"[bold]DeskAgent[/bold]  [red]subscribe error: {e}[/red]")
            finally:
                self._client = None
                self._session_id = None
                # 断线后挂起的审批 / 工具调用无法再收到后续事件：统一收尾并停止 timer。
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

    # ---- 事件路由 ----

    def _handle_event(self, event: dict[str, Any]) -> None:
        """按 type 路由；捕获异常防止 socket loop 因单个事件崩溃。"""
        try:
            self._handle_event_inner(event)
        except Exception:
            log.exception("_handle_event crashed  event_type=%s", event.get("type", "?"))

    def _handle_event_inner(self, event: dict[str, Any]) -> None:
        event_type = event.get("type", "")
        if event_type == "llm.token":
            self._transcript.append_token(event.get("token", ""))
            return

        # 非 token 事件结束当前流式文本块。
        self._break_llm()

        if event_type == "session.waiting_for_input":
            if not self._event_is_for_session(event):
                return
            if self._cancelling:
                # 兜底：run.finished(cancelled) 未到达 / 未收尾时，waiting 统一清理挂起项。
                self._finish_pending_tool_blocks(cancelled=True)
                self._clear_pending_permissions("cancelled")
            self._set_idle()
            return

        if event_type == "session.closed":
            if not self._event_is_for_session(event):
                return
            self._finish_pending_tool_blocks(cancelled=True)
            self._clear_pending_permissions("cancelled")
            self._reset_run_state()
            prompt = self._prompt()
            if prompt is not None:
                prompt.disabled = True
                prompt.read_only = False
                prompt.border_title = "session closed"
            self._update_header("disconnected")
            return

        if event_type == "run.started":
            run_id = event.get("run_id", "")
            # 仅跟踪当前会话的 run（session_id 为后端新字段，旧事件为空时按当前状态放行）。
            sid = str(event.get("session_id") or "")
            if self._busy and (not sid or not self._session_id or sid == self._session_id):
                self._current_run_id = run_id or None
            self._transcript.render_event(event)
            return

        if event_type == "permission.requested":
            self._handle_permission_requested(event)
            return

        if event_type == "permission.denied":
            self._handle_server_permission_denied(event)
            return

        if event_type == "run.finished":
            self._handle_run_finished(event)

        self._transcript.render_event(event)

    def _handle_run_finished(self, event: dict[str, Any]) -> None:
        """取消事件决定是否收尾本地运行态；展示行由展示器统一渲染。"""
        if event.get("reason") != "cancelled":
            return
        run_id = str(event.get("run_id") or "")
        # 取消是会话级的：主 run 被取消后，子 Agent 的待审批也不会再被服务端接受。
        ours = self._cancelling or (self._busy and self._is_current_run(run_id))
        if ours:
            self._finish_pending_tool_blocks(cancelled=True)
            self._clear_pending_permissions("cancelled")
            self._set_idle()


# TUI 入口：读取配置并启动 DeskTuiApp
def run(config: DeskConfig, replay_run_id: str | None = None) -> None:
    app = DeskTuiApp(config, replay_run_id=replay_run_id)
    app.run()
