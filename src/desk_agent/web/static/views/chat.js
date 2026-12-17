// 聊天视图：会话侧栏 + 消息流（流式 LLM 文本 / 工具卡片 / run 状态）+ 输入框 + 权限审批。

import {
  closeSession,
  compact,
  createSession,
  getState,
  loadHistory,
  loadSkills,
  on,
  onEvent,
  previewPermission,
  respondPermission,
  sendMessage,
  switchSession,
} from "../store.js";
import { el, icon, permissionModal, toolCard } from "../components.js";

const SLASH_COMMANDS = [
  { name: "compact", description: "Compress context window", kind: "command" },
];

// 从 Anthropic content（string 或 blocks 数组）中抽取纯文本
function extractText(content) {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  return content
    .filter((b) => b && b.type === "text")
    .map((b) => b.text || "")
    .join("");
}

export function initChat(root) {
  // ---- 布局 ----
  const sidebar = el("aside", { class: "sidebar" });
  const sidebarHead = el("div", { class: "sidebar-head" },
    el("span", { class: "sidebar-title" }, "Sessions"),
    el("button", {
      type: "button",
      class: "btn btn-primary btn-sm",
      title: "New session",
      onclick: () => doCreateSession(),
    }, icon("plus", 16), el("span", {}, "New")),
  );
  const sessionList = el("div", { class: "session-list" });
  sidebar.append(sidebarHead, sessionList);

  const main = el("div", { class: "chat-main" });
  const runStatus = el("div", { class: "run-status" }, "");
  const messages = el("div", { class: "messages" });
  const inputRow = el("div", { class: "input-row" },
    el("textarea", {
      class: "chat-input",
      placeholder: "Type a message — /skill to invoke, /compact to compress",
      rows: "1",
      "aria-label": "Message",
      role: "combobox",
      "aria-autocomplete": "list",
      "aria-haspopup": "listbox",
      "aria-expanded": "false",
      "aria-controls": "slash-menu",
    }),
    el("button", {
      type: "button",
      class: "btn btn-primary",
      title: "Send message (Enter)",
      onclick: () => doSend(),
    }, icon("send", 17), el("span", {}, "Send")),
    el("button", {
      type: "button",
      class: "btn btn-ghost",
      title: "Compress context",
      onclick: () => doCompact(),
    }, icon("compress", 17), el("span", {}, "Compact")),
  );
  main.append(runStatus, messages, inputRow);

  const layout = el("div", { class: "chat-layout" }, sidebar, main);
  root.appendChild(layout);

  const textarea = inputRow.querySelector(".chat-input");
  const MAX_INPUT_HEIGHT = 200;

  const slashMenu = el("div", {
    class: "slash-menu",
    id: "slash-menu",
    role: "listbox",
    "aria-label": "Slash commands and skills",
    hidden: true,
  });
  const slashList = el("div", { class: "slash-menu-list" });
  slashMenu.append(
    slashList,
    el("div", { class: "slash-menu-foot" },
      el("span", { class: "slash-hint" }, el("kbd", {}, "↑"), el("kbd", {}, "↓"), "Navigate"),
      el("span", { class: "slash-hint" }, el("kbd", {}, "Enter"), el("kbd", {}, "Tab"), "Select"),
      el("span", { class: "slash-hint" }, el("kbd", {}, "Esc"), "Close"),
    ),
  );
  inputRow.appendChild(slashMenu);

  // ---- 内部状态 ----
  let currentAssistant = null;
  let assistantText = "";
  const toolCards = new Map();
  const permEvents = new Map(); // toolUseId -> { evt, sessionId }：待审批事件（含其他会话）
  const openPerms = new Map(); // toolUseId -> { modal, sessionId }：已弹出的弹窗
  let activeRunId = null;

  let slashItems = [];
  let slashIndex = 0;
  let slashDismissed = false;
  let lastSlashQuery = null;

  // 输入框随内容增长（占位提示换行时也不会被裁切），到最大高度后内部滚动。
  function resizeInput() {
    textarea.style.height = "auto";
    const next = Math.min(Math.max(textarea.scrollHeight + 2, 46), MAX_INPUT_HEIGHT);
    textarea.style.height = `${next}px`;
  }

  function slashQuery() {
    const match = /^\/(\S*)$/.exec(textarea.value);
    return match ? match[1] : null;
  }

  function slashCandidates() {
    const items = SLASH_COMMANDS.slice();
    const seen = new Set(items.map((item) => item.name));
    for (const skill of getState().skills || []) {
      const name = typeof skill?.name === "string" ? skill.name : "";
      if (!name || seen.has(name)) continue;
      seen.add(name);
      items.push({
        name,
        description: typeof skill.description === "string" ? skill.description : "",
        kind: "skill",
      });
    }
    return items;
  }

  function syncSlashActive() {
    const options = slashList.querySelectorAll(".slash-item");
    options.forEach((option, index) => {
      const active = index === slashIndex;
      option.classList.toggle("active", active);
      option.setAttribute("aria-selected", active ? "true" : "false");
    });
    const activeNode = options[slashIndex];
    if (!slashItems.length || !activeNode) {
      textarea.removeAttribute("aria-activedescendant");
      return;
    }
    textarea.setAttribute("aria-activedescendant", `slash-option-${slashIndex}`);
    const listRect = slashList.getBoundingClientRect();
    const itemRect = activeNode.getBoundingClientRect();
    if (itemRect.top < listRect.top) {
      slashList.scrollTop -= listRect.top - itemRect.top + 4;
    } else if (itemRect.bottom > listRect.bottom) {
      slashList.scrollTop += itemRect.bottom - listRect.bottom + 4;
    }
  }

  function closeSlashMenu() {
    lastSlashQuery = null;
    slashMenu.hidden = true;
    textarea.setAttribute("aria-expanded", "false");
    textarea.removeAttribute("aria-activedescendant");
  }

  function renderSlashMenu() {
    const query = slashQuery();
    if (query === null || slashDismissed) {
      closeSlashMenu();
      return;
    }
    const normalized = query.toLowerCase();
    if (normalized !== lastSlashQuery) {
      slashIndex = 0;
      lastSlashQuery = normalized;
    }
    const matches = slashCandidates().filter((item) =>
      !normalized || item.name.toLowerCase().includes(normalized));
    // 前缀匹配优先，其余子串匹配保持原顺序，避免输入 /re 时误选包含 re 的其他 Skill。
    slashItems = normalized
      ? [
          ...matches.filter((item) => item.name.toLowerCase().startsWith(normalized)),
          ...matches.filter((item) => !item.name.toLowerCase().startsWith(normalized)),
        ]
      : matches;
    if (!slashItems.length) {
      slashIndex = 0;
      slashList.replaceChildren(
        el("div", { class: "slash-empty" }, `No commands match "/${query}".`),
      );
    } else {
      if (slashIndex >= slashItems.length) slashIndex = 0;
      slashList.replaceChildren(...slashItems.map((item, index) => {
        const active = index === slashIndex;
        return el("button", {
          type: "button",
          class: "slash-item" + (active ? " active" : ""),
          role: "option",
          id: `slash-option-${index}`,
          "aria-selected": active ? "true" : "false",
          tabindex: "-1",
          onmousedown: (e) => e.preventDefault(),
          onmouseenter: () => {
            if (slashIndex !== index) {
              slashIndex = index;
              syncSlashActive();
            }
          },
          onclick: () => chooseSlashItem(item),
        },
          el("span", { class: "slash-item-icon", "aria-hidden": "true" },
            icon(item.kind === "command" ? "compress" : "sparkles", 17),
          ),
          el("span", { class: "slash-item-text" },
            el("span", { class: "slash-item-name" },
              el("span", { class: "slash-prefix" }, "/"),
              item.name,
            ),
            el("span", { class: "slash-item-desc" }, item.description || "No description"),
          ),
          el("span", { class: "slash-item-kind" }, item.kind === "command" ? "Command" : "Skill"),
        );
      }));
    }
    slashMenu.hidden = false;
    textarea.setAttribute("aria-expanded", "true");
    syncSlashActive();
  }

  function chooseSlashItem(item) {
    textarea.value = `/${item.name} `;
    slashDismissed = false;
    slashIndex = 0;
    closeSlashMenu();
    resizeInput();
    textarea.focus();
    textarea.setSelectionRange(textarea.value.length, textarea.value.length);
  }

  function setSlashIndex(index) {
    if (!slashItems.length) return;
    slashIndex = (index + slashItems.length) % slashItems.length;
    syncSlashActive();
  }

  function handleInput() {
    resizeInput();
    slashDismissed = false;
    const opening = slashMenu.hidden && slashQuery() !== null;
    renderSlashMenu();
    if (opening) loadSkills().catch(() => {});
  }

  function onDocumentPointerDown(e) {
    if (slashMenu.hidden) return;
    if (e.target === textarea || slashMenu.contains(e.target)) return;
    slashDismissed = true;
    closeSlashMenu();
  }

  textarea.addEventListener("input", handleInput);
  textarea.addEventListener("blur", () => {
    slashDismissed = true;
    closeSlashMenu();
  });
  document.addEventListener("pointerdown", onDocumentPointerDown);
  window.addEventListener("resize", resizeInput);
  resizeInput();
  requestAnimationFrame(resizeInput);
  loadSkills().catch(() => {});

  function scrollToBottom() {
    messages.scrollTop = messages.scrollHeight;
  }

  function breakAssistant() {
    currentAssistant = null;
    assistantText = "";
  }

  function appendAssistantToken(token) {
    if (!currentAssistant) {
      currentAssistant = el("div", { class: "msg assistant" });
      messages.appendChild(currentAssistant);
    }
    assistantText += token;
    currentAssistant.textContent = assistantText;
    scrollToBottom();
  }

  function appendBlock(node) {
    breakAssistant();
    messages.appendChild(node);
    scrollToBottom();
    return node;
  }

  function setRunStatus(text, kind = "") {
    runStatus.textContent = text;
    runStatus.className = "run-status" + (kind ? " run-status-" + kind : "");
  }

  // ---- 输入处理 ----
  function doSend() {
    const content = textarea.value.trim();
    if (!content) return;
    const sid = getState().currentSessionId;
    if (!sid) {
      setRunStatus("No active session — create one first", "err");
      return;
    }
    if (getState().busy) {
      setRunStatus("Agent is busy…", "warn");
      return;
    }
    if (content === "/compact") {
      textarea.value = "";
      slashDismissed = false;
      closeSlashMenu();
      resizeInput();
      doCompact();
      return;
    }
    textarea.value = "";
    slashDismissed = false;
    closeSlashMenu();
    resizeInput();
    // 乐观渲染用户消息
    appendBlock(el("div", { class: "msg user" }, content));
    setRunStatus("running…", "warn");
    sendMessage(content).catch((e) => {
      setRunStatus("send error: " + e.message, "err");
    });
  }

  async function doCompact() {
    const sid = getState().currentSessionId;
    if (!sid) return;
    appendBlock(el("div", { class: "line system" }, "⚡ compacting context…"));
    try {
      const r = await compact();
      if (r) {
        appendBlock(el("div", { class: "line ok" },
          `⚡ Context compacted — summary=${r.summary_tokens} tokens, saved≈${r.saved_tokens}`));
      }
    } catch (e) {
      appendBlock(el("div", { class: "line err" }, "compact error: " + e.message));
    }
  }

  async function doCreateSession() {
    try {
      await createSession();
    } catch (e) {
      setRunStatus("create error: " + e.message, "err");
    }
  }

  function doSwitchSession(sessionId) {
    if (getState().currentSessionId === sessionId) return;
    switchSession(sessionId);
  }

  async function doCloseSession(sessionId) {
    try {
      await closeSession(sessionId);
    } catch (e) {
      setRunStatus("close error: " + e.message, "err");
    }
  }

  // ---- 权限审批：按会话排队，切换会话时只显示当前会话的弹窗 ----
  function permSid(evt) {
    return String(evt.session_id || getState().currentSessionId || "");
  }

  function recordPerm(evt) {
    const sid = permSid(evt);
    if (!sid) return;
    permEvents.set(String(evt.tool_use_id), { evt, sessionId: sid });
    renderSessions();
  }

  function dropPerm(toolUseId) {
    const key = String(toolUseId);
    const had = permEvents.delete(key);
    const open = openPerms.get(key);
    if (open) {
      open.modal.close();
      openPerms.delete(key);
    }
    if (had || open) renderSessions();
  }

  function openPerm(evt) {
    const key = String(evt.tool_use_id);
    if (openPerms.has(key) || !permEvents.has(key)) return;
    const sid = permSid(evt);
    const modal = permissionModal(evt, async (toolUseId, decision) => {
      await respondPermission(toolUseId, decision);
      // 提交成功即视为已处理，避免切换会话后再次弹出
      permEvents.delete(String(toolUseId));
      openPerms.delete(String(toolUseId));
      renderSessions();
    }, () => previewPermission(evt.tool_use_id, evt.tool_name, evt.params, sid));
    document.body.appendChild(modal.overlay);
    modal.focus();
    openPerms.set(key, { modal, sessionId: sid });
  }

  // 会话切换时：关闭其他会话的弹窗，弹出当前会话待审批的请求
  function syncPermModals() {
    const sid = getState().currentSessionId;
    for (const [key, open] of [...openPerms]) {
      if (open.sessionId !== sid) {
        open.modal.close();
        openPerms.delete(key);
      }
    }
    if (!sid) return;
    for (const [key, entry] of [...permEvents]) {
      if (entry.sessionId === sid && !openPerms.has(key)) openPerm(entry.evt);
    }
  }

  // 输入框快捷键：补全菜单优先处理方向键 / Enter / Tab / Esc；
  // 菜单关闭时 Enter 发送，Shift/Ctrl+Enter 换行。
  textarea.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (!slashMenu.hidden) {
      if ((e.key === "ArrowDown" || e.key === "ArrowUp") && slashItems.length) {
        e.preventDefault();
        setSlashIndex(slashIndex + (e.key === "ArrowDown" ? 1 : -1));
        return;
      }
      if ((e.key === "Enter" || (e.key === "Tab" && !e.shiftKey)) && slashItems.length) {
        e.preventDefault();
        chooseSlashItem(slashItems[slashIndex]);
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        slashDismissed = true;
        closeSlashMenu();
        return;
      }
    }
    if (e.key === "Enter" && !e.shiftKey && !e.ctrlKey && !e.metaKey) {
      e.preventDefault();
      doSend();
    }
  });

  // ---- 历史渲染 ----
  function renderHistory(messagesList) {
    for (const m of messagesList) {
      if (m.role === "user") {
        appendBlock(el("div", { class: "msg user" }, extractText(m.content)));
      } else if (m.role === "assistant") {
        if (typeof m.content === "string") {
          if (m.content) appendBlock(el("div", { class: "msg assistant" }, m.content));
        } else if (Array.isArray(m.content)) {
          for (const block of m.content) {
            if (!block) continue;
            if (block.type === "text" && block.text) {
              appendBlock(el("div", { class: "msg assistant" }, block.text));
            } else if (block.type === "tool_use") {
              const card = toolCard(block.name, block.input);
              card.root.open = false;
              appendBlock(card.root);
            }
          }
        }
      }
    }
  }

  // ---- 侧栏渲染 ----
  function renderSessions() {
    const { sessions, currentSessionId } = getState();
    sessionList.replaceChildren();
    if (!sessions.length) {
      sessionList.appendChild(el("div", { class: "session-empty" }, "No sessions yet. Use New to start one."));
    }
    for (const s of sessions) {
      const title = s.title || s.id;
      const pending = [...permEvents.values()].filter((p) => p.sessionId === s.id).length;
      const active = s.id === currentSessionId;
      const item = el("div", {
        class: "session-item" + (active ? " active" : ""),
      },
        el("button", {
          type: "button",
          class: "session-select",
          "aria-current": active ? "true" : null,
          onclick: () => doSwitchSession(s.id),
        },
          el("span", { class: "session-title" }, title),
          el("span", { class: "session-meta" },
            `${s.run_count} runs · ${s.status}`,
            pending
              ? el("span", { class: "session-meta-pending" }, ` · ${pending} 待审批`)
              : null,
          ),
        ),
        el("button", {
          type: "button",
          class: "session-close",
          title: "Close session",
          "aria-label": `Close session: ${title}`,
          onclick: (e) => { e.stopPropagation(); doCloseSession(s.id); },
        }, icon("x", 15)),
      );
      sessionList.appendChild(item);
    }
  }

  // 当前会话变化时（含初始选中/新建）加载历史
  let loadedSessionId = null;
  async function loadCurrentSession(sessionId) {
    messages.replaceChildren();
    breakAssistant();
    toolCards.clear();
    setRunStatus("");
    if (!sessionId) {
      syncPermModals();
      return;
    }
    try {
      const data = await loadHistory(sessionId);
      renderHistory(data.messages || []);
    } catch (e) {
      appendBlock(el("div", { class: "line err" }, "history error: " + e.message));
    }
    syncPermModals();
  }

  // ---- daemon 事件处理 ----
  function handleEvent(evt) {
    const t = evt.type;
    if (t === "llm.token") {
      appendAssistantToken(evt.token || "");
      return;
    }
    // 非 token 事件：结束当前流式块
    breakAssistant();

    switch (t) {
      case "session.message_received":
        // 已乐观渲染，跳过（多客户端场景可在此同步）
        break;

      case "skill.invoked": {
        const args = evt.arguments ? "  " + evt.arguments : "";
        // via=catalog 表示模型判断后加载；via=explicit 表示用户输入 /name
        const label = evt.via === "catalog"
          ? `skill: ${evt.skill_name}`
          : `/${evt.skill_name}`;
        appendBlock(el("div", { class: "line skill" }, `${label}${args}`));
        break;
      }

      case "run.started":
        activeRunId = evt.run_id;
        appendBlock(el("div", { class: "line run" },
          "run ", el("span", { class: "mono" }, evt.run_id),
          evt.goal ? "  " + evt.goal.slice(0, 96) : ""));
        setRunStatus("run " + (evt.run_id || "").slice(0, 8) + " — step 0", "warn");
        break;

      case "step.started":
        if (evt.run_id && evt.run_id !== activeRunId) break;
        appendBlock(el("div", { class: "line step" }, "step " + evt.step));
        setRunStatus("run " + (activeRunId || "").slice(0, 8) + " — step " + evt.step, "warn");
        break;

      case "tool.call_started": {
        const card = toolCard(evt.tool_name, evt.params);
        toolCards.set(String(evt.tool_use_id), card);
        appendBlock(card.root);
        break;
      }

      case "tool.call_finished": {
        const card = toolCards.get(String(evt.tool_use_id));
        if (card) {
          card.finish(evt.output, evt.elapsed_ms);
          toolCards.delete(String(evt.tool_use_id));
        }
        break;
      }

      case "tool.call_failed": {
        const card = toolCards.get(String(evt.tool_use_id));
        if (card) {
          card.fail(evt.error_message, evt.elapsed_ms);
          toolCards.delete(String(evt.tool_use_id));
        }
        break;
      }

      case "llm.usage": {
        const pct = Math.round((evt.context_pct || 0) * 100);
        appendBlock(el("div", { class: "line usage" },
          `tokens in=${evt.input_tokens} out=${evt.output_tokens} cache=${evt.cache_read_input_tokens} ctx=${pct}%`));
        break;
      }

      case "context.compacted":
        appendBlock(el("div", { class: "line ok" },
          `⚡ Context compacted — original≈${evt.original_tokens} → summary=${evt.summary_tokens}`));
        break;

      case "run.finished": {
        activeRunId = null;
        setRunStatus("");
        if (evt.status === "success") {
          appendBlock(el("div", { class: "line ok" }, `✓ completed — ${evt.steps} steps`));
        } else {
          const reason = evt.reason ? "  " + evt.reason : "";
          appendBlock(el("div", { class: "line err" }, `✗ failed${reason} — ${evt.steps} steps`));
        }
        break;
      }

      case "permission.requested": {
        recordPerm(evt);
        if (permSid(evt) === getState().currentSessionId) openPerm(evt);
        break;
      }

      case "permission.denied": {
        dropPerm(evt.tool_use_id);
        if (!evt.session_id || evt.session_id === getState().currentSessionId) {
          appendBlock(el("div", { class: "line muted" }, `✗ permission denied (${evt.decision})`));
        }
        break;
      }

      case "permission.granted": {
        dropPerm(evt.tool_use_id);
        if (!evt.session_id || evt.session_id === getState().currentSessionId) {
          appendBlock(el("div", { class: "line ok" }, `✓ permission granted (${evt.decision})`));
        }
        break;
      }

      case "log.line": {
        if (evt.level === "ERROR" || evt.level === "WARNING") {
          appendBlock(el("div", { class: "line muted" },
            `${evt.level} ${evt.message || ""}`));
        }
        break;
      }

      default:
        break;
    }
  }

  function onState() {
    renderSessions();
    if (!slashMenu.hidden) renderSlashMenu();
    const sid = getState().currentSessionId;
    if (sid !== loadedSessionId) {
      loadedSessionId = sid;
      loadCurrentSession(sid);
    }
  }

  const offEvent = onEvent(handleEvent);
  const offState = on("state", onState);

  // 初始渲染
  renderSessions();

  return () => {
    window.removeEventListener("resize", resizeInput);
    document.removeEventListener("pointerdown", onDocumentPointerDown);
    offEvent();
    offState();
    for (const open of openPerms.values()) open.modal.close();
    openPerms.clear();
    permEvents.clear();
    root.removeChild(layout);
  };
}
