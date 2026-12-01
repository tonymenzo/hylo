/* hylo web — what the reader chose last time, applied before the page
 * is first drawn so nothing jumps: the theme, and whether the hub's
 * list of sessions is folded away. Loaded in <head>, before the body. */
"use strict";
(() => {
  const root = document.documentElement;
  let theme = null, side = null;
  try { theme = localStorage.getItem("hylo-theme"); side = localStorage.getItem("hylo-hub-side"); } catch { /* private mode */ }
  if (theme === "light" || theme === "dark") root.dataset.theme = theme;
  else if (window.matchMedia?.("(prefers-color-scheme: light)").matches) root.dataset.theme = "light";
  if (side === "closed") root.dataset.side = "closed";
})();
