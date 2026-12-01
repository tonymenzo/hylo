/* hylo web — the hub page: sessions, presets, records, setup.
 *
 * Every call carries the hub's token in a header. The token arrives
 * once in the URL (?token=), is kept in sessionStorage and taken out of
 * the address bar; the session pages under /s/ and /r/ find it there.
 */
"use strict";
(() => {
  const S = { token: null, info: null, view: "sessions", preset: null, sessions: [] };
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
  const fill = (el, ...kids) => el.replaceChildren(...kids.flat().filter((k) => k != null && k !== false));

  // ---------- API ----------
  async function call(path, { method = "GET", body = null } = {}) {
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
    if (!res.ok || data.ok === false && data.error && !("rows" in data)) throw new Error(data.error || res.statusText);
    return data;
  }
  function setConn(ok) {
    const el = $("#conn");
    el.className = "conn " + (ok ? "ok" : "bad");
    el.title = ok ? "connected" : "connection lost";
  }
  function toast(text, err = false) {
    const el = h("div", { class: "toast" + (err ? " err" : ""), text });
    $("#toasts").append(el);
    setTimeout(() => el.remove(), 7000);
  }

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

  // ---------- sessions ----------
  async function refreshSessions() {
    let data;
    try { data = await call("sessions"); } catch { return; }
    S.sessions = data.sessions;
    const box = $("#sessions");
    if (!data.sessions.length) {
      return fill(box, h("div", { class: "empty", text: S.info.presets ? "No sessions yet. Start one from “new session”." : "No sessions yet." }));
    }
    const row = (s) => h("tr", null,
      h("td", null, h("span", { class: "state" }, h("span", { class: `dot ${s.state}` }), s.state)),
      h("td", { class: "name" }, s.url ? h("a", { class: "hub-link", href: s.url, text: s.name }) : s.name),
      h("td", { class: "wide", text: when(s.started), title: s.started ? new Date(s.started * 1000).toLocaleString() : "" }),
      h("td", { class: "num", text: s.agents ?? "—" }),
      h("td", { class: "num", text: money(s.cost) }),
      h("td", { class: "acts" },
        s.state === "running" ? h("button", { class: "small-btn stop", type: "button", text: "stop", onclick: (e) => stop(s.name, e.currentTarget) }) : null,
        s.url ? h("a", { class: "open", href: s.url, text: s.live ? "open" : "replay" }) : h("span", { class: "dim small", text: "no web view" })));
    fill(box, h("table", { class: "hub-table" },
      h("thead", null, h("tr", null,
        h("th", { text: "state" }), h("th", { text: "session" }), h("th", { class: "wide", text: "started" }),
        h("th", { class: "num", text: "agents" }), h("th", { class: "num", text: "cost" }), h("th"))),
      h("tbody", null, data.sessions.map(row))),
      data.truncated ? h("p", { class: "dim small", text: "Older sessions are not listed." }) : null);
  }
  async function stop(name, btn) {
    if (!window.confirm(`Stop session ${name}? Its agents end; the record stays for replay.`)) return;
    btn.disabled = true; btn.textContent = "stopping…";
    try { await call("sessions/stop", { method: "POST", body: { name } }); }
    catch (e) { toast(`stop ${name}: ${e.message || e}`, true); }
    refreshSessions();
  }

  // ---------- new session ----------
  async function loadPresets() {
    let data;
    try { data = await call("presets"); } catch { return; }
    const box = $("#presets");
    if (!data.presets.length) {
      $("#start").disabled = true;
      return fill(box, h("div", { class: "empty", text: "The presets directory holds no .yaml config." }));
    }
    if (!data.presets.some((p) => p.id === S.preset)) S.preset = data.presets[0].id;
    fill(box, data.presets.map((p) => {
      const input = h("input", { type: "radio", name: "preset", value: p.id, checked: p.id === S.preset });
      input.addEventListener("change", () => { S.preset = p.id; });
      return h("label", { class: "preset" }, input,
        h("b", { text: p.title }),
        p.description ? h("span", { class: "desc", text: p.description }) : null,
        h("span", { class: "pid", text: p.id }));
    }));
  }
  function fieldInput(ext, f) {
    const id = `f-${ext.id}-${f.name}`;
    let input;
    if (f.type === "textarea") input = h("textarea", { id, rows: 3 });
    else if (f.type === "select") {
      input = h("select", { id }, f.required ? null : h("option", { value: "", text: "—" }),
        f.options.map((o) => h("option", { value: o, text: o })));
    } else input = h("input", { id, type: f.type === "checkbox" ? "checkbox" : f.type, step: f.type === "number" ? "any" : null });
    if (f.type === "checkbox") input.checked = f.default === true;
    else if (f.default != null) input.value = String(f.default);
    if (f.required && f.type !== "checkbox") input.required = true;
    input.dataset.ext = ext.id; input.dataset.field = f.name; input.dataset.type = f.type;
    const help = f.help ? h("div", { class: "help", text: f.help }) : null;
    if (f.type === "checkbox") return h("div", { class: "field check" }, h("label", null, input, f.label), help);
    return h("div", { class: "field" }, h("label", { for: id, text: f.label + (f.required ? " *" : "") }), input, help);
  }
  function buildFields() {
    const groups = [];
    for (const ext of S.info.extensions) {
      if (!ext.fields.length) continue;
      groups.push(h("div", { class: "ext-group" }, ext.fields.map((f) => fieldInput(ext, f))));
    }
    fill($("#ext-fields"), groups);
  }
  function readFields() {
    const out = {};
    for (const el of document.querySelectorAll("#ext-fields [data-field]")) {
      const { ext, field, type } = el.dataset;
      let v;
      if (type === "checkbox") v = el.checked;
      else if (type === "number") v = el.value === "" ? null : Number(el.value);
      else v = el.value === "" ? null : el.value;
      (out[ext] ||= {})[field] = v;
    }
    return out;
  }
  async function start(ev) {
    ev.preventDefault();
    if (!S.preset) return;
    const btn = $("#start"), status = $("#start-status");
    btn.disabled = true; status.textContent = "starting…";
    try {
      const out = await call("sessions", { method: "POST", body: { preset: S.preset, task: $("#task").value, fields: readFields() } });
      location.assign(out.url);
    } catch (e) {
      status.textContent = "";
      toast(`could not start: ${e.message || e}`, true);
      btn.disabled = false;
    }
  }

  // ---------- records ----------
  async function loadRecords() {
    let data;
    try { data = await call("records"); } catch { return; }
    const box = $("#records");
    if (!data.records.length) return fill(box, h("div", { class: "empty", text: "The records directory holds no export." }));
    fill(box, h("table", { class: "hub-table" },
      h("thead", null, h("tr", null, h("th", { text: "record" }), h("th", { class: "wide", text: "kind" }),
        h("th", { class: "wide", text: "modified" }), h("th", { class: "num", text: "size" }), h("th"))),
      h("tbody", null, data.records.map((r) => h("tr", null,
        h("td", { class: "name" }, h("a", { class: "hub-link", href: r.url, text: r.path })),
        h("td", { class: "wide", text: r.kind }),
        h("td", { class: "wide", text: when(r.modified) }),
        h("td", { class: "num", text: size(r.size) }),
        h("td", { class: "acts" }, h("a", { class: "open", href: r.url, text: "replay" })))))));
  }

  // ---------- setup ----------
  function paintDoctor(d) {
    $("#setup-flag").hidden = d.ok !== false;
    const box = $("#doctor");
    const head = d.error
      ? h("div", { class: "doctor-head bad", text: d.error })
      : h("div", { class: `doctor-head ${d.ok ? "ok" : "bad"}`, text: d.ok ? "Everything required is in place." : "Something required is missing." });
    const rows = d.rows.map((r) => h("li", { class: `${r.ok ? "ok" : "bad"}${r.required ? "" : " optional"}` },
      h("span", { class: "mark", text: r.ok ? "✓" : "✗", "aria-label": r.ok ? "ok" : "not ok" }),
      h("span", { text: r.name }),
      h("span", { class: "detail", text: r.detail }),
      h("span", { class: "req", text: r.required ? "required" : "optional" })));
    fill(box, head, h("ul", { class: "checks" }, rows));
  }
  async function loadDoctor(again = false) {
    const btn = $("#doctor-run");
    btn.disabled = true;
    try { paintDoctor(await call("doctor", again ? { method: "POST", body: {} } : {})); }
    catch (e) { fill($("#doctor"), h("div", { class: "empty err", text: String(e.message || e) })); }
    btn.disabled = false;
  }

  // ---------- views ----------
  const ExtViews = new Map();
  function setView(view) {
    S.view = view;
    for (const b of document.querySelectorAll("#views button")) b.classList.toggle("active", b.dataset.view === view);
    for (const v of document.querySelectorAll(".hub-view")) v.classList.toggle("active", v.id === `view-${view}`);
    if (location.hash !== `#${view}`) history.replaceState(null, "", `${location.pathname}#${view}`);
    if (view === "sessions") refreshSessions();
    if (view === "new") loadPresets();
    if (view === "records") loadRecords();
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
    $('#views [data-view="new"]').hidden = !S.info.presets;
    $('#views [data-view="records"]').hidden = !S.info.records;
    $('#views [data-view="setup"]').hidden = !S.info.doctor;
    addPanels();
    buildFields();
    for (const b of document.querySelectorAll("#views button")) b.addEventListener("click", () => setView(b.dataset.view));
    $("#new-form").addEventListener("submit", start);
    $("#doctor-run").addEventListener("click", () => loadDoctor(true));
    if (S.info.doctor) loadDoctor();

    const wanted = location.hash.slice(1);
    const tab = wanted && document.querySelector(`#views button[data-view="${CSS.escape(wanted)}"]:not([hidden])`);
    setView(tab ? wanted : "sessions");
    setInterval(() => { if (S.view === "sessions" && !document.hidden) refreshSessions(); }, POLL_MS);
  }
  boot();
})();
