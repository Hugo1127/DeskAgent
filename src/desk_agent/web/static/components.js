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
    body.replaceChildren(
      el("div", { class: "tc-section" },
        el("div", { class: "tc-section-title" }, "params"),
        el("pre", { class: "tc-pre" }, formatJson(params)),
      ),
      el("div", { class: "tc-section" },
        el("div", { class: "tc-section-title" }, "output"),
        el("pre", { class: "tc-pre" + (isError ? " tc-error" : "") }, output || ""),
      ),
      el("div", { class: "tc-elapsed" }, `${elapsed}ms`),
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
  };
}

// 权限审批模态框。onDecision(toolUseId, decision) 返回 Promise：
// 只有提交成功才关闭弹窗；失败时保留弹窗并展示错误，允许重试。
// onPreview() 可选，返回 Promise<{decision, tier, reason, forced, preview_text}>，用于 dry-run 预览。
// 返回 { overlay, close, focus }；close() 仅用于服务端已判定（超时/拒绝）或切换会话时强制关闭。
export function permissionModal(perm, onDecision, onPreview) {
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
      previewBtn,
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
      el("div", {}, "Esc = 拒绝本次；点击遮罩不会关闭弹窗"),
    ),
  );
  overlay.appendChild(dialog);

  function setBusy(busy) {
    previewBtn.disabled = busy || !onPreview;
    for (const button of buttons) button.disabled = busy;
  }

  async function submit(decision) {
    if (submitting || settled) return;
    if (typeof onDecision !== "function") {
      status.className = "modal-status err";
      status.textContent = "当前客户端不支持提交审批";
      return;
    }
    submitting = true;
    setBusy(true);
    status.className = "modal-status";
    status.textContent = "正在提交审批…";
    try {
      await onDecision(toolUseId, decision);
      settled = true;
      close();
    } catch (e) {
      status.className = "modal-status err";
      status.textContent = "审批提交失败：" + (e && e.message ? e.message : String(e));
    } finally {
      submitting = false;
      if (!settled) setBusy(false);
    }
  }

  if (onPreview) {
    previewBtn.addEventListener("click", async () => {
      previewBtn.disabled = true;
      previewBtn.textContent = "previewing...";
      previewArea.replaceChildren(
        el("div", { class: "modal-preview-muted" }, "loading preview..."),
      );
      try {
        const r = await onPreview();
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
        previewArea.replaceChildren(
          el("div", { class: "modal-preview-err" }, "preview error: " + e.message),
        );
      } finally {
        previewBtn.textContent = "Dry-run preview";
        previewBtn.disabled = submitting;
      }
    });
  }

  function close() {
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
    status.className = "modal-status";
    status.textContent = "请选择一项审批操作（Esc = 拒绝本次）";
    dialog.focus();
  });

  // Esc = 拒绝本次；只有最上层弹窗响应，避免堆叠时同时拒绝多个请求
  function onDocumentKeydown(e) {
    if (e.key !== "Escape" || settled) return;
    const overlays = document.querySelectorAll(".modal-overlay");
    if (!overlays.length || overlays[overlays.length - 1] !== overlay) return;
    e.preventDefault();
    submit("deny_once");
  }
  document.addEventListener("keydown", onDocumentKeydown);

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
