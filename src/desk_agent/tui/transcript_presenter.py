"""把 daemon 的展示类事件投影为 TUI 记录流。

展示器只维护与「如何显示」有关的状态（流式块、未完成工具块、子 Agent 计时），
不处理会话生命周期、权限决策或 IPC，因此可以独立于 ``DeskTuiApp`` 演进。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from textual.widget import Widget
from textual.widgets import Static

from desk_agent.tui.formatting import context_bar, preview
from desk_agent.tui.transcript_widgets import LLMStreamBlock, ToolCallBlock


class TuiTranscriptPresenter:
    """将展示类事件渲染到日志视图，并追踪未完成的工具 / 子 Agent。"""

    def __init__(self, append: Callable[[Widget], None]) -> None:
        self._append = append
        self._current_llm: LLMStreamBlock | None = None
        self._pending_tool_blocks: dict[str, ToolCallBlock] = {}
        self._subagent_run_ids: dict[str, str] = {}
        self._subagent_start_times: dict[str, float] = {}
        self._last_context_pct = 0.0

    @property
    def pending_tool_blocks(self) -> dict[str, ToolCallBlock]:
        """未完成工具块；由宿主在断连 / 取消等生命周期节点统一收尾。"""
        return self._pending_tool_blocks

    @property
    def last_context_pct(self) -> float:
        return self._last_context_pct

    @last_context_pct.setter
    def last_context_pct(self, value: float) -> None:
        self._last_context_pct = value

    def append_token(self, token: str) -> None:
        if self._current_llm is None:
            self._current_llm = LLMStreamBlock()
            self._append(self._current_llm)
        self._current_llm.append_token(token)

    def finish_stream(self) -> None:
        """结束当前流式块；下一个 token 会开启新块。"""
        if self._current_llm is not None:
            self._current_llm.finalize_markdown()
        self._current_llm = None

    def finish_pending_tools(self, *, cancelled: bool = True) -> None:
        """收尾仍挂起的工具块（取消后服务端可能不再补发结果事件）。"""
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

    def render_event(self, event: dict[str, Any]) -> bool:
        """渲染一个非流式、非权限类事件；返回是否识别该事件。"""
        event_type = event.get("type", "")
        if event_type == "run.started":
            self._render_run_started(event)
        elif event_type == "skill.invoked":
            self._render_skill_invoked(event)
        elif event_type == "subagent.started":
            self._render_subagent_started(event)
        elif event_type == "subagent.finished":
            self._render_subagent_finished(event)
        elif event_type == "step.started":
            self._render_step_started(event)
        elif event_type == "tool.call_started":
            self._render_tool_started(event)
        elif event_type == "tool.call_finished":
            self._render_tool_finished(event)
        elif event_type == "tool.call_failed":
            self._render_tool_failed(event)
        elif event_type == "run.finished":
            self._render_run_finished(event)
        elif event_type == "llm.usage":
            self._render_usage(event)
        elif event_type == "context.compacted":
            self._render_context_compacted(event)
        elif event_type == "log.line":
            self._render_log_line(event)
        else:
            return False
        return True

    def _render_run_started(self, event: dict[str, Any]) -> None:
        run_id = event.get("run_id", "")
        goal = event.get("goal", "")
        self._append(Static(
            f"[dim]run[/dim]  [cyan]{run_id}[/cyan]  [dim]{preview(goal, 96)}[/dim]",
            classes="run-header",
        ))

    def _render_skill_invoked(self, event: dict[str, Any]) -> None:
        skill_name = event.get("skill_name", "")
        arguments = event.get("arguments", "")
        args_preview = preview(arguments, 80) if arguments else ""
        args_part = f"  [dim]{args_preview}[/dim]" if args_preview else ""
        # via=catalog 表示模型判断后加载；via=explicit 表示用户输入 /name
        if event.get("via", "explicit") == "catalog":
            label = f"[bold cyan]skill[/bold cyan]  [cyan]{skill_name}[/cyan]"
        else:
            label = f"[bold cyan]/{skill_name}[/bold cyan]"
        self._append(Static(f"{label}{args_part}", classes="log-line"))

    def _render_subagent_started(self, event: dict[str, Any]) -> None:
        run_id = event.get("run_id", "")
        description = event.get("description", "")
        self._subagent_run_ids[run_id] = description
        self._subagent_start_times[run_id] = time.monotonic()
        short_id = run_id[:8] if len(run_id) >= 8 else run_id
        self._append(Static(
            f"[dim]┌─[/dim] [cyan]{preview(description, 72)}[/cyan]  [dim]{short_id}[/dim]",
            classes="log-line",
        ))

    def _render_subagent_finished(self, event: dict[str, Any]) -> None:
        run_id = event.get("run_id", "")
        status = event.get("status", "")
        description = self._subagent_run_ids.pop(run_id, event.get("description", ""))
        start = self._subagent_start_times.pop(run_id, None)
        elapsed = f"  [dim]{time.monotonic() - start:.1f}s[/dim]" if start is not None else ""
        desc_part = f"[cyan]{preview(description, 72)}[/cyan]{elapsed}"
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

    def _render_step_started(self, event: dict[str, Any]) -> None:
        if event.get("run_id", "") in self._subagent_run_ids:
            return
        step = event.get("step", "")
        self._append(Static(
            f"[dim]step {step}[/dim]",
            classes="step-divider",
        ))

    def _render_tool_started(self, event: dict[str, Any]) -> None:
        tool_use_id = str(event.get("tool_use_id", ""))
        tool_name = str(event.get("tool_name", ""))
        params = event.get("params") or {}
        block = ToolCallBlock(tool_name, params)
        if event.get("run_id", "") in self._subagent_run_ids:
            block.styles.padding = (0, 2, 0, 6)
        self._pending_tool_blocks[tool_use_id] = block
        self._append(block)

    def _render_tool_finished(self, event: dict[str, Any]) -> None:
        tool_use_id = str(event.get("tool_use_id", ""))
        elapsed_ms = int(event.get("elapsed_ms") or 0)
        output = str(event.get("output") or "")
        if tool_use_id in self._pending_tool_blocks:
            block = self._pending_tool_blocks.pop(tool_use_id)
            block.set_result(output, elapsed_ms)

    def _render_tool_failed(self, event: dict[str, Any]) -> None:
        tool_use_id = str(event.get("tool_use_id", ""))
        elapsed_ms = int(event.get("elapsed_ms") or 0)
        error_msg = str(event.get("error_message") or "")
        error_class = str(event.get("error_class") or "")
        if tool_use_id in self._pending_tool_blocks:
            block = self._pending_tool_blocks.pop(tool_use_id)
            block.set_result(
                error_msg,
                elapsed_ms,
                is_error=True,
                cancelled=error_class == "cancelled",
            )

    def _render_run_finished(self, event: dict[str, Any]) -> None:
        status = event.get("status", "")
        steps = event.get("steps", 0)
        reason = event.get("reason") or ""
        if status == "success":
            self._append(Static(
                f"[bold green]✓ completed[/bold green]  [dim]{steps} steps[/dim]",
                classes="run-ok",
            ))
        elif reason == "cancelled":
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

    def _render_usage(self, event: dict[str, Any]) -> None:
        if event.get("run_id", "") in self._subagent_run_ids:
            return
        pct = float(event.get("context_pct") or 0.0)
        self._last_context_pct = pct
        bar = context_bar(pct)
        self._append(Static(
            f"[dim]  tokens  "
            f"in={event.get('input_tokens')} "
            f"out={event.get('output_tokens')} "
            f"cache={event.get('cache_read_input_tokens')}[/dim]"
            f"  {bar}",
            classes="usage",
        ))

    def _render_context_compacted(self, event: dict[str, Any]) -> None:
        original = event.get("original_tokens", 0)
        summary = event.get("summary_tokens", 0)
        self._last_context_pct = 0.0
        self._append(Static(
            f"[bold cyan]⚡ Context compacted[/bold cyan]"
            f"  [dim]original≈{original} tokens → summary={summary} tokens[/dim]",
            classes="log-line",
        ))

    def _render_log_line(self, event: dict[str, Any]) -> None:
        level = event.get("level", "INFO")
        color = "bold red" if level == "ERROR" else ("yellow" if level == "WARNING" else "dim")
        self._append(Static(
            f"[{color}]{level}[/{color}]  "
            f"[dim]{event.get('source', '')}[/dim]  {event.get('message', '')}",
            classes="log-line",
        ))
