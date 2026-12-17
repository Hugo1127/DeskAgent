// 权限审批队列：按会话记录待审批事件、管理弹窗生命周期并提交决策。
// 弹窗的视觉细节由 components.permissionModal 负责，本模块只做队列与状态同步。

import { permissionModal } from "../../components.js";
import {
  getState,
  previewPermission,
  respondPermission,
} from "../../store.js";


export class PermissionCenter {
  constructor({ onStop, onChange }) {
    this.onStop = onStop;
    this.onChange = onChange;
    this.pending = new Map(); // toolUseId -> { evt, sessionId, receivedAt }
    this.open = new Map(); // toolUseId -> { modal, sessionId }
  }

  sessionIdFor(evt) {
    return String(evt.session_id || getState().currentSessionId || "");
  }

  countFor(sessionId) {
    const sid = String(sessionId);
    let count = 0;
    for (const entry of this.pending.values()) {
      if (entry.sessionId === sid) count += 1;
    }
    return count;
  }

  record(evt, receivedAt = Date.now()) {
    const sid = this.sessionIdFor(evt);
    if (!sid) return;
    const key = String(evt.tool_use_id);
    const existing = this.pending.get(key);
    // 缺少 expires_at 时按“收到时刻”兜底计时；切换会话重开时保留首次记录的时间。
    this.pending.set(key, {
      evt,
      sessionId: sid,
      receivedAt: existing ? existing.receivedAt : receivedAt,
    });
    this.onChange();
  }

  drop(toolUseId) {
    const key = String(toolUseId);
    const had = this.pending.delete(key);
    const open = this.open.get(key);
    if (open) {
      open.modal.close();
      this.open.delete(key);
    }
    if (had || open) this.onChange();
  }

  // 关闭并移除指定会话的待审批记录/弹窗（服务端已终态，或切换时按快照重建）。
  clearForSession(sessionId) {
    const sid = String(sessionId || "");
    if (!sid) return;
    for (const [key, entry] of [...this.pending]) {
      if (entry.sessionId === sid) this.drop(key);
    }
  }

  // run.finished（尤其 cancelled）后关闭该 run 遗留的审批弹窗：取消后后端不会发 permission.denied。
  clearForFinishedRun(
    runId,
    sessionId,
    { replay = false, pendingReplayPerms = null } = {},
  ) {
    const rid = runId ? String(runId) : "";
    if (replay && pendingReplayPerms) {
      for (const [key, pe] of [...pendingReplayPerms]) {
        if (!rid || String(pe.run_id || "") === rid) pendingReplayPerms.delete(key);
      }
    }
    for (const [key, entry] of [...this.pending]) {
      const sameRun = rid && entry.evt.run_id && String(entry.evt.run_id) === rid;
      const sameSessionWithoutRun = !rid && sessionId &&
        entry.sessionId === String(sessionId);
      if (sameRun || sameSessionWithoutRun) this.drop(key);
    }
  }

  // 切换会话开始时立即关掉其他会话已打开的弹窗（清理其倒计时 timer），当前会话的按快照重建。
  closeOtherSessionModals(sessionId) {
    for (const [key, open] of [...this.open]) {
      if (open.sessionId !== sessionId) {
        open.modal.close();
        this.open.delete(key);
      }
    }
  }

  openModal(evt) {
    const key = String(evt.tool_use_id);
    if (this.open.has(key) || !this.pending.has(key)) return;
    const sid = this.sessionIdFor(evt);
    const entry = this.pending.get(key);
    const modal = permissionModal(evt, async (toolUseId, decision) => {
      await respondPermission(toolUseId, decision);
      // 提交成功即视为已处理，避免切换会话后再次弹出
      this.pending.delete(String(toolUseId));
      this.open.delete(String(toolUseId));
      this.onChange();
    }, () => previewPermission(evt.tool_use_id, evt.tool_name, evt.params, sid), {
      fallbackTimeoutS: getState().permissionTimeoutS,
      receivedAt: entry ? entry.receivedAt : Date.now(),
      onStop: () => this.onStop(),
    });
    document.body.appendChild(modal.overlay);
    modal.focus();
    this.open.set(key, { modal, sessionId: sid });
  }

  // 会话切换时：关闭其他会话的弹窗，弹出当前会话待审批的请求
  syncForSession(sessionId = getState().currentSessionId) {
    for (const [key, open] of [...this.open]) {
      if (open.sessionId !== sessionId) {
        open.modal.close();
        this.open.delete(key);
      }
    }
    if (!sessionId) return;
    for (const [key, entry] of [...this.pending]) {
      if (entry.sessionId === sessionId && !this.open.has(key)) {
        this.openModal(entry.evt);
      }
    }
  }

  dispose() {
    for (const open of this.open.values()) open.modal.close();
    this.open.clear();
    this.pending.clear();
  }
}
