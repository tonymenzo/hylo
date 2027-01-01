/* hylo web — the hub page: sessions, a new-session form, records, setup.
 *
 * Every call carries the hub's token in a header. The token arrives
 * once in the URL (?token=), is kept in sessionStorage and taken out of
 * the address bar; the session pages under /s/ and /r/ find it there.
 */
"use strict";
(() => {
  const S = {
    token: null, info: null, view: "sessions", sessions: [],
    presets: [], preset: null,        // the chosen preset's id, or null when none can be started
    axes: null, choice: {},           // an extension's preset axes, and the option picked on each
    catalog: null, mode: "dynamic", narrow: false,
  };
  const POLL_MS = 4000;

  const $ = (sel, root = document) => root.querySelector(sel);
  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v == null || v === false) continue;
      if (k === "class") el.className = v;
      else if (k === "text") el.textContent = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? "" : v);
    }
    for (const kid of kids.flat()) {
      if (kid == null || kid === false) continue;
      el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    }
    return el;
  }
  const fill = (el, ...kids) => el.replaceChildren(...kids.flat(3).filter((k) => k != null && k !== false));

  // ---------- API ----------
  /** JSON from /hub/api/<path>; throws on an error status. With
   *  ``raw`` it returns {status, ok, data} and leaves errors to the caller. */
  async function call(path, { method = "GET", body = null, raw = false } = {}) {
    const headers = { "X-Hylo-Token": S.token };
    if (body != null) headers["Content-Type"] = "application/json";
    let res;
    try {
      res = await fetch(`/hub/api/${path}`, { method, headers, body: body != null ? JSON.stringify(body) : null });
    } catch (e) {
      setConn(false);
      throw e;
    }
    setConn(res.status < 500);
    if (res.status === 401) { $("#gate").hidden = false; throw new Error("unauthorized"); }
    const data = await res.json().catch(() => ({ ok: false, error: res.statusText }));
    if (raw) return { status: res.status, ok: res.ok, data };
    if (!res.ok) throw new Error(data.error || res.statusText);
    return data;
  }
  /** The dot at the bar's right: red when the server is gone; else in the
   *  accent, pulsing while a session here has an agent in a turn (each
   *  row's ``working``, re-read every POLL_MS on any tab). */
  function setConn(ok) { S.connOk = ok; paintConn(); }
  function paintConn() {
    const el = $("#conn");
    const ok = S.connOk !== false;
    const n = (S.sessions || []).filter((s) => s.state === "running" && s.working > 0).length;
    const cls = "conn " + (ok ? "ok" : "bad") + (ok && n ? " working" : "");
    const text = !ok ? "connection lost" : n ? `${n} session${n === 1 ? "" : "s"} working` : "idle";
    if (el.className !== cls) el.className = cls;
    if (el.title !== text) { el.title = text; (el.querySelector(".sr-only") || el).textContent = text; }
  }
  function toast(text, err = false) {
    const el = h("div", { class: "toast" + (err ? " err" : ""), text, role: err ? "alert" : "status" });
    el.addEventListener("click", () => el.remove());
    $("#toasts").append(el);
    setTimeout(() => el.remove(), 7000);
  }

  // ---------- reporting a problem ----------
  /** When an extension names where problems are reported (its manifest's
   *  ``report``): "Report a problem" links that open a new issue there,
   *  filled in, in a new tab. The hub builds the address (POST
   *  /hub/api/report; hylo/web/report.py), with paths, keys and session
   *  content taken out. One link stays in the top bar and carries no
   *  error; one appears beside a session that could not start and
   *  carries what went wrong. Nothing is sent from here: the user reads
   *  the issue on the tracker's page and submits it there. */
  const Report = {
    label: null, ranAt: undefined,
    TIP: "Opens a new issue, filled in, in your browser. Nothing is sent until you submit it there.",
    /** The browser and the system, as plain names (no version of the system). */
    client() {
      const ua = navigator.userAgent || "";
      const os = /Windows/.test(ua) ? "Windows" : /iPhone|iPad/.test(ua) ? "iOS" : /Macintosh|Mac OS X/.test(ua) ? "macOS"
        : /Android/.test(ua) ? "Android" : /CrOS/.test(ua) ? "ChromeOS" : /Linux|X11/.test(ua) ? "Linux" : null;
      const pick = (re, name) => { const m = ua.match(re); return m ? `${name} ${m[1]}` : null; };
      const browser = pick(/Edg\/(\d+)/, "Edge") || pick(/Firefox\/(\d+)/, "Firefox") || pick(/Chrome\/(\d+)/, "Chrome")
        || pick(/Version\/(\d+)[\d.]* Safari/, "Safari") || (/AppleWebKit/.test(ua) ? "WebKit" : null);
      return { os, browser };
    },
    async url(where, error = null) {
      return (await call("report", { method: "POST", body: { where, error, client: this.client() } })).url;
    },
    /** The top bar's link, with what the hub knows now (the setup check's rows among it). */
    async refresh() {
      if (!this.label) return;
      try { const a = $("#report"); a.href = await this.url("hub"); a.hidden = false; } catch { /* it stays as it was */ }
    },
    boot() {
      const ext = (S.info.extensions || []).find((e) => e.report);
      if (!ext) return;
      this.label = ext.report.label;
      for (const a of [$("#report"), $("#start-report")]) { a.textContent = this.label; a.title = this.TIP; }
      this.refresh();
    },
  };

  // ---------- formatting ----------
  function when(ts) {
    if (!ts) return "—";
    const d = new Date(ts * 1000);
    const day = d.toDateString() === new Date().toDateString() ? "" : d.toLocaleDateString(undefined, { month: "short", day: "numeric" }) + " ";
    return day + d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  }
  const money = (v) => (v == null ? "—" : `$${Number(v).toFixed(v < 1 ? 3 : 2)}`);
  function size(n) {
    if (n == null) return "—";
    const units = ["B", "kB", "MB", "GB"];
    let i = 0;
    while (n >= 1000 && i < units.length - 1) { n /= 1000; i++; }
    return `${n.toFixed(i ? 1 : 0)} ${units[i]}`;
  }
  function itemsText(items, none) {
    if (typeof items === "string") return items;
    if (!items || !items.length) return none;
    return items.length > 4 ? `${items.slice(0, 4).join(", ")} and ${items.length - 4} more` : items.join(", ");
  }

  // ---------- a row's own actions: rename, delete ----------
  /** Each row of the sessions and records lists ends in one small
   *  button that is always there; it opens a menu with Rename and
   *  Delete. Nothing in the list appears, disappears or moves: the
   *  menu and a rename's message float over the page, the name is
   *  edited in its own cell, and a delete is confirmed in a dialog.
   *  While any of these is open the lists are not redrawn. */
  const NAME_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
  const NAME_RULE = "1 to 64 letters, digits, dots, dashes or underscores, starting with a letter or digit";
  const Rows = { hold: 0, menu: null };
  function closeMenu(refocus = true) {
    const m = Rows.menu;
    if (!m) return;
    Rows.menu = null; Rows.hold--;
    m.el.remove(); m.btn.setAttribute("aria-expanded", "false");
    document.removeEventListener("mousedown", m.away, true);
    window.removeEventListener("resize", m.close); window.removeEventListener("scroll", m.close, true);
    if (refocus) m.btn.focus();
  }
  /** items: [{text, run, off}] where off is why it cannot be chosen now. */
  function openMenu(btn, items) {
    if (Rows.menu) { const same = Rows.menu.btn === btn; closeMenu(same); if (same) return; }
    const why = [...new Set(items.map((i) => i.off).filter(Boolean))];
    const el = h("div", { class: "row-menu", role: "menu", "aria-label": btn.getAttribute("aria-label") },
      items.map((i) => {
        const b = h("button", { type: "button", role: "menuitem", text: i.text, class: i.danger ? "danger" : null, "aria-disabled": i.off ? "true" : null });
        b.addEventListener("click", () => { if (i.off) return; closeMenu(false); i.run(); });
        return b;
      }),
      why.length ? h("p", { class: "row-menu-note", text: why.join(" ") }) : null);
    document.body.append(el);
    const r = btn.getBoundingClientRect(), box = el.getBoundingClientRect();
    const top = r.bottom + 4 + box.height > window.innerHeight ? Math.max(4, r.top - 4 - box.height) : r.bottom + 4;
    el.style.top = `${top}px`;
    el.style.left = `${Math.max(4, Math.min(r.right - box.width, window.innerWidth - box.width - 4))}px`;
    const buttons = [...el.querySelectorAll("button")];
    el.addEventListener("keydown", (e) => {
      const i = buttons.indexOf(document.activeElement);
      if (e.key === "ArrowDown") { e.preventDefault(); buttons[(i + 1) % buttons.length].focus(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); buttons[(i - 1 + buttons.length) % buttons.length].focus(); }
      else if (e.key === "Home") { e.preventDefault(); buttons[0].focus(); }
      else if (e.key === "End") { e.preventDefault(); buttons[buttons.length - 1].focus(); }
      else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeMenu(); }
      else if (e.key === "Tab") { closeMenu(); }
    });
    const m = { el, btn, away: (e) => { if (!el.contains(e.target) && !btn.contains(e.target)) closeMenu(false); }, close: () => closeMenu(false) };
    document.addEventListener("mousedown", m.away, true);
    window.addEventListener("resize", m.close); window.addEventListener("scroll", m.close, true);
    Rows.menu = m; Rows.hold++;
    btn.setAttribute("aria-expanded", "true");
    buttons[0].focus();
  }
  function moreButton(what, key, items) {
    const btn = h("button", { class: "more-btn", type: "button", "aria-haspopup": "menu", "aria-expanded": "false",
      "aria-label": `Rename or delete ${what}`, title: "Rename or delete" }, h("span", { class: "more-dots", "aria-hidden": "true" }));
    btn.dataset.key = key;
    btn.addEventListener("click", () => openMenu(btn, items()));
    btn.addEventListener("keydown", (e) => { if (e.key === "ArrowDown" && !Rows.menu) { e.preventDefault(); openMenu(btn, items()); } });
    return btn;
  }
  /** Edit a name where it stands: an input laid over the cell (the
   *  cell keeps its size), Enter to save, Escape or leaving to give up.
   *  save(name) rejects with what to tell the user, shown under the input. */
  function renameInline(cell, current, what, save, after, free = null) {
    if (cell.querySelector(".rename-input")) return;
    const input = h("input", { class: "rename-input", type: "text", value: current, spellcheck: "false", autocomplete: "off",
      maxlength: free ? "80" : "64", "aria-label": free ? `Title of ${what}` : `New name for ${what}`, placeholder: free ? "title" : null,
      title: free ? "Enter saves, Escape cancels. Empty: no title." : `Enter saves, Escape cancels. ${NAME_RULE}.` });
    if (free) input.classList.add("free");
    const note = h("div", { class: "rename-note", role: "alert", hidden: true });
    cell.classList.add("renaming");
    cell.append(input);
    document.body.append(note);     // over the page, so a list that scrolls sideways does not cut it off
    Rows.hold++;
    let done = false, saving = false;
    const finish = (refocus) => {
      if (done) return;
      done = true; Rows.hold--;
      input.remove(); note.remove(); cell.classList.remove("renaming");
      after(refocus);
    };
    const say = (text) => {
      note.textContent = text; note.hidden = false; input.setAttribute("aria-invalid", "true");
      const r = input.getBoundingClientRect();
      note.style.left = `${Math.max(4, Math.min(r.left, window.innerWidth - note.offsetWidth - 4))}px`;
      note.style.top = `${r.bottom + 4}px`;
    };
    input.addEventListener("input", () => { note.hidden = true; input.removeAttribute("aria-invalid"); });
    input.addEventListener("keydown", async (e) => {
      e.stopPropagation();
      if (e.key === "Escape") { e.preventDefault(); finish(true); return; }
      if (e.key !== "Enter" || saving) return;
      e.preventDefault();
      const name = input.value.trim();
      if (name === current) { finish(true); return; }
      if (!free && !NAME_RE.test(name)) { say(`A name is ${NAME_RULE}.`); return; }
      saving = true; input.readOnly = true;
      try { await save(name); finish(true); }
      catch (err) { saving = false; input.readOnly = false; say(String(err.message || err)); input.focus(); }
    });
    input.addEventListener("blur", () => { if (!saving) setTimeout(() => { if (document.activeElement !== input) finish(false); }, 0); });
    input.focus(); input.select();
  }
  /** A dialog over the page. render(close) returns its content; Escape
   *  and a click outside close it; the focus stays inside and goes back
   *  to where it was. */
  const Dialog = {
    last: null,
    open(render) {
      const box = $("#dialog");
      if (box.hidden) { this.last = document.activeElement; Rows.hold++; }
      const card = h("div", { class: "overlay-card pane dialog-card", role: "dialog", "aria-modal": "true" });
      fill(card, render(() => this.close()));
      const title = card.querySelector(".pane-title");
      if (title) { title.id = "dialog-title"; card.setAttribute("aria-labelledby", "dialog-title"); }
      fill(box, card);
      box.hidden = false;
      (card.querySelector("[data-first]") || card.querySelector("button"))?.focus();
    },
    close() {
      const box = $("#dialog");
      if (box.hidden) return;
      box.hidden = true; fill(box); Rows.hold--;
      const last = this.last;
      this.last = null;
      // The lists were held still while it was open: draw them as they are now.
      const key = last?.dataset?.key;
      Promise.all([refreshSessions(), S.view === "records" ? loadRecords() : null]).then(() => {
        if (last && last.isConnected) last.focus();
        else if (key) focusKey($("#hub-main"), key);
      });
    },
    wire() {
      const box = $("#dialog");
      box.addEventListener("mousedown", (e) => { if (e.target === box) this.close(); });
      box.addEventListener("keydown", (e) => {
        if (e.key === "Escape") { e.preventDefault(); this.close(); return; }
        if (e.key !== "Tab") return;
        const f = [...box.querySelectorAll("button:not([disabled]), a[href], input")];
        if (!f.length) return;
        const first = f[0], last = f[f.length - 1];
        if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
        else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
      });
    },
  };
  /** Ask before something that cannot be taken back by the same click. */
  function confirmDialog({ title, lines, action, onYes, back = null, kind = "danger" }) {
    Dialog.open((close) => {
      const yes = h("button", { type: "button", class: kind, text: action });
      yes.addEventListener("click", async () => {
        yes.disabled = true;
        try { await onYes(); (back || close)(); }
        catch (e) { yes.disabled = false; toast(String(e.message || e), true); }
      });
      const no = h("button", { type: "button", text: "Cancel", "data-first": true, onclick: () => (back || close)() });
      return [h("h2", { class: "pane-title", text: title }), lines.map((l) => (l instanceof Node ? l : h("p", { text: l }))),
        h("div", { class: "dialog-acts" }, no, yes)];
    });
  }
  const plural = (n, one, many = one + "s") => `${n} ${n === 1 ? one : many}`;
  function focusKey(box, key) {
    for (const el of box.querySelectorAll("[data-key]")) if (el.dataset.key === key) { el.focus(); return; }
  }

  async function deleteSession(name) {
    let plan;
    try { plan = await call(`sessions/removal?name=${encodeURIComponent(name)}`); }
    catch (e) { toast(`delete ${name}: ${e.message || e}`, true); return; }
    const lines = [
      `The conversation: its journal and its agents' logs${plan.sandboxes.length ? `, and the working files of ${plural(plan.sandboxes.length, "agent")} kept in the store` : ""} (${plural(plan.files, "file")}, ${size(plan.bytes)}).`,
    ];
    if (plan.outside.length) {
      lines.push(h("p", null, "Left where they are, since they are outside the store: the agents' working files in ",
        plan.outside.slice(0, 4).flatMap((p, i) => [i ? ", " : "", h("code", { text: p })]),
        plan.outside.length > 4 ? ` and ${plan.outside.length - 4} more folders` : "", "."));
    }
    lines.push("It goes to the trash, and can be put back from there until the trash is emptied.");
    confirmDialog({
      title: `Delete ${name}?`, lines, action: "Delete",
      onYes: async () => { await call("sessions/delete", { method: "POST", body: { name } }); toast(`${name} is in the trash.`); Trash.count(); },
    });
  }

  // ---------- the trash ----------
  const Trash = {
    async count() {
      let data;
      try { data = await call("trash"); } catch { return null; }
      for (const el of document.querySelectorAll(".trash-count")) el.textContent = String(data.entries.length);
      return data.entries;
    },
    async open() {
      const entries = (await this.count()) || [];
      const again = () => this.open();
      Dialog.open((close) => {
        const row = (e) => {
          const what = e.kind === "record" ? (e.path || e.name) : e.name;
          const put = h("button", { type: "button", class: "small-btn", text: "put back", "aria-label": `Put ${what} back`, onclick: async () => {
            try { await call("trash/restore", { method: "POST", body: { where: e.where, id: e.id } }); toast(`${what} is back.`); refreshSessions(); if (S.info.records) loadRecords(); }
            catch (err) { toast(String(err.message || err), true); }
            again();
          } });
          put.disabled = !e.kind;
          const gone = h("button", { type: "button", class: "small-btn stop", text: "delete for good", "aria-label": `Delete ${what} for good`, onclick: () => confirmDialog({
            title: `Delete ${what} for good?`, lines: [`${e.kind === "record" ? "This record" : "This session"} (${plural(e.files ?? 0, "file")}, ${size(e.bytes)}) is removed from the disk. This cannot be undone.`],
            action: "Delete for good", back: again,
            onYes: () => call("trash/purge", { method: "POST", body: { where: e.where, id: e.id } }),
          }) });
          return h("tr", null,
            h("td", { class: "wide", text: e.kind || "?" }), h("td", { class: "name", text: what }),
            h("td", { class: "wide when", text: when(e.deleted_at) }), h("td", { class: "num", text: size(e.bytes) }),
            h("td", { class: "acts" }, put, gone));
        };
        const empty = h("button", { type: "button", class: "stop", text: "Empty the trash…", onclick: () => confirmDialog({
          title: "Empty the trash?", lines: [`${plural(entries.length, "item")} ${entries.length === 1 ? "is" : "are"} removed from the disk. This cannot be undone.`],
          action: "Empty the trash", back: again,
          onYes: () => call("trash/purge", { method: "POST", body: { all: true } }),
        }) });
        empty.disabled = !entries.length;
        return [h("h2", { class: "pane-title", text: "trash" }),
          entries.length
            ? h("div", { class: "trash-list" }, h("table", { class: "hub-table" },
                h("thead", null, h("tr", null, h("th", { class: "wide", text: "kind" }), h("th", { text: "name" }), h("th", { class: "wide", text: "deleted" }), h("th", { class: "num", text: "size" }), h("th"))),
                h("tbody", null, entries.map(row))))
            : h("div", { class: "empty", text: "The trash is empty." }),
          h("div", { class: "dialog-acts" }, empty, h("button", { type: "button", text: "Close", "data-first": true, onclick: close }))];
      });
    },
  };

  // ---------- sessions ----------
  /** The column of sessions: two lines each, the whole entry a link.
   *  Line 1 the name after a dot (hollow when stopped, steady when
   *  running, pulsing while an agent in it is in a turn: the top bar's
   *  signal), line 2 when it started and what it cost. The entry is
   *  redrawn only when what it shows changes, so the 4 s refresh leaves
   *  the scroll position, the focus and the pointer where they were. */
  function stopSession(name) {
    confirmDialog({
      title: `Stop ${name}?`, action: "Stop",
      lines: ["Its agents stop now. Nothing is lost: open it and write to it, or choose Continue, to go on."],
      onYes: async () => { await call("sessions/stop", { method: "POST", body: { name } }); },
    });
  }
  /** Continue a stopped session: its agents come back with their
   *  conversations, under the same id, and its page is opened. */
  async function continueSession(name, accepted = false) {
    try {
      const res = await call("sessions/resume", { method: "POST", body: accepted ? { name, api_key_ok: true } : { name }, raw: true });
      if (res.status === 409 && res.data.needs === "api_key_ok") {
        const keys = (res.data.engines || []).map((e) => `${e.label} (${e.key})`).join(", ");
        confirmDialog({ title: `Continue ${name} on an API key?`, action: "Continue", kind: "primary",
          lines: [`It would be paid by an API key, billed per use: ${keys}.`],
          onYes: () => continueSession(name, true) });
        return;
      }
      if (!res.ok) throw new Error(res.data.error || "refused");
      location.assign(res.data.url);
    } catch (e) { toast(`The session was not continued: ${String(e.message || e)}`, true); }
  }
  function sessionEntry(s) {
    const running = s.state === "running", working = running && s.working > 0;
    const state = working ? "working" : running ? "running" : "stopped";
    const facts = [state, s.agents != null ? plural(s.agents, "agent") : null,
      s.toolkits && s.toolkits.length ? `toolkits: ${s.toolkits.join(", ")}` : null,
      s.started ? `started ${new Date(s.started * 1000).toLocaleString()}` : null].filter(Boolean).join(" · ");
    // The title is the entry's main line when there is one, with the id small beneath it,
    // beside the time and the cost; without a title the id is the main line, as before.
    const lines = [
      h("span", { class: "sess-line" }, h("span", { class: `sess-dot ${state}`, "aria-hidden": "true" }), h("span", { class: `sess-name${s.title ? " titled" : ""}`, text: s.title || s.name }),
        h("span", { class: "sr-only", text: `, ${state}` })),
      h("span", { class: "sess-meta" }, s.title ? h("span", { class: "sess-id", text: s.name }) : null,
        `${s.title ? " · " : ""}${when(s.started)} · ${money(s.cost)}${s.url ? "" : " · no web view"}`)];
    const tip = `${s.title ? `${s.title} · ` : ""}${s.name} · ${facts}`;
    const link = s.url ? h("a", { class: "sess-link", href: s.url, title: tip }, lines) : h("div", { class: "sess-link", title: tip }, lines);
    const el = h("div", { class: "sess", role: "listitem" }, link);
    // A running session's folder and address are in use: it is stopped before its id is changed.
    const off = running ? "A running session is stopped before its id is changed or it is deleted." : !s.stored ? "This session has no record in the store." : null;
    const again = async (refocus) => { const key = more.dataset.key; await refreshSessions(); if (refocus) focusKey($("#sessions"), key); };
    const more = moreButton(`session ${s.title || s.name}`, `more:${s.name}`, () => [
      { text: "Edit title", off: s.stored || running ? null : "This session has no record in the store.",
        run: () => renameInline(el, s.title || "", `session ${s.name}`,
          (title) => call("sessions/title", { method: "POST", body: { name: s.name, title } }), again, true) },
      running ? { text: "Stop…", run: () => stopSession(s.name) } : null,
      !running && s.stored ? { text: "Continue", run: () => continueSession(s.name) } : null,
      { text: "Rename id…", off, run: () => renameInline(el, s.name, `session ${s.name}`,
          (to) => call("sessions/rename", { method: "POST", body: { name: s.name, to } }).then(() => { more.dataset.key = `more:${to}`; }), again) },
      { text: "Delete…", off, danger: true, run: () => deleteSession(s.name) },
    ].filter(Boolean));
    el.append(more);
    return el;
  }
  async function refreshSessions() {
    let data;
    try { data = await call("sessions"); } catch { return; }
    S.sessions = data.sessions;
    paintConn();
    if (Rows.hold > 0) return;     // a menu, a rename or a dialog is open: the list stays as it is
    const box = $("#sessions");
    let list = box.querySelector(".sess-list");
    if (!data.sessions.length) {
      if (!box.querySelector(".empty.none")) fill(box, h("div", { class: "empty none", text: "No sessions yet." }));
      return;
    }
    if (!list) { list = h("div", { class: "sess-list", role: "list" }); fill(box, list); }
    const focused = document.activeElement && box.contains(document.activeElement) ? [document.activeElement.dataset.key, document.activeElement.getAttribute("href")] : null;
    const top = box.scrollTop;
    const have = new Map([...list.children].map((el) => [el.dataset.name, el]));
    for (const [i, s] of data.sessions.entries()) {
      const shape = JSON.stringify([s.name, s.title, s.state, s.working > 0, s.url, s.started, s.cost, s.agents, s.toolkits, s.stored]);
      let el = have.get(s.name);
      have.delete(s.name);
      if (!el || el.dataset.shape !== shape) {
        const fresh = sessionEntry(s);
        fresh.dataset.name = s.name; fresh.dataset.shape = shape;
        if (el) el.replaceWith(fresh);
        el = fresh;
      }
      if (list.children[i] !== el) list.insertBefore(el, list.children[i] || null);
    }
    for (const gone of have.values()) gone.remove();
    let note = box.querySelector(".sess-older");
    if (data.truncated && !note) box.append(h("p", { class: "dim small sess-older", text: "Older sessions are not listed." }));
    if (!data.truncated && note) note.remove();
    if (box.scrollTop !== top) box.scrollTop = top;
    if (focused && !box.contains(document.activeElement)) {
      const el = [...box.querySelectorAll("[data-key], a")].find((e) => (focused[0] && e.dataset.key === focused[0]) || (focused[1] && e.getAttribute("href") === focused[1]));
      el?.focus({ preventScroll: true });
    }
  }
  /** The column folds away to a rail and comes back; the choice is kept
   *  (static/prefs.js applies it before the page is first drawn). */
  function paintSide() {
    const closed = document.documentElement.dataset.side === "closed";
    const btn = $("#side-toggle");
    btn.setAttribute("aria-expanded", closed ? "false" : "true");
    btn.title = closed ? "Show the list of sessions" : "Hide the list of sessions";
    btn.setAttribute("aria-label", btn.title);
  }
  function toggleSide() {
    const root = document.documentElement;
    const closed = root.dataset.side !== "closed";
    if (closed) root.dataset.side = "closed"; else delete root.dataset.side;
    try { localStorage.setItem("hylo-hub-side", closed ? "closed" : "open"); } catch { /* private mode */ }
    paintSide();
  }

  // ---------- new session: the preset ----------
  const presetById = (id) => S.presets.find((p) => p.id === id) || null;
  function ceilingText(ceiling, none) {
    if (ceiling === "loadout") return "the project's active loadout";
    if (ceiling === "all") return "every installed toolkit";
    return itemsText(ceiling, none);
  }
  function detailsList(p, file) {
    const d = p.details || {};
    // The engine and model are the Harness and Model rows' to say: a preset's own are replaced by them.
    const rows = [["file", file ? p.id : null], ["deepest level", d.max_depth],
      ["starts with", d.loadout ? `loadout ${d.loadout}` : null], ["starting toolkits", itemsText(d.toolkits, null)]];
    return h("dl", { class: "kv" }, rows.filter(([, v]) => v != null && v !== "").flatMap(([k, v]) => [h("dt", { text: k }), h("dd", { text: String(v) })]));
  }
  /** A preset's facts, closed until asked for (the preset cards). */
  function disclosure(p, file = true) {
    return h("details", { class: "more" }, h("summary", { text: "Details" }), detailsList(p, file));
  }
  function paintCards() {
    const box = $("#presets");
    if (!S.presets.length) return fill(box, h("div", { class: "empty", text: "The presets directory holds no .yaml config." }));
    if (!presetById(S.preset)) S.preset = S.presets[0].id;
    fill(box, S.presets.map((p) => {
      const input = h("input", { type: "radio", name: "preset", value: p.id });
      input.checked = p.id === S.preset;
      input.addEventListener("change", () => { S.preset = p.id; presetChanged(); });
      return h("div", { class: "preset" },
        h("label", null, input, h("b", { text: p.title }), p.description ? h("span", { class: "desc", text: p.description }) : null),
        disclosure(p));
    }));
  }
  /** Whether an axis is a row under the choices made on the axes before it. */
  const axisApplies = (axis) => !axis.when || Object.entries(axis.when).every(([id, ids]) => ids.includes(S.choice[id]));
  /** The axes that are choices now, in order. */
  const liveAxes = (upTo = S.axes.axes.length) => S.axes.axes.slice(0, upTo).filter((a) => a.options && axisApplies(a));
  function axisEntry(swap = null) {
    const live = liveAxes();
    const want = (a) => (swap && swap.id === a.id ? swap.option : S.choice[a.id]);
    return S.axes.presets.find((e) => Object.keys(e.when).length === live.length && live.every((a) => e.when[a.id] === want(a))) || null;
  }
  // The axes are settled in their order: an earlier choice stands, and a later axis offers only
  // the options that still lead to a preset. So a choice never lands on a combination that
  // cannot be had, and no line has to appear to say so.
  function axisOffers(i, id) {
    const axis = S.axes.axes[i], before = liveAxes(i);
    return S.axes.presets.some((e) => e.preset && presetById(e.preset) && e.when[axis.id] === id
      && before.every((a) => e.when[a.id] === S.choice[a.id]));
  }
  function settleAxes(from = 0) {
    S.axes.axes.forEach((axis, i) => {
      if (i < from || !axis.options || !axisApplies(axis) || axisOffers(i, S.choice[axis.id])) return;
      const next = axis.options.find((o) => axisOffers(i, o.id));
      if (next) S.choice[axis.id] = next.id;
    });
  }
  /** Why an option of a later axis is not offered: the reason its combination gives. */
  function axisRefusal(axis, id) {
    const entry = axisEntry({ id: axis.id, option: id });
    return (entry && entry.unavailable) || "Not available with the choices above.";
  }
  function paintAxes() {
    const box = $("#axes");
    const entry = axisEntry();
    const preset = entry && entry.preset ? presetById(entry.preset) : null;
    S.preset = preset ? preset.id : null;
    const controls = [];
    S.axes.axes.forEach((axis, i) => {
      if (!axisApplies(axis)) return;
      const labelId = `axis-${axis.id}`;
      if (!axis.options) {             // a row that states something
        controls.push(h("div", { class: "axis" }, h("div", { class: "axis-label", id: labelId, text: axis.label }),
          h("div", { class: "axis-value", "aria-labelledby": labelId, text: axis.value }),
          h("div", { class: "axis-desc", text: axis.description || "" })));
        return;
      }
      const picked = axis.options.find((o) => o.id === S.choice[axis.id]);
      controls.push(h("div", { class: "axis" },
        h("div", { class: "axis-label", id: labelId, text: axis.label }),
        h("div", { class: "seg big", role: "radiogroup", "aria-labelledby": labelId }, axis.options.map((o) => {
          const on = o.id === S.choice[axis.id];
          const btn = h("button", { type: "button", role: "radio", "aria-checked": on ? "true" : "false", class: on ? "active" : null, text: o.label,
            onclick: () => { S.choice[axis.id] = o.id; settleAxes(i + 1); paintAxes(); presetChanged(); $(`#axes [data-key="${axis.id}:${o.id}"]`)?.focus(); } });
          btn.dataset.key = `${axis.id}:${o.id}`;
          if (!on && liveAxes(i).length && !axisOffers(i, o.id)) { btn.disabled = true; btn.title = axisRefusal(axis, o.id); }
          return btn;
        })),
        picked && picked.field && Hosted[picked.field]
          ? h("div", { class: "axis-field" }, Hosted[picked.field])
          : h("div", { class: "axis-desc", text: picked ? picked.description : "" })));
    });
    // Behind axes a preset has no "Details": the rows below (harness, model, tools, advanced)
    // already say and set what it held. Only a combination that cannot be had says so here.
    const foot = preset ? null
      : h("div", { class: "axis-foot unavailable", role: "status", text: entry && entry.unavailable ? entry.unavailable : "This combination is not available." });
    fill(box, controls, ...(foot ? [foot] : []));
  }
  async function loadPresets() {
    let data;
    try { data = await call("presets"); } catch { return; }
    S.presets = data.presets;
    if (S.axes) { $("#axes").hidden = false; $("#presets").hidden = true; settleAxes(); paintAxes(); }
    else paintCards();
    presetChanged();
  }
  function presetChanged() {
    paintFields();
    paintAdvanced();
    loadHarness();
    Composer.paint();
    paintCuration();
  }

  // ---------- new session: tools ----------
  let Picker = null;
  function groupsFor(kit) {
    for (const ext of S.info.extensions) {
      const groups = (ext.bundle_groups || {})[kit];
      if (groups) return groups;
    }
    return null;
  }
  async function loadCatalog() {
    let data;
    try { data = await call("catalog"); } catch { data = { available: false, reason: "the catalog could not be loaded" }; }
    const note = $("#tools-note");
    if (!data.available) {
      S.catalog = null;
      $("#tools").hidden = true;
      note.hidden = false;
      note.textContent = `Tool curation is not available here (${data.reason}); the session uses the preset's own tools.`;
      return;
    }
    S.catalog = data;
    note.hidden = true;
    $("#tools").hidden = false;
    Picker = window.HyloPicker({ h, fill, call, toast, groupsFor, onChange: paintCuration });
    Picker.setCatalog(data);
    Picker.mount($("#picker"));
    for (const b of document.querySelectorAll("#curation-mode button")) b.addEventListener("click", () => setMode(b.dataset.mode));
    $("#narrow").addEventListener("change", (e) => {
      S.narrow = e.target.checked;
      if (S.narrow && !Picker.counts().toolkits) { Picker.selectAll(); Picker.render(); }
      paintCuration();
    });
    paintCuration();
  }
  function setMode(mode) {
    S.mode = mode;
    // Manual starts from the preset's own ceiling, not from nothing.
    const d = (presetById(S.preset) || {}).details || {};
    if (mode === "manual" && Picker && !Picker.counts().toolkits && d.ceiling_loadout) Picker.useLoadout(d.ceiling_loadout);
    paintCuration();
    $(`#curation-mode [data-mode="${mode}"]`).focus();
  }
  function paintCuration() {
    if (!S.catalog || !Picker) return;
    for (const b of document.querySelectorAll("#curation-mode button")) {
      const on = b.dataset.mode === S.mode;
      b.classList.toggle("active", on);
      b.setAttribute("aria-checked", on ? "true" : "false");
    }
    const manual = S.mode === "manual";
    const d = (presetById(S.preset) || {}).details || {};
    const starts = d.loadout ? `the loadout ${d.loadout}` : itemsText(d.toolkits, "no toolkits");
    const ceiling = d.ceiling == null ? "nothing more" : ceilingText(d.ceiling, "nothing more");
    let hint;
    if (manual) hint = `Selection: ${Picker.summary()}.`;
    else if (S.narrow) hint = `Starts with ${starts}. Can add tools from the selection: ${Picker.summary()}.`;
    else hint = `Starts with ${starts}. Can add tools from ${ceiling}.`;
    $("#curation-desc").textContent = manual
      ? "Agents are limited to the tools selected below."
      : "Tools are assigned dynamically by the root agent.";
    $("#curation-desc").title = hint;
    $("#narrow-row").style.visibility = manual ? "hidden" : "visible";
    $("#picker").hidden = !(manual || S.narrow);
  }
  function curation() {
    if (!S.catalog || !Picker) return null;
    if (S.mode === "manual") return { mode: "manual", selection: Picker.selection() };
    return S.narrow ? { mode: "dynamic", selection: Picker.selection() } : { mode: "dynamic" };
  }

  // ---------- new session: extension fields, start ----------
  // A select with a few options is a control like the preset's: a labelled
  // row with one button per option.
  function segmentField(ext, f, id) {
    const hidden = h("input", { type: "hidden", id });
    hidden.dataset.ext = ext.id; hidden.dataset.field = f.name; hidden.dataset.type = f.type;
    hidden.value = f.default != null ? String(f.default) : f.options[0];
    const labels = f.option_labels || {};
    const buttons = f.options.map((o) => h("button", { type: "button", role: "radio", text: labels[o] || o, "data-value": o }));
    const paint = () => { for (const b of buttons) { const on = b.dataset.value === hidden.value; b.classList.toggle("active", on); b.setAttribute("aria-checked", on ? "true" : "false"); } };
    for (const b of buttons) b.addEventListener("click", () => { hidden.value = b.dataset.value; paint(); });
    paint();
    const seg = h("div", { class: "seg big", role: "radiogroup", "aria-labelledby": `${id}-label` }, buttons, hidden);
    if (f.where === "advanced") return [h("span", { id: `${id}-label`, text: f.label, title: f.help || null }), seg];
    return h("div", { class: "axis" }, h("div", { class: "axis-label", id: `${id}-label`, text: f.label }), seg,
      h("div", { class: "axis-desc", text: f.help || "" }));
  }
  /** One field's input, carrying what readFields needs to send it. */
  function fieldControl(ext, f, id) {
    let input;
    if (f.type === "textarea") input = h("textarea", { id, rows: 3 });
    else if (f.type === "select") {
      input = h("select", { id }, f.required ? null : h("option", { value: "", text: "—" }),
        f.options.map((o) => h("option", { value: o, text: (f.option_labels || {})[o] || o })));
    } else input = h("input", { id, type: f.type === "checkbox" ? "checkbox" : f.type, step: f.type === "number" ? "any" : null });
    if (f.type === "checkbox") input.checked = f.default === true;
    else if (f.default != null) input.value = String(f.default);
    if (f.required && f.type !== "checkbox") input.required = true;
    input.dataset.ext = ext.id; input.dataset.field = f.name; input.dataset.type = f.type;
    return input;
  }
  /** A field as the nodes of its place: a row of the form, or a label and a control of the
   *  Advanced grid. A line of text, a number or a list is a row like the model's, sized as it is. */
  function fieldInput(ext, f) {
    const id = `f-${ext.id}-${f.name}`;
    const label = f.label + (f.required ? " *" : "");
    if (f.type === "select" && f.options.length <= 5 && (f.required || f.default != null)) return segmentField(ext, f, id);
    const input = fieldControl(ext, f, id);
    if (f.where === "advanced") {
      if (f.type === "select") input.className = "model-select";
      return [h("label", { for: id, text: label, title: f.help || null }), input];
    }
    const help = f.help ? h("div", { class: "help", text: f.help }) : null;
    if (f.type === "checkbox") return h("div", { class: "field check" }, h("label", null, input, f.label), help);
    if (f.type === "textarea") return h("div", { class: "field" }, h("label", { for: id, text: label }), input, help);
    input.className = "model-select";
    return h("div", { class: "axis" }, h("label", { class: "axis-label", for: id, text: label }), input,
      h("div", { class: "axis-desc", text: f.help || "" }));
  }
  // Fields[i] = { when, nodes }: every field built once, shown or hidden as the axes are chosen.
  // Hosted[name]: the input of a field an axis option shows in its own row.
  const Fields = [], Hosted = {};
  function buildFields() {
    const groups = [], advanced = [];
    for (const ext of S.info.extensions) {
      const rows = [], heads = new Map();
      for (const f of ext.fields) {
        if (f.hosted) {
          const input = fieldControl(ext, f, `f-${ext.id}-${f.name}`);
          input.className = "model-select";
          input.placeholder = f.help || f.label;
          input.setAttribute("aria-label", f.label);
          Hosted[f.name] = input;
          continue;
        }
        const nodes = [fieldInput(ext, f)].flat();
        Fields.push({ when: f.when || null, nodes, heading: f.where === "advanced" ? f.heading : null });
        if (f.where !== "advanced") { rows.push(...nodes); continue; }
        if (!heads.has(f.heading)) heads.set(f.heading, []);
        heads.get(f.heading).push(...nodes);
      }
      if (rows.length) groups.push(h("div", { class: "ext-group" }, rows));
      for (const [heading, nodes] of heads) {
        const head = h("div", { class: "adv-head", text: heading });
        head.dataset.extHead = heading;
        advanced.push(head, ...nodes);
      }
    }
    fill($("#ext-fields"), groups);
    $("#advanced .adv-grid").append(...advanced);
    paintFields();
  }
  /** Show the fields the chosen axes offer; a heading goes with its last field. */
  function paintFields() {
    const shown = new Set();
    for (const f of Fields) {
      const on = !f.when || Object.entries(f.when).every(([axis, ids]) => ids.includes(S.choice[axis]));
      for (const n of f.nodes) n.hidden = !on;
      if (on && f.heading) shown.add(f.heading);
    }
    for (const head of document.querySelectorAll("#advanced [data-ext-head]")) head.hidden = !shown.has(head.dataset.extHead);
  }
  // Advanced: hylo's own settings for this session. Empty means the preset's.
  function readAdvanced() {
    const out = {};
    for (const el of document.querySelectorAll("#advanced input[data-adv]")) {
      if (el.value === "") continue;
      out[el.dataset.adv] = Math.round(Number(el.value) * Number(el.dataset.scale || 1));
    }
    // A switch is sent only once it has been set by hand; until then it shows the preset's.
    for (const seg of document.querySelectorAll("#advanced .seg[data-adv]")) {
      if (seg.dataset.touched) out[seg.dataset.adv] = seg.querySelector(".active").dataset.value === "true";
    }
    return Object.keys(out).length ? out : null;
  }
  function setSeg(seg, value) {
    for (const o of seg.querySelectorAll("button")) { const on = o.dataset.value === value; o.classList.toggle("active", on); o.setAttribute("aria-checked", on ? "true" : "false"); }
  }
  function paintAdvanced() {
    const d = (presetById(S.preset) || {}).details || {};
    const show = (v, none, scale = 1) => (v == null ? none : String(Math.round(v / scale)));
    $("#adv-workers").placeholder = show(d.max_workers, "32");
    $("#adv-depth").placeholder = show(d.max_depth, "3");
    $("#adv-rounds").placeholder = show(d.max_tool_iterations, "50");
    $("#adv-time").placeholder = show(d.wall_clock_s, "none", 60);
    $("#adv-wait").placeholder = show(d.max_wait_s, "1800");
    $("#adv-output").placeholder = show(d.tool_output_max_chars, "40000");
    for (const seg of document.querySelectorAll("#advanced .seg[data-adv]")) {
      // A setting the preset leaves out shows hylo's default for it.
      const value = d[seg.dataset.adv];
      if (!seg.dataset.touched) setSeg(seg, String(typeof value === "boolean" ? value : seg.dataset.default === "true"));
    }
  }

  // ---------- new session: the harness and the models ----------
  /** Which engine the root runs on, on which model, and what its
   *  workers get. The choices come from GET /hub/api/models for the
   *  chosen preset (hylo's own engine table and model catalogue) and
   *  go back as ids; the hub checks every one. Rows keep their place
   *  and size whatever is chosen: only their contents change. */
  const H = { data: null, cache: new Map(), engine: null, model: {}, wDefault: "", wAllow: new Set(), child: "", web: "", effort: "" };
  const engineRow = () => (H.data?.engines || []).find((e) => e.id === H.engine) || null;
  const allModels = () => (H.data?.engines || []).flatMap((e) => e.models.map((m) => ({ ...m, engine: e.label })));
  async function loadHarness() {
    const id = S.preset;
    if (!id) return;
    let data = H.cache.get(id);
    if (!data) {
      try { data = await call(`models?preset=${encodeURIComponent(id)}`); } catch { return; }
      // While an engine's own model table is still being fetched, ask again shortly and keep nothing.
      // (A list being asked of an engine's program is short work: sooner.)
      const wait = data.engines.some((e) => e.loading) ? 700 : 2000;
      clearTimeout(H.timer);
      if (data.probing && (H.probes = (H.probes || 0) + 1) <= 40) H.timer = setTimeout(() => { if (S.preset === id) loadHarness(); }, wait);
      else { H.cache.set(id, data); H.probes = 0; }
    }
    if (S.preset !== id) return;
    H.data = data;
    if (!data.engines.some((e) => e.id === H.engine)) H.engine = data.default;
    loadMore(id);
    const known = new Set(allModels().map((m) => m.id));
    if (!known.has(H.wDefault)) H.wDefault = "";
    for (const m of [...H.wAllow]) if (!known.has(m)) H.wAllow.delete(m);
    paintHarness();
  }
  /** A gateway's own model list is asked for only when the Harness is
   *  the engine that uses it: the hub says "more" until then. */
  async function loadMore(id) {
    const row = engineRow();
    if (!row || !row.more) return;
    let data;
    try { data = await call(`models?preset=${encodeURIComponent(id)}&engine=${encodeURIComponent(row.id)}`); } catch { return; }
    if (S.preset !== id || !H.data) return;
    const fresh = data.engines.find((e) => e.id === row.id);
    if (!fresh) return;
    row.models = fresh.models; row.more = false;
    paintHarness();
  }
  function options(select, rows, value) {
    fill(select, rows.map((r) => (r.group
      ? h("optgroup", { label: r.group }, r.items.map((m) => h("option", { value: m.id, text: m.label, title: m.note || null })))
      : h("option", { value: r.id, text: r.label, title: r.note || null }))));
    select.value = [...select.options].some((o) => o.value === value) ? value : "";
  }
  function paintHarness() {
    const d = H.data;
    if (!d) return;
    const seg = $("#harness-engine");
    fill(seg, d.engines.map((e) => {
      const on = e.id === H.engine;
      const btn = h("button", { type: "button", role: "radio", "aria-checked": on ? "true" : "false", class: on ? "active" : null,
        title: e.login ? (e.access === "key" ? "API key" : e.signed_in ? "Signed in" : "Not signed in") : null,
        onclick: () => { H.engine = e.id; paintHarness(); loadMore(S.preset); $(`#harness-engine [data-key="${e.id}"]`)?.focus(); } },
        e.label, e.login && !e.signed_in && e.access !== "key" ? h("span", { class: "quiet-flag", "aria-label": "not signed in", text: "○" }) : null);
      btn.dataset.key = e.id;
      return btn;
    }));
    const row = engineRow();
    const desc = $("#harness-desc");
    if (!row) fill(desc);
    // On a key and not on an account: said here, before the button is pressed.
    else if (row.access === "key") fill(desc, `API key: ${row.key}, billed per use.`);
    else if (row.login && !row.signed_in) {
      fill(desc, "Not signed in. ", S.info.engines ? h("button", { type: "button", class: "linkish", text: "Sign in on the setup tab", onclick: () => setView("setup") }) : null);
    } else fill(desc, row.login ? "Signed in." : row.id === "orchestral" ? "Runs on provider API keys." : "The preset's own engine.");

    // root model: the engine's models, or free text when hylo lists none
    const same = row && row.id === d.preset.engine;
    const preset = same && d.preset.model ? d.preset.model : null;
    const first = { id: "", label: preset ? `Preset (${preset})` : row && row.default_model ? `Default (${row.default_model})` : "Default" };
    const select = $("#root-model"), text = $("#root-model-text");
    // A list on its way keeps the menu, saying so, in the place the list will take.
    const loading = !!(row && row.loading);
    const free = !row || (!row.models.length && !loading);
    select.hidden = free; text.hidden = !free;
    select.disabled = loading;
    select.setAttribute("aria-busy", loading ? "true" : "false");
    if (free) { text.placeholder = preset || "default"; text.value = H.model[H.engine] || ""; }
    else if (loading) options(select, [{ id: "", label: "Loading models…" }], "");
    else options(select, [first, ...row.models], H.model[H.engine] || "");
    const picked = row?.models.find((m) => m.id === H.model[H.engine]);
    $("#model-desc").textContent = loading ? `Asking ${row.label} for its models.` : free ? "Any model name this engine accepts." : picked ? picked.note : preset ? "As the preset says." : "The engine's own default.";

    // workers
    const groups = d.engines.filter((e) => e.models.length).map((e) => ({ group: e.label, items: e.models }));
    const wd = d.preset.workers_default;
    options($("#w-default"), [{ id: "", label: wd ? `Preset (${wd})` : "Engine default" }, ...groups], H.wDefault);
    const presetAllow = d.preset.workers_allow.length && !(d.preset.workers_allow.length === 1 && d.preset.workers_allow[0] === "*")
      ? `Preset (${d.preset.workers_allow.length})` : "Preset (any)";
    $("#w-allow-sum").textContent = H.wAllow.size ? `${H.wAllow.size} of ${allModels().length}` : groups.length ? presetAllow : "No list for these engines";
    fill($("#w-allow-list"), groups.flatMap((g) => [h("div", { class: "multi-head", text: g.group }), ...g.items.map((m) => {
      const box = h("input", { type: "checkbox", value: m.id });
      box.checked = H.wAllow.has(m.id);
      box.addEventListener("change", () => {
        box.checked ? H.wAllow.add(m.id) : H.wAllow.delete(m.id);
        $("#w-allow-sum").textContent = H.wAllow.size ? `${H.wAllow.size} of ${allModels().length}` : presetAllow;
      });
      return h("label", { class: "multi-item", title: m.note || null }, box, m.label);
    })]));
    // Codex's own settings apply when the root runs on Codex.
    const codex = d.engines.find((e) => e.id === "codex");
    const onCodex = H.engine === "codex";
    options($("#codex-child"), [{ id: "", label: d.preset.child_model ? `Preset (${d.preset.child_model})` : "Codex default" }, ...(codex ? codex.models : [])], H.child);
    options($("#codex-web"), [{ id: "", label: d.preset.web_search ? `Preset (${d.preset.web_search})` : "Codex default" }, ...d.web_search.map((w) => ({ id: w, label: w }))], H.web);
    $("#codex-effort").placeholder = d.preset.reasoning_effort || "default";
    $("#codex-compact").placeholder = d.preset.auto_compact_token_limit || "default";
    $("#codex-tier").placeholder = d.preset.service_tier || "default";
    $("#codex-child").disabled = !onCodex;
    // The selected engine's own settings, and no other's.
    const pc = d.preset.claude || {};
    options($("#claude-effort"), [{ id: "", label: pc.effort ? `Preset (${pc.effort})` : "Model default" }, ...(d.claude_effort || []).map((e) => ({ id: e, label: e }))], H.effort);
    $("#claude-compact").placeholder = pc.auto_compact_window || "default";
    for (const el of document.querySelectorAll("#advanced [data-engine]")) el.hidden = el.dataset.engine !== H.engine;
  }
  function readHarness() {
    if (!H.data || !H.engine) return null;
    const out = { engine: H.engine };
    const row = engineRow();
    const model = row && row.models.length ? H.model[H.engine] : $("#root-model-text").value.trim();
    if (model) out.model = model;
    const workers = {};
    if (H.wDefault) workers.default = H.wDefault;
    if (H.wAllow.size) workers.allow = [...H.wAllow];
    if (Object.keys(workers).length) out.workers = workers;
    if (H.engine === "codex") {
      const codex = {};
      if (H.child) codex.child_model = H.child;
      if ($("#codex-effort").value.trim()) codex.reasoning_effort = $("#codex-effort").value.trim();
      if (H.web) codex.web_search = H.web;
      if ($("#codex-compact").value.trim()) codex.auto_compact_token_limit = Number($("#codex-compact").value);
      if ($("#codex-tier").value.trim()) codex.service_tier = $("#codex-tier").value.trim();
      if (Object.keys(codex).length) out.codex = codex;
    }
    if (H.engine === "claude_agent") {
      const claude = {};
      if (H.effort) claude.effort = H.effort;
      if ($("#claude-compact").value.trim()) claude.auto_compact_window = Number($("#claude-compact").value);
      if (Object.keys(claude).length) out.claude = claude;
    }
    return out;
  }
  function wireHarness() {
    $("#root-model").addEventListener("change", (e) => { H.model[H.engine] = e.target.value; paintHarness(); });
    $("#root-model-text").addEventListener("input", (e) => { H.model[H.engine] = e.target.value.trim(); });
    $("#w-default").addEventListener("change", (e) => { H.wDefault = e.target.value; });
    $("#codex-child").addEventListener("change", (e) => { H.child = e.target.value; });
    $("#codex-web").addEventListener("change", (e) => { H.web = e.target.value; });
    $("#claude-effort").addEventListener("change", (e) => { H.effort = e.target.value; });
    document.addEventListener("click", (e) => { const m = $("#w-allow"); if (m.open && !m.contains(e.target)) m.open = false; });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && $("#w-allow").open) { $("#w-allow").open = false; $("#w-allow summary").focus(); } });
  }
  function readFields() {
    const out = {};
    for (const el of document.querySelectorAll("#new-form [data-field]")) {
      if (el.closest("[hidden]")) continue;          // not offered for these axes: the default stands
      const { ext, field, type } = el.dataset;
      let v;
      if (type === "checkbox") v = el.checked;
      else if (type === "number") v = el.value === "" ? null : Number(el.value);
      else v = el.value === "" ? null : el.value;
      (out[ext] ||= {})[field] = v;
    }
    return out;
  }
  /** The composer at the foot of the form: the first request, typed
   *  as in a chat. Enter starts the session with it and goes there;
   *  Shift+Enter is a new line. With the box empty Enter does nothing,
   *  and the button, which then reads Start, starts a session that
   *  waits for its first request. While it starts nothing can be sent
   *  twice, and the text stays until the session's page takes over. */
  const Composer = {
    starting: false,
    text: () => $("#task").value.trim(),
    paint() {
      const btn = $("#start"), has = !!this.text();
      const label = has ? "Send" : "Start";
      if (btn.textContent !== label) btn.textContent = label;
      btn.title = has ? "Start the session with this request (Enter)" : "Start the session with no request; it waits for one";
      btn.disabled = this.starting || !S.preset;
      $("#task").readOnly = this.starting;
      $("#composer").classList.toggle("busy", this.starting);
    },
    /** ``report``: the address of a new issue about this line, shown as a link after it. */
    say(text, bad = false, report = null) {
      const el = $("#start-status");
      el.textContent = text; el.title = text;
      el.classList.toggle("bad", bad);
      const link = $("#start-report");
      if (report) { link.href = report; link.hidden = false; }
      else if (!link.hidden) { link.hidden = true; link.removeAttribute("href"); }
    },
    grow() { const t = $("#task"); t.style.height = "auto"; t.style.height = Math.min(200, t.scrollHeight) + "px"; },
    /** ``accepted``: the user has agreed that the session runs on an API
     *  key. The hub says when that is needed and starts nothing until then. */
    async start(accepted = false) {
      if (this.starting || !S.preset) return;
      this.starting = true;
      this.paint(); this.say("starting…");
      try {
        const body = { preset: S.preset, task: this.text(), fields: readFields() };
        if (S.axes) body.choices = Object.fromEntries(liveAxes().map((a) => [a.id, S.choice[a.id]]));
        if (accepted) body.api_key_ok = true;
        const adv = readAdvanced();
        if (adv) body.advanced = adv;
        const harness = readHarness();
        if (harness) body.harness = harness;
        const c = curation();
        if (c) body.curation = c;
        const res = await call("sessions", { method: "POST", body, raw: true });
        if (res.status === 409 && res.data.needs === "api_key_ok") {
          this.starting = false;
          this.paint(); this.say("");
          this.askKey(res.data.engines || []);
          return;
        }
        if (!res.ok) throw new Error(res.data.error || "refused");
        const out = res.data;
        this.say("opening the session…");
        location.assign(out.url);           // the box stays as it is until the page is left
      } catch (e) {
        const why = String(e.message || e);
        // The line and its link appear together: the address is asked for first.
        let report = null;
        if (Report.label) { try { report = await Report.url("session-start", why); } catch { /* the line alone */ } }
        this.starting = false;
        this.paint(); this.say(`Could not start: ${why}`, true, report);
        $("#task").focus();
      }
    },
    askKey(engines) {
      confirmDialog({
        title: "Start on an API key?", action: "Start", kind: "primary",
        lines: [
          ...engines.map((e) => `${e.label} is not signed in to an account, so it runs on ${e.key}.`),
          "An API key is billed per use by the provider and is not covered by a subscription.",
        ],
        // The dialog closes first; the start then goes on as if the button had been pressed.
        onYes: async () => { setTimeout(() => this.start(true), 0); },
      });
    },
    wire() {
      const t = $("#task");
      t.addEventListener("input", () => { this.grow(); this.paint(); if (!this.starting) this.say(""); });
      t.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); if (this.text()) this.start(); }
        if (e.key === "Escape") t.blur();
      });
      $("#start").addEventListener("click", () => this.start());
      // Enter in any other field of the form changes that field; it never starts a session.
      $("#new-form").addEventListener("submit", (e) => e.preventDefault());
      // A page restored from the browser's history (Back from the session) is usable again.
      window.addEventListener("pageshow", () => { this.starting = false; this.paint(); this.say(""); });
      this.paint();
    },
  };

  // ---------- records ----------
  async function loadRecords() {
    let data;
    try { data = await call("records"); } catch { return; }
    if (Rows.hold > 0) return;
    const box = $("#records");
    if (!data.records.length) return fill(box, h("div", { class: "empty", text: "The records directory holds no export." }));
    const row = (r) => {
      const nameCell = h("td", { class: "name" }, h("a", { class: "hub-link", href: r.url, text: r.path }));
      const more = moreButton(`record ${r.path}`, `more:${r.id}`, () => [
        { text: "Rename", run: () => renameInline(nameCell, r.name, `record ${r.path}`,
            (to) => call("records/rename", { method: "POST", body: { id: r.id, to } }).then((out) => { more.dataset.key = `more:${out.id}`; }),
            async (refocus) => { const key = more.dataset.key; await loadRecords(); if (refocus) focusKey($("#records"), key); }) },
        { text: "Delete…", danger: true, run: () => {
            confirmDialog({
              title: `Delete ${r.path}?`, action: "Delete",
              lines: [`The record ${r.kind === "folder" ? "folder" : "archive"}${r.size != null ? ` (${size(r.size)})` : ""}. The session it was exported from is not touched.`,
                "It goes to the trash, and can be put back from there until the trash is emptied."],
              onYes: async () => { await call("records/delete", { method: "POST", body: { id: r.id } }); toast(`${r.path} is in the trash.`); Trash.count(); },
            });
          } },
      ]);
      return h("tr", null, nameCell,
        h("td", { class: "wide", text: r.kind }),
        h("td", { class: "wide when", text: when(r.modified) }),
        h("td", { class: "num", text: size(r.size) }),
        h("td", { class: "acts" }, h("a", { class: "open", href: r.url, text: "replay" }), more));
    };
    fill(box, h("table", { class: "hub-table" },
      h("thead", null, h("tr", null, h("th", { text: "record" }), h("th", { class: "wide", text: "kind" }),
        h("th", { class: "wide", text: "modified" }), h("th", { class: "num", text: "size" }), h("th"))),
      h("tbody", null, data.records.map(row))));
  }

  // ---------- setup ----------
  /** The hub runs the checks in the background (from its start, and
   *  on "Check again") and answers at once with what it knows. Until
   *  the rows are known there is one quiet line; once they are, they
   *  keep their place while a new run fills them in. */
  let doctorTimer = null;
  /** A row the hub can change (it carries ``edit`` and the hub was
   *  started with --doctor-set): its value in a field where the detail
   *  is, and Choose… where the hub can open a file dialog. Enter, or
   *  leaving the field, saves what was typed; an emptied field clears
   *  the value; Escape puts the saved value back. The row's parts keep
   *  their places whatever it is doing: the detail, or why a save was
   *  refused, is the text after them. What is typed and not yet saved
   *  survives a repaint. */
  const Edits = {
    draft: new Map(), error: new Map(), saving: null,
    cell(r, running, canChoose) {
      const e = r.edit, busy = running || this.saving !== null;
      const input = h("input", { class: "edit-input", type: "text", spellcheck: "false", autocomplete: "off", autocapitalize: "off",
        maxlength: "4096", placeholder: e.hint || e.kind, "aria-label": `${r.name}: ${e.kind}`, value: this.draft.has(e.key) ? this.draft.get(e.key) : e.value });
      input.dataset.key = e.key;
      // "Choose…" opens the file dialog of the machine the hub runs on, where it has one.
      const choose = canChoose && e.pick ? h("button", { type: "button", class: "small-btn", text: "Choose…", "aria-label": `Choose ${r.name}` }) : null;
      const error = this.error.get(e.key);
      const note = h("span", { class: `edit-note${error ? " bad" : ""}`, role: error ? "alert" : null,
        text: error || (running ? "checking…" : r.detail), title: error || r.detail || "" });
      input.disabled = busy;
      input.addEventListener("input", () => {
        if (input.value === e.value) this.draft.delete(e.key); else this.draft.set(e.key, input.value);
        if (this.error.delete(e.key)) { note.textContent = r.detail; note.title = r.detail || ""; note.classList.remove("bad"); note.removeAttribute("role"); }
      });
      input.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") { ev.preventDefault(); this.send(e.key, input.value); }
        else if (ev.key === "Escape") { ev.preventDefault(); input.value = e.value; this.draft.delete(e.key); input.dispatchEvent(new Event("input")); }
      });
      // Leaving the field with something new in it saves it (a refused value is not sent twice).
      input.addEventListener("change", () => { if (input.value !== e.value && !this.error.has(e.key)) this.send(e.key, input.value, false); });
      if (choose) {
        choose.disabled = busy;
        choose.addEventListener("click", async () => {
          if (this.saving !== null) return;
          choose.disabled = true;
          try {
            const out = await call("doctor/choose", { method: "POST", body: { key: e.key } });
            if (out.path) return this.send(e.key, out.path);
          } catch (err) {
            this.error.set(e.key, String(err.message || err));
            note.textContent = this.error.get(e.key); note.classList.add("bad");
          }
          choose.disabled = this.saving !== null;
        });
      }
      return h("span", { class: "edit" }, input, choose, note);
    },
    async send(key, value, refocus = true) {
      if (this.saving !== null) return;
      this.saving = key;
      for (const el of document.querySelectorAll("#doctor .edit input, #doctor .edit button")) el.disabled = true;
      let out = null;
      try {
        out = await call("doctor/set", { method: "POST", body: { key, value } });
        this.draft.delete(key); this.error.delete(key);
      } catch (e) {
        this.error.set(key, String(e.message || e));
      }
      this.saving = null;
      if (out) paintDoctor(out); else await loadDoctor();
      if (refocus) document.querySelector(`#doctor .edit-input[data-key="${CSS.escape(key)}"]`)?.focus();
    },
  };
  function paintDoctor(d) {
    $("#setup-flag").hidden = !(d.ok === false && !d.running);
    const box = $("#doctor");
    const known = d.rows.length > 0;
    let head;
    if (d.running || d.ok == null) head = h("div", { class: "doctor-head dim", role: "status", text: "Checking…" });
    else if (d.error) head = h("div", { class: "doctor-head bad", text: d.error });
    else head = h("div", { class: `doctor-head ${d.ok ? "ok" : "bad"}`, text: d.ok ? "Everything required is in place." : "Something required is missing." });
    const item = (r) => h("li", { class: d.running ? "pending" : `${r.ok ? "ok" : "bad"}${r.required ? "" : " optional"}` },
      h("span", { class: "mark", text: d.running ? "·" : r.ok ? "✓" : r.required ? "✗" : "–", "aria-label": d.running ? "checking" : r.ok ? "ok" : r.required ? "missing" : "not set up" }),
      r.url ? h("span", {}, h("a", { class: "row-link", href: r.url, target: "_blank", rel: "noopener noreferrer", text: r.name, title: r.url }))
            : h("span", { text: r.name }),
      r.edit ? Edits.cell(r, d.running, d.choose) : h("span", { class: "detail", text: d.running ? "checking…" : r.detail }),
      h("span", { class: "req", text: r.required ? "required" : "" }));
    // Rows that name a group are shown under its heading, with how many of them are in place;
    // groups keep the order they first appear in, and rows without one come first, unheaded.
    const groups = [];
    for (const r of d.rows) {
      let g = groups.find((x) => x.name === (r.group || ""));
      if (!g) groups.push(g = { name: r.group || "", rows: [] });
      g.rows.push(r);
    }
    groups.sort((a, b) => (a.name === "") === (b.name === "") ? 0 : a.name === "" ? -1 : 1);
    const lists = groups.map((g) => h("section", { class: "check-group" },
      g.name ? h("h3", { class: "check-title" }, h("span", { text: g.name }),
        h("span", { class: "check-count", text: d.running ? "" : `${g.rows.filter((r) => r.ok).length} of ${g.rows.length}` })) : null,
      h("ul", { class: `checks${g.rows.some((r) => r.edit) ? " has-edit" : ""}` }, g.rows.map(item))));
    // A field being typed in keeps the focus and the caret through a repaint.
    const at = document.activeElement?.classList.contains("edit-input") ? [document.activeElement.dataset.key, document.activeElement.selectionStart, document.activeElement.selectionEnd] : null;
    fill(box, head, known ? lists : null);
    if (at) {
      const again = box.querySelector(`.edit-input[data-key="${CSS.escape(at[0])}"]`);
      if (again && !again.disabled) { again.focus(); try { again.setSelectionRange(at[1], at[2]); } catch { /* not a text field */ } }
    }
    $("#doctor-run").disabled = !!d.running;
    clearTimeout(doctorTimer);
    if (d.running || d.ok == null) doctorTimer = setTimeout(() => loadDoctor(), 700);
    // A finished check changes what a report says about the setup.
    else if (d.ran_at !== Report.ranAt) { Report.ranAt = d.ran_at; Report.refresh(); }
  }
  async function loadDoctor(again = false) {
    try { paintDoctor(await call("doctor", again ? { method: "POST", body: {} } : {})); }
    catch (e) { fill($("#doctor"), h("div", { class: "empty err", text: String(e.message || e) })); $("#doctor-run").disabled = false; }
  }

  // ---------- setup: signing in to an engine ----------
  /** The hub runs the engine's own login command. The page gets the
   *  link that command printed (and, for some, a code to type there),
   *  sends back the code the user pastes, and watches for the command
   *  to finish. The pasted code is cleared from the field as it is
   *  sent and is kept nowhere on the page. */
  /** API keys: which provider keys are set, from where, and what uses
   *  them; set, replace or remove one in hylo's own .env. The page never
   *  receives a key's value, and the field a key is typed into is
   *  emptied as soon as it is sent. */
  const Keys = {
    busy: false,
    async load() {
      // A key being typed is not wiped by a refresh.
      if (this.busy || [...document.querySelectorAll("#keys .key-input")].some((i) => i.value)) return;
      let data;
      try { data = await call("keys"); } catch { return; }
      this.paint(data);
    },
    paint(data) {
      $("#keys-pane").hidden = !data.keys.length;
      // Only what cannot be left out: where a key goes is said when one is stored.
      $("#keys-foot").textContent = data.writable ? "" : "python-dotenv is not installed, so keys cannot be stored from this page.";
      $("#keys").title = data.writable ? `Provider keys are saved to ${data.file}.` : "";
      fill($("#keys"), data.keys.map((k) => this.row(k)));
      // An engine's own state still being read: ask again shortly.
      clearTimeout(this.timer);
      if (data.keys.some((k) => k.checking)) this.timer = setTimeout(() => this.load(), 700);
    },
    async send(action, env, value, focusSel) {
      this.busy = true;
      for (const b of document.querySelectorAll("#keys button, #keys input")) b.disabled = true;
      try {
        const out = await call(`keys/${action}`, { method: "POST", body: value == null ? { env } : { env, value } });
        this.paint(out);
        toast(action === "set" ? `${env} is stored. ${out.effect}` : `${env} is removed.`);
      } catch (e) {
        toast(String(e.message || e), true);
        try { this.paint(await call("keys")); } catch { /* the next visit */ }
      }
      this.busy = false;
      document.querySelector(`#keys .engine[data-env="${CSS.escape(env)}"] ${focusSel}`)?.focus();
    },
    row(k) {
      const el = h("div", { class: "engine" });
      el.dataset.env = k.env;
      // What is in use, in a few words: an engine signed in to an account sets its key aside.
      const idle = k.set && k.use && k.use !== "in use";
      const state = h("span", { class: `engine-state key-state ${k.set && !idle ? "ok" : "dim"}`, text: k.set ? (k.use ? `set · ${k.use}` : "set") : "not set",
        title: k.set ? `${k.why ? `${k.why} ` : ""}From ${k.source_text}.` : null });
      const head = h("div", { class: "engine-head" }, h("b", { class: "engine-name", text: k.label }), h("span", { class: "key-var", text: k.env }), state);
      const acts = h("span", { class: "key-acts" });
      if (k.editable) {
        const input = h("input", { class: "key-input", type: "password", autocomplete: "new-password", spellcheck: "false", autocapitalize: "off",
          maxlength: "4096", placeholder: k.set ? "a new key, to replace it" : "paste the key", "aria-label": `${k.set ? "A new key" : "The key"} for ${k.label} (${k.env})` });
        const save = h("button", { type: "button", class: "small-btn", text: k.set ? "Replace" : "Set" });
        const go = () => {
          const value = input.value;
          input.value = "";                       // gone from the page before the request leaves
          if (!value.trim()) { input.focus(); return; }
          this.send("set", k.env, value, ".key-input");
        };
        save.addEventListener("click", go);
        input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); go(); } });
        const remove = h("button", { type: "button", class: "small-btn stop", text: "Remove", "aria-label": `Remove the key for ${k.label} (${k.env})`,
          onclick: () => confirmDialog({
            title: `Remove ${k.env}?`, action: "Remove",
            lines: [`The key for ${k.label} is removed from hylo's own .env. Sessions started from now on run without it; the ones running keep it until they end.`],
            onYes: () => this.send("unset", k.env, null, ".key-input"),
          }) });
        remove.disabled = !k.set;
        acts.append(input, save, remove);
      } else {
        acts.append(h("span", { class: "key-fixed", text: k.set ? "set outside this page; change it there" : "cannot be stored from this page" }));
      }
      head.append(acts);
      el.append(head);
      // What uses the key is a tooltip on its name, not a line of its own.
      head.querySelector(".engine-name").title = k.uses.length ? `Used by ${k.uses.join("; ")}.` : "Nothing here uses it.";
      return el;
    },
  };

  /** Put text on the clipboard: the clipboard API where the browser
   *  allows it, else a hidden field and the old copy command (a webview
   *  may refuse the first). False when neither worked. */
  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(text); return true; }
    } catch { /* refused: the older way */ }
    const ta = h("textarea", { class: "copy-source", readonly: true, "aria-hidden": "true", tabindex: "-1" });
    ta.value = text;
    document.body.append(ta);
    const before = document.activeElement;
    let done = false;
    try { ta.focus({ preventScroll: true }); ta.select(); ta.setSelectionRange(0, text.length); done = document.execCommand("copy"); } catch { done = false; }
    ta.remove();
    before?.focus?.({ preventScroll: true });
    return done;
  }
  /** A Copy button that says so in its own place: "Copied" for a moment,
   *  in a width fixed by its longest word, and told to assistive
   *  technology. When nothing could be copied, what is to be copied is
   *  selected (``target``) so it can be copied by hand, and it says that. */
  function copyButton(label, text, target, aria) {
    const byHand = /Mac|iPhone|iPad/.test(navigator.platform || "") ? "Press \u2318C" : "Press Ctrl+C";
    const words = h("span", { class: "copy-words", text: label });
    const said = h("span", { class: "sr-only", role: "status" });
    const btn = h("button", { type: "button", class: "small-btn copy-btn", "aria-label": aria || label }, words,
      h("span", { class: "copy-size", "aria-hidden": "true" }, h("span", { text: label }), h("span", { text: "Copied" }), h("span", { text: byHand })), said);
    let timer = null;
    btn.addEventListener("click", async () => {
      const ok = await copyText(text);
      if (!ok && target) {
        const range = document.createRange(); range.selectNodeContents(target);
        const sel = window.getSelection(); sel.removeAllRanges(); sel.addRange(range);
        target.focus?.({ preventScroll: true });
      }
      words.textContent = ok ? "Copied" : target ? byHand : "Not copied";
      said.textContent = ok ? "Copied" : target ? "Could not copy. It is selected: press Control or Command C." : "Could not copy.";
      btn.classList.toggle("done", ok);
      clearTimeout(timer);
      timer = setTimeout(() => { words.textContent = label; btn.classList.remove("done"); said.textContent = ""; }, ok ? 1600 : 4000);
    });
    return btn;
  }

  const Engines = {
    rows: [], timer: null, busy: new Set(), sure: new Set(), method: {},
    live: (a) => a && ["starting", "waiting", "verifying"].includes(a.state),
    async load() {
      let data;
      try { data = await call("engines"); } catch { return; }
      this.paint([...data.engines, ...(data.hosting || [])]);
    },
    paint(rows) {
      // What a key's row says is in use follows what the engine's sign-in comes to.
      const how = JSON.stringify(rows.map((r) => [r.id, r.signed_in, r.how]));
      if (this.how && this.how !== how && S.info.keys) Keys.load();
      this.how = how;
      this.rows = rows;
      // Engines, and under them the accounts where code is kept, each in its own list.
      const boxes = { engine: $("#engines"), hosting: $("#hosting") };
      for (const b of Object.values(boxes)) for (const stale of b.querySelectorAll(":scope > :not(.engine)")) stale.remove();
      $("#hosting-block").hidden = !rows.some((r) => r.kind === "hosting" && r.installed);
      for (const row of rows) {
        const box = boxes[row.kind] || boxes.engine;
        // A row is rebuilt only when what it shows changes, so a
        // refresh never disturbs a field being typed in.
        // (The time left is shown in minutes: a second gone by is not a change.)
        const shown = row.attempt ? { ...row, attempt: { ...row.attempt, expires_in: row.attempt.expires_in == null ? null : Math.ceil(row.attempt.expires_in / 60) } } : row;
        const key = JSON.stringify([shown, this.busy.has(row.id), this.sure.has(row.id)]);
        let el = box.querySelector(`.engine[data-engine="${row.id}"]`);
        if (el && el.dataset.shape === key) continue;
        const fresh = this.row(row);
        fresh.dataset.shape = key;
        // A code being typed, and the focus, are carried into the row's new drawing.
        const typed = el?.querySelector(".engine-code"), field = fresh.querySelector(".engine-code");
        const focused = el && el.contains(document.activeElement) ? (document.activeElement.className || "").split(" ")[0] : null;
        if (typed && field) field.value = typed.value;
        if (el) el.replaceWith(fresh); else box.append(fresh);
        if (focused) fresh.querySelector(`.${CSS.escape(focused)}`)?.focus({ preventScroll: true });
      }
      clearTimeout(this.timer);
      // Keep asking while a sign-in is under way, or a state is still being checked.
      if (rows.some((r) => this.live(r.attempt))) this.timer = setTimeout(() => this.load(), 1500);
      else if (rows.some((r) => r.checking)) this.timer = setTimeout(() => this.load(), 500);
    },
    replace(row) { this.paint(this.rows.map((r) => (r.id === row.id ? row : r))); },
    async act(id, action, body = {}) {
      this.busy.add(id); this.paint(this.rows);
      try {
        const out = await call(`engines/${action}`, { method: "POST", body: { engine: id, ...body } });
        this.busy.delete(id);
        this.replace(out.engine);
      } catch (e) {
        this.busy.delete(id);
        toast(String(e.message || e), true);
        await this.load();
      }
    },
    row(r) {
      const a = r.attempt, live = this.live(a), busy = this.busy.has(r.id);
      const el = h("div", { class: "engine" });
      el.dataset.engine = r.id;
      let state;
      if (!r.installed) state = h("span", { class: "engine-state dim", text: "not installed" });
      else if (r.checking && !live) state = h("span", { class: "engine-state dim", role: "status", text: "checking…" });
      else if (r.signed_in) state = h("span", { class: "engine-state ok", text: r.how ? `signed in · ${r.how}` : "signed in" });
      else if (live) state = h("span", { class: "engine-state wait", text: "signing in…" });
      else state = h("span", { class: "engine-state dim", text: "not signed in" });
      const head = h("div", { class: "engine-head" }, h("b", { class: "engine-name", text: r.label }),
        r.version ? h("span", { class: "engine-version dim", title: "The installed version", text: r.version }) : null, state);
      if (r.installed && !live && !r.checking) {
        if (r.signed_in) {
          const sure = this.sure.has(r.id);
          head.append(h("button", { type: "button", class: `small-btn stop${sure ? " sure" : ""}`, disabled: busy, text: busy ? "signing out…" : sure ? "Really sign out?" : "Sign out",
            onclick: () => {
              if (!this.sure.has(r.id)) {
                this.sure.add(r.id); this.paint(this.rows);
                setTimeout(() => { if (this.sure.delete(r.id)) this.paint(this.rows); }, 5000);
                return;
              }
              this.sure.delete(r.id);
              this.act(r.id, "logout");
            } }));
        } else {
          let pick = null;
          if (r.methods.length > 1) {
            pick = h("select", { class: "engine-method", "aria-label": `How to sign in to ${r.label}`, disabled: busy },
              r.methods.map((m) => h("option", { value: m.id, text: m.label })));
            pick.value = this.method[r.id] || r.methods[0].id;
            pick.addEventListener("change", () => { this.method[r.id] = pick.value; });
          }
          head.append(h("span", { class: "engine-acts" }, pick,
            h("button", { type: "button", class: "primary small", disabled: busy, text: busy ? "starting…" : "Sign in",
              onclick: () => this.act(r.id, "login", { method: (pick && pick.value) || r.methods[0].id }) })));
        }
      }
      el.append(head);
      if (live) el.append(this.steps(r, a, busy));
      else if (a && a.error) {
        // What the engine said, then what can be done about it.
        el.append(h("div", { class: "engine-note bad", role: "alert", text: a.error }));
        for (const hint of a.hints || []) el.append(h("div", { class: "engine-note hint", text: hint }));
      }
      else if (a && a.state === "signed_in" && !r.signed_in) el.append(h("div", { class: "engine-note bad", role: "alert", text: "The sign-in command finished, but the engine does not report being signed in." }));
      return el;
    },
    /** The step a sign-in is at, as one block in the engine's row: the
     *  page to open (and its link to copy), the code to enter there set
     *  large with its own Copy, or the field for a code to bring back;
     *  one line saying what to do; a spinner while the engine waits; and
     *  Cancel. Every control is one height. */
    steps(r, a, busy) {
      const box = h("div", { class: "signin" });
      const wait = (text) => h("span", { class: "signin-wait", role: "status" }, h("span", { class: "spinner", "aria-hidden": "true" }), text);
      if (a.state === "starting") {
        box.append(h("div", { class: "signin-row" }, wait("Starting…")));
      } else {
        const todo = a.user_code ? "Open the page, enter this code, then return here."
          : a.needs_code ? "Open the page, sign in, then paste the code it gives you."
          : a.state === "verifying" ? "" : "Open the page and sign in.";
        if (todo) box.append(h("p", { class: "signin-todo", text: todo }));
        if (a.url) {
          box.append(h("div", { class: "signin-row" },
            h("a", { class: "open signin-open", href: a.url, target: "_blank", rel: "noopener noreferrer", text: "Open sign-in page" }),
            copyButton("Copy link", a.url, null, `Copy the sign-in link for ${r.label}`)));
        }
        if (a.user_code) {
          const code = h("code", { class: "signin-code", text: a.user_code, tabindex: "0", "aria-label": `Code: ${a.user_code.split("").join(" ")}` });
          box.append(h("div", { class: "signin-row" }, code, copyButton("Copy", a.user_code, code, "Copy the code")));
        }
        if (a.needs_code) {
          const id = `code-${r.id}`;
          const input = h("input", { id, type: "password", class: "engine-code", autocomplete: "off", spellcheck: "false", autocapitalize: "off", maxlength: 4096,
            placeholder: a.code_label.toLowerCase(), "aria-label": `${a.code_label} from the sign-in page` });
          const send = () => {
            const code = input.value.trim();
            input.value = "";                       // not kept on the page
            if (code) this.act(r.id, "code", { code });
          };
          input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); send(); } });
          box.append(h("div", { class: "signin-row" }, input,
            h("button", { type: "button", class: "small-btn", disabled: busy, text: "Submit", onclick: send })));
        }
      }
      const mins = a.expires_in != null ? Math.max(1, Math.ceil(a.expires_in / 60)) : null;
      box.append(h("div", { class: "signin-row signin-foot" },
        a.state === "starting" ? h("span") : wait(a.state === "verifying" ? "Checking…" : `Waiting${mins ? ` · ${mins} min left` : "…"}`),
        h("button", { type: "button", class: "small-btn", text: "Cancel", onclick: () => this.act(r.id, "cancel") })));
      return box;
    },
  };

  // ---------- views ----------
  const ExtViews = new Map();
  function setView(view) {
    S.view = view;
    for (const b of document.querySelectorAll("#views button")) b.classList.toggle("active", b.dataset.view === view);
    for (const v of document.querySelectorAll(".hub-view")) v.classList.toggle("active", v.id === `view-${view}`);
    if (location.hash !== `#${view}`) history.replaceState(null, "", `${location.pathname}#${view}`);
    if (view === "sessions") {
      refreshSessions();
      // As in a chat, the box to type in has the focus (not on a phone, where that raises the keyboard).
      if (S.info.presets && window.matchMedia("(min-width: 801px)").matches) $("#task").focus({ preventScroll: true });
      // Coming back (from signing in on the setup tab, say): ask again who is signed in.
      if (H.data && S.preset) { H.cache.clear(); loadHarness(); }
      // What a refused start said may no longer hold (it asked for a sign-in, say).
      if (!Composer.starting) Composer.say("");
    }
    if (view === "records") loadRecords();
    if (view === "setup" && S.info.engines) Engines.load();
    if (view === "setup" && S.info.keys) Keys.load();
    ExtViews.get(view)?.show();
  }
  function addPanels() {
    const X = window.HyloExt;
    for (const entry of X.panels(S.info, "home")) {
      const body = h("div", { class: "hub-ext" });
      $("#hub-main").append(h("section", { id: `view-${entry.key}`, class: "hub-view" },
        h("div", { class: "pane" }, h("h2", { class: "pane-title", text: entry.panel.title }), body)));
      const btn = h("button", { text: entry.panel.title });
      btn.dataset.view = entry.key;
      $("#views").append(btn);
      let mounted = false;
      ExtViews.set(entry.key, {
        show() {
          if (mounted) return;
          mounted = true;
          X.mount(entry, body, { token: S.token, info: S.info, where: "home" });
        },
      });
    }
  }

  // ---------- boot ----------
  async function boot() {
    let theme = null;
    try { theme = localStorage.getItem("hylo-theme"); } catch { /* private mode */ }
    if (theme) document.documentElement.dataset.theme = theme;
    else if (window.matchMedia?.("(prefers-color-scheme: light)").matches) document.documentElement.dataset.theme = "light";
    $("#theme-toggle").addEventListener("click", () => {
      const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
      document.documentElement.dataset.theme = next;
      try { localStorage.setItem("hylo-theme", next); } catch { /* private mode */ }
    });

    const url = new URL(location.href);
    const fromUrl = url.searchParams.get("token");
    try {
      if (fromUrl) sessionStorage.setItem("hylo-token", fromUrl);
      S.token = fromUrl || sessionStorage.getItem("hylo-token");
    } catch { S.token = fromUrl; }
    if (fromUrl) { url.searchParams.delete("token"); history.replaceState(null, "", url.pathname + url.search + url.hash); }
    if (!S.token) { $("#gate").hidden = false; return; }

    try { S.info = await call("info"); } catch { return; }
    window.HyloExt.brand(S.info);
    document.title = S.info.name;
    $("#hub-version").textContent = `hylo ${S.info.version}`;
    Report.boot();
    $("#new-wrap").hidden = !S.info.presets;
    $("#view-sessions").classList.toggle("no-form", !S.info.presets);
    if (S.info.presets) loadPresets();
    // The records tab is there when there is a record to replay: an empty records directory, as every
    // new project's is, would be a tab that leads nowhere.
    const recordsTab = $('#views [data-view="records"]');
    recordsTab.hidden = true;
    if (S.info.records) call("records").then((d) => { recordsTab.hidden = !(d.records || []).length; }).catch(() => { recordsTab.hidden = false; });
    $('#views [data-view="setup"]').hidden = !(S.info.doctor || S.info.engines || S.info.keys);
    $("#doctor-pane").hidden = !S.info.doctor;
    $("#signin-pane").hidden = !S.info.engines;
    S.axes = (S.info.extensions.find((e) => e.preset_axes) || {}).preset_axes || null;
    if (S.axes) for (const axis of S.axes.axes) if (axis.options) S.choice[axis.id] = axis.options[0].id;
    addPanels();
    buildFields();
    for (const b of document.querySelectorAll("#views button")) b.addEventListener("click", () => setView(b.dataset.view));
    Composer.wire();
    wireHarness();
    for (const b of document.querySelectorAll("#adv-approve button, #adv-scripts button, #adv-combinators button")) b.addEventListener("click", () => {
      b.parentElement.dataset.touched = "1";
      setSeg(b.parentElement, b.dataset.value);
    });
    Dialog.wire();
    $("#side-toggle").addEventListener("click", toggleSide);
    paintSide();
    for (const b of document.querySelectorAll(".trash-open")) b.addEventListener("click", () => Trash.open());
    Trash.count();
    $("#doctor-run").addEventListener("click", () => loadDoctor(true));
    if (S.info.doctor) loadDoctor();
    if (S.info.presets) loadCatalog();

    const wanted = location.hash.slice(1);
    const tab = wanted && document.querySelector(`#views button[data-view="${CSS.escape(wanted)}"]:not([hidden])`);
    setView(tab ? wanted : "sessions");
    setInterval(() => { if (!document.hidden) refreshSessions(); }, POLL_MS);
  }
  boot();
})();
