/* hylo web — the document panel: a file from an agent's workspace,
 * opened beside the chat instead of in place of it.
 *
 * A path an agent mentions, a file it wrote, or something the user
 * attached opens here. A PDF is drawn by hylo's own viewer (pdfview.js,
 * on PDF.js), so it shows in any webview, with or without a PDF viewer
 * of its own; an image goes into <img>; text is shown as text (Markdown
 * rendered). Bytes come through fetch with the token in a header, as
 * everywhere, and are held once. Every open reads the file again, so a
 * document an agent rewrites is the new one the next time, and a
 * reload of an open PDF keeps the place.
 *
 * Exposed as window.HyloViewer(deps) for app.js.
 */
"use strict";
(() => {
  window.HyloViewer = function createViewer({ h, fill, api, apiBlob, rawUrl, authHeaders, renderMarkdown, isLive, openInFiles, onChange }) {
    const $ = (id) => document.getElementById(id);
    const st = { addr: null, path: null, meta: null, url: null, pdf: null, seq: 0, timer: null };
    const size = (n) => (n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`);
    const baseOf = (path) => path.slice(path.lastIndexOf("/") + 1);

    function release() {
      if (st.url) URL.revokeObjectURL(st.url);
      st.url = null;
      if (st.pdf) st.pdf.destroy();        // the document, its worker and canvases
      st.pdf = null;
      clearInterval(st.timer);
      st.timer = null;
    }
    async function blob(type) {
      let data = await apiBlob("files/raw", { addr: st.addr, path: st.path });
      if (type) data = new Blob([data], { type });      // a new label on the same bytes, not a copy
      release();
      st.url = URL.createObjectURL(data);
      return st.url;
    }
    function note(big, small, extra) {
      return h("div", { class: "fv-binary" }, h("div", { class: "big", text: big }), small ? h("div", { class: "dim", text: small }) : null, extra);
    }

    async function body(meta) {
      release();        // whatever was open before: its blob, or its PDF document and worker
      if (meta.kind !== "text" && meta.size > meta.raw_limit) {
        return note("too large to open here", `${size(meta.size)}; files up to ${size(meta.raw_limit)} open in the page. It is in the agent's workspace.`);
      }
      if (meta.kind === "pdf") {
        release();
        const box = h("div", { class: "doc-pdf" });
        st.pdf = window.HyloPdf.mount(box, { url: rawUrl(st.addr, st.path), headers: authHeaders(), name: meta.name });
        return box;
      }
      if (meta.kind === "image") {
        const svg = meta.name.toLowerCase().endsWith(".svg");
        return h("div", { class: "doc-image" }, h("img", { src: await blob(svg ? "image/svg+xml" : null), alt: meta.name }));
      }
      if (meta.kind === "text") {
        const text = meta.content || "";
        const cut = meta.truncated ? h("div", { class: "dim small doc-cut", text: "The start of the file is shown; download it for the rest." }) : null;
        if (/\.(md|markdown)$/i.test(meta.name)) return h("div", { class: "doc-text prose" }, renderMarkdown(text), cut);
        const CC = window.HyloCode;
        const view = CC ? CC.codeBlock(text, { lang: CC.langForPath(meta.name), title: meta.name, lineNumbers: true, collapse: 0 }) : h("pre", { text });
        return h("div", { class: "doc-text" }, view, cut);
      }
      return note("not a file that can be shown", `${size(meta.size)}. Download it to open it with another program.`);
    }

    function head(meta) {
      const reload = h("button", { class: "small-btn", id: "doc-reload", type: "button", text: "reload", title: "Read the file again", onclick: () => show({ quiet: true }) });
      const canGet = meta.size <= meta.raw_limit;
      fill($("doc-head"),
        h("div", { class: "doc-name" }, h("b", { text: meta.name }),
          h("span", { class: "dim", text: `${meta.path} · ${size(meta.size)} · ${new Date(meta.mtime * 1000).toLocaleString()}` })),
        h("div", { class: "doc-tools" }, reload,
          h("button", { class: "small-btn", id: "doc-download", type: "button", text: "download", disabled: !canGet, title: canGet ? "Save a copy" : "too large to download here", onclick: download }),
          h("button", { class: "small-btn", id: "doc-files", type: "button", text: "files view", title: "Show it in the files view", onclick: () => { const { addr, path } = st; close(); openInFiles(addr, path); } }),
          h("button", { class: "icon", id: "doc-close", type: "button", text: "✕", title: "Close ( Esc )", "aria-label": "Close", onclick: close })));
    }
    async function download() {
      const data = await apiBlob("files/raw", { addr: st.addr, path: st.path });
      const url = URL.createObjectURL(new Blob([data], { type: "application/octet-stream" }));
      const a = h("a", { href: url, download: st.meta.name });
      document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
    }

    /** While a live session's document is open, notice when the file
     *  changes: text is read again, a PDF or image offers a reload (so
     *  the place being read is not lost). */
    function watch() {
      clearInterval(st.timer);
      if (!isLive()) return;
      const seq = st.seq;
      st.timer = setInterval(async () => {
        if (seq !== st.seq || document.hidden || !st.meta) return;
        let now;
        try { now = await api("files/read", { addr: st.addr, path: st.path }); } catch { return; }
        if (seq !== st.seq || now.ok === false || (now.mtime === st.meta.mtime && now.size === st.meta.size)) return;
        if (st.meta.kind === "text") return show({ quiet: true });
        const btn = $("doc-reload");
        if (btn) { btn.textContent = "changed · reload"; btn.classList.add("changed"); }
      }, 4000);
    }

    async function show({ quiet = false } = {}) {
      const seq = ++st.seq;
      const box = $("doc-body");
      if (!quiet) fill(box, h("div", { class: "empty", text: "opening…" }));
      let meta;
      try {
        meta = await api("files/read", { addr: st.addr, path: st.path });
        if (meta.ok === false) throw new Error(meta.error || "not found");
      } catch (e) {
        if (seq !== st.seq) return;
        st.meta = null;
        fill($("doc-head"), h("div", { class: "doc-name" }, h("b", { text: baseOf(st.path) }), h("span", { class: "dim", text: st.path })),
          h("div", { class: "doc-tools" }, h("button", { class: "icon", id: "doc-close", type: "button", text: "✕", title: "Close ( Esc )", "aria-label": "Close", onclick: close })));
        fill(box, note("not in this agent's workspace", String(e.message || e)));
        return;
      }
      if (seq !== st.seq) return;
      // An open PDF read again stays where it was being read.
      if (quiet && st.pdf && st.meta && st.meta.kind === "pdf" && meta.kind === "pdf" && meta.size <= meta.raw_limit) {
        st.meta = meta;
        head(meta);
        st.pdf.reload();
        watch();
        return;
      }
      st.meta = meta;
      head(meta);
      let view;
      try { view = await body(meta); } catch (e) { view = note("could not be opened", String(e.message || e)); }
      if (seq !== st.seq) return;
      fill(box, view);
      watch();
    }

    function open(addr, path) {
      if (!addr || !path) return;
      st.addr = addr; st.path = path;
      $("doc").hidden = false;
      $("main").classList.add("with-doc");
      onChange?.(true);
      show();
    }
    function close() {
      if ($("doc").hidden) return;
      st.seq++;
      release();
      st.meta = null;
      $("doc").hidden = true;
      $("main").classList.remove("with-doc");
      fill($("doc-body"));
      onChange?.(false);
    }
    return { open, close, get isOpen() { return !$("doc").hidden; }, get path() { return st.path; } };
  };
})();
