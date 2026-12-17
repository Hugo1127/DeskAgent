// 聊天输入框的斜杠命令补全控制器。
// 负责输入框自增高、候选筛选、键盘导航和弹窗 ARIA 状态；
// 是否发送消息由构造时注入的 onSubmit 回调决定。

import { el, icon } from "../../components.js";
import { filterSlashCandidates } from "./helpers.js";

const MAX_INPUT_HEIGHT = 200;


export class SlashCompleter {
  constructor({ textarea, menu, list, getState, loadSkills, onSubmit }) {
    this.textarea = textarea;
    this.menu = menu;
    this.list = list;
    this.getState = getState;
    this.loadSkills = loadSkills;
    this.onSubmit = onSubmit;

    this.items = [];
    this.index = 0;
    this.dismissed = false;
    this.lastQuery = null;

    this._onInput = () => this.handleInput();
    this._onBlur = () => {
      this.dismissed = true;
      this.close();
    };
    this._onDocumentPointerDown = (e) => this.handleDocumentPointerDown(e);
    this._onResize = () => this.resize();
    this._onKeydown = (e) => this.handleKeydown(e);
  }

  attach() {
    this.textarea.addEventListener("input", this._onInput);
    this.textarea.addEventListener("blur", this._onBlur);
    this.textarea.addEventListener("keydown", this._onKeydown);
    document.addEventListener("pointerdown", this._onDocumentPointerDown);
    window.addEventListener("resize", this._onResize);
    this.resize();
    requestAnimationFrame(() => this.resize());
    this.loadSkills().catch(() => {});
  }

  dispose() {
    this.textarea.removeEventListener("input", this._onInput);
    this.textarea.removeEventListener("blur", this._onBlur);
    this.textarea.removeEventListener("keydown", this._onKeydown);
    document.removeEventListener("pointerdown", this._onDocumentPointerDown);
    window.removeEventListener("resize", this._onResize);
  }

  // 输入框随内容增长（占位提示换行时也不会被裁切），到最大高度后内部滚动。
  resize() {
    this.textarea.style.height = "auto";
    const next = Math.min(
      Math.max(this.textarea.scrollHeight + 2, 46),
      MAX_INPUT_HEIGHT,
    );
    this.textarea.style.height = `${next}px`;
  }

  slashQuery() {
    const match = /^\/(\S*)$/.exec(this.textarea.value);
    return match ? match[1] : null;
  }

  syncActive() {
    const options = this.list.querySelectorAll(".slash-item");
    options.forEach((option, index) => {
      const active = index === this.index;
      option.classList.toggle("active", active);
      option.setAttribute("aria-selected", active ? "true" : "false");
    });
    const activeNode = options[this.index];
    if (!this.items.length || !activeNode) {
      this.textarea.removeAttribute("aria-activedescendant");
      return;
    }
    this.textarea.setAttribute("aria-activedescendant", `slash-option-${this.index}`);
    const listRect = this.list.getBoundingClientRect();
    const itemRect = activeNode.getBoundingClientRect();
    if (itemRect.top < listRect.top) {
      this.list.scrollTop -= listRect.top - itemRect.top + 4;
    } else if (itemRect.bottom > listRect.bottom) {
      this.list.scrollTop += itemRect.bottom - listRect.bottom + 4;
    }
  }

  close() {
    this.lastQuery = null;
    this.menu.hidden = true;
    this.textarea.setAttribute("aria-expanded", "false");
    this.textarea.removeAttribute("aria-activedescendant");
  }

  render() {
    const query = this.slashQuery();
    if (query === null || this.dismissed) {
      this.close();
      return;
    }
    const normalized = query.toLowerCase();
    if (normalized !== this.lastQuery) {
      this.index = 0;
      this.lastQuery = normalized;
    }
    this.items = filterSlashCandidates(normalized, this.getState().skills);
    if (!this.items.length) {
      this.index = 0;
      this.list.replaceChildren(
        el("div", { class: "slash-empty" }, `No commands match "/${query}".`),
      );
    } else {
      if (this.index >= this.items.length) this.index = 0;
      this.list.replaceChildren(...this.items.map((item, index) => {
        const active = index === this.index;
        return el("button", {
          type: "button",
          class: "slash-item" + (active ? " active" : ""),
          role: "option",
          id: `slash-option-${index}`,
          "aria-selected": active ? "true" : "false",
          tabindex: "-1",
          onmousedown: (e) => e.preventDefault(),
          onmouseenter: () => {
            if (this.index !== index) {
              this.index = index;
              this.syncActive();
            }
          },
          onclick: () => this.choose(item),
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
    this.menu.hidden = false;
    this.textarea.setAttribute("aria-expanded", "true");
    this.syncActive();
  }

  choose(item) {
    this.textarea.value = `/${item.name} `;
    this.dismissed = false;
    this.index = 0;
    this.close();
    this.resize();
    this.textarea.focus();
    this.textarea.setSelectionRange(this.textarea.value.length, this.textarea.value.length);
  }

  setIndex(index) {
    if (!this.items.length) return;
    this.index = (index + this.items.length) % this.items.length;
    this.syncActive();
  }

  handleInput() {
    this.resize();
    this.dismissed = false;
    const opening = this.menu.hidden && this.slashQuery() !== null;
    this.render();
    if (opening) this.loadSkills().catch(() => {});
  }

  handleDocumentPointerDown(e) {
    if (this.menu.hidden) return;
    if (e.target === this.textarea || this.menu.contains(e.target)) return;
    this.dismissed = true;
    this.close();
  }

  handleKeydown(e) {
    if (e.isComposing || e.keyCode === 229) return;
    if (!this.menu.hidden) {
      if ((e.key === "ArrowDown" || e.key === "ArrowUp") && this.items.length) {
        e.preventDefault();
        this.setIndex(this.index + (e.key === "ArrowDown" ? 1 : -1));
        return;
      }
      if ((e.key === "Enter" || (e.key === "Tab" && !e.shiftKey)) && this.items.length) {
        e.preventDefault();
        this.choose(this.items[this.index]);
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        this.dismissed = true;
        this.close();
        return;
      }
    }
    if (e.key === "Enter" && !e.shiftKey && !e.ctrlKey && !e.metaKey) {
      e.preventDefault();
      this.onSubmit();
    }
  }

  refreshIfOpen() {
    if (!this.menu.hidden) this.render();
  }

  resetAfterSubmit() {
    this.textarea.value = "";
    this.dismissed = false;
    this.close();
    this.resize();
  }
}
