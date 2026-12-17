// 聊天记录流的 DOM 渲染：助手流式文本、工具卡片、步骤行与消息历史。
// 只负责「把事件画出来」，不持有运行态、权限队列或网络状态。

import { el, toolCard } from "../../components.js";
import { extractText } from "./helpers.js";


export class ChatTranscript {
  constructor(container) {
    this.container = container;
    this.currentAssistant = null;
    this.assistantText = "";
    this.toolCards = new Map();
  }

  scrollToBottom() {
    this.container.scrollTop = this.container.scrollHeight;
  }

  breakAssistant() {
    this.currentAssistant = null;
    this.assistantText = "";
  }

  appendAssistantToken(token) {
    if (!this.currentAssistant) {
      this.currentAssistant = el("div", { class: "msg assistant" });
      this.container.appendChild(this.currentAssistant);
    }
    this.assistantText += token;
    this.currentAssistant.textContent = this.assistantText;
    this.scrollToBottom();
  }

  appendBlock(node) {
    this.breakAssistant();
    this.container.appendChild(node);
    this.scrollToBottom();
    return node;
  }

  appendLine(text, kind = "") {
    if (typeof text === "string") {
      return this.appendBlock(el("div", { class: "line" + (kind ? " " + kind : "") }, text));
    }
    return this.appendBlock(el("div", { class: "line" + (kind ? " " + kind : "") }, ...text));
  }

  appendUserMessage(content) {
    return this.appendBlock(el("div", { class: "msg user" }, content));
  }

  clear() {
    this.container.replaceChildren();
    this.breakAssistant();
    this.toolCards.clear();
  }

  // ---- 历史回放 ----

  renderHistory(messagesList) {
    for (const m of messagesList) {
      if (m.role === "user") {
        this.appendUserMessage(extractText(m.content));
      } else if (m.role === "assistant") {
        if (typeof m.content === "string") {
          if (m.content) this.appendBlock(el("div", { class: "msg assistant" }, m.content));
        } else if (Array.isArray(m.content)) {
          for (const block of m.content) {
            if (!block) continue;
            if (block.type === "text" && block.text) {
              this.appendBlock(el("div", { class: "msg assistant" }, block.text));
            } else if (block.type === "tool_use") {
              const card = toolCard(block.name, block.input);
              card.root.open = false;
              this.appendBlock(card.root);
            }
          }
        }
      }
    }
  }

  // ---- 运行事件 ----

  renderRunStarted(evt, { replay = false } = {}) {
    if (replay && evt.goal) {
      // 事件日志没有 session.message_received；按 run 的 goal 还原用户消息气泡。
      this.appendUserMessage(evt.goal);
    }
    this.appendBlock(el("div", { class: "line run" },
      "run ", el("span", { class: "mono" }, evt.run_id),
      evt.goal ? "  " + evt.goal.slice(0, 96) : ""));
  }

  renderStep(step) {
    this.appendBlock(el("div", { class: "line step" }, "step " + step));
  }

  renderSkillInvoked(evt) {
    const args = evt.arguments ? "  " + evt.arguments : "";
    // via=catalog 表示模型判断后加载；via=explicit 表示用户输入 /name
    const label = evt.via === "catalog"
      ? `skill: ${evt.skill_name}`
      : `/${evt.skill_name}`;
    this.appendBlock(el("div", { class: "line skill" }, `${label}${args}`));
  }

  startTool(evt) {
    const card = toolCard(evt.tool_name, evt.params);
    this.toolCards.set(String(evt.tool_use_id), card);
    this.appendBlock(card.root);
  }

  finishTool(evt) {
    const key = String(evt.tool_use_id);
    const card = this.toolCards.get(key);
    if (card) {
      card.finish(evt.output, evt.elapsed_ms);
      this.toolCards.delete(key);
    }
  }

  failTool(evt) {
    const key = String(evt.tool_use_id);
    const card = this.toolCards.get(key);
    if (!card) return;
    if (evt.error_class === "cancelled") {
      card.cancel(evt.error_message || "Cancelled by user.", evt.elapsed_ms);
    } else {
      card.fail(evt.error_message, evt.elapsed_ms);
    }
    this.toolCards.delete(key);
  }

  cancelPendingTools() {
    // 旧数据 / 丢事件时兜底：把仍处于运行态的工具卡片收尾为 Cancelled。
    for (const [toolUseId, card] of [...this.toolCards]) {
      card.cancel("Cancelled by user.");
      this.toolCards.delete(toolUseId);
    }
  }

  renderUsage(evt) {
    const pct = Math.round((evt.context_pct || 0) * 100);
    this.appendBlock(el("div", { class: "line usage" },
      `tokens in=${evt.input_tokens} out=${evt.output_tokens} cache=${evt.cache_read_input_tokens} ctx=${pct}%`));
  }

  renderContextCompacted(evt) {
    this.appendBlock(el("div", { class: "line ok" },
      `⚡ Context compacted — original≈${evt.original_tokens} → summary=${evt.summary_tokens}`));
  }

  renderRunFinished(evt) {
    const isCancelled = evt.reason === "cancelled" || evt.status === "cancelled";
    const steps = Number.isFinite(Number(evt.steps)) ? Number(evt.steps) : null;
    const stepsText = steps === null ? "" : ` after ${steps} steps`;
    if (evt.status === "success") {
      this.appendBlock(el("div", { class: "line ok" }, `✓ completed — ${evt.steps} steps`));
    } else if (isCancelled) {
      // 用户主动结束：友好的 stopped 行，不按普通失败展示。
      this.appendBlock(el("div", { class: "line stopped" },
        `■ stopped — run cancelled${stepsText}`));
    } else {
      const reason = evt.reason ? "  " + evt.reason : "";
      this.appendBlock(el("div", { class: "line err" },
        `✗ failed${reason} — ${evt.steps} steps`));
    }
  }

  renderPermissionDecision(granted, decision) {
    if (granted) {
      this.appendBlock(el("div", { class: "line ok" }, `✓ permission granted (${decision})`));
    } else {
      this.appendBlock(el("div", { class: "line muted" }, `✗ permission denied (${decision})`));
    }
  }

  renderLogLine(evt) {
    if (evt.level === "ERROR" || evt.level === "WARNING") {
      this.appendBlock(el("div", { class: "line muted" },
        `${evt.level} ${evt.message || ""}`));
    }
  }
}
