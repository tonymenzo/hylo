/* hylo web — a PDF viewer that does not depend on the browser having
 * one. WebKitGTK has none, and a PDF in a frame is not something a
 * desktop webview can be relied on to show, so pages are drawn here,
 * with PDF.js (vendor/pdfjs, loaded the first time a PDF is opened).
 *
 * PDF.js's own page viewer does the heavy part: pages in one vertical
 * scroll, drawn to canvases at the device's pixel ratio only as they
 * come near the viewport (a few are kept, the rest released, so a long
 * paper costs a handful of canvases), a text layer for selecting and
 * copying, and its find controller. Around it this file adds a small
 * bar (page n of N, zoom, find) and keyboard keys.
 *
 * Under the page's Content-Security-Policy as it is: the library, its
 * worker, fonts and character maps are files of this origin; eval is
 * off (isEvalSupported: false); a document's own JavaScript is never
 * run (no scripting manager is created). The file's bytes are fetched
 * by PDF.js itself with the token header, so they are held once.
 *
 *   const view = HyloPdf.mount(host, { url, headers, name, onState })
 *   view.reload()     read the file again, keeping the place
 *   view.destroy()    release the document, its worker and canvases
 *
 * Exposed as window.HyloPdf for viewer.js and files.js.
 */
"use strict";
(() => {
  const BASE = "/static/vendor/pdfjs/";
  const MIN_SCALE = 0.25, MAX_SCALE = 5;
  let libs = null;
  const stats = { open: 0, opened: 0 };     // documents alive now, and ever (a leak shows as open > what is on screen)

  function el(tag, attrs, ...kids) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v == null || v === false) continue;
      if (k === "class") node.className = v;
      else if (k === "text") node.textContent = v;
      else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
      else node.setAttribute(k, v === true ? "" : v);
    }
    for (const kid of kids.flat()) if (kid != null && kid !== false) node.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    return node;
  }

  /** The library and the viewer component, fetched once. */
  function load() {
    if (!libs) {
      libs = (async () => {
        await new Promise((resolve, reject) => {
          const link = el("link", { rel: "stylesheet", href: `${BASE}pdf_viewer.css` });
          link.addEventListener("load", resolve);
          link.addEventListener("error", () => reject(new Error("the PDF viewer's stylesheet did not load")));
          document.head.append(link);
        });
        const lib = await import(`${BASE}pdf.min.mjs`);
        globalThis.pdfjsLib = lib;                      // the viewer component looks for it here
        lib.GlobalWorkerOptions.workerSrc = `${BASE}pdf.worker.min.mjs`;
        const view = await import(`${BASE}pdf_viewer.mjs`);
        return { lib, view };
      })();
      libs.catch(() => { libs = null; });
    }
    return libs;
  }

  function mount(host, { url, headers = {}, name = "document", onState = null } = {}) {
    const page = el("input", { class: "pdfv-page", type: "text", inputmode: "numeric", size: 3, "aria-label": "Page", disabled: true });
    const pages = el("span", { class: "pdfv-pages", text: "" });
    const zoom = el("span", { class: "pdfv-zoom", text: "", "aria-live": "off" });
    const find = el("input", { class: "pdfv-find", type: "search", placeholder: "find in document", spellcheck: "false", autocomplete: "off", "aria-label": "Find in document", disabled: true });
    const found = el("span", { class: "pdfv-found", "aria-live": "polite" });
    const btn = (text, title, onclick) => el("button", { type: "button", class: "small-btn", text, title, "aria-label": title, onclick, disabled: true });
    const controls = [
      btn("‹", "Previous page", () => go(pv.currentPageNumber - 1)), page, pages, btn("›", "Next page", () => go(pv.currentPageNumber + 1)),
      el("span", { class: "pdfv-gap" }),
      btn("−", "Zoom out ( - )", () => scaleBy(1 / 1.2)), zoom, btn("+", "Zoom in ( + )", () => scaleBy(1.2)), btn("fit", "Fit the width", () => fit()),
      el("span", { class: "pdfv-gap" }),
      find, found, btn("↑", "Previous match ( shift+enter )", () => search("again", true)), btn("↓", "Next match ( enter )", () => search("again", false)),
    ];
    const inner = el("div", { class: "pdfViewer" });
    const scroll = el("div", { class: "pdfv-scroll", tabindex: 0, role: "document", "aria-label": name }, inner);
    const message = el("div", { class: "pdfv-msg", role: "status", text: "opening…" });
    const root = el("div", { class: "pdfv" }, el("div", { class: "pdfv-bar" }, controls), el("div", { class: "pdfv-stage" }, scroll, message));
    host.replaceChildren(root);

    let pv = null, bus = null, links = null, finder = null, task = null, doc = null;
    let seq = 0, dead = false, fitted = true, lastQuery = "";
    const state = { status: "loading", pages: 0, page: 0, scale: 0, error: null };
    const tell = (change) => { Object.assign(state, change); onState?.({ ...state }); };

    function fail(text, kind) {
      message.textContent = text;
      message.hidden = false;
      scroll.hidden = true;
      for (const c of controls) if ("disabled" in c) c.disabled = true;
      tell({ status: "error", error: kind });
    }
    function go(n) {
      if (!pv || !doc) return;
      pv.currentPageNumber = Math.min(doc.numPages, Math.max(1, n | 0 || 1));
    }
    function scaleBy(factor) {
      if (!pv) return;
      fitted = false;
      pv.currentScale = Math.min(MAX_SCALE, Math.max(MIN_SCALE, pv.currentScale * factor));
    }
    function fit() {
      if (!pv) return;
      fitted = true;
      pv.currentScaleValue = "page-width";
    }
    function search(type, previous) {
      if (!bus) return;
      const query = find.value.trim();
      if (type === "" && query === lastQuery) return;
      lastQuery = query;
      if (!query) found.textContent = "";
      bus.dispatch("find", { source: root, type, query, caseSensitive: false, entireWord: false, highlightAll: true, findPrevious: !!previous, matchDiacritics: false });
    }
    let findTimer = null;
    find.addEventListener("input", () => { clearTimeout(findTimer); findTimer = setTimeout(() => search("", false), 200); });
    find.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); clearTimeout(findTimer); if (find.value.trim() !== lastQuery) search("", false); else search("again", e.shiftKey); }
      else if (e.key === "Escape") { e.stopPropagation(); find.value = ""; search("", false); scroll.focus(); }
    });
    page.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); go(Number(page.value)); scroll.focus(); } });
    page.addEventListener("blur", () => { if (pv) page.value = String(pv.currentPageNumber); });
    root.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "f") { e.preventDefault(); find.focus(); find.select(); return; }
      if (e.target === find || e.target === page || e.ctrlKey || e.metaKey || e.altKey || !pv) return;
      const step = Math.max(40, scroll.clientHeight - 40);
      const keys = {
        PageDown: () => scroll.scrollBy(0, step), PageUp: () => scroll.scrollBy(0, -step),
        Home: () => go(1), End: () => go(doc.numPages),
        "+": () => scaleBy(1.2), "=": () => scaleBy(1.2), "-": () => scaleBy(1 / 1.2), "0": () => fit(),
      };
      const act = keys[e.key];
      if (act) { e.preventDefault(); e.stopPropagation(); act(); }
    });
    // Fit-width follows the panel when it is resized.
    let lastWidth = 0;
    const sized = new ResizeObserver(() => {
      const w = scroll.clientWidth;
      if (pv && doc && fitted && w && Math.abs(w - lastWidth) > 1) { lastWidth = w; pv.currentScaleValue = "page-width"; }
    });
    sized.observe(scroll);

    async function release() {
      const closing = task;
      task = doc = null;
      if (pv) { try { pv.setDocument(null); } catch { /* already gone */ } }
      if (links) { try { links.setDocument(null, null); } catch { /* already gone */ } }
      if (closing) {
        stats.open -= 1;
        try { await closing.destroy(); } catch { /* the worker is gone either way */ }
      }
    }

    /** Open the file; ``keep`` is a place to return to (a reload). */
    async function open(keep = null) {
      const mine = ++seq;
      let lib, view;
      try { ({ lib, view } = await load()); }
      catch (e) { if (mine === seq && !dead) fail(`The PDF viewer could not be loaded (${e.message || e}).`, "viewer"); return; }
      if (mine !== seq || dead) return;
      await release();
      if (mine !== seq || dead) return;
      if (!pv) {
        bus = new view.EventBus();
        links = new view.PDFLinkService({ eventBus: bus, externalLinkTarget: view.LinkTarget.BLANK, externalLinkRel: "noopener noreferrer nofollow" });
        finder = new view.PDFFindController({ eventBus: bus, linkService: links });
        pv = new view.PDFViewer({
          container: scroll, viewer: inner, eventBus: bus, linkService: links, findController: finder,
          textLayerMode: 1,                                        // select and copy
          annotationMode: lib.AnnotationMode.ENABLE,               // links; no form filling
          annotationEditorMode: lib.AnnotationEditorType.DISABLE,
          imageResourcesPath: `${BASE}images/`,
        });
        links.setViewer(pv);
        bus.on("pagechanging", (e) => { if (document.activeElement !== page) page.value = String(e.pageNumber); tell({ page: e.pageNumber }); });
        bus.on("scalechanging", (e) => { zoom.textContent = `${Math.round(e.scale * 100)}%`; tell({ scale: e.scale }); });
        bus.on("updatefindmatchescount", (e) => { found.textContent = e.matchesCount.total ? `${e.matchesCount.current} of ${e.matchesCount.total}` : ""; });
        bus.on("updatefindcontrolstate", (e) => {
          if (e.state === view.FindState.NOT_FOUND) found.textContent = "not found";
          else if (e.matchesCount?.total) found.textContent = `${e.matchesCount.current} of ${e.matchesCount.total}`;
        });
      }
      tell({ status: "loading", error: null });
      const loading = lib.getDocument({
        url, httpHeaders: headers, withCredentials: false,
        isEvalSupported: false,                                    // no eval, no new Function
        cMapUrl: `${BASE}cmaps/`, cMapPacked: true,
        standardFontDataUrl: `${BASE}standard_fonts/`,
        enableXfa: false,
      });
      task = loading;
      stats.open += 1; stats.opened += 1;
      // A protected file is not asked for its password here.
      let asked = false;
      loading.onPassword = () => { asked = true; loading.destroy().catch(() => {}); };
      let pdf;
      try { pdf = await loading.promise; }
      catch (e) {
        if (task === loading) { task = null; stats.open -= 1; }
        if (mine !== seq || dead) return;
        const what = e && e.name;
        if (asked || what === "PasswordException")
          fail("This PDF is protected by a password and cannot be shown here. It can still be downloaded.", "password");
        else if (what === "MissingPDFException" || what === "UnexpectedResponseException") fail("The file could not be read from the workspace.", "missing");
        else fail("This file could not be read as a PDF; it may be damaged. It can still be downloaded.", "invalid");
        return;
      }
      if (mine !== seq || dead) { loading.destroy().catch(() => {}); if (task === loading) { task = null; stats.open -= 1; } return; }
      doc = pdf;
      message.hidden = true;
      scroll.hidden = false;
      for (const c of controls) if ("disabled" in c) c.disabled = false;
      pages.textContent = `of ${pdf.numPages}`;
      page.value = "1";
      bus.on("pagesinit", () => {
        if (mine !== seq) return;
        fitted = keep ? keep.fitted : true;
        pv.currentScaleValue = keep && !keep.fitted ? String(keep.scale) : "page-width";
        lastWidth = scroll.clientWidth;
        if (keep) {
          // Back to the same place: the page, then the exact offset.
          pv.currentPageNumber = Math.min(pdf.numPages, keep.page);
          const back = () => { if (mine === seq && !dead) { scroll.scrollTop = Math.min(keep.top, scroll.scrollHeight); scroll.scrollLeft = keep.left; } };
          back(); requestAnimationFrame(back);
        }
        tell({ status: "ready", pages: pdf.numPages, page: pv.currentPageNumber });
        if (lastQuery) { const q = lastQuery; lastQuery = ""; find.value = q; search("", false); }
      }, { once: true });
      pv.setDocument(pdf);
      links.setDocument(pdf, null);
    }

    open();
    return {
      root, state,
      /** Read the file again and return to the same page and offset. */
      reload() {
        const keep = pv && doc ? { page: pv.currentPageNumber, scale: pv.currentScale, fitted, top: scroll.scrollTop, left: scroll.scrollLeft } : null;
        return open(keep);
      },
      async destroy() {
        if (dead) return;
        dead = true; seq += 1;
        clearTimeout(findTimer);
        sized.disconnect();
        await release();
        pv = bus = links = finder = null;
        root.remove();
      },
      get page() { return pv ? pv.currentPageNumber : 0; },
      get pageCount() { return doc ? doc.numPages : 0; },
    };
  }

  window.HyloPdf = { mount, load, stats };
})();
