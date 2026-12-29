/* hylo web — extensions (hub mode). Shared by the hub page and the
 * session page when it is served under a hub.
 *
 * An extension (see hylo/web/ext.py) can rename the UI, restyle it and
 * add panels. A panel is an ES module served from the extension's
 * static/ folder, loaded with import() the first time its tab is
 * shown. It exports
 *
 *   export function mount(api) { ... }
 *
 * and gets:
 *
 *   api.container   an empty element to fill; the panel owns it
 *   api.where       "home" or "session"
 *   api.ext         { id, name, base }     base is "/ext/<id>/"
 *   api.hub         { name, version }
 *   api.session     null on the home page; in a session
 *                   { name, base, live, meta }   base is "/s/<name>"
 *                   (the session API is at base + "/api/...")
 *   api.fetch(path, init)   fetch on this origin with the token header;
 *                           path starts with "/"
 *   api.json(path, init)    the same, parsed; throws on an error status
 *   api.bench(dir)          in a session, when toolbench is installed
 *                           where hylo runs: draws its dashboard in the
 *                           container over the runs in `dir`, a folder
 *                           of the root agent's workspace, in the
 *                           page's theme. Resolves to the dashboard's
 *                           handle, or to null without toolbench.
 *
 * The page's Content-Security-Policy applies to panels as to hylo's
 * own script: same-origin scripts, styles and requests only, no inline
 * script, no eval.
 */
"use strict";
(() => {
  function tokenFetch(token) {
    return (path, init = {}) => {
      if (typeof path !== "string" || !path.startsWith("/") || path.startsWith("//")) {
        return Promise.reject(new Error("path must start with a single /"));
      }
      const headers = new Headers(init.headers || {});
      headers.set("X-Hylo-Token", token);
      return fetch(path, { ...init, headers });
    };
  }

  /** toolbench's dashboard (web/bench.py) in `container`, over the runs
   *  in `dir` of the session's root workspace. Its script is loaded
   *  once; it draws in a shadow root, in hylo's colours (app.css,
   *  .bench-host) and the page's theme. */
  let benchReady = null;
  async function bench(container, session, call, dir) {
    const info = session && session.meta && session.meta.bench;
    if (!info || !Array.isArray(info.js) || !info.js.length) return null;
    benchReady ||= Promise.all(info.js.map((src) => new Promise((res, rej) => {
      const sc = document.createElement("script");
      sc.src = src; sc.onload = res; sc.onerror = () => rej(new Error(`${src} did not load`));
      document.head.append(sc);
    })));
    await benchReady;
    const D = window[info.global || "ToolbenchDashboard"];
    if (!D || typeof D.mount !== "function") throw new Error("the dashboard did not start");
    const host = document.createElement("div");
    host.className = "bench-host";
    container.classList.add("bench");
    container.replaceChildren(host);
    const theme = () => (document.documentElement.dataset.theme === "light" ? "light" : "dark");
    const handle = D.mount(host, {
      css: (info.css || [])[0], theme: theme(),
      api: (route, params = {}) => call(`${session.base}/api/bench/${encodeURIComponent(route)}?${new URLSearchParams({ ...params, dir })}`),
    });
    new MutationObserver(() => handle.setTheme(theme()))
      .observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return handle;
  }

  window.HyloExt = {
    /** What the hub says about itself and its extensions, or null when
     *  this page is not served by a hub. */
    async info(token) {
      try {
        const res = await fetch("/hub/api/info", { headers: { "X-Hylo-Token": token } });
        if (!res.ok) return null;
        const data = await res.json();
        return data && data.ok ? data : null;
      } catch { return null; }
    },

    /** Apply the extensions' name, stylesheets, CSS variables and brand
     *  mark (the last extension that ships one). */
    brand(info) {
      for (const ext of info.extensions || []) {
        const theme = ext.theme || {};
        if (theme.mark && theme.mark.url) {
          document.documentElement.style.setProperty("--brand-mark", `url("${encodeURI(theme.mark.url)}")`);
          for (const dot of document.querySelectorAll(".brand .dot")) {
            dot.classList.remove("pulse-green");
            dot.classList.add("mark");
            dot.classList.toggle("as-image", theme.mark.as === "image");
          }
        }
        // A hub writes all of this into the page as it serves it (web/skin.py), so
        // the first paint is the skin's; then nothing here adds or changes anything.
        const href = theme.css && new URL(theme.css, location.href).href;
        if (href && ![...document.querySelectorAll('link[rel="stylesheet"]')].some((l) => l.href === href)) {
          const link = document.createElement("link");
          link.rel = "stylesheet";
          link.href = theme.css;
          document.head.append(link);
        }
        for (const [name, value] of Object.entries(theme.variables || {})) {
          document.documentElement.style.setProperty(name, value);
        }
      }
      for (const el of document.querySelectorAll("[data-brand]")) if (el.textContent !== info.name) el.textContent = info.name;
    },

    /** The panels declared for "home" or "session", in extension order. */
    panels(info, where) {
      const out = [];
      for (const ext of info.extensions || []) {
        for (const panel of ext.panels || []) {
          if (panel.where === where) out.push({ key: `ext-${ext.id}-${panel.id}`, ext, panel });
        }
      }
      return out;
    },

    /** Load a panel's module and hand it its container. */
    async mount(entry, container, { token, info, where, session = null }) {
      const call = tokenFetch(token);
      const api = {
        container,
        where,
        ext: { id: entry.ext.id, name: entry.ext.name, base: entry.ext.base },
        hub: { name: info.name, version: info.version },
        session,
        fetch: call,
        async json(path, init) {
          const res = await call(path, init);
          const data = await res.json().catch(() => null);
          if (!res.ok) throw new Error((data && data.error) || res.statusText);
          return data;
        },
        bench: (dir) => bench(container, session, call, String(dir || "")),
      };
      try {
        const mod = await import(entry.panel.module);
        const mount = mod.mount || mod.default;
        if (typeof mount !== "function") throw new Error("the module exports no mount(api)");
        await mount(api);
      } catch (e) {
        container.textContent = `${entry.panel.title}: ${e.message || e}`;
        container.classList.add("empty", "err");
      }
    },
  };
})();
