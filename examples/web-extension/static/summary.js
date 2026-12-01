// A session panel: who is in the session, read from the session API
// (api.session.base + "/api/...") with the token api.json carries.

export async function mount(api) {
  const snap = await api.json(`${api.session.base}/api/snapshot`);
  const list = document.createElement("ul");
  list.className = "example-list";
  const walk = (node, depth) => {
    if (!node) return;
    const li = document.createElement("li");
    li.textContent = `${"· ".repeat(depth)}${node.label} — ${node.status}`;
    list.append(li);
    for (const child of node.children || []) walk(child, depth + 1);
  };
  walk(snap.tree, 0);
  const head = document.createElement("p");
  head.textContent = `${api.session.name} (${api.session.live ? "live" : "replay"}), as ${api.hub.name} sees it:`;
  api.container.replaceChildren(head, list);
}
