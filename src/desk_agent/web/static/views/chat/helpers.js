// 聊天视图的纯函数与策略常量：不依赖 DOM、store 或网络。

export const SLASH_COMMANDS = [
  { name: "compact", description: "Compress context window", kind: "command" },
];

// Stop 请求的竞态重试参数：cancel 可能先于 send_message 到达而返回 cancelled=false，
// 此时保持 stopping，短延迟重试（初次 + 2 次；期间若 run.started 到达再额外给 2 次机会）。
export const STOP_RETRY_DELAY_MS = 160;
export const STOP_BASE_ATTEMPTS = 3;
export const STOP_EXTRA_ATTEMPTS = 2;
export const STOP_RECONCILE_DELAY_MS = 4000;

// 从 Anthropic content（string 或 blocks 数组）中抽取纯文本
export function extractText(content) {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  return content
    .filter((b) => b && b.type === "text")
    .map((b) => b.text || "")
    .join("");
}

// 事件指纹（键排序）用于快照与加载期间实时缓冲的去重。
export function stableStringify(value) {
  if (Array.isArray(value)) return "[" + value.map(stableStringify).join(",") + "]";
  if (value && typeof value === "object") {
    return "{" + Object.keys(value).sort().map((key) =>
      JSON.stringify(key) + ":" + stableStringify(value[key])).join(",") + "}";
  }
  return JSON.stringify(value);
}

export function eventKey(evt) {
  return stableStringify(evt);
}

export function eventBelongsToSession(evt, sessionId, runIds) {
  if (!evt || typeof evt !== "object") return false;
  if (evt.session_id) return String(evt.session_id) === String(sessionId);
  if (evt.run_id) return runIds.has(String(evt.run_id));
  return false;
}

// 合并内建命令与已加载 skill，并按 name 去重。
export function slashCandidates(skills) {
  const items = SLASH_COMMANDS.slice();
  const seen = new Set(items.map((item) => item.name));
  for (const skill of skills || []) {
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

// 前缀匹配优先，其余子串匹配保持原顺序，避免输入 /re 时误选包含 re 的其他 Skill。
export function filterSlashCandidates(query, skills) {
  const normalized = String(query || "").toLowerCase();
  const matches = slashCandidates(skills).filter((item) =>
    !normalized || item.name.toLowerCase().includes(normalized));
  return normalized
    ? [
        ...matches.filter((item) => item.name.toLowerCase().startsWith(normalized)),
        ...matches.filter((item) => !item.name.toLowerCase().startsWith(normalized)),
      ]
    : matches;
}
