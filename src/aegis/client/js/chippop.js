// The popup of the composer's model, effort and permission chips (#13): a list
// above the message box, and a tap on a row applies it. The box is never
// written, so there is no draft to keep. The rows are complete()'s
// (commands.js), so a chip offers exactly what the typed command does.
//
// With a mouse the popup takes the focus, so no key reaches the box; on a
// touch screen the box keeps it, or the keyboard would drop. Either way the
// box gets it back only if it had it when the chip was pressed.

import { complete, rowNode } from "./commands.js";
import { ask, cancelAsk } from "./dialog.js";
import { icon } from "./glyphs.js";
import { rootOf } from "./root.js";

const CHIPS = "#chip-model, #chip-effort, #chip-perm";

function node(tag, attrs = {}) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  return n;
}

export class ChipPop {
  // host: the composer, which holds the chips; the popup is drawn in it.
  // input: its message box. touch: the (pointer: coarse) query.
  // load(): Promise<catalog> of the session in view, or null once it said why not.
  // meta(): that session. run(line, session): send a command to `session`.
  // opening(): another list is about to open; close yours.
  constructor({ host, input, t, touch, load, meta, run, opening }) {
    Object.assign(this, { host, input, t, touch, load, meta, run, opening });
    this.now = null; // what is open: {chip, cmd, session, had, sel, catalog}
    this.items = [];
    this.at = 0;
    this.held = null; // the row an Enter still down chose, applied on its release
    this.asking = null; // the `full` question, while it is open
    this.el = node("div", { class: "chip-pop", id: "chip-pop" });
    this.el.hidden = true;
    this.filter = node("input", { id: "chip-pop-filter", spellcheck: "false", autocomplete: "off", enterkeyhint: "send" });
    this.filter.placeholder = t("chippop.filter");
    this.note = node("div", { class: "note" });
    this.list = node("div", { id: "chip-pop-list", role: "listbox", tabindex: "-1" });
    this.el.append(this.filter, this.note, this.list);
    host.append(this.el);
    // A press on a row, or on the popup's frame, leaves the focus where it is.
    this.el.addEventListener("mousedown", (ev) => ev.target !== this.filter && ev.target !== this.list && ev.preventDefault());
    this.list.addEventListener("click", (ev) => {
      const r = ev.target.closest("[role=option]");
      if (r) this.choose([...this.list.children].indexOf(r));
    });
    this.filter.addEventListener("input", () => this.draw());
    this.el.addEventListener("keydown", (ev) => this.onKey(ev));
    this.el.addEventListener("keyup", (ev) => {
      if (ev.key === "Enter" && this.held !== null) this.choose(this.held);
    });
    input.addEventListener("blur", () => this.now && (this.now.sel = this.selection()));
    this.outside = (ev) => {
      if (!this.now) return;
      const path = ev.composedPath();
      if (path.includes(this.el) || path.some((n) => n.matches?.(CHIPS) && this.host.contains(n))) return;
      this.close();
    };
    this.place = this.place.bind(this);
    document.addEventListener("pointerdown", this.outside, true);
    window.addEventListener("resize", this.place);
    // The keyboard of a phone shrinks only the visual viewport.
    window.visualViewport?.addEventListener("resize", this.place);
    this.sized = new ResizeObserver(this.place); // a box that grows moves it up
    this.sized.observe(host);
  }

  get isOpen() {
    return !!this.now;
  }

  focused() {
    return this.host.getRootNode().activeElement;
  }

  selection() {
    const i = this.input;
    return [i.selectionStart, i.selectionEnd, i.selectionDirection];
  }

  // Where the box's caret goes back to: where it is while the box has the focus
  // (touch, where typing goes on under the popup), else where it was left.
  caret() {
    return this.now && this.focused() !== this.input ? this.now.sel : this.selection();
  }

  // `chip`'s popup, or closed if it is the one open. Another chip's replaces
  // it and inherits whether the box had the focus.
  toggle(chip, cmd) {
    if (this.now?.chip === chip) return void this.close({ back: true });
    const session = this.meta();
    if (!session) return;
    const had = this.now ? this.now.had : this.focused() === this.input;
    const sel = this.caret();
    this.close();
    this.opening();
    const now = (this.now = { chip, cmd, session, had, sel, catalog: null });
    this.items = [];
    this.list.replaceChildren();
    this.list.setAttribute("aria-label", this.t(`chippop.${cmd}`));
    this.filter.value = "";
    this.filter.hidden = cmd !== "model";
    this.el.classList.toggle("filtered", cmd === "model");
    this.note.textContent = this.t("chippop.loading");
    this.note.hidden = false;
    this.el.hidden = false;
    chip.setAttribute("aria-expanded", "true");
    this.place();
    if (!this.touch.matches) (cmd === "model" ? this.filter : this.list).focus({ preventScroll: true });
    this.read(now);
  }

  async read(now) {
    const catalog = await this.load();
    if (this.now !== now) return; // closed, or another chip's, meanwhile
    if (!catalog || this.meta()?.key !== now.session.key) return void this.close({ back: true });
    now.catalog = catalog;
    this.draw();
  }

  // The session's value of what is open; a model by the name /model takes.
  current() {
    const { cmd, session, catalog } = this.now;
    const s = this.meta()?.key === session.key ? this.meta() : session;
    if (cmd !== "model") return s[cmd];
    return catalog.models.find((m) => m.value === s.model || m.resolved === s.model)?.value ?? s.model;
  }

  draw() {
    const now = this.now;
    if (!now?.catalog) return;
    const { cmd, session, catalog } = now;
    const q = cmd === "model" ? this.filter.value.trim() : "";
    this.items = complete(`/${cmd} ${q}`, catalog, session, this.t).items;
    // A full id the list does not show: after the matches, so that Enter
    // applies the best of them first. The server judges it (unknown_model).
    if (q && !catalog.models.some((m) => m.value === q))
      this.items.push({ insert: `/model ${q} `, label: q, positions: [], hint: "", doc: this.t("chippop.typed"), source: "" });
    const current = this.current();
    this.at = q ? 0 : Math.max(0, this.items.findIndex((it) => it.label === current));
    this.list.replaceChildren(
      ...this.items.map((it, i) => {
        const row = rowNode(it, false);
        const mark = node("span", { class: "mk" });
        if (it.label === current) mark.append(icon("done"));
        row.prepend(mark);
        row.id = `chip-opt-${i}`;
        row.setAttribute("role", "option");
        row.setAttribute("aria-selected", String(it.label === current));
        return row;
      }),
    );
    // Only a model's efforts can be an empty list.
    const model = catalog.models.find((m) => m.value === session.model || m.resolved === session.model);
    this.note.textContent = this.items.length ? "" : this.t("chippop.noEffort", { model: model?.label ?? session.model });
    this.note.hidden = !!this.items.length;
    this.place();
    this.mark();
  }

  // Above the message box, its left edge in line with its chip and inside the
  // window, no taller than the room up to the top of it.
  place() {
    if (!this.now) return;
    const host = this.host.getBoundingClientRect();
    const top = (window.visualViewport?.offsetTop || 0) + 8;
    // 6 px: how far client.css lets it over the composer's top padding.
    this.el.style.maxHeight = `${Math.max(0, host.top + 6 - top)}px`;
    this.el.style.left = "0px";
    const at = this.now.chip.getBoundingClientRect().left;
    const left = Math.max(8, Math.min(at, document.documentElement.clientWidth - this.el.offsetWidth - 8));
    this.el.style.left = `${left - host.left}px`;
  }

  // The row the keys are on.
  mark() {
    const rows = [...this.list.children];
    rows.forEach((r, i) => r.classList.toggle("on", i === this.at));
    for (const holder of [this.list, this.filter]) {
      if (rows[this.at]) holder.setAttribute("aria-activedescendant", rows[this.at].id);
      else holder.removeAttribute("aria-activedescendant");
    }
    rows[this.at]?.scrollIntoView({ block: "nearest" });
  }

  jump(i) {
    if (!this.items.length) return;
    this.at = (i + this.items.length) % this.items.length;
    this.mark();
  }

  // Ctrl, Alt and Meta chords stay the page's. Every other key of a list with
  // no filter stops here: j, n or ? would act on the page behind it.
  onKey(ev) {
    if (ev.isComposing || ev.ctrlKey || ev.altKey || ev.metaKey) return;
    if (ev.target !== this.filter) ev.stopPropagation();
    const used = () => {
      ev.preventDefault();
      ev.stopPropagation();
    };
    if (ev.key === "Escape") {
      used();
      this.close({ back: true });
    } else if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      used();
      this.jump(this.at + (ev.key === "ArrowDown" ? 1 : -1));
    } else if ((ev.key === "Home" || ev.key === "End") && !ev.shiftKey) {
      used();
      this.jump(ev.key === "Home" ? 0 : -1);
    } else if (ev.key === "Enter") {
      used();
      if (ev.repeat) return;
      // `full` waits for the release: its question focuses OK, and a key still
      // down would answer it.
      if (this.asks(this.items[this.at])) this.held = this.at;
      else this.choose(this.at);
    } else if (ev.key === " " && ev.target !== this.filter) used();
  }

  // Whether applying this row asks first: `full`, from any other mode.
  asks(item) {
    return this.now?.cmd === "permission" && item?.label === "full" && this.current() !== "full";
  }

  choose(i) {
    const now = this.now;
    const it = this.items[i];
    this.held = null;
    if (!now || !it) return;
    if (it.label === this.current()) return void this.close({ back: true });
    const line = it.insert.trimEnd();
    if (this.asks(it)) return void this.askFull(line);
    this.close({ back: true });
    this.run(line, now.session);
  }

  async askFull(line) {
    const { session, had } = this.now;
    const sel = this.caret();
    this.close();
    const question = (this.asking = { dropped: false });
    const yes = await ask(this.t("chippop.askFull"), { ok: this.t("dialog.ok"), cancel: this.t("dialog.cancel"), root: rootOf(this.host) });
    if (this.asking === question) this.asking = null;
    if (question.dropped) return;
    // At once, still within the press that answered, so that a phone can raise
    // its keyboard. Not from under another question that replaced this one.
    if (had && !this.focused()?.closest?.(".dialog:not([hidden])")) this.refocus(sel);
    if (yes) this.run(line, session);
  }

  refocus(sel) {
    if (this.focused() === this.input) return; // it kept the focus, and its caret
    this.input.focus({ preventScroll: true });
    this.input.setSelectionRange(...sel);
  }

  // The view is changing: nothing is sent, and the focus is the new view's.
  leave() {
    if (this.asking) {
      this.asking.dropped = true;
      this.asking = null;
      cancelAsk();
    }
    this.close();
  }

  // `back`: give the box the focus again, if it had it.
  close({ back = false } = {}) {
    const now = this.now;
    if (!now) return false;
    this.now = null;
    this.held = null;
    const active = this.focused();
    if (active && this.el.contains(active)) active.blur();
    this.el.hidden = true;
    now.chip.setAttribute("aria-expanded", "false");
    if (back && now.had) this.refocus(now.sel);
    return true;
  }

  destroy() {
    this.close();
    document.removeEventListener("pointerdown", this.outside, true);
    window.removeEventListener("resize", this.place);
    window.visualViewport?.removeEventListener("resize", this.place);
    this.sized.disconnect();
    this.el.remove();
  }
}
