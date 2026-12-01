/* hylo web — the tool picker of the hub's new-session form.
 *
 * Shows a toolbase catalog (GET /hub/api/catalog) as toolkits, their
 * bundles (the main unit), each bundle's tools, and skills, and keeps
 * a selection of them. The selection leaves as names only:
 *
 *   {toolkits: {<toolkit>: {all: true}
 *                        | {all, bundles: [...], tools: [...], skills: [...] | null}}}
 *
 * A bundle with every tool ticked is sent as the bundle; other ticked
 * tools are sent one by one. Skills are on unless switched off, as in
 * a toolbase loadout, and follow their bundle.
 *
 * Exposed as window.HyloPicker(deps) for hub.js.
 */
"use strict";
(() => {
  window.HyloPicker = function createPicker({ h, fill, call, toast, groupsFor, onChange }) {
    let catalog = null;          // the /hub/api/catalog payload
    const kits = new Map();      // toolkit name -> index (see indexKit)
    const state = new Map();     // toolkit name -> { on, tools: Set, off: Set (skills switched off) }
    const open = new Set();      // expanded bundles, as "kit/bundle"
    const closedKits = new Set();
    const openSkills = new Set();   // toolkits whose skills list is shown
    let query = "";
    let root = null, list = null, summaryEl = null, loadoutSel = null, saveBox = null;

    // ---------- catalog ----------
    function indexKit(kit) {
      const unavailable = new Map(kit.bundles.filter((b) => b.unavailable).map((b) => [b.name, b.unavailable]));
      const tools = new Map(kit.tools.map((t) => [t.name, t]));
      // A tool can be ticked if it is in no bundle, or in one this machine can serve.
      const usable = (t) => !t.bundles.length || t.bundles.some((b) => !unavailable.has(b));
      return {
        kit, tools, unavailable,
        usable: new Set(kit.tools.filter(usable).map((t) => t.name)),
        loose: kit.tools.filter((t) => !t.bundles.length),
        skills: kit.skills,
      };
    }
    function setCatalog(data) {
      catalog = data;
      kits.clear(); state.clear();
      for (const kit of data.toolkits) {
        kits.set(kit.name, indexKit(kit));
        state.set(kit.name, { on: false, tools: new Set(), off: new Set() });
      }
    }

    // ---------- selection ----------
    const st = (name) => state.get(name);
    function included(name) {
      const ix = kits.get(name), s = st(name);
      return ix.tools.size ? s.tools.size > 0 : s.on;
    }
    function bundleTools(ix, bundle) { return bundle.tools.filter((t) => ix.usable.has(t)); }
    function bundleState(name, bundle) {
      const ix = kits.get(name), s = st(name);
      const members = bundleTools(ix, bundle);
      const n = members.filter((t) => s.tools.has(t)).length;
      return { n, total: members.length, full: members.length > 0 && n === members.length };
    }
    function skillOn(name, skill) {
      const ix = kits.get(name), s = st(name);
      if (!included(name) || s.off.has(skill.name)) return false;
      if (!skill.bundle) return true;
      const bundle = ix.kit.bundles.find((b) => b.name === skill.bundle);
      if (!bundle || bundle.unavailable) return false;
      // A bundle that is only skills comes with the toolkit.
      return bundleTools(ix, bundle).length ? bundleState(name, bundle).n > 0 : true;
    }
    function setKit(name, on) {
      const ix = kits.get(name), s = st(name);
      s.on = on;
      s.tools = new Set(on ? ix.usable : []);
      if (!on) s.off.clear();
    }
    function setBundles(name, bundles, on) {
      const ix = kits.get(name), s = st(name);
      for (const bundle of bundles) for (const t of bundleTools(ix, bundle)) on ? s.tools.add(t) : s.tools.delete(t);
    }
    function clear() { for (const name of kits.keys()) setKit(name, false); }

    /** The selection as the hub takes it. */
    function selection() {
      const out = {};
      for (const [name, ix] of kits) {
        if (!included(name)) continue;
        const s = st(name);
        const onSkills = ix.skills.filter((k) => skillOn(name, k)).map((k) => k.name);
        const everySkill = onSkills.length === ix.skills.length;
        if (!ix.tools.size || s.tools.size === ix.usable.size) {
          out[name] = everySkill ? { all: true } : { all: true, skills: onSkills };
          continue;
        }
        const bundles = ix.kit.bundles.filter((b) => !b.unavailable && bundleState(name, b).full);
        const covered = new Set(bundles.flatMap((b) => bundleTools(ix, b)));
        out[name] = {
          all: false,
          bundles: bundles.map((b) => b.name),
          tools: [...s.tools].filter((t) => !covered.has(t)).sort(),
          skills: onSkills,
        };
      }
      return { toolkits: out };
    }
    /** Replace the selection with one in that same form (a loadout). */
    function load(sel) {
      clear();
      for (const [name, entry] of Object.entries((sel && sel.toolkits) || {})) {
        const ix = kits.get(name);
        if (!ix) continue;
        const s = st(name);
        if (entry.all) setKit(name, true);
        else {
          for (const b of ix.kit.bundles) if ((entry.bundles || []).includes(b.name)) setBundles(name, [b], true);
          for (const t of entry.tools || []) if (ix.usable.has(t)) s.tools.add(t);
          s.on = s.tools.size > 0;
        }
        if (Array.isArray(entry.skills)) {
          for (const k of ix.skills) if (!entry.skills.includes(k.name)) s.off.add(k.name);
        }
      }
    }
    function counts() {
      const c = { toolkits: 0, bundles: 0, tools: 0, skills: 0 };
      for (const [name, ix] of kits) {
        if (!included(name)) continue;
        c.toolkits += 1;
        c.tools += st(name).tools.size;
        c.bundles += ix.kit.bundles.filter((b) => !b.unavailable && bundleState(name, b).full).length;
        c.skills += ix.skills.filter((k) => skillOn(name, k)).length;
      }
      return c;
    }
    const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
    function summary() {
      const c = counts();
      if (!c.toolkits) return "no tools selected";
      return [plural(c.toolkits, "toolkit"), plural(c.bundles, "bundle"), plural(c.tools, "tool"), plural(c.skills, "skill")].join(" · ");
    }

    // ---------- rendering ----------
    const hit = (...texts) => !query || texts.some((t) => (t || "").toLowerCase().includes(query));
    function box(key, { checked, some = false, disabled = false, label, onchange }) {
      const input = h("input", { type: "checkbox", "aria-label": label, disabled });
      input.checked = checked;
      input.indeterminate = !checked && some;
      input.dataset.key = key;
      input.addEventListener("change", () => { onchange(input.checked); changed(); });
      return input;
    }
    function toolRow(name, tool, usable) {
      const s = st(name);
      const id = `pk-${name}-t-${tool.name}`;
      return h("label", { class: `pk-tool${usable ? "" : " off"}`, for: id },
        Object.assign(box(`t:${name}:${tool.name}`, {
          checked: s.tools.has(tool.name), disabled: !usable, label: tool.name,
          onchange: (on) => { on ? s.tools.add(tool.name) : s.tools.delete(tool.name); },
        }), { id }),
        h("span", { class: "pk-name", text: tool.name }),
        h("span", { class: "pk-desc", text: tool.description }));
    }
    function bundleRow(name, bundle) {
      const ix = kits.get(name);
      const key = `${name}/${bundle.name}`;
      const tools = bundle.tools.map((t) => ix.tools.get(t)).filter(Boolean);
      const selfHit = hit(bundle.name, bundle.description);
      const shown = selfHit ? tools : tools.filter((t) => hit(t.name, t.description));
      if (!selfHit && !shown.length) return null;
      const bs = bundleState(name, bundle);
      const isOpen = open.has(key) || (query && !selfHit);
      const toggle = h("button", {
        type: "button", class: "pk-twist", "aria-expanded": isOpen ? "true" : "false",
        title: isOpen ? "Hide the tools" : "Show the tools", text: isOpen ? "▾" : "▸",
        onclick: () => { open.has(key) ? open.delete(key) : open.add(key); render(); },
      });
      toggle.dataset.key = `x:${key}`;
      const id = `pk-${name}-b-${bundle.name}`;
      const head = h("div", { class: `pk-bundle${bundle.unavailable ? " off" : ""}` },
        Object.assign(box(`b:${key}`, {
          checked: bs.full, some: bs.n > 0, disabled: !!bundle.unavailable || !bs.total, label: bundle.name,
          onchange: (on) => setBundles(name, [bundle], on),
        }), { id }),
        h("label", { class: "pk-name", for: id, text: bundle.name }),
        h("span", { class: "pk-desc", text: bundle.unavailable || bundle.description }),
        h("span", { class: "pk-count", text: bs.n && !bs.full ? `${bs.n} of ${plural(tools.length, "tool")}` : plural(tools.length, "tool") }),
        tools.length ? toggle : null);
      return h("div", { class: "pk-bundle-wrap" }, head,
        isOpen ? h("div", { class: "pk-tools" }, shown.map((t) => toolRow(name, t, ix.usable.has(t.name)))) : null);
    }
    function groupBlock(name, label, bundles) {
      const rows = bundles.map((b) => bundleRow(name, b)).filter(Boolean);
      if (!rows.length) return null;
      const usable = bundles.filter((b) => !b.unavailable && bundleState(name, b).total);
      const full = usable.length > 0 && usable.every((b) => bundleState(name, b).full);
      const some = usable.some((b) => bundleState(name, b).n > 0);
      const id = `pk-${name}-g-${label}`;
      return h("div", { class: "pk-group" },
        label ? h("div", { class: "pk-group-head" },
          Object.assign(box(`g:${name}:${label}`, {
            checked: full, some, disabled: !usable.length, label: `All of ${label}`,
            onchange: (on) => setBundles(name, usable, on),
          }), { id }),
          h("label", { for: id, text: label })) : null,
        rows);
    }
    function kitBlock(name) {
      const ix = kits.get(name), s = st(name), kit = ix.kit;
      const kitHit = hit(kit.name);
      const declared = groupsFor(name) || [];
      const placed = new Set(declared.flatMap((g) => g.bundles));
      const byName = new Map(kit.bundles.map((b) => [b.name, b]));
      const groups = declared.map((g) => groupBlock(name, g.label, g.bundles.map((b) => byName.get(b)).filter(Boolean)));
      const rest = kit.bundles.filter((b) => !placed.has(b.name));
      groups.push(groupBlock(name, declared.length ? "Other" : "", rest));
      const loose = ix.loose.filter((t) => hit(t.name, t.description));
      const skills = ix.skills.filter((k) => hit(k.name, k.description));
      const body = [
        ...groups,
        loose.length ? h("div", { class: "pk-group wide" },
          h("div", { class: "pk-group-head plain", text: kit.bundles.length ? "Tools in no bundle" : "Tools" }),
          h("div", { class: "pk-tools flat" }, loose.map((t) => toolRow(name, t, true)))) : null,
        skills.length ? h("div", { class: "pk-group wide" },
          (() => {
            const shown = openSkills.has(name) || !!query;
            const on = ix.skills.filter((k) => skillOn(name, k)).length;
            const b = h("button", { type: "button", class: "pk-group-head plain pk-skills-twist", "aria-expanded": shown ? "true" : "false",
              text: `${shown ? "▾" : "▸"} Skills · ${on} of ${ix.skills.length} included`,
              onclick: () => { openSkills.has(name) ? openSkills.delete(name) : openSkills.add(name); render(); } });
            b.dataset.key = `xs:${name}`;
            return b;
          })(),
          !(openSkills.has(name) || query) ? null : h("div", { class: "pk-skills" }, skills.map((k) => {
            const follows = k.bundle && !skillOn(name, k) && !s.off.has(k.name);
            const id = `pk-${name}-s-${k.name}`;
            return h("label", { class: `pk-tool${included(name) && !follows ? "" : " off"}`, for: id,
              title: follows ? `Comes with the ${k.bundle} bundle` : null },
              Object.assign(box(`s:${name}:${k.name}`, {
                checked: skillOn(name, k), disabled: !included(name) || !!follows, label: k.name,
                onchange: (on) => { on ? s.off.delete(k.name) : s.off.add(k.name); },
              }), { id }),
              h("span", { class: "pk-name", text: k.name }),
              h("span", { class: "pk-desc", text: k.description + (k.bundle ? `  (${k.bundle})` : "") }));
          }))) : null,
      ].filter(Boolean);
      if (query && !kitHit && !body.length) return null;
      const all = ix.tools.size ? s.tools.size === ix.usable.size && ix.usable.size > 0 : s.on;
      const closed = closedKits.has(name) && !query;
      const id = `pk-${name}-k`;
      const twist = h("button", { type: "button", class: "pk-twist", "aria-expanded": closed ? "false" : "true", text: closed ? "▸" : "▾",
        title: closed ? "Show this toolkit" : "Hide this toolkit",
        onclick: () => { closedKits.has(name) ? closedKits.delete(name) : closedKits.add(name); render(); } });
      twist.dataset.key = `xk:${name}`;
      const button = (label, on) => {
        const b = h("button", { type: "button", class: "small-btn", text: label === "all" ? "All" : "None", onclick: () => { setKit(name, on); changed(); } });
        b.dataset.key = `k${on ? "all" : "none"}:${name}`;
        return b;
      };
      return h("section", { class: `pk-kit${included(name) ? " on" : ""}` },
        h("header", { class: "pk-kit-head" },
          twist,
          Object.assign(box(`k:${name}`, {
            checked: all, some: included(name), label: `All of ${kit.name}`,
            onchange: (on) => setKit(name, on),
          }), { id }),
          h("label", { class: "pk-kit-name", for: id, text: kit.name }),
          kit.version ? h("span", { class: "pk-version", text: kit.version }) : null,
          h("span", { class: "pk-desc", text: kit.description }),
          h("span", { class: "pk-kit-tools" }, button("all", true), button("none", false))),
        closed ? null : h("div", { class: "pk-kit-body" }, body.length ? body : h("div", { class: "dim small", text: "This toolkit has nothing to pick from." })));
    }
    function render() {
      if (!list) return;
      const active = document.activeElement && list.contains(document.activeElement) ? document.activeElement.dataset.key : null;
      const blocks = [...kits.keys()].map(kitBlock).filter(Boolean);
      fill(list, blocks.length ? blocks : h("div", { class: "empty", text: `Nothing matches “${query}”.` }));
      summaryEl.textContent = summary();
      if (active) {
        for (const el of list.querySelectorAll("[data-key]")) if (el.dataset.key === active) { el.focus(); break; }
      }
    }
    // A loadout stays named in the selector until the selection is edited.
    function changed(fromLoadout) {
      if (!fromLoadout && loadoutSel) loadoutSel.value = "";
      render(); onChange();
    }

    // ---------- loadouts ----------
    async function refreshLoadouts() {
      let data;
      try { data = await call("loadouts"); } catch { return; }
      const kept = loadoutSel.value;
      fill(loadoutSel, h("option", { value: "", text: "Loadout…" }),
        data.loadouts.map((l) => h("option", { value: l.name, text: l.scope === "project" ? l.name : `${l.name} (${l.scope})` })));
      loadoutSel.hidden = !data.loadouts.length;
      if ([...loadoutSel.options].some((o) => o.value === kept)) loadoutSel.value = kept;
    }
    async function useLoadout(name) {
      if (!name) return;
      try {
        const data = await call(`loadout?name=${encodeURIComponent(name)}`);
        load(data.selection);
        changed(true);
        loadoutSel.value = name;
      } catch (e) { toast(`loadout ${name}: ${e.message || e}`, true); loadoutSel.value = ""; }
    }
    function saveControls() {
      const name = h("input", { type: "text", class: "pk-save-name", placeholder: "Name", maxlength: 64, spellcheck: "false", "aria-label": "Loadout name" });
      const btn = h("button", { type: "button", class: "small-btn", text: "Save" });
      let replace = false;
      name.addEventListener("input", () => { replace = false; btn.textContent = "Save"; });
      async function save() {
        const value = name.value.trim();
        if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(value)) { toast("A loadout name is letters, digits, - and _.", true); return; }
        btn.disabled = true;
        try {
          const res = await call("loadouts", { method: "POST", body: { name: value, selection: selection(), overwrite: replace }, raw: true });
          if (res.status === 409) { replace = true; btn.textContent = `replace ${value}?`; return; }
          if (!res.ok) throw new Error(res.data.error || "could not save");
          toast(`Saved loadout ${value}.`);
          replace = false; btn.textContent = "Save"; name.value = "";
          refreshLoadouts();
        } catch (e) { toast(`save: ${e.message || e}`, true); }
        finally { btn.disabled = false; }
      }
      btn.addEventListener("click", save);
      name.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); save(); } });
      return h("span", { class: "pk-save" }, h("span", { class: "dim", text: "Save as loadout" }), name, btn);
    }

    // ---------- mount ----------
    function mount(container) {
      const search = h("input", { type: "search", class: "pk-search", placeholder: "Search bundles, tools and skills", spellcheck: "false", autocomplete: "off", "aria-label": "Find a bundle, tool or skill" });
      search.addEventListener("input", () => { query = search.value.trim().toLowerCase(); render(); });
      search.addEventListener("keydown", (e) => { if (e.key === "Enter") e.preventDefault(); });
      loadoutSel = h("select", { class: "pk-loadouts", "aria-label": "Start from a loadout", hidden: true });
      loadoutSel.addEventListener("change", () => useLoadout(loadoutSel.value));
      saveBox = catalog.can_save ? saveControls() : null;
      summaryEl = h("div", { class: "pk-summary", "aria-live": "polite" });
      list = h("div", { class: "pk-list" });
      root = h("div", { class: "picker" },
        h("div", { class: "pk-bar" }, search,
          h("span", { class: "pk-from" }, h("span", { class: "dim", text: "Select" }),
            h("button", { type: "button", class: "small-btn", text: "None", onclick: () => { clear(); changed(); } }),
            h("button", { type: "button", class: "small-btn", text: "All", onclick: () => { for (const n of kits.keys()) setKit(n, true); changed(); } }),
            loadoutSel),
          saveBox),
        summaryEl, list);
      fill(container, root);
      render();
      refreshLoadouts();
    }

    return { setCatalog, mount, selection, load, clear, summary, counts, render, useLoadout,
      selectAll() { for (const n of kits.keys()) setKit(n, true); } };
  };
})();
