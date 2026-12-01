"""The web hub: one port for every session. Listing, starting from a
preset, proxying to a live session, replaying sessions and records,
the doctor checklist and extensions; and the auth, Host and path rules
on every route. Scripted engines, no LLM, no network beyond loopback."""

from __future__ import annotations

import http.client
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from hylo import AgentSpec, BehaviorRegistry, Runtime
from hylo.config import load_config
from hylo.control import ControlServer
from hylo.event_log import EventLog
from hylo.export import export_session
from hylo.web import SessionView, WebServer
from hylo.web.ext import ExtensionError, load_extension, load_extensions
from hylo.web.hub import (
    DaemonSessions,
    Doctor,
    Endpoint,
    Hub,
    HubError,
    HubServer,
    parse_doctor_rows,
    parse_session_url,
    preset_summary,
    resolve_inside,
)
from hylo.web.server import _SECURITY_HEADERS
from tests.unit.test_web import _req, session  # noqa: F401  (fixture)

PRESET = """\
# Idle agent
# A root that waits for a message.
#
# Second paragraph, not shown.

llms:
  default:
    provider: anthropic
root:
  role_prompt: idle
  engine: scripted-none
"""


class FakeSessions:
    """Stands in for ``DaemonSessions``: a "daemon" is a scripted
    runtime in this process with its own ``WebServer`` on loopback, so
    the hub's proxy talks real HTTP to a real session server."""

    def __init__(self) -> None:
        self.live: dict[str, tuple[Runtime, WebServer]] = {}
        self.configs: dict[str, dict] = {}

    def running(self):
        return {n: Endpoint(port=w.port, token=w.token) for n, (_rt, w) in self.live.items()}

    def start(self, name: str, config_path: Path) -> None:
        cfg = load_config(config_path)
        self.configs[name] = cfg.model_dump()
        reg = BehaviorRegistry()
        reg.register("idle", lambda *a, **kw: "idle")
        rt = Runtime(store_dir=Path(cfg.runtime.store_dir), session_id=name, engine_factory=reg.factory())
        agents = rt.session_dir / "agents"
        rt._spawn_listener = lambda rec: setattr(rec, "event_log", EventLog(agents / f"{rec.addr.id}.jsonl"))
        root = rt.root(AgentSpec(role_prompt="idle", label="root"))
        if cfg.initial_task:
            rt.send_external(to=root, body=cfg.initial_task)
        control = ControlServer(runtime=rt, socket_path=rt.session_dir / "unused.sock")
        view = SessionView.live_session(rt, control, name=name)
        self.live[name] = (rt, WebServer(lambda _at: view, port=0).start())

    def stop(self, name: str) -> bool:
        rt, web = self.live.pop(name)
        web.stop()
        rt._journal.flush()
        for rec in list(rt._records.values()):
            if getattr(rec, "event_log", None) is not None:
                rec.event_log.close()
        rt.shutdown()
        return True

    def close(self) -> None:
        for name in list(self.live):
            self.stop(name)


def _make_ext(root: Path, manifest: dict | None = None, *, hook: str | None = None) -> Path:
    static = root / "static"
    static.mkdir(parents=True, exist_ok=True)
    (static / "panel.js").write_text("export function mount(api) { api.container.textContent = 'hi'; }\n")
    (static / "theme.css").write_text(".brand { color: red; }\n")
    (static / "page.html").write_text("<script>alert(1)</script>")
    (root / "secret.txt").write_text("not served")
    data = {
        "id": "demo",
        "name": "Demo Bench",
        "theme": {"css": "theme.css", "variables": {"--green": "#7aa2f7"}},
        "panels": [
            {"id": "notes", "title": "notes", "where": "session", "module": "panel.js"},
            {"id": "home", "title": "home", "where": "home", "module": "panel.js"},
        ],
        "fields": [
            {"name": "effort", "label": "Effort", "type": "select", "options": ["low", "high"], "default": "low"},
            {"name": "depth", "label": "Depth", "type": "number"},
            {"name": "verbose", "label": "Verbose", "type": "checkbox"},
        ],
    }
    if hook is not None:
        (root / "hook.py").write_text(hook)
        data["hook"] = "hook.py"
    if manifest is not None:
        data = manifest
    (root / "manifest.json").write_text(json.dumps(data))
    return root


HOOK = """\
def build_config(config, fields, context):
    config["root"]["label"] = f"{fields['effort']}-{context['session']}"
    if fields.get("depth") is not None:
        config.setdefault("runtime", {})["max_depth"] = int(fields["depth"])
    config.setdefault("runtime", {})["store_dir"] = "/somewhere/else"
    return config
"""


@pytest.fixture
def hubenv(session, tmp_path):  # noqa: F811
    """A hub over the ``session`` fixture's store (which holds the
    journaled session ``s1``), with presets, records, a doctor command
    and one extension."""
    session["rt"]._journal.flush()
    store = session["dir"].parent.parent
    presets = tmp_path / "presets"
    presets.mkdir()
    (presets / "idle.yaml").write_text(PRESET)
    (presets / "notes.txt").write_text("not a preset")
    records = tmp_path / "records"
    records.mkdir()
    rep = export_session(session["dir"], records / "run1", store_dir=store, archive=True)
    assert Path(rep["archive"]).name == "run1.tar.gz"
    doctor_log = tmp_path / "doctor-argv.json"
    doctor = tmp_path / "doctor.py"
    doctor.write_text(
        "import json, sys\n"
        f"open({str(doctor_log)!r}, 'w').write(json.dumps({{'argv': sys.argv[1:], 'stdin': sys.stdin.read()}}))\n"
        "print(json.dumps([\n"
        "  {'name': 'engine', 'ok': True, 'detail': 'found', 'required': True},\n"
        "  {'name': 'extras', 'ok': False, 'detail': 'missing', 'required': False},\n"
        "]))\n"
    )
    backend = FakeSessions()
    ext = load_extension(_make_ext(tmp_path / "ext", hook=HOOK))
    hub = Hub(
        store_dir=store, presets_dir=presets, records_dir=records,
        doctor=[sys.executable, str(doctor), "--fixed"], extensions=[ext],
        sessions=backend, work_dir=tmp_path / "work",
    )
    web = HubServer(hub, port=0).start()
    yield {
        "web": web, "hub": hub, "backend": backend, "store": store, "presets": presets,
        "records": records, "doctor_log": doctor_log, "tmp": tmp_path, "session": session,
    }
    web.stop()
    backend.close()
    hub.close()


def _headers(server, path, *, token=True, method="GET"):
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    headers = {"Host": f"127.0.0.1:{server.port}"}
    if token:
        headers["X-Hylo-Token"] = server.token
    conn.request(method, path, headers=headers)
    res = conn.getresponse()
    res.read()
    conn.close()
    return res


def _record_id(web, path):
    return next(r["id"] for r in _req(web, "GET", "/hub/api/records")[1]["records"] if r["path"] == path)


def _start(web, **body):
    status, out = _req(web, "POST", "/hub/api/sessions", body={"preset": "idle.yaml", **body})
    assert status == 200, out
    return out["name"]


# ---------- auth and Host on every route ----------


GET_ROUTES = [
    "/hub/api/info", "/hub/api/sessions", "/hub/api/presets", "/hub/api/records", "/hub/api/doctor",
    "/s/s1/api/meta", "/s/s1/api/snapshot", "/s/s1/api/files/workspaces", "/s/s1/api/export",
]
POST_ROUTES = ["/hub/api/sessions", "/hub/api/sessions/stop", "/hub/api/doctor", "/s/s1/api/send"]


def test_pages_are_public_and_every_api_route_needs_the_token(hubenv):
    web = hubenv["web"]
    status, page = _req(web, "GET", "/", token=False)
    assert status == 200 and b"hub.js" in page
    assert _req(web, "GET", "/static/hub.js", token=False)[0] == 200
    assert _req(web, "GET", "/static/ext.js", token=False)[0] == 200
    # The session page is the same static file wherever it is mounted.
    status, page = _req(web, "GET", "/s/s1/", token=False)
    assert status == 200 and b"/static/app.js" in page
    rid = _record_id(web, "run1.tar.gz")
    live = _start(web)
    for route in GET_ROUTES + [f"/r/{rid}/api/meta", f"/s/{live}/api/meta", f"/s/{live}/api/snapshot"]:
        assert _req(web, "GET", route, token=False)[0] == 401, route
        assert _req(web, "GET", route, token="wrong")[0] == 401, route
        assert _req(web, "GET", route)[0] == 200, route
    for route in POST_ROUTES + [f"/r/{rid}/api/send", f"/s/{live}/api/send", f"/s/{live}/api/terminate"]:
        assert _req(web, "POST", route, token=False, body={})[0] == 401, route
        assert _req(web, "POST", route, token="wrong", body={})[0] == 401, route


def test_host_header_is_checked_on_every_route(hubenv):
    web = hubenv["web"]
    rid = _record_id(web, "run1.tar.gz")
    live = _start(web)
    gets = GET_ROUTES + ["/", "/static/hub.js", "/ext/demo/panel.js", "/s/s1/", f"/r/{rid}/api/meta", f"/s/{live}/api/meta"]
    for route in gets:
        assert _req(web, "GET", route, host="evil.example:80")[0] == 421, route
        assert _req(web, "GET", route, host="localhost.evil.example")[0] == 421, route
    for route in POST_ROUTES + [f"/s/{live}/api/send", f"/r/{rid}/api/send"]:
        assert _req(web, "POST", route, host="evil.example", body={})[0] == 421, route
    # A tunnel's local port differs: still this server.
    assert _req(web, "GET", "/hub/api/info", host="localhost:9000")[0] == 200
    assert _req(web, "GET", f"/s/{live}/api/meta", host="localhost:9000")[0] == 200


def test_responses_keep_the_security_headers(hubenv):
    web = hubenv["web"]
    live = _start(web)
    for route in ["/", "/hub/api/info", "/ext/demo/panel.js", "/s/s1/", f"/s/{live}/api/meta", "/s/s1/api/meta", "/s/s1"]:
        res = _headers(web, route)
        for key, value in _SECURITY_HEADERS.items():
            assert res.getheader(key) == value, (route, key)
    assert "script-src" not in _SECURITY_HEADERS["Content-Security-Policy"]  # scripts: 'self' only
    assert "default-src 'self'" in _SECURITY_HEADERS["Content-Security-Policy"]


def test_session_page_paths(hubenv):
    web = hubenv["web"]
    res = _headers(web, "/s/s1", token=False)
    assert res.status == 302 and res.getheader("Location") == "/s/s1/"
    assert _req(web, "GET", "/s/..%2f/api/meta")[0] == 404
    assert _req(web, "GET", "/s/s1/other", token=False)[0] == 404
    assert _req(web, "GET", "/nothing", token=False)[0] == 404
    assert _req(web, "GET", "/s/unknown/api/meta")[0] == 404
    # The session API is not at the root of a hub.
    assert _req(web, "GET", "/api/meta")[0] == 404
    # The page finds its API under the prefix it was served at.
    app = _req(web, "GET", "/static/app.js", token=False)[1]
    assert b"${BASE}/api/" in app and b'fetch(`/api/' not in app


# ---------- listing and replay ----------


def test_lists_a_finished_session_and_replays_it_read_only(hubenv):
    web, sess = hubenv["web"], hubenv["session"]
    status, out = _req(web, "GET", "/hub/api/sessions")
    [row] = out["sessions"]
    assert row["name"] == "s1" and row["state"] == "finished" and not row["live"]
    assert row["agents"] == 3 and row["started"] is not None and row["url"] == "/s/s1/"
    status, meta = _req(web, "GET", "/s/s1/api/meta")
    assert status == 200 and meta["live"] is False and meta["session"] == "s1"
    status, snap = _req(web, "GET", "/s/s1/api/snapshot")
    assert [c["label"] for c in snap["tree"]["children"]] == ["a", "b"]
    early = meta["started"] + 1e-6
    assert _req(web, "GET", f"/s/s1/api/snapshot?at={early}")[1]["tree"]["children"] == []
    for route, body in [
        ("/s/s1/api/send", {"addr": sess["a"].id, "body": "x"}),
        ("/s/s1/api/terminate", {"addr": sess["a"].id}),
        ("/s/s1/api/auto_mode", {"on": True}),
        ("/s/s1/api/permission", {"req_id": "r", "decision": "allow"}),
    ]:
        assert _req(web, "POST", route, body=body)[0] == 403, route
    assert sess["rt"].auto_mode is False


def test_a_store_entry_that_leaves_the_store_is_not_a_session(hubenv):
    web, store, tmp = hubenv["web"], hubenv["store"], hubenv["tmp"]
    outside = tmp / "outside-session"
    shutil.copytree(store / "sessions" / "s1", outside)
    os.symlink(outside, store / "sessions" / "linked")
    names = [r["name"] for r in _req(web, "GET", "/hub/api/sessions")[1]["sessions"]]
    assert names == ["s1"]
    assert _req(web, "GET", "/s/linked/api/meta")[0] == 404


# ---------- starting, proxying, stopping ----------


def test_start_a_preset_session_and_reach_it_through_the_hub(hubenv):
    web, backend = hubenv["web"], hubenv["backend"]
    status, out = _req(web, "GET", "/hub/api/presets")
    assert out["presets"] == [
        {"id": "idle.yaml", "title": "Idle agent", "description": "A root that waits for a message."}
    ]
    name = _start(web, task="say hello")
    assert name.startswith("hylo-")
    rows = {r["name"]: r for r in _req(web, "GET", "/hub/api/sessions")[1]["sessions"]}
    assert rows[name]["state"] == "running" and rows[name]["live"] and rows[name]["url"] == f"/s/{name}/"
    assert rows[name]["agents"] == 1 and rows["s1"]["state"] == "finished"
    assert [r["name"] for r in _req(web, "GET", "/hub/api/sessions")[1]["sessions"]][0] == name  # running first
    # The task became the session's initial task; the store is the hub's.
    cfg = backend.configs[name]
    assert cfg["mode"] == "one-shot" and cfg["initial_task"] == "say hello"
    assert Path(cfg["runtime"]["store_dir"]) == hubenv["store"]

    status, meta = _req(web, "GET", f"/s/{name}/api/meta")
    assert status == 200 and meta["live"] is True and meta["session"] == name
    status, snap = _req(web, "GET", f"/s/{name}/api/snapshot")
    root = snap["tree"]["addr"]
    status, sent = _req(web, "POST", f"/s/{name}/api/send", body={"addr": root, "body": "hi"})
    assert status == 200 and sent["ok"]
    status, events = _req(web, "GET", f"/s/{name}/api/events?addr={root}")
    texts = [e["text"] for e in events["events"] if e["kind"] == "user_input"]
    assert "say hello" in texts and "hi" in texts
    # Errors come through as the session gave them.
    assert _req(web, "POST", f"/s/{name}/api/send", body={"addr": root, "body": ""})[0] == 400
    assert _req(web, "POST", f"/s/{name}/api/send", body=b"not json")[0] == 400
    assert _req(web, "GET", f"/s/{name}/api/snapshot?at=notanumber")[0] == 400
    assert _req(web, "POST", f"/s/{name}/api/nope", body={})[0] == 404


def test_the_session_token_stays_behind_the_hub(hubenv):
    web, backend = hubenv["web"], hubenv["backend"]
    name = _start(web)
    _rt, daemon = backend.live[name]
    assert daemon.token != web.token and len(web.token) >= len(daemon.token)
    # The daemon's token opens nothing on the hub...
    assert _req(web, "GET", f"/s/{name}/api/meta", token=daemon.token)[0] == 401
    assert _req(web, "POST", f"/s/{name}/api/send", token=daemon.token, body={})[0] == 401
    # ...and no hub response carries it.
    for route in ["/hub/api/sessions", "/hub/api/info", f"/s/{name}/api/meta", f"/s/{name}/api/snapshot"]:
        raw = json.dumps(_req(web, "GET", route)[1])
        assert daemon.token not in raw, route
    # The hub's token opens nothing on the daemon directly.
    assert _req(daemon, "GET", "/api/meta", token=web.token)[0] == 401


def test_stop_a_running_session(hubenv):
    web, backend = hubenv["web"], hubenv["backend"]
    name = _start(web)
    assert _req(web, "POST", "/hub/api/sessions/stop", body={"name": "s1"})[0] == 400  # not running
    assert _req(web, "POST", "/hub/api/sessions/stop", body={"name": "../x"})[0] == 400
    assert _req(web, "POST", "/hub/api/sessions/stop", body={})[0] == 400
    status, out = _req(web, "POST", "/hub/api/sessions/stop", body={"name": name})
    assert status == 200 and out["ok"] and name not in backend.live
    rows = {r["name"]: r for r in _req(web, "GET", "/hub/api/sessions")[1]["sessions"]}
    assert rows[name]["state"] == "finished" and rows[name]["url"] == f"/s/{name}/"
    # What it left is a read-only replay.
    status, meta = _req(web, "GET", f"/s/{name}/api/meta")
    assert status == 200 and meta["live"] is False
    assert _req(web, "POST", f"/s/{name}/api/send", body={"addr": "x", "body": "y"})[0] == 403


def test_a_session_that_went_away_is_a_bad_gateway(hubenv):
    web, backend = hubenv["web"], hubenv["backend"]
    name = _start(web)
    _rt, daemon = backend.live[name]
    backend.running = lambda: {name: Endpoint(port=daemon.port, token="stale")}
    assert _req(web, "GET", f"/s/{name}/api/meta")[0] == 502  # not 401: the browser's token was right
    daemon.stop()
    backend.running = lambda: {name: Endpoint(port=daemon.port, token=daemon.token)}
    assert _req(web, "GET", f"/s/{name}/api/meta")[0] == 502
    del backend.running
    daemon._thread = None  # already stopped; let the fixture close the rest
    daemon._serving = False
    daemon.stop = lambda: None


# ---------- presets: only files inside the directory ----------


def test_presets_cannot_leave_their_directory(hubenv):
    web, presets, tmp, backend = hubenv["web"], hubenv["presets"], hubenv["tmp"], hubenv["backend"]
    outside = tmp / "outside.yaml"
    outside.write_text(PRESET)
    os.symlink(outside, presets / "link.yaml")
    (tmp / "elsewhere").mkdir()
    (tmp / "elsewhere" / "deep.yaml").write_text(PRESET)
    os.symlink(tmp / "elsewhere", presets / "linkdir")
    (presets / "sub").mkdir()
    (presets / "sub" / "inner.yaml").write_text(PRESET)
    ids = [p["id"] for p in _req(web, "GET", "/hub/api/presets")[1]["presets"]]
    assert ids == ["idle.yaml", "sub/inner.yaml"]
    bad = [
        "../outside.yaml", str(outside), "link.yaml", "linkdir/deep.yaml", "sub/../../outside.yaml",
        "./idle.yaml", "sub//inner.yaml", "idle.yaml\x00", "..\\outside.yaml", "notes.txt", "missing.yaml",
        "", None, 7, ["idle.yaml"], {"path": "idle.yaml"},
    ]
    for preset in bad:
        status, out = _req(web, "POST", "/hub/api/sessions", body={"preset": preset})
        assert status == 400, preset
    assert backend.live == {}
    assert _req(web, "POST", "/hub/api/sessions", body={"preset": "sub/inner.yaml"})[0] == 200


def test_resolve_inside(tmp_path):
    root = tmp_path / "root"
    (root / "a").mkdir(parents=True)
    (root / "a" / "f").write_text("x")
    assert resolve_inside(root, "a/f") == (root / "a" / "f").resolve()
    for rel in ["..", "a/..", "/etc/passwd", "a/../../x", "", ".", "a/./f"]:
        with pytest.raises(HubError):
            resolve_inside(root, rel)


def test_a_bad_preset_or_task_is_refused(hubenv):
    web, presets = hubenv["web"], hubenv["presets"]
    (presets / "broken.yaml").write_text("root: {role_prompt: x}\nnonsense: 1\n")
    (presets / "list.yaml").write_text("- a\n- b\n")
    status, out = _req(web, "POST", "/hub/api/sessions", body={"preset": "broken.yaml"})
    assert status == 400 and "config invalid" in out["error"]
    assert _req(web, "POST", "/hub/api/sessions", body={"preset": "list.yaml"})[0] == 400
    assert _req(web, "POST", "/hub/api/sessions", body={"preset": "idle.yaml", "task": {"x": 1}})[0] == 400
    assert hubenv["backend"].live == {}


def test_preset_summary(tmp_path):
    path = tmp_path / "p.yaml"
    path.write_text("\n# Title here\n#\n# First line\n# of the description.\n#\n# Later.\nroot: {}\n# not this\n")
    assert preset_summary(path) == ("Title here", "First line of the description.")
    path.write_text("root: {}\n")
    assert preset_summary(path) == ("p", "")


def test_no_presets_directory(session, tmp_path):  # noqa: F811
    hub = Hub(store_dir=tmp_path, sessions=FakeSessions(), work_dir=tmp_path / "w")
    web = HubServer(hub, port=0).start()
    try:
        info = _req(web, "GET", "/hub/api/info")[1]
        assert info["name"] == "hylo" and not info["presets"] and not info["records"] and not info["doctor"]
        assert _req(web, "GET", "/hub/api/presets")[1]["presets"] == []
        assert _req(web, "GET", "/hub/api/records")[1]["records"] == []
        assert _req(web, "POST", "/hub/api/sessions", body={"preset": "idle.yaml"})[0] == 400
        # No doctor configured: nothing to show.
        assert _req(web, "GET", "/hub/api/doctor")[1] == {"ok": True, "configured": False, "rows": []}
    finally:
        web.stop()


# ---------- records ----------


def test_records_replay_read_only(hubenv):
    web, sess = hubenv["web"], hubenv["session"]
    records = _req(web, "GET", "/hub/api/records")[1]["records"]
    assert {(r["path"], r["kind"]) for r in records} == {("run1", "folder"), ("run1.tar.gz", "archive")}
    for path in ("run1", "run1.tar.gz"):
        rid = _record_id(web, path)
        status, meta = _req(web, "GET", f"/r/{rid}/api/meta")
        assert status == 200 and meta["live"] is False, path
        status, snap = _req(web, "GET", f"/r/{rid}/api/snapshot")
        assert [c["label"] for c in snap["tree"]["children"]] == ["a", "b"]
        assert _req(web, "GET", f"/r/{rid}/api/events?addr={sess['a'].id}")[1]["events"]
        for route in ("send", "terminate", "auto_mode", "permission"):
            assert _req(web, "POST", f"/r/{rid}/api/{route}", body={"addr": "x", "body": "y"})[0] == 403
        assert _req(web, "GET", f"/r/{rid}/", token=False)[0] == 200
    # The archive was unpacked inside the hub's working folder, nowhere else.
    assert (hubenv["tmp"] / "work" / "records" / _record_id(web, "run1.tar.gz")).is_dir()


def test_records_cannot_leave_their_directory(hubenv):
    web, records, tmp = hubenv["web"], hubenv["records"], hubenv["tmp"]
    outside = tmp / "outside-record"
    shutil.copytree(records / "run1", outside)
    os.symlink(outside, records / "linked")
    shutil.copy(records / "run1.tar.gz", tmp / "outside.tar.gz")
    os.symlink(tmp / "outside.tar.gz", records / "linked.tar.gz")
    paths = {r["path"] for r in _req(web, "GET", "/hub/api/records")[1]["records"]}
    assert paths == {"run1", "run1.tar.gz"}
    for bad in ["..", "%2e%2e", "run1", "..%2frun1", "0" * 15, "0" * 16, "g" * 16, "0" * 17]:
        assert _req(web, "GET", f"/r/{bad}/api/meta")[0] == 404, bad
    # A record id is not a path: the listing is the only way to one.
    assert _req(web, "GET", "/hub/api/records?path=/etc")[1]["records"][0]["path"] in paths


def test_a_record_folder_with_a_link_out_is_refused(hubenv):
    web, records, tmp = hubenv["web"], hubenv["records"], hubenv["tmp"]
    secret = tmp / "secret.txt"
    secret.write_text("private")
    shutil.copytree(records / "run1", records / "sneaky")
    os.symlink(secret, records / "sneaky" / "agents" / "stolen.jsonl")
    rid = _record_id(web, "sneaky")
    status, out = _req(web, "GET", f"/r/{rid}/api/meta")
    assert status == 400 and "link" in out["error"]


def test_a_record_cannot_show_files_outside_itself(hubenv):
    """A journal names each sandbox by absolute path. A record that
    names a real folder on this machine must not get a file view of it."""
    web, records, store, sess = hubenv["web"], hubenv["records"], hubenv["store"], hubenv["session"]
    box = sess["rt"].sandbox_of(sess["root"])
    box.mkdir(parents=True, exist_ok=True)
    (box / "private.txt").write_text("mine")
    # The stored session (the user's own) does see its sandbox.
    ws = _req(web, "GET", "/s/s1/api/files/workspaces")[1]["workspaces"]
    assert ws and ws[0]["exists"]
    # A raw copy of the session folder as a record: its journal still
    # points at that sandbox.
    shutil.copytree(store / "sessions" / "s1", records / "raw", ignore=shutil.ignore_patterns("*.sock"))
    rid = _record_id(web, "raw")
    status, out = _req(web, "GET", f"/r/{rid}/api/files/workspaces")
    assert status == 200 and all(not w["exists"] for w in out["workspaces"])
    for w in out["workspaces"]:
        assert str(box) not in w["path"]
        assert _req(web, "GET", f"/r/{rid}/api/files/list?addr={w['id']}")[0] == 400
        assert _req(web, "GET", f"/r/{rid}/api/files/read?addr={w['id']}&path=private.txt")[0] == 400


def test_an_archive_that_is_not_an_export_is_refused(hubenv):
    import tarfile

    web, records, tmp = hubenv["web"], hubenv["records"], hubenv["tmp"]
    (records / "junk.tar.gz").write_bytes(b"not a tarball")
    (tmp / "payload.py").write_text("raise SystemExit('imported')\n")
    with tarfile.open(records / "code.tar.gz", "w:gz") as tar:
        tar.add(tmp / "payload.py", arcname="payload.py")
        tar.add(tmp / "payload.py", arcname="manifest.json")
    for name in ("junk.tar.gz", "code.tar.gz"):
        rid = _record_id(web, name)
        assert _req(web, "GET", f"/r/{rid}/api/meta")[0] == 400, name
    assert "payload" not in sys.modules


def test_an_oversized_archive_is_refused(hubenv, monkeypatch):
    import hylo.web.hub as hubmod

    monkeypatch.setattr(hubmod, "MAX_RECORD_BYTES", 10)
    rid = _record_id(hubenv["web"], "run1.tar.gz")
    status, out = _req(hubenv["web"], "GET", f"/r/{rid}/api/meta")
    assert status == 400 and "too large" in out["error"]


# ---------- doctor ----------


def test_doctor_rows_and_checklist(hubenv):
    web = hubenv["web"]
    status, out = _req(web, "GET", "/hub/api/doctor")
    assert status == 200 and out["configured"] and out["ok"] is True  # the failing row is optional
    assert out["rows"] == [
        {"name": "engine", "ok": True, "detail": "found", "required": True},
        {"name": "extras", "ok": False, "detail": "missing", "required": False},
    ]


def test_doctor_command_takes_nothing_from_the_request(hubenv):
    web, log = hubenv["web"], hubenv["doctor_log"]
    fixed = {"argv": ["--fixed"], "stdin": ""}
    _req(web, "GET", "/hub/api/doctor")
    assert json.loads(log.read_text()) == fixed
    attempts = [
        ("GET", "/hub/api/doctor?argv=--evil&cmd=rm&command=id&refresh=1", None),
        ("POST", "/hub/api/doctor?argv=--evil", {"argv": ["--evil"], "command": "id", "cmd": ["sh", "-c", "id"], "env": {"X": "1"}, "cwd": "/"}),
        ("POST", "/hub/api/doctor", {"doctor": "touch /tmp/x", "args": ["; id"]}),
    ]
    for method, route, body in attempts:
        log.unlink(missing_ok=True)
        status, out = _req(web, method, route, body=body)
        assert status == 200 and [r["name"] for r in out["rows"]] == ["engine", "extras"]
        if method == "POST":  # a POST runs it again; a GET inside the cache window does not
            assert json.loads(log.read_text()) == fixed
        else:
            assert not log.exists()
    assert hubenv["hub"].doctor._argv[1:] == (str(hubenv["tmp"] / "doctor.py"), "--fixed")
    # No route sets or replaces the command.
    for route in ("/hub/api/doctor/argv", "/hub/api/doctor/set", "/hub/api/config"):
        assert _req(web, "POST", route, body={"argv": ["id"]})[0] == 404


def test_doctor_failures_are_reported(tmp_path):
    missing = Doctor([str(tmp_path / "no-such-command")]).result()
    assert missing["ok"] is False and "could not be run" in missing["error"]
    slow = Doctor([sys.executable, "-c", "import time; time.sleep(5)"], timeout_s=0.2).result()
    assert slow["ok"] is False and "did not finish" in slow["error"]
    garbage = Doctor([sys.executable, "-c", "print('hello')"]).result()
    assert garbage["ok"] is False and "JSON" in garbage["error"]
    failing = Doctor([sys.executable, "-c", "print('[{\"name\": \"x\", \"ok\": false}]')"]).result()
    assert failing["ok"] is False and failing["rows"][0]["required"] is True
    with pytest.raises(ValueError):
        Doctor([])


def test_parse_doctor_rows():
    lines = '{"name": "a", "ok": true}\n{"name": "b", "ok": "yes", "detail": 3, "required": false}\n'
    assert parse_doctor_rows(lines) == [
        {"name": "a", "ok": True, "detail": "", "required": True},
        {"name": "b", "ok": False, "detail": "3", "required": False},  # only a literal true is ok
    ]
    assert parse_doctor_rows("") == []
    with pytest.raises(ValueError):
        parse_doctor_rows('[{"ok": true}]')
    with pytest.raises(ValueError):
        parse_doctor_rows('"text"')


# ---------- extensions ----------


def test_extension_is_described_and_its_files_served(hubenv):
    web = hubenv["web"]
    info = _req(web, "GET", "/hub/api/info")[1]
    assert info["name"] == "Demo Bench"
    [ext] = info["extensions"]
    assert ext["id"] == "demo" and ext["theme"] == {"css": "/ext/demo/theme.css", "variables": {"--green": "#7aa2f7"}}
    assert {(p["where"], p["module"]) for p in ext["panels"]} == {("session", "/ext/demo/panel.js"), ("home", "/ext/demo/panel.js")}
    assert [f["name"] for f in ext["fields"]] == ["effort", "depth", "verbose"]
    assert "hook" not in ext and str(hubenv["tmp"]) not in json.dumps(info)  # no local paths
    res = _headers(web, "/ext/demo/panel.js", token=False)
    assert res.status == 200 and res.getheader("Content-Type") == "text/javascript; charset=utf-8"
    assert res.getheader("X-Content-Type-Options") == "nosniff"
    assert _headers(web, "/ext/demo/theme.css", token=False).getheader("Content-Type") == "text/css; charset=utf-8"


def test_extension_static_serves_only_allowed_types_inside_static(hubenv):
    web, tmp = hubenv["web"], hubenv["tmp"]
    static = tmp / "ext" / "static"
    os.symlink(tmp / "ext" / "hook.py", static / "hook.js")       # leaves static/
    os.symlink(tmp / "ext" / "secret.txt", static / "leak.txt")
    (static / "data.bin").write_bytes(b"\x00\x01")
    (static / "noext").write_text("x")
    bad = [
        "/ext/demo/page.html",            # not an allowed type
        "/ext/demo/data.bin", "/ext/demo/noext",
        "/ext/demo/../hook.py", "/ext/demo/%2e%2e/hook.py", "/ext/demo/..%2fsecret.txt",
        "/ext/demo/../secret.txt", "/ext/demo/../manifest.json", "/ext/demo//etc/passwd",
        "/ext/demo/hook.js", "/ext/demo/leak.txt",
        "/ext/demo/", "/ext/demo", "/ext/other/panel.js", "/ext/../static/app.js", "/ext/",
    ]
    for route in bad:
        assert _req(web, "GET", route, token=False)[0] == 404, route
        assert _req(web, "GET", route)[0] == 404, route


def test_fields_reach_the_hook_and_the_hub_keeps_its_store(hubenv):
    web, backend = hubenv["web"], hubenv["backend"]
    name = _start(web, fields={"demo": {"effort": "high", "depth": 1, "verbose": True}})
    cfg = backend.configs[name]
    assert cfg["root"]["label"] == f"high-{name}" and cfg["runtime"]["max_depth"] == 1
    # The hook asked for another store; sessions stay where the hub lists them.
    assert Path(cfg["runtime"]["store_dir"]) == hubenv["store"]
    # Defaults apply when a field is left out.
    assert backend.configs[_start(web)]["root"]["label"].startswith("low-")
    for fields in [
        {"demo": {"effort": "extreme"}},          # not an option
        {"demo": {"depth": "1; rm"}},             # not a number
        {"demo": {"depth": True}},
        {"demo": {"verbose": "yes"}},
        {"demo": {"unknown": 1}},
        {"demo": ["effort"]},
        {"other": {"effort": "low"}},             # no such extension
        ["demo"],
    ]:
        status, out = _req(web, "POST", "/hub/api/sessions", body={"preset": "idle.yaml", "fields": fields})
        assert status == 400, fields


def test_a_hook_that_fails_refuses_the_start(session, tmp_path):  # noqa: F811
    presets = tmp_path / "presets"
    presets.mkdir()
    (presets / "idle.yaml").write_text(PRESET)
    backend = FakeSessions()
    for i, (body, message) in enumerate([
        ("def build_config(config, fields, context):\n    raise RuntimeError('no licence')\n", "no licence"),
        ("def build_config(config, fields, context):\n    return 'nope'\n", "config mapping"),
        ("def build_config(config, fields, context):\n    config['surprise'] = 1\n    return config\n", "config invalid"),
    ]):
        ext = load_extension(_make_ext(tmp_path / f"ext{i}", {"id": f"e{i}", "hook": "hook.py"}, hook=body))
        hub = Hub(store_dir=tmp_path, presets_dir=presets, extensions=[ext], sessions=backend, work_dir=tmp_path / f"w{i}")
        with pytest.raises(HubError, match=message):
            hub.start_session("idle.yaml")
    assert backend.live == {}


def test_manifest_validation(tmp_path):
    def load(i, manifest, **kw):
        return load_extension(_make_ext(tmp_path / f"x{i}", manifest, **kw))

    ok = load(0, {"id": "plain"})
    assert ok.public() == {
        "id": "plain", "name": None, "base": "/ext/plain/",
        "theme": {"css": None, "variables": {}}, "panels": [], "fields": [],
    }
    (tmp_path / "outside.js").write_text("export function mount() {}")
    bad = [
        {},                                                        # no id
        {"id": "Bad Id"}, {"id": "../x"}, {"id": 7},
        {"id": "a", "surprise": 1},                                # unknown key
        {"id": "a", "name": ""},
        {"id": "a", "theme": {"css": "../hook.py"}},
        {"id": "a", "theme": {"css": "panel.js"}},                 # not a stylesheet
        {"id": "a", "theme": {"css": "missing.css"}},
        {"id": "a", "theme": {"variables": {"green": "#fff"}}},
        {"id": "a", "theme": {"variables": {"--x": "url(https://evil.example/x)"}}},
        {"id": "a", "theme": {"variables": {"--x": "red; background: blue"}}},
        {"id": "a", "theme": {"variables": {"--x": "red} body {display:none"}}},
        {"id": "a", "theme": {"extra": 1}},
        {"id": "a", "panels": {"id": "p"}},
        {"id": "a", "panels": [{"id": "p", "title": "p", "module": "../hook.py"}]},
        {"id": "a", "panels": [{"id": "p", "title": "p", "module": "/etc/passwd"}]},
        {"id": "a", "panels": [{"id": "p", "title": "p", "module": "https://evil.example/x.js"}]},
        {"id": "a", "panels": [{"id": "p", "title": "p", "module": "theme.css"}]},
        {"id": "a", "panels": [{"id": "p", "title": "p", "module": "linked.js"}]},   # symlink out
        {"id": "a", "panels": [{"id": "p", "title": "p", "module": "panel.js", "where": "sidebar"}]},
        {"id": "a", "panels": [{"id": "p", "module": "panel.js"}, {"id": "p", "module": "panel.js"}]},
        {"id": "a", "panels": [{"id": "p", "module": "panel.js", "onload": "x"}]},
        {"id": "a", "fields": [{"name": "bad name"}]},
        {"id": "a", "fields": [{"name": "f", "type": "password"}]},
        {"id": "a", "fields": [{"name": "f", "type": "select"}]},
        {"id": "a", "fields": [{"name": "f", "type": "text", "options": ["a"]}]},
        {"id": "a", "fields": [{"name": "f", "type": "select", "options": ["a"], "default": "b"}]},
        {"id": "a", "fields": [{"name": "f", "type": "number", "default": "3"}]},
        {"id": "a", "fields": [{"name": "f"}, {"name": "f"}]},
        {"id": "a", "hook": "../hook.py"}, {"id": "a", "hook": "static/panel.js"}, {"id": "a", "hook": "missing.py"},
        {"id": "a", "hook": "/etc/passwd"}, {"id": "a", "hook": 3},
    ]
    for i, manifest in enumerate(bad, start=1):
        root = tmp_path / f"x{i}"
        (root / "static").mkdir(parents=True)
        os.symlink(tmp_path / "outside.js", root / "static" / "linked.js")
        with pytest.raises(ExtensionError):
            load(i, manifest)
    # A hook must define build_config, and import cleanly.
    with pytest.raises(ExtensionError, match="build_config"):
        load(900, {"id": "a", "hook": "hook.py"}, hook="x = 1\n")
    with pytest.raises(ExtensionError, match="failed to import"):
        load(901, {"id": "a", "hook": "hook.py"}, hook="raise RuntimeError('boom')\n")
    with pytest.raises(ExtensionError):
        load_extension(tmp_path / "nowhere")
    (tmp_path / "x902").mkdir()
    (tmp_path / "x902" / "manifest.json").write_text("{not json")
    with pytest.raises(ExtensionError, match="JSON"):
        load_extension(tmp_path / "x902")
    with pytest.raises(ExtensionError, match="share the id"):
        load_extensions([tmp_path / "x0", tmp_path / "x0"])


def test_no_request_loads_an_extension(hubenv):
    """Extensions come from the operator at start. Nothing a request
    carries adds one or names a hook."""
    web, hub, tmp = hubenv["web"], hubenv["hub"], hubenv["tmp"]
    evil = _make_ext(tmp / "evil", {"id": "evil", "hook": "hook.py"}, hook="raise SystemExit('loaded')\n")
    before = [e.id for e in hub.extensions]
    body = {"preset": "idle.yaml", "ext": [str(evil)], "extensions": [str(evil)], "hook": str(evil / "hook.py")}
    assert _req(web, "POST", "/hub/api/sessions", body=body)[0] == 200
    for route in ("/hub/api/ext", "/hub/api/extensions", "/hub/api/info"):
        assert _req(web, "POST", f"{route}?ext={evil}", body={"ext": str(evil), "dir": str(evil)})[0] == 404
    assert [e.id for e in hub.extensions] == before
    assert _req(web, "GET", "/ext/evil/panel.js", token=False)[0] == 404
    assert "hylo_web_ext_evil" not in sys.modules


def test_the_example_extension_is_valid():
    root = Path(__file__).resolve().parents[2] / "examples" / "web-extension"
    ext = load_extension(root)
    assert ext.id == "example" and ext.hook is not None
    assert {p["where"] for p in ext.panels} == {"home", "session"}
    for panel in ext.panels:
        assert ext.static_file(panel["module"]) is not None
    out = ext.hook({"root": {"role_prompt": "r"}}, ext.clean_fields({"notes": "be brief"}), {})
    assert out["root"]["role_prompt"] == "r\n\nbe brief" and out["runtime"]["max_depth"] == 2


# ---------- finding session daemons ----------


def test_session_url_must_be_loopback():
    assert parse_session_url("http://127.0.0.1:8765/?token=abc\n") == Endpoint(port=8765, token="abc")
    assert parse_session_url("http://localhost:9/?token=t") == Endpoint(port=9, token="t")
    assert parse_session_url("http://[::1]:9/?token=t") == Endpoint(port=9, token="t")
    for bad in [
        "http://evil.example:80/?token=t", "http://10.0.0.5:8765/?token=t", "https://127.0.0.1:1/?token=t",
        "http://127.0.0.1/?token=t", "http://127.0.0.1:1/", "http://127.0.0.1:x/?token=t", "", "file:///etc/passwd",
        "http://127.0.0.1@evil.example:80/?token=t",
    ]:
        assert parse_session_url(bad) is None, bad


def test_daemon_sessions_reads_pid_and_url_files(session, tmp_path, monkeypatch):  # noqa: F811
    """A running daemon is a live PID file plus an owner-only URL file;
    the hub proxies to what that file names, if it is loopback."""
    import hylo.daemon as daemon
    from hylo.web import launch

    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(daemon, "session_dir", lambda: state)
    monkeypatch.setattr(launch, "session_dir", lambda: state)
    web = WebServer(lambda _at: session["view"], port=0).start()
    try:
        me = str(os.getpid())
        (state / "hylo-aaa111.pid").write_text(me)
        launch._write_url("hylo-aaa111", web.url)
        (state / "hylo-bbb222.pid").write_text(me)              # tmux-only: no URL file
        (state / "hylo-ccc333.pid").write_text(me)
        launch._write_url("hylo-ccc333", "http://evil.example:80/?token=t")
        (state / "hylo-ddd444.pid").write_text("999999999")     # stale
        launch._write_url("hylo-ddd444", web.url)
        (state / "other.pid").write_text(me)
        backend = DaemonSessions()
        assert backend.running() == {
            "hylo-aaa111": Endpoint(port=web.port, token=web.token),
            "hylo-bbb222": None,
            "hylo-ccc333": None,
        }
        hub = Hub(store_dir=tmp_path / "empty", sessions=backend, work_dir=tmp_path / "w")
        front = HubServer(hub, port=0).start()
        try:
            rows = {r["name"]: r for r in _req(front, "GET", "/hub/api/sessions")[1]["sessions"]}
            assert rows["hylo-aaa111"]["live"] and rows["hylo-aaa111"]["agents"] == 3
            assert not rows["hylo-bbb222"]["live"] and rows["hylo-bbb222"]["url"] is None
            status, meta = _req(front, "GET", "/s/hylo-aaa111/api/meta")
            assert status == 200 and meta["session"] == "s1" and meta["live"] is True
            assert _req(front, "GET", "/s/hylo-ccc333/api/meta")[0] == 404
            assert _req(front, "GET", "/s/hylo-ddd444/api/meta")[0] == 404
        finally:
            front.stop()
            hub.close()
    finally:
        web.stop()


# ---------- command line ----------


def test_cli_parses_hub_flags(monkeypatch, tmp_path):
    from hylo import cli
    from hylo.web import launch

    seen = {}
    monkeypatch.setattr(launch, "cmd_web_hub", lambda **kw: seen.update(kw) or 0)
    argv = [
        "web", "--hub", "--store", str(tmp_path), "--presets", "p", "--records", "r",
        "--ext", "one", "--ext", "two", "--doctor", "check --json", "--port", "9999", "--no-browser",
    ]
    assert cli.main(argv) == 0
    assert seen == {
        "store_dir": tmp_path, "presets_dir": Path("p"), "records_dir": Path("r"),
        "ext_dirs": [Path("one"), Path("two")], "doctor": "check --json",
        "port": 9999, "host": "127.0.0.1", "open_browser": False,
    }
    with pytest.raises(SystemExit):
        cli.main(["web", "--presets", "p", "x.yaml"])     # hub flags need --hub
    with pytest.raises(SystemExit):
        cli.main(["web", "--hub", "x.yaml"])              # a hub takes no config


def test_hub_refuses_a_bad_extension_or_directory(tmp_path, capsys):
    from hylo.web import launch

    assert launch.cmd_web_hub(store_dir=tmp_path, presets_dir=tmp_path / "missing", open_browser=False) == 2
    assert launch.cmd_web_hub(store_dir=tmp_path, ext_dirs=[tmp_path / "missing"], open_browser=False) == 2
    assert launch.cmd_web_hub(store_dir=tmp_path, doctor="   ", open_browser=False) == 2


def test_a_named_session_must_be_free_and_well_formed(session, tmp_path, monkeypatch):  # noqa: F811
    import hylo.daemon as daemon
    from hylo.web import launch

    monkeypatch.setattr(daemon, "session_dir", lambda: tmp_path)
    monkeypatch.setattr(launch, "session_dir", lambda: tmp_path)
    monkeypatch.setattr(launch, "pid_path_for", lambda n: tmp_path / f"{n}.pid")
    config = tmp_path / "c.yaml"
    config.write_text(PRESET)
    (tmp_path / "hylo-taken1.pid").write_text("1")
    monkeypatch.setattr(launch, "_serve_live", lambda *a, **kw: pytest.fail("must not start"))
    for name in ["../x", "other-abc", "hylo-", "hylo-a/b", "hylo-taken1"]:
        assert launch.cmd_web(config, open_browser=False, name=name) == 2, name
