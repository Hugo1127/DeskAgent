// 聊天视图：会话侧栏 + 消息流（流式 LLM 文本 / 工具卡片 / run 状态）+ 输入框 + 权限审批。

import {
  cancelRun,
  closeSession,
  compact,
  createSession,
  getState,
  loadHistory,
  loadSkills,
  loadTimeline,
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

// Stop 请求的竞态重试参数：/cancel 可能先于 send_message 到达而返回 cancelled=false，
// 此时保持 stopping，短延迟重试（初次 + 2 次；期间若 run.started 到达再额外给 2 次机会）。
const STOP_RETRY_DELAY_MS = 160;
const STOP_BASE_ATTEMPTS = 3;
const STOP_EXTRA_ATTEMPTS = 2;
const STOP_RECONCILE_DELAY_MS = 4000;

// 从 Anthropic content（string 或 blocks 数组）中抽取纯文本
function extractText(content) {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  return content
    .filter((b) => b && b.type === "text")
    .map((b) => b.text || "")
    .join("");
}

// 事件指纹（键排序）用于快照与加载期间实时缓冲的去重。
function stableStringify(value) {
  if (Array.isArray(value)) return "[" + value.map(stableStringify).join(",") + "]";
  if (value && typeof value === "object") {
    return "{" + Object.keys(value).sort().map((key) =>
      JSON.stringify(key) + ":" + stableStringify(value[key])).join(",") + "}";
  }
  return JSON.stringify(value);
}

function eventKey(evt) {
  return stableStringify(evt);
}

function eventBelongsToSession(evt, sessionId, runIds) {
  if (!evt || typeof evt !== "object") return false;
  if (evt.session_id) return String(evt.session_id) === String(sessionId);
  if (evt.run_id) return runIds.has(String(evt.run_id));
  return false;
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

  // 发送 / 停止共用一个圆形按钮：空闲为发送箭头；运行中为旋转进度环 + 停止方块；
  // 停止请求进行中（stopping）禁用按钮防止重复请求。固定尺寸避免按钮宽度跳动。
  const sendBtn = el("button", {
    type: "button",
    class: "btn btn-primary send-btn",
    "data-mode": "idle",
    title: "Send message (Enter)",
    "aria-label": "Send message",
    onclick: () => onSendButtonClick(),
  },
    el("span", { class: "send-glyph send-glyph-idle", "aria-hidden": "true" }, icon("send", 18)),
    el("span", { class: "send-glyph send-glyph-run", "aria-hidden": "true" },
      el("span", { class: "send-spinner" }),
      el("span", { class: "send-stop-square" }),
    ),
  );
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
    sendBtn,
    el("button", {
      type: "button",
      class: "btn btn-ghost compact-btn",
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
  let sessionRunIds = new Set();
  let awaitingOwnRun = false;
  let loadingSession = false;
  let pendingLiveEvents = [];
  let loadRequestSeq = 0;
  let stopPending = false; // 当前视图已发起 Stop、等待服务端收尾（stopping 防重复）
  let stopPromise = null; // 正在进行的 Stop 流程（共享给弹窗内 Stop run，避免并发 cancel）
  let sendSeq = 0; // 发送代次：同一视图内旧 send 的迟到响应不得污染新一次发送
  let runEpoch = 0; // 运行代次：run 结束 / 新发送时递增，使旧的 stop 异步流程失效
  let runStartedCounter = 0; // 每次实时 run.started 递增，供 Stop 竞态重试判断
  let viewToken = 0; // 视图/会话代次：丢弃切换会话或卸载后旧异步响应
  let disposed = false;
  let reconcileTimer = null;
  const runningBySession = new Map(); // sessionId -> runId（侧栏运行指示 + 快照兜底）
  const runOwners = new Map(); // runId -> sessionId（过滤其他会话的 run.finished）
  let lastSessionsRef = null;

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

  // ---- 运行状态（按当前会话）与发送/停止 ----
  function isRunBusy() {
    return Boolean(activeRunId) || awaitingOwnRun;
  }

  function clearReconcileTimer() {
    if (reconcileTimer !== null) {
      clearTimeout(reconcileTimer);
      reconcileTimer = null;
    }
  }

  function isCurrentView(token, sessionId) {
    return !disposed && token === viewToken && getState().currentSessionId === sessionId;
  }

  function runStatusIsTransient() {
    const text = runStatus.textContent || "";
    return text === "running…" || text.startsWith("stopping run") ||
      text.startsWith("Stop requested") || text.startsWith("Stop not confirmed");
  }

  function updateRunButton() {
    const mode = stopPending ? "stopping" : isRunBusy() ? "running" : "idle";
    sendBtn.dataset.mode = mode;
    sendBtn.disabled = mode === "stopping";
    sendBtn.classList.toggle("is-running", mode === "running");
    sendBtn.classList.toggle("is-stopping", mode === "stopping");
    if (mode === "idle") {
      sendBtn.title = "Send message (Enter)";
      sendBtn.setAttribute("aria-label", "Send message");
      sendBtn.removeAttribute("aria-busy");
    } else if (mode === "stopping") {
      sendBtn.title = "Stopping run…";
      sendBtn.setAttribute("aria-label", "Stopping run…");
      sendBtn.setAttribute("aria-busy", "true");
    } else {
      sendBtn.title = "Stop run";
      sendBtn.setAttribute("aria-label", "Stop run");
      sendBtn.setAttribute("aria-busy", "true");
    }
  }

  function updateRunUi() {
    updateRunButton();
    renderSessions();
  }

  function forgetRun(runId) {
    if (!runId) return;
    const target = String(runId);
    for (const [sid, rid] of [...runningBySession]) {
      if (String(rid) === target) runningBySession.delete(sid);
    }
    runOwners.delete(target);
  }

  // 用 timeline.active_run_id 校正当前视图运行态（取消 / 发送失败 / 事件丢失的兜底）。
  // 返回 "active" | "idle" | "starting" | null（无法判断）。
  async function reconcileRunState(token, sid, expectedEpoch = runEpoch) {
    const seenActive = activeRunId;
    let timeline = null;
    try {
      timeline = await loadTimeline(sid);
    } catch {
      return null;
    }
    if (!isCurrentView(token, sid) || expectedEpoch !== runEpoch) return null;
    if (!timeline || !Object.prototype.hasOwnProperty.call(timeline, "active_run_id")) return null;
    // 期间若有新的 run.started，忽略这份可能更旧的快照
    if (activeRunId && activeRunId !== seenActive) return null;
    const aid = timeline.active_run_id ? String(timeline.active_run_id) : "";
    if (aid) {
      activeRunId = aid;
      sessionRunIds.add(aid);
      runningBySession.set(sid, aid);
      updateRunUi();
      return "active";
    }
    if (awaitingOwnRun) return "starting";
    activeRunId = null;
    stopPending = false;
    forgetRun(seenActive);
    runningBySession.delete(sid);
    if (runStatusIsTransient()) setRunStatus("");
    updateRunUi();
    return "idle";
  }

  // cancel 已受理但终端事件迟到/丢失时，4s 后按 timeline 校正；仍活跃则解除 stopping 允许重试。
  function scheduleStopReconcile(token, sid, epoch = runEpoch) {
    clearReconcileTimer();
    reconcileTimer = setTimeout(async () => {
      reconcileTimer = null;
      if (!isCurrentView(token, sid) || epoch !== runEpoch) return;
      if (!stopPending && !isRunBusy()) return;
      const state = await reconcileRunState(token, sid, epoch);
      if (!isCurrentView(token, sid) || epoch !== runEpoch) return;
      if (state === "idle" || !stopPending) return;
      stopPending = false;
      if (isRunBusy()) {
        setRunStatus("Stop requested — the run is still winding down. Press stop to try again.", "warn");
      }
      updateRunUi();
    }, STOP_RECONCILE_DELAY_MS);
  }

  function onSendButtonClick() {
    if (stopPending) return;
    if (isRunBusy()) {
      doStop().catch(() => {});
      return;
    }
    doSend();
  }

  function doSend() {
    const content = textarea.value.trim();
    if (!content) return;
    const sid = getState().currentSessionId;
    if (!sid) {
      setRunStatus("No active session — create one first", "err");
      return;
    }
    if (stopPending) {
      setRunStatus("Stopping the current run…", "warn");
      return;
    }
    if (isRunBusy()) {
      setRunStatus("Agent is busy — stop the current run first", "warn");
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
    // 乐观渲染用户消息；按钮同步进入运行态（无需等 run.started），立即可点 stop。
    appendBlock(el("div", { class: "msg user" }, content));
    const token = viewToken;
    const willSend = ++sendSeq;
    const pendingMarker = "__pending__:" + willSend;
    const startedAtSend = runStartedCounter;
    runEpoch += 1;
    awaitingOwnRun = true;
    stopPending = false;
    runningBySession.set(sid, pendingMarker);
    setRunStatus("running…", "warn");
    updateRunUi();
    sendMessage(content, sid).then(
      (result) => {
        if (runningBySession.get(sid) === pendingMarker) {
          runningBySession.delete(sid);
          renderSessions();
        }
        // 旧一次发送的迟到响应：不得改写新一次发送/新 run 的状态。
        if (willSend !== sendSeq || !isCurrentView(token, sid)) return;
        awaitingOwnRun = false;
        // 阻塞中的发送请求已返回（run 已结束）；若 run.finished 事件迟到，兜底复位。
        if (!activeRunId) {
          stopPending = false;
          runningBySession.delete(sid);
          if (runStatusIsTransient()) setRunStatus("");
          updateRunUi();
          return;
        }
        updateRunUi();
        const finishedId = result && result.run_id ? String(result.run_id) : "";
        if (finishedId && String(activeRunId) === finishedId) {
          clearReconcileTimer();
          reconcileTimer = setTimeout(() => {
            reconcileTimer = null;
            if (willSend !== sendSeq || !isCurrentView(token, sid)) return;
            if (!activeRunId || String(activeRunId) !== finishedId) return;
            activeRunId = null;
            stopPending = false;
            forgetRun(finishedId);
            if (runStatusIsTransient()) setRunStatus("");
            updateRunUi();
          }, 1500);
        }
      },
      (e) => {
        if (runningBySession.get(sid) === pendingMarker) {
          runningBySession.delete(sid);
          renderSessions();
        }
        if (willSend !== sendSeq || !isCurrentView(token, sid)) return;
        runEpoch += 1;
        awaitingOwnRun = false;
        stopPending = false;
        clearReconcileTimer();
        // 发送期间若已收到 run.started，run 可能仍在服务端执行：保留它并交给快照校正。
        if (runStartedCounter === startedAtSend) {
          activeRunId = null;
          runningBySession.delete(sid);
        }
        setRunStatus("send error: " + (e && e.message ? e.message : String(e)), "err");
        updateRunUi();
        // 请求失败但服务端可能已启动 run：用快照兜底确认一次，避免按钮状态误判。
        reconcileRunState(token, sid, runEpoch);
      },
    );
  }

  // 点击 stop：立即进入 stopping（防重复）；cancel 返回 cancelled=false 但界面仍在运行/
  // 等待 run.started 时保持 stopping 并短延迟重试，直到取消受理或收到终态事件。
  function doStop() {
    if (stopPromise) return stopPromise;
    // cancel 已受理、等待终端事件期间：不再重复发送取消请求（多个弹窗共享 stopping 态）。
    if (stopPending) return Promise.resolve({ cancelled: true, run_id: activeRunId || "", pending: true });
    const sid = getState().currentSessionId;
    if (!sid) return Promise.resolve({ cancelled: false, run_id: "" });
    if (!isRunBusy()) {
      if (!stopPending) setRunStatus("Nothing to stop — no active run.", "warn");
      return Promise.resolve({ cancelled: false, run_id: "" });
    }
    const token = viewToken;
    const stopEpoch = runEpoch;
    stopPending = true;
    setRunStatus("stopping run…", "warn");
    updateRunUi();
    const promise = (async () => {
      let attempts = 0;
      let extra = 0;
      let lastStarted = runStartedCounter;
      let result = { cancelled: false, run_id: "" };
      while (attempts < STOP_BASE_ATTEMPTS + extra) {
        attempts += 1;
        if (!isCurrentView(token, sid) || stopEpoch !== runEpoch || !isRunBusy()) break;
        try {
          result = (await cancelRun(sid)) || { cancelled: false, run_id: "" };
        } catch (e) {
          if (!isCurrentView(token, sid) || stopEpoch !== runEpoch) return { cancelled: false, run_id: "" };
          stopPending = false;
          setRunStatus("stop failed: " + (e && e.message ? e.message : String(e)), "err");
          updateRunUi();
          throw e;
        }
        if (!isCurrentView(token, sid) || stopEpoch !== runEpoch) return result;
        if (result.run_id) sessionRunIds.add(String(result.run_id));
        if (!isRunBusy()) {
          stopPending = false;
          updateRunUi();
          return result;
        }
        if (result.cancelled) {
          // 已受理：保持 stopping，等 run.finished / waiting / closing；事件丢失由兜底校正。
          if (!activeRunId && result.run_id) {
            activeRunId = String(result.run_id);
            runningBySession.set(sid, String(result.run_id));
          }
          updateRunUi();
          scheduleStopReconcile(token, sid, stopEpoch);
          return result;
        }
        // cancelled=false 但界面仍在运行/等待 run.started：不当作已停止，短延迟重试。
        await new Promise((resolve) => setTimeout(resolve, STOP_RETRY_DELAY_MS));
        if (!isCurrentView(token, sid) || stopEpoch !== runEpoch || !isRunBusy()) break;
        if (runStartedCounter !== lastStarted) {
          // 重试期间 run 才真正启动：额外多给重试次数。
          extra = Math.min(extra + 1, STOP_EXTRA_ATTEMPTS);
          lastStarted = runStartedCounter;
        }
      }
      if (!isCurrentView(token, sid) || stopEpoch !== runEpoch) return result;
      stopPending = false;
      updateRunUi();
      if (isRunBusy()) {
        setRunStatus("Stop not confirmed — press stop to try again.", "warn");
        reconcileRunState(token, sid, stopEpoch);
        return { ...result, pending: true };
      }
      return result;
    })();
    stopPromise = promise;
    promise.then(
      () => { if (stopPromise === promise) stopPromise = null; },
      () => { if (stopPromise === promise) stopPromise = null; },
    );
    return promise;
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

  function recordPerm(evt, receivedAt = Date.now()) {
    const sid = permSid(evt);
    if (!sid) return;
    const key = String(evt.tool_use_id);
    const existing = permEvents.get(key);
    // 缺少 expires_at 时按“收到时刻”兜底计时；切换会话重开时保留首次记录的时间。
    permEvents.set(key, {
      evt,
      sessionId: sid,
      receivedAt: existing ? existing.receivedAt : receivedAt,
    });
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

  // 关闭并移除指定会话的待审批记录/弹窗（服务端已终态：run 取消、waiting/closed，或切换时按快照重建）。
  function clearPermsForSession(sessionId) {
    const sid = String(sessionId || "");
    if (!sid) return;
    for (const [key, entry] of [...permEvents]) {
      if (entry.sessionId === sid) dropPerm(key);
    }
  }

  // run.finished（尤其 cancelled）后关闭该 run 遗留的审批弹窗：取消后后端不会发 permission.denied。
  function clearPermsForFinishedRun(runId, sessionId, { replay = false, pendingReplayPerms = null } = {}) {
    const rid = runId ? String(runId) : "";
    if (replay && pendingReplayPerms) {
      for (const [key, pe] of [...pendingReplayPerms]) {
        if (!rid || String(pe.run_id || "") === rid) pendingReplayPerms.delete(key);
      }
    }
    for (const [key, entry] of [...permEvents]) {
      const sameRun = rid && entry.evt.run_id && String(entry.evt.run_id) === rid;
      const sameSessionWithoutRun = !rid && sessionId && entry.sessionId === String(sessionId);
      if (sameRun || sameSessionWithoutRun) dropPerm(key);
    }
  }

  // 切换会话开始时立即关掉其他会话已打开的弹窗（清理其倒计时 timer），当前会话的按快照重建。
  function closeOtherSessionModals(sessionId) {
    for (const [key, open] of [...openPerms]) {
      if (open.sessionId !== sessionId) {
        open.modal.close();
        openPerms.delete(key);
      }
    }
  }

  function openPerm(evt) {
    const key = String(evt.tool_use_id);
    if (openPerms.has(key) || !permEvents.has(key)) return;
    const sid = permSid(evt);
    const entry = permEvents.get(key);
    const modal = permissionModal(evt, async (toolUseId, decision) => {
      await respondPermission(toolUseId, decision);
      // 提交成功即视为已处理，避免切换会话后再次弹出
      permEvents.delete(String(toolUseId));
      openPerms.delete(String(toolUseId));
      renderSessions();
    }, () => previewPermission(evt.tool_use_id, evt.tool_name, evt.params, sid), {
      fallbackTimeoutS: getState().permissionTimeoutS,
      receivedAt: entry ? entry.receivedAt : Date.now(),
      onStop: () => doStop(),
    });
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

  // 会话摘要列表更新时，用 session.list[].active_run_id 初始化/校正侧栏的运行跟踪。
  function syncRunningFromSessions(sessions) {
    if (!Array.isArray(sessions) || sessions === lastSessionsRef) return;
    lastSessionsRef = sessions;
    const sid = getState().currentSessionId;
    const ids = new Set();
    for (const s of sessions) {
      ids.add(String(s.id));
      if (s.active_run_id) {
        const rid = String(s.active_run_id);
        runningBySession.set(s.id, rid);
        runOwners.set(rid, s.id);
      } else if (s.id !== sid) {
        // 列表快照无活跃 run：清理该会话旧的运行跟踪（当前会话以本地事件/快照为准）
        runningBySession.delete(s.id);
      }
    }
    for (const [id, rid] of [...runningBySession]) {
      if (!ids.has(String(id))) {
        runningBySession.delete(id);
        runOwners.delete(String(rid));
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
      const stoppingHere = active && stopPending;
      // 运行态按会话区分：当前会话看本地运行态；其他会话只看跟踪到的活跃 run。
      const running = stoppingHere || (active && isRunBusy()) || runningBySession.has(s.id);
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
            running
              ? el("span", { class: "session-meta-running" + (stoppingHere ? " is-stopping" : "") },
                  ` · ${stoppingHere ? "stopping" : "running"}`)
              : null,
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

  function resetTranscript() {
    // 进入新会话代次：旧 send/stop 的异步响应与定时器全部失效，按钮状态复位。
    viewToken += 1;
    runEpoch += 1;
    messages.replaceChildren();
    breakAssistant();
    toolCards.clear();
    activeRunId = null;
    awaitingOwnRun = false;
    stopPending = false;
    stopPromise = null;
    clearReconcileTimer();
    setRunStatus("");
    updateRunUi();
  }

  function acceptPendingRun(evt) {
    if (!awaitingOwnRun) return;
    if (!evt || (evt.type !== "run.started" && evt.type !== "run.finished")) return;
    const runId = evt.run_id ? String(evt.run_id) : "";
    if (!runId) return;
    const sid = getState().currentSessionId;
    if (!sid) return;
    // 只接受当前会话的 run（新事件带 session_id；旧事件靠 runOwners 识别其他会话）。
    if (evt.session_id && String(evt.session_id) !== String(sid)) return;
    const owner = runOwners.get(runId);
    if (owner && String(owner) !== String(sid)) return;
    sessionRunIds.add(runId);
    awaitingOwnRun = false;
  }

  // 当前会话变化时（含初始选中/新建）加载历史。
  // 优先回放该 session 的 run 事件流：线程历史不包含步骤/工具输出，且运行中的 run 尚未写入 thread；
  // 没有事件日志的旧会话再退回 messages 历史。
  let loadedSessionId = null;
  async function loadCurrentSession(sessionId) {
    const seq = ++loadRequestSeq;
    loadingSession = true;
    pendingLiveEvents = [];
    sessionRunIds = new Set();
    resetTranscript();
    closeOtherSessionModals(sessionId);
    if (!sessionId) {
      loadingSession = false;
      pendingLiveEvents = [];
      syncPermModals();
      updateRunUi();
      return;
    }
    const summary = getState().sessions.find((s) => s.id === sessionId);
    const summaryActive = summary && summary.active_run_id ? String(summary.active_run_id) : "";
    for (const runId of summary?.run_ids || []) sessionRunIds.add(String(runId));
    if (summaryActive) {
      // 先用列表里的 active_run_id 立即恢复 stop 按钮；随后以 timeline 快照为准校正。
      sessionRunIds.add(summaryActive);
      activeRunId = summaryActive;
      runningBySession.set(sessionId, summaryActive);
      runOwners.set(summaryActive, sessionId);
      updateRunUi();
    }

    let timeline = null;
    try {
      timeline = await loadTimeline(sessionId);
    } catch {
      timeline = null;
    }
    if (seq !== loadRequestSeq || getState().currentSessionId !== sessionId) return;

    let snapshotEvents = [];
    let usedTimeline = false;
    if (timeline) {
      usedTimeline = true;
      for (const runId of timeline.run_ids || []) sessionRunIds.add(String(runId));
      snapshotEvents = Array.isArray(timeline.events)
        ? timeline.events.filter((evt) => evt && typeof evt === "object")
        : [];
      for (const evt of snapshotEvents) {
        if (evt.run_id) sessionRunIds.add(String(evt.run_id));
      }
      // 快照是目标会话待审批状态的权威来源：清掉旧记录/弹窗（含遗留 timer），再按回放重建。
      clearPermsForSession(sessionId);
      const pendingReplayPerms = new Map();
      for (const evt of snapshotEvents) {
        handleDaemonEvent(evt, { replay: true, pendingReplayPerms });
      }
      // 回放结束后的活跃 run 以服务端 active_run_id 为准；旧服务端没有该字段时沿用回放/列表推导。
      if (Object.prototype.hasOwnProperty.call(timeline, "active_run_id")) {
        activeRunId = timeline.active_run_id ? String(timeline.active_run_id) : "";
      } else if (!activeRunId && summaryActive) {
        activeRunId = summaryActive;
      }
      if (activeRunId) {
        sessionRunIds.add(String(activeRunId));
        runOwners.set(String(activeRunId), sessionId);
        runningBySession.set(sessionId, String(activeRunId));
        // 运行中且仍等待审批的请求在切回会话时重新弹出（已 granted/denied/run 已结束的会被删除）。
        for (const evt of pendingReplayPerms.values()) {
          if (String(evt.run_id) === String(activeRunId) && permSid(evt) === sessionId) {
            recordPerm(evt);
          }
        }
      } else {
        runningBySession.delete(sessionId);
      }
    }
    if (!snapshotEvents.length) {
      if (!usedTimeline && summaryActive) {
        activeRunId = summaryActive;
        sessionRunIds.add(summaryActive);
        runningBySession.set(sessionId, summaryActive);
        runOwners.set(summaryActive, sessionId);
      }
      try {
        const data = await loadHistory(sessionId);
        if (seq !== loadRequestSeq || getState().currentSessionId !== sessionId) return;
        renderHistory(data.messages || []);
      } catch (e) {
        if (seq !== loadRequestSeq || getState().currentSessionId !== sessionId) return;
        appendBlock(el("div", { class: "line err" }, "history error: " + e.message));
      }
    }

    if (usedTimeline) {
      // 拉取快照期间到达的实时事件先缓冲；快照里已有的按指纹去重，其余按顺序补放。
      const seen = new Map();
      for (const evt of snapshotEvents) {
        const key = eventKey(evt);
        seen.set(key, (seen.get(key) || 0) + 1);
      }
      const buffered = pendingLiveEvents;
      pendingLiveEvents = [];
      loadingSession = false;
      for (const evt of buffered) {
        if (!evt || typeof evt !== "object") continue;
        const key = eventKey(evt);
        const overlap = seen.get(key) || 0;
        if (overlap > 0) {
          seen.set(key, overlap - 1);
          continue;
        }
        processLiveEvent(evt);
      }
    } else {
      pendingLiveEvents = [];
      loadingSession = false;
    }
    updateRunUi();
    syncPermModals();
  }

  // ---- daemon 事件处理 ----
  function handleDaemonEvent(evt, { replay = false, pendingReplayPerms = null } = {}) {
    if (!evt || typeof evt !== "object") return;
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

      case "run.started": {
        activeRunId = evt.run_id || null;
        if (!replay) runStartedCounter += 1;
        if (evt.run_id) {
          sessionRunIds.add(String(evt.run_id));
          runOwners.set(String(evt.run_id), getState().currentSessionId || "");
        }
        if (replay && evt.goal) {
          // 事件日志没有 session.message_received；按 run 的 goal 还原用户消息气泡。
          appendBlock(el("div", { class: "msg user" }, evt.goal));
        }
        appendBlock(el("div", { class: "line run" },
          "run ", el("span", { class: "mono" }, evt.run_id),
          evt.goal ? "  " + evt.goal.slice(0, 96) : ""));
        setRunStatus(stopPending && !replay
          ? "stopping run…"
          : "run " + (evt.run_id || "").slice(0, 8) + " — step 0", "warn");
        if (!replay) updateRunUi();
        break;
      }

      case "step.started":
        if (evt.run_id && evt.run_id !== activeRunId) break;
        appendBlock(el("div", { class: "line step" }, "step " + evt.step));
        setRunStatus(stopPending
          ? "stopping run…"
          : "run " + (activeRunId || "").slice(0, 8) + " — step " + evt.step, "warn");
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
          if (evt.error_class === "cancelled") {
            card.cancel(evt.error_message || "Cancelled by user.", evt.elapsed_ms);
          } else {
            card.fail(evt.error_message, evt.elapsed_ms);
          }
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
        const finishedRunId = evt.run_id
          ? String(evt.run_id)
          : (activeRunId ? String(activeRunId) : "");
        const isCancelled = evt.reason === "cancelled" || evt.status === "cancelled";
        activeRunId = null;
        if (!replay) {
          runEpoch += 1;
          awaitingOwnRun = false;
          stopPending = false;
          clearReconcileTimer();
          forgetRun(finishedRunId);
          const currentSid = getState().currentSessionId;
          if (currentSid) {
            runningBySession.delete(String(currentSid));
            if (runOwners.get(finishedRunId) === String(currentSid)) runOwners.delete(finishedRunId);
          }
        }
        // 取消后后端不会补 permission.denied；关闭该 run 遗留的审批弹窗，并清理回放中的待审批。
        clearPermsForFinishedRun(finishedRunId, evt.session_id || getState().currentSessionId, {
          replay,
          pendingReplayPerms,
        });
        if (isCancelled) {
          // 旧数据 / 丢事件时兜底：把仍处于运行态的工具卡片收尾为 Cancelled。
          for (const [toolUseId, card] of [...toolCards]) {
            card.cancel("Cancelled by user.");
            toolCards.delete(toolUseId);
          }
        }
        setRunStatus("");
        const steps = Number.isFinite(Number(evt.steps)) ? Number(evt.steps) : null;
        const stepsText = steps === null ? "" : ` after ${steps} steps`;
        if (evt.status === "success") {
          appendBlock(el("div", { class: "line ok" }, `✓ completed — ${evt.steps} steps`));
        } else if (isCancelled) {
          // 用户主动结束：友好的 stopped 行，不按普通失败展示。
          appendBlock(el("div", { class: "line stopped" }, `■ stopped — run cancelled${stepsText}`));
        } else {
          const reason = evt.reason ? "  " + evt.reason : "";
          appendBlock(el("div", { class: "line err" }, `✗ failed${reason} — ${evt.steps} steps`));
        }
        if (!replay) updateRunUi();
        break;
      }

      // 服务端已回到等待输入 / 会话结束：即使用户没点 stop，也复位当前会话的运行态按钮。
      case "session.waiting_for_input":
      case "session.closed": {
        if (replay) break;
        const currentSid = getState().currentSessionId;
        runEpoch += 1;
        awaitingOwnRun = false;
        stopPending = false;
        clearReconcileTimer();
        if (activeRunId) forgetRun(String(activeRunId));
        activeRunId = null;
        if (currentSid) runningBySession.delete(String(currentSid));
        if (evt.session_id) runningBySession.delete(String(evt.session_id));
        if (runStatusIsTransient() || (runStatus.textContent || "").startsWith("run ")) {
          setRunStatus("");
        }
        updateRunUi();
        break;
      }

      case "permission.requested": {
        if (replay) {
          if (pendingReplayPerms) pendingReplayPerms.set(String(evt.tool_use_id), evt);
        } else {
          recordPerm(evt);
          if (permSid(evt) === getState().currentSessionId) openPerm(evt);
        }
        break;
      }

      case "permission.denied": {
        if (replay) pendingReplayPerms?.delete(String(evt.tool_use_id));
        dropPerm(evt.tool_use_id);
        if (replay || !evt.session_id || evt.session_id === getState().currentSessionId) {
          appendBlock(el("div", { class: "line muted" }, `✗ permission denied (${evt.decision})`));
        }
        break;
      }

      case "permission.granted": {
        if (replay) pendingReplayPerms?.delete(String(evt.tool_use_id));
        dropPerm(evt.tool_use_id);
        if (replay || !evt.session_id || evt.session_id === getState().currentSessionId) {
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

  // 维护跨会话的运行跟踪（侧栏 running 指示 / 识别其他会话的 run），只在生命周期事件上变化。
  function trackRunLifecycle(evt) {
    if (!evt || typeof evt !== "object") return false;
    const t = evt.type;
    const currentSid = getState().currentSessionId;
    if (t === "run.started" && evt.run_id) {
      const runId = String(evt.run_id);
      const sid = evt.session_id
        ? String(evt.session_id)
        : (awaitingOwnRun || activeRunId ? String(currentSid || "") : "");
      if (!sid) return false;
      runningBySession.set(sid, runId);
      runOwners.set(runId, sid);
      return true;
    }
    if (t === "run.finished") {
      const runId = evt.run_id ? String(evt.run_id) : "";
      if (!runId) return false;
      let changed = false;
      const owner = runOwners.get(runId);
      const ownerValue = owner ? String(runningBySession.get(owner) || "") : "";
      if (owner && (ownerValue === runId || ownerValue.startsWith("__pending__"))) {
        runningBySession.delete(owner);
        changed = true;
      }
      runOwners.delete(runId);
      for (const [sid, rid] of [...runningBySession]) {
        if (String(rid) === runId) {
          runningBySession.delete(sid);
          changed = true;
        }
      }
      return changed;
    }
    if (t === "session.waiting_for_input" || t === "session.closed") {
      const sid = evt.session_id ? String(evt.session_id) : "";
      if (sid && runningBySession.delete(sid)) return true;
    }
    return false;
  }

  // 实时事件处理：审批事件要维护其他会话的待审批计数；其余事件只进入当前会话。
  function processLiveEvent(evt) {
    if (!evt || typeof evt !== "object") return;
    // 先识别“自己的 run”（awaitingOwnRun），再更新跨会话跟踪（run.finished 需要 runOwners 旧值）。
    acceptPendingRun(evt);
    const tracked = trackRunLifecycle(evt);
    const sid = getState().currentSessionId;
    if (!sid) {
      if (tracked) renderSessions();
      return;
    }
    if (evt.type === "permission.requested") {
      recordPerm(evt);
      if (permSid(evt) === sid) openPerm(evt);
      if (tracked) renderSessions();
      return;
    }
    if (evt.type === "permission.granted" || evt.type === "permission.denied") {
      dropPerm(evt.tool_use_id);
      if (evt.session_id && evt.session_id !== sid) {
        if (tracked) renderSessions();
        return;
      }
    }
    if (evt.type === "session.waiting_for_input" || evt.type === "session.closed") {
      // 服务端已回到等待输入：该会话不应再有待审批，清理其他会话遗留的计数/弹窗。
      if (evt.session_id) clearPermsForSession(String(evt.session_id));
    }
    if (tracked) renderSessions();
    if (!eventBelongsToSession(evt, sid, sessionRunIds)) return;
    handleDaemonEvent(evt, { replay: false });
  }

  // 实时事件入口：加载快照期间先缓冲。
  function handleLiveEvent(evt) {
    if (!evt || typeof evt !== "object") return;
    if (loadingSession) {
      pendingLiveEvents.push(evt);
      return;
    }
    processLiveEvent(evt);
  }

  function onState() {
    syncRunningFromSessions(getState().sessions);
    renderSessions();
    if (!slashMenu.hidden) renderSlashMenu();
    const sid = getState().currentSessionId;
    if (sid !== loadedSessionId) {
      loadedSessionId = sid;
      loadCurrentSession(sid);
    }
  }

  const offEvent = onEvent(handleLiveEvent);
  const offState = on("state", onState);

  // 初始渲染
  onState();

  return () => {
    disposed = true;
    viewToken += 1;
    loadRequestSeq += 1;
    loadingSession = false;
    pendingLiveEvents = [];
    clearReconcileTimer();
    window.removeEventListener("resize", resizeInput);
    document.removeEventListener("pointerdown", onDocumentPointerDown);
    offEvent();
    offState();
    for (const open of openPerms.values()) open.modal.close();
    openPerms.clear();
    permEvents.clear();
    runningBySession.clear();
    runOwners.clear();
    root.removeChild(layout);
  };
}
