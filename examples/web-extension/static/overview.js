// A home-page panel: totals over the hub's sessions.
// static/ext.js in hylo documents the `api` object.

function card(value, label) {
  const el = document.createElement("div");
  el.className = "example-card";
  const b = document.createElement("b");
  b.textContent = value;
  el.append(b, label);
  return el;
}

export async function mount(api) {
  const { sessions } = await api.json("/hub/api/sessions");
  const running = sessions.filter((s) => s.state === "running").length;
  const cost = sessions.reduce((sum, s) => sum + (s.cost || 0), 0);
  const grid = document.createElement("div");
  grid.className = "example-cards";
  grid.append(
    card(sessions.length, "sessions"),
    card(running, "running now"),
    card(`$${cost.toFixed(2)}`, "recorded cost"),
  );
  api.container.replaceChildren(grid);
}
