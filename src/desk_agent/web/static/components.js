// 轻量 DOM 组件与工具函数（无依赖）。
// 安全模型：所有文本一律通过 el() 的「文本节点」插入，浏览器不会解析其中的 HTML，
// 因此无需额外转义；escapeHtml 仅供未来需要 innerHTML 注入的场景使用。

const ESCAPE_MAP = {
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
};

// 统一的线性图标。只包含静态常量路径，不接受外部输入。
const ICON_PATHS = {
  plus: '<path d="M5 12h14"/><path d="M12 5v14"/>',
  send: '<path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/>',
  compress: '<path d="m14 10 7-7"/><path d="M20 10h-6V4"/><path d="m3 21 7-7"/><path d="M4 14h6v6"/>',
  "log-out": '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" x2="9" y1="12" y2="12"/>',
  refresh: '<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/>',
  chat: '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
  dashboard: '<rect width="7" height="9" x="3" y="3" rx="1"/><rect width="7" height="5" x="14" y="3" rx="1"/><rect width="7" height="9" x="14" y="12" rx="1"/><rect width="7" height="5" x="3" y="16" rx="1"/>',
  history: '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l4 2"/>',
  sparkles: '<path d="m12 3-1.9 5.8a2 2 0 0 1-1.3 1.3L3 12l5.8 1.9a2 2 0 0 1 1.3 1.3L12 21l1.9-5.8a2 2 0 0 1 1.3-1.3L21 12l-5.8-1.9a2 2 0 0 1-1.3-1.3Z"/><path d="M5 3v4"/><path d="M19 17v4"/><path d="M3 5h4"/><path d="M17 19h4"/>',
  x: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
  check: '<path d="M20 6 9 17l-5-5"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  stop: '<rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor" stroke="none"/>',
  "chevron-right": '<path d="m9 18 6-6-6-6"/>',
  "shield-alert": '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/><path d="M12 8v4"/><path d="M12 16h.01"/>',
};

let permissionModalSequence = 0;

// HTML 转义：仅当把文本注入 innerHTML 时使用（el 的文本节点已天然安全，无需调用）
export function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ESCAPE_MAP[c]);
}

// 创建 DOM 元素。字符串子节点一律作为「文本节点」插入（安全，不解析 HTML）。
// attrs 支持 class / text / html / on* 事件监听 / 其余作为 attribute。
export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    // 布尔 false 表示「不设置该属性」（如 disabled:false 不能写成 disabled="false"）
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key === "html") node.innerHTML = value;
    else if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2).toLowerCase(), value);
    } else node.setAttribute(key, value);
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    if (child instanceof Node) {
      node.appendChild(child);
    } else {
      node.appendChild(document.createTextNode(String(child)));
    }
  }
  return node;
}

// 创建品牌标记（纯装饰，对辅助技术隐藏）。
export function brandMark() {
  const mark = el("span", { class: "brand-mark", "aria-hidden": "true" });
  mark.innerHTML = '<svg viewBox="0 0 28 28" width="28" height="28" focusable="false"><rect x="1" y="1" width="26" height="26" rx="8"/><path d="m8 10 4 4-4 4M14.5 18h5.5"/></svg>';
  return mark;
}

// 创建统一线性图标。name 来自下方的静态图标表。
export function icon(name, size = 18) {
  const holder = el("span", { class: "icon", "aria-hidden": "true" });
  holder.innerHTML = `<svg class="icon" viewBox="0 0 24 24" width="${size}" height="${size}" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${ICON_PATHS[name] || ""}</svg>`;
  return holder.firstElementChild;
}

// 格式化 JSON（缩进 2）
export function formatJson(obj) {
  try {
    return JSON.stringify(obj, null, 2);
  } catch {
    return String(obj);
  }
}

// 从工具参数中提取最利于摘要展示的关键字段（与 TUI 的 _param_summary 对齐）
export function paramSummary(toolName, params) {
  const keysByTool = {
    read_file: ["path"],
    write_file: ["path"],
    list_dir: ["path", "max_depth"],
    bash: ["command"],
    note_save: ["content"],
  };
  const paramsObj = params || {};
  const keys = keysByTool[toolName] || [];
  let parts = keys
    .filter((k) => k in paramsObj)
    .map((k) => `${k}=${JSON.stringify(paramsObj[k])}`);
  if (!parts.length) {
    parts = Object.entries(paramsObj)
      .slice(0, 2)
      .map(([k, v]) => `${k}=${JSON.stringify(v)}`);
  }
  let text = parts.join(", ");
  if (text.length > 96) text = text.slice(0, 93) + "…";
  return text;
}

// 可折叠工具调用卡片。返回 { root, finish(output, elapsed), fail(error, elapsed) }
export function toolCard(toolName, params) {
  const status = el("span", { class: "tc-status" },
    el("span", { class: "tc-status-dot", "aria-hidden": "true" }),
    "…",
  );
  const summary = el("summary", { class: "tc-summary" },
    el("span", { class: "tc-badge" }, "tool"),
    el("span", { class: "tc-name" }, toolName),
    el("span", { class: "tc-params" }, paramSummary(toolName, params)),
    status,
    el("span", { class: "tc-chevron", "aria-hidden": "true" }, icon("chevron-right", 16)),
  );
  const body = el("div", { class: "tc-body" });
  const root = el("details", { class: "tool-card" }, summary, body);

  function renderBody(output, elapsed, isError) {
    const elapsedNode = elapsed === null || elapsed === undefined || elapsed === ""
      ? null
      : el("div", { class: "tc-elapsed" }, `${elapsed}ms`);
    body.replaceChildren(
      el("div", { class: "tc-section" },
        el("div", { class: "tc-section-title" }, "params"),
        el("pre", { class: "tc-pre" }, formatJson(params)),
      ),
      el("div", { class: "tc-section" },
        el("div", { class: "tc-section-title" }, "output"),
        el("pre", { class: "tc-pre" + (isError ? " tc-error" : "") }, output || ""),
      ),
      elapsedNode,
    );
  }

  return {
    root,
    finish(output, elapsed) {
      root.classList.add("done");
      status.replaceChildren(icon("check", 14), "Done");
      renderBody(output, elapsed, false);
    },
    fail(error, elapsed) {
      root.classList.add("failed");
      status.replaceChildren(icon("x", 14), "Failed");
      renderBody(error, elapsed, true);
    },
    // 用户提前结束 run 时收尾工具卡片；不按普通失败展示。
    cancel(reason, elapsed) {
      root.classList.add("cancelled");
      status.replaceChildren(icon("stop", 12), "Cancelled");
      renderBody(reason || "Cancelled by user.", elapsed, false);
    },
  };
}

// 剩余毫秒 → 倒计时文本 MM:SS（向上取整；0 显示 00:00）
export function formatCountdown(ms) {
  const totalSeconds = Math.max(0, Math.ceil(Number(ms) / 1000));
  const mm = Math.floor(totalSeconds / 60);
  const ss = totalSeconds % 60;
  return `${String(mm).padStart(2, "0")}:${String(ss).padStart(2, "0")}`;
}

// 解析审批倒计时信息。优先使用服务端下发的绝对截止时间 expires_at；
// 兼容缺少 expires_at 的旧事件：用 timeout_s / bootstrap 配置的 permission_timeout_s
// 从收到时刻 receivedAt 起算；显式 timeout<=0 或 expires_at 为空表示不超时（返回 null）。
export function resolvePermissionDeadline(perm, options = {}) {
  const info = perm && typeof perm === "object" ? perm : {};
  const opts = options && typeof options === "object" ? options : {};
  const hasOwn = (key) => Object.prototype.hasOwnProperty.call(info, key);
  const receivedAt = Number.isFinite(Number(opts.receivedAt))
    ? Number(opts.receivedAt)
    : Date.now();
  const rawExpires = typeof info.expires_at === "string" ? info.expires_at.trim() : "";
  const expiresMs = rawExpires ? Date.parse(rawExpires) : NaN;
  const timeoutRaw = Number(info.timeout_s);
  const hasTimeout = hasOwn("timeout_s") && Number.isFinite(timeoutRaw);

  let deadline = NaN;
  let timeoutS = 0;
  if (Number.isFinite(expiresMs)) {
    deadline = expiresMs;
    timeoutS = hasTimeout ? timeoutRaw : 0;
  } else if (hasTimeout && timeoutRaw > 0) {
    timeoutS = timeoutRaw;
    deadline = receivedAt + timeoutS * 1000;
  } else if (hasOwn("expires_at") || hasTimeout) {
    // 新协议显式声明不超时（expires_at 为空字符串 / timeout_s<=0）。
    return null;
  } else {
    const fallback = Number(opts.fallbackTimeoutS);
    if (!Number.isFinite(fallback) || fallback <= 0) return null;
    timeoutS = fallback;
    deadline = receivedAt + timeoutS * 1000;
  }
  if (!Number.isFinite(deadline)) return null;

  // totalMs 只用于进度条比例：优先 timeout_s，其次 expires_at - ts，最后 deadline - receivedAt。
  let totalMs = timeoutS > 0 ? timeoutS * 1000 : NaN;
  if (!Number.isFinite(totalMs) || totalMs <= 0) {
    const tsMs = Date.parse(info.ts || "");
    if (Number.isFinite(tsMs) && deadline > tsMs) totalMs = deadline - tsMs;
  }
  if (!Number.isFinite(totalMs) || totalMs <= 0) {
    totalMs = Math.max(deadline - receivedAt, 1000);
  }
  return { deadline, totalMs, timeoutS };
}

// 权限审批模态框。onDecision(toolUseId, decision) 返回 Promise：
// 只有提交成功才关闭弹窗；失败时保留弹窗并展示错误，允许重试。
// onPreview() 可选，返回 Promise<{decision, tier, reason, forced, preview_text}>，用于 dry-run 预览。
// options 可选：{ fallbackTimeoutS, receivedAt, onStop }。
// - fallbackTimeoutS / receivedAt：事件缺少 expires_at 时按 timeout_s / 引导配置兜底计时。
// - onStop()：可选，返回 Promise<{cancelled, run_id}>；弹窗内 “Stop run” 用来结束整个请求（区别于 Deny）。
// 返回 { overlay, close, focus }；close() 仅用于服务端已判定（超时/拒绝）或切换会话时强制关闭。
export function permissionModal(perm, onDecision, onPreview, options = {}) {
  const opts = options && typeof options === "object" ? options : {};
  const {
    tool_use_id: toolUseId,
    tool_name: toolName,
    params,
    param_preview: preview,
    tier,
    decision_reason: decisionReason,
  } = perm;
  const forced = perm.forced === true ||
    tier === "tier1_deny_pattern" || tier === "tier2_outside_cwd";
  const countdown = resolvePermissionDeadline(perm, {
    fallbackTimeoutS: opts.fallbackTimeoutS === undefined ? 60 : opts.fallbackTimeoutS,
    receivedAt: opts.receivedAt,
  });
  const onStop = typeof opts.onStop === "function" ? opts.onStop : null;
  const choices = forced
    ? [
        ["allow_once", "Allow once", "allow"],
        ["deny_once", "Deny", "deny"],
      ]
    : [
        ["allow_once", "Allow once", "allow"],
        ["session_allow", "Allow for session", "allow"],
        ["always_allow_global", "Allow globally", "allow"],
        ["deny_once", "Deny", "deny"],
        ["session_deny", "Deny for session", "deny"],
        ["always_deny_global", "Deny globally", "deny"],
      ];

  const previewArea = el("div", { class: "modal-preview-area" },
    el("div", { class: "modal-preview-muted" },
      "点击下方按钮查看 dry-run 预览（只读分析，不执行命令）"),
  );
  const previewBtn = el("button", {
    type: "button",
    class: "btn btn-ghost btn-sm btn-preview",
    text: "Dry-run preview",
    disabled: !onPreview,
    title: "预览策略决策链与工具副作用（不执行）",
  });
  const status = el("div", { class: "modal-status" });

  let submitting = false;
  let settled = false;
  let stopping = false; // Stop run 已提交 / 等待服务端收尾
  let timedOut = false; // 倒计时到 0：等待服务端 permission.denied(timeout) 关闭
  let closed = false;
  let previewing = false;
  let countdownTimer = null;
  let stopFallbackTimer = null;

  const groups = { allow: [], deny: [] };
  const buttons = choices.map(([decision, label, kind]) => {
    const button = el("button", {
      type: "button",
      class: "btn btn-" + kind + (decision === "allow_once" ? " btn-decision-primary" : ""),
      onclick: () => submit(decision),
    }, label);
    groups[kind].push(button);
    return button;
  });

  // 审批超时倒计时：role="timer" 默认不逐秒播报（显式 aria-live="off"），避免读屏每秒打断。
  let timerBox = null;
  let timerText = null;
  let timerFill = null;
  if (countdown) {
    timerText = el("span", { class: "perm-timer-text" },
      "Auto-deny in " + formatCountdown(countdown.deadline - Date.now()));
    timerFill = el("div", { class: "perm-timer-fill" });
    timerBox = el("div", {
      class: "perm-timer",
      role: "timer",
      "aria-live": "off",
      "aria-label": "Approval auto-deny countdown",
    },
      el("div", { class: "perm-timer-head" },
        icon("clock", 15),
        timerText,
      ),
      el("div", { class: "perm-timer-track", "aria-hidden": "true" }, timerFill),
    );
  }

  // 弹窗内 Stop run：结束整个请求，与 Deny（仅拒绝本次工具调用）区分开。
  let stopBtn = null;
  let stopBtnLabel = null;
  if (onStop) {
    stopBtnLabel = el("span", {}, "Stop run");
    stopBtn = el("button", {
      type: "button",
      class: "btn btn-ghost btn-sm btn-stop-run",
      title: "Stop the whole run (not just this tool call)",
      onclick: () => stopRun(),
    }, icon("stop", 13), stopBtnLabel);
  }

  const titleId = "permission-title-" + (++permissionModalSequence);
  const overlay = el("div", { class: "modal-overlay" });
  const dialog = el("div", {
    class: "modal",
    role: "dialog",
    "aria-modal": "true",
    "aria-labelledby": titleId,
    tabindex: "-1",
  },
    el("div", { class: "modal-title", id: titleId },
      icon("shield-alert", 22),
      el("span", {}, "Permission required"),
    ),
    el("div", { class: "modal-tool" },
      el("span", { class: "tc-badge" }, "tool"),
      el("strong", {}, toolName),
    ),
    timerBox,
    preview ? el("div", { class: "modal-preview" }, preview) : null,
    tier ? el("div", { class: "modal-reason" },
      el("span", { class: "modal-tier" }, tier),
      decisionReason ? el("span", { class: "modal-reason-text" }, decisionReason) : null,
    ) : null,
    forced ? el("div", { class: "modal-forced" },
      icon("shield-alert", 16),
      el("span", {}, "命中安全屏障（黑名单 / 越界路径），本次仅支持单次允许 / 拒绝"),
    ) : null,
    params && Object.keys(params).length
      ? el("pre", { class: "modal-params" }, formatJson(params))
      : null,
    previewArea,
    el("div", { class: "modal-actions" + (forced ? " choices-2" : "") },
      el("div", { class: "modal-utility" }, previewBtn, stopBtn),
      el("div", { class: "modal-group", role: "group", "aria-label": "Allow" }, ...groups.allow),
      el("div", { class: "modal-group", role: "group", "aria-label": "Deny" }, ...groups.deny),
    ),
    status,
    el("div", { class: "modal-hint" },
      forced
        ? el("div", {}, "安全屏障：选择不会写入 session 或 policy.toml")
        : el("div", {},
            el("div", {}, "once — 仅本次调用"),
            el("div", {}, "session — 当前会话内记住"),
            el("div", {}, "global — 写入 policy.toml，跨会话生效"),
          ),
      onStop
        ? el("div", {}, "Stop run — 结束整个请求；Deny — 仅拒绝本次工具调用")
        : null,
      countdown
        ? el("div", {}, "倒计时结束后服务端将自动拒绝本次调用")
        : null,
      el("div", {}, "Esc = 拒绝本次；点击遮罩不会关闭弹窗"),
    ),
  );
  overlay.appendChild(dialog);

  // 统一刷新按钮可用性：提交中 / Stop run 中 / 已超时 时禁用决策按钮；
  // 超时只禁用决策按钮，停止整个 run 仍可作为退出方式（由 refreshControls 单独判断）。
  function refreshControls() {
    const locked = submitting || stopping || settled || closed;
    previewBtn.disabled = locked || previewing || timedOut || !onPreview;
    for (const button of buttons) button.disabled = locked || timedOut;
    if (stopBtn) stopBtn.disabled = locked;
  }

  function setStopLabel(text) {
    if (stopBtnLabel) stopBtnLabel.textContent = text;
  }

  // 每秒更新文本、每 250ms 更新进度条；到 0 后停在超时等待态，不再继续计时。
  function updateCountdown() {
    if (!countdown || closed || timedOut) return;
    const remaining = countdown.deadline - Date.now();
    if (remaining <= 0) {
      timedOut = true;
      if (countdownTimer !== null) {
        clearInterval(countdownTimer);
        countdownTimer = null;
      }
      if (timerBox) {
        timerBox.classList.remove("is-warn");
        timerBox.classList.add("is-timed-out");
        timerBox.setAttribute("data-remaining", "0");
      }
      if (timerText) timerText.textContent = "Timed out — waiting for server…";
      if (timerFill) timerFill.style.width = "0%";
      if (!submitting && !stopping) {
        status.className = "modal-status warn";
        status.textContent = "审批已超时，等待服务端自动拒绝…";
      }
      refreshControls();
      return;
    }
    if (timerText) {
      const text = "Auto-deny in " + formatCountdown(remaining);
      if (timerText.textContent !== text) timerText.textContent = text;
    }
    if (timerFill) {
      const total = countdown.totalMs > 0 ? countdown.totalMs : remaining;
      const pct = Math.min(100, Math.max(0, (remaining / total) * 100));
      timerFill.style.width = pct.toFixed(2) + "%";
    }
    if (timerBox) {
      timerBox.classList.toggle("is-warn", remaining <= 10_000);
      timerBox.setAttribute("data-remaining", String(Math.ceil(remaining / 1000)));
    }
  }

  // Stop run：调用方（聊天视图）负责 cancel 接口与状态维护，这里只处理本弹窗的按钮/提示。
  async function stopRun() {
    if (stopping || submitting || settled || closed || !onStop) return;
    stopping = true;
    setStopLabel("Stopping…");
    status.className = "modal-status";
    status.textContent = "正在结束整个请求…";
    refreshControls();
    try {
      const res = await onStop();
      if (closed || settled) return;
      if (res && res.cancelled === true) {
        status.className = "modal-status warn";
        status.textContent = "正在停止 run，等待服务端收尾…";
        if (stopFallbackTimer !== null) clearTimeout(stopFallbackTimer);
        // 正常情况下服务端会发 run.finished 关闭本弹窗；若事件丢失则 4s 后恢复可操作性。
        stopFallbackTimer = setTimeout(() => {
          stopFallbackTimer = null;
          if (closed || settled) return;
          stopping = false;
          setStopLabel("Stop run");
          status.className = "modal-status warn";
          status.textContent = "已请求停止，run 仍在收尾…";
          refreshControls();
        }, 4000);
        return;
      }
      stopping = false;
      setStopLabel("Stop run");
      status.className = "modal-status err";
      status.textContent = res && res.pending
        ? "停止尚未确认，run 仍在启动中，请再试一次。"
        : "没有可停止的运行（可能已结束）。";
      refreshControls();
    } catch (e) {
      if (closed || settled) return;
      stopping = false;
      setStopLabel("Stop run");
      status.className = "modal-status err";
      status.textContent = "停止失败：" + (e && e.message ? e.message : String(e));
      refreshControls();
    }
  }

  async function submit(decision) {
    if (submitting || settled || timedOut || stopping) return;
    if (typeof onDecision !== "function") {
      status.className = "modal-status err";
      status.textContent = "当前客户端不支持提交审批";
      return;
    }
    submitting = true;
    refreshControls();
    status.className = "modal-status";
    status.textContent = "正在提交审批…";
    try {
      await onDecision(toolUseId, decision);
      settled = true;
      close();
    } catch (e) {
      if (closed) return;
      status.className = "modal-status err";
      status.textContent = "审批提交失败：" + (e && e.message ? e.message : String(e));
    } finally {
      submitting = false;
      if (!settled && !closed) refreshControls();
    }
  }

  if (onPreview) {
    previewBtn.addEventListener("click", async () => {
      if (previewing || submitting || stopping || timedOut || closed) return;
      previewing = true;
      previewBtn.textContent = "previewing...";
      refreshControls();
      previewArea.replaceChildren(
        el("div", { class: "modal-preview-muted" }, "loading preview..."),
      );
      try {
        const r = await onPreview();
        if (closed) return;
        const meta = "decision=" + (r.decision || "?") + "  " + (r.tier || "") +
          (r.forced ? "  forced（仅单次）" : "") +
          (r.reason ? "  -  " + r.reason : "");
        previewArea.replaceChildren(
          el("div", { class: "modal-preview-meta" }, meta),
          el("pre", { class: "modal-preview-text" },
            r.preview_text || "(no preview available)"),
          el("div", { class: "modal-preview-muted" },
            "预览为静态分析，不代表实际执行结果"),
        );
      } catch (e) {
        if (closed) return;
        previewArea.replaceChildren(
          el("div", { class: "modal-preview-err" }, "preview error: " + e.message),
        );
      } finally {
        previewing = false;
        if (!closed) {
          previewBtn.textContent = "Dry-run preview";
          refreshControls();
        }
      }
    });
  }

  function close() {
    if (closed) return;
    closed = true;
    if (countdownTimer !== null) {
      clearInterval(countdownTimer);
      countdownTimer = null;
    }
    if (stopFallbackTimer !== null) {
      clearTimeout(stopFallbackTimer);
      stopFallbackTimer = null;
    }
    document.removeEventListener("keydown", onDocumentKeydown);
    overlay.remove();
  }

  // 服务端已判定（超时 / 其他客户端已拒绝）或切换会话时使用：不再提交决策
  function forceClose() {
    settled = true;
    close();
  }

  function focus() {
    dialog.focus();
  }

  overlay.addEventListener("click", (e) => {
    if (e.target !== overlay || settled) return;
    if (timedOut) {
      status.className = "modal-status warn";
      status.textContent = "审批已超时，等待服务端自动拒绝…";
      dialog.focus();
      return;
    }
    status.className = "modal-status";
    status.textContent = "请选择一项审批操作（Esc = 拒绝本次）";
    dialog.focus();
  });

  // Esc = 拒绝本次；只有最上层弹窗响应，避免堆叠时同时拒绝多个请求
  function onDocumentKeydown(e) {
    if (e.key !== "Escape" || settled || timedOut || stopping) return;
    const overlays = document.querySelectorAll(".modal-overlay");
    if (!overlays.length || overlays[overlays.length - 1] !== overlay) return;
    e.preventDefault();
    submit("deny_once");
  }
  document.addEventListener("keydown", onDocumentKeydown);

  refreshControls();
  if (countdown) {
    updateCountdown();
    if (!timedOut) countdownTimer = setInterval(updateCountdown, 250);
  }

  return { overlay, close: forceClose, focus };
}

// ISO 时间戳 → 本地可读字符串
export function formatTime(ts) {
  if (!ts) return "";
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return ts;
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

// 毫秒 → 可读时长
export function formatDuration(ms) {
  if (ms == null) return "";
  const n = Number(ms);
  if (n < 1000) return `${n}ms`;
  if (n < 60_000) return `${(n / 1000).toFixed(1)}s`;
  return `${Math.floor(n / 60_000)}m ${Math.round((n % 60_000) / 1000)}s`;
}
