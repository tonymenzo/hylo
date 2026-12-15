"""The trace view: an optional viewer over a session, served from an
installed package under the UI's own rules. A stand-in package takes the
place of tooltrace here, so what is checked is hylo's side: when the tab
exists, what is served, what the builder is handed, and what is kept."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from hylo.web import ReplayCache, WebServer, trace
from tests.unit.test_web import _req, server, session  # noqa: F401  (fixtures)
from tests.unit.test_web_hub import _headers, _record_id, hubenv  # noqa: F401  (fixtures)

STATIC = Path(__file__).resolve().parents[2] / "src" / "hylo" / "web" / "static"

FAKE_VIEWER = """\
from pathlib import Path
HERE = Path(__file__).resolve().parent
def assets():
    return {"dir": HERE, "css": HERE / "viewer.css", "js": HERE / "viewer.js",
            "files": FILES, "global": "TooltraceViewer", "root_class": "tooltrace"}
FILES = ["viewer.css", "viewer.js"]
"""

FAKE_SESSION = """\
import json
from pathlib import Path
CALLS = []
def viewer_data(session, **options):
    CALLS.append({"session": str(session), **{k: (str(v) if isinstance(v, Path) else v) for k, v in options.items()}})
    lines = (Path(session) / "journal.jsonl").read_text().splitlines()
    sandbox = options.get("sandbox")
    rows = sorted(p.name for p in Path(sandbox).iterdir()) if options.get("files") and sandbox and Path(sandbox).is_dir() else []
    return {"meta": {"session": Path(session).name, "live": bool(options.get("live"))},
            "nodes": [{"id": f"n{i}", "kind": "agent"} for i, _ in enumerate(lines)],
            "edges": [], "files": {"dirs": [""], "rows": [[0, n] for n in rows]}}
"""


@pytest.fixture
def fake_tooltrace(tmp_path, monkeypatch):
    """A package named tooltrace with the three things hylo uses."""
    pkg = tmp_path / "site" / "tooltrace"
    (pkg / "viewer").mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "viewer" / "__init__.py").write_text(FAKE_VIEWER)
    (pkg / "viewer" / "viewer.css").write_text(".tooltrace { color: red; }\n")
    (pkg / "viewer" / "viewer.js").write_text("window.TooltraceViewer = { mount() {} };\n")
    (pkg / "viewer" / "notes.txt").write_text("not served")
    (pkg / "session.py").write_text(FAKE_SESSION)
    monkeypatch.syspath_prepend(str(tmp_path / "site"))
    for name in [m for m in sys.modules if m == "tooltrace" or m.startswith("tooltrace.")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setattr(trace, "_available", None)
    monkeypatch.setattr(trace, "_caches", type(trace._caches)())
    yield pkg
    for name in [m for m in sys.modules if m == "tooltrace" or m.startswith("tooltrace.")]:
        sys.modules.pop(name, None)


@pytest.fixture
def no_tooltrace(monkeypatch):
    monkeypatch.setattr(trace, "_available", False)


def _calls():
    assert trace.available()
    return sys.modules["tooltrace.session"].CALLS


# ---------- without it ----------


def test_without_tooltrace_nothing_changes(server, no_tooltrace):  # noqa: F811
    """No tab (meta names no viewer), no files, and the data route says why."""
    status, meta = _req(server, "GET", "/api/meta")
    assert status == 200 and meta["trace"] is None
    assert _req(server, "GET", "/static/trace/viewer.js", token=False)[0] == 404
    assert _req(server, "GET", "/static/trace/viewer.css", token=False)[0] == 404
    status, out = _req(server, "GET", "/api/trace")
    assert status == 400 and "tooltrace" in out["error"]
    assert _req(server, "GET", "/static/app.js", token=False)[0] == 200


def test_a_broken_install_is_the_same_as_none(tmp_path, monkeypatch):
    pkg = tmp_path / "site" / "tooltrace"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "viewer.py").write_text("raise RuntimeError('half installed')\n")
    monkeypatch.syspath_prepend(str(tmp_path / "site"))
    for name in [m for m in sys.modules if m == "tooltrace" or m.startswith("tooltrace.")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setattr(trace, "_available", None)
    assert trace.available() is False and trace.info() is None and trace.asset("viewer.js") is None
    for name in [m for m in sys.modules if m == "tooltrace" or m.startswith("tooltrace.")]:
        sys.modules.pop(name, None)


# ---------- the viewer's files ----------


def test_the_viewer_is_served_from_the_package_under_the_pages_rules(server, fake_tooltrace):  # noqa: F811
    status, meta = _req(server, "GET", "/api/meta")
    assert meta["trace"] == {"css": ["/static/trace/viewer.css"], "js": ["/static/trace/viewer.js"],
                             "global": "TooltraceViewer"}
    for name, ctype in [("viewer.js", "text/javascript; charset=utf-8"), ("viewer.css", "text/css; charset=utf-8")]:
        res = _headers(server, f"/static/trace/{name}", token=False)
        assert res.status == 200 and res.getheader("Content-Type") == ctype
        assert res.getheader("X-Content-Type-Options") == "nosniff"
        assert "default-src 'self'" in res.getheader("Content-Security-Policy")
    assert _req(server, "GET", "/static/trace/viewer.js", token=False)[1] == b"window.TooltraceViewer = { mount() {} };\n"
    # the Host check holds for them as for every route
    assert _req(server, "GET", "/static/trace/viewer.js", token=False, host="evil.example")[0] == 421


def test_only_the_files_the_package_lists_are_served(server, fake_tooltrace, tmp_path):  # noqa: F811
    for name in ("notes.txt", "__init__.py", "../session.py", "..%2Fsession.py", "viewer.js/", "", "viewer.js%00"):
        assert _req(server, "GET", f"/static/trace/{name}", token=False)[0] == 404, name
    # a package that lists something else: only stylesheets and scripts, only its own directory
    viewer = sys.modules["tooltrace.viewer"]
    outside = tmp_path / "outside.js"
    outside.write_text("alert(1)")
    os.symlink(outside, fake_tooltrace / "viewer" / "link.js")
    viewer.FILES[:] = ["viewer.css", "viewer.js", "notes.txt", "__init__.py", "../session.py", "link.js"]
    for name in ("notes.txt", "__init__.py", "../session.py", "link.js"):
        assert trace.asset(name) is None, name
        assert _req(server, "GET", f"/static/trace/{name}", token=False)[0] == 404, name
    assert trace.asset("viewer.js") is not None


# ---------- the data ----------


def test_the_data_needs_the_token_and_is_built_once(server, session, fake_tooltrace, monkeypatch):  # noqa: F811
    session["rt"]._journal.flush()
    assert _req(server, "GET", "/api/trace", token=False)[0] == 401
    assert _req(server, "GET", "/api/trace", token="wrong")[0] == 401
    assert _req(server, "GET", "/api/trace", host="evil.example")[0] == 421
    assert not _calls()
    status, quick = _req(server, "GET", "/api/trace?files=0")
    assert status == 200 and quick["ok"] and quick["files"] is False and quick["rev"].endswith("-0")
    assert quick["data"]["meta"] == {"session": "s1", "live": True} and quick["data"]["nodes"]
    status, full = _req(server, "GET", "/api/trace")
    assert full["files"] is True and full["rev"].endswith("-1") and full["rev"][:-2] == quick["rev"][:-2]
    assert [(c["files"], c["live"], c["redact"]) for c in _calls()] == [(False, True, False), (True, True, False)]
    # asked again: the kept build, and nothing sent when the page has it
    assert _req(server, "GET", "/api/trace")[1]["data"] == full["data"]
    assert _req(server, "GET", f"/api/trace?rev={full['rev']}")[1] == {"ok": True, "rev": full["rev"], "unchanged": True}
    assert len(_calls()) == 2
    # the session moves on: within the pause the kept build is still the answer
    session["view"].send(session["a"].id, "again")
    session["rt"]._journal.flush()
    assert _req(server, "GET", f"/api/trace?rev={full['rev']}")[1].get("unchanged") is True
    assert len(_calls()) == 2
    # and after it a new one
    monkeypatch.setattr(trace, "MIN_REBUILD_S", {False: 0.0, True: 0.0})
    status, later = _req(server, "GET", f"/api/trace?rev={full['rev']}")
    assert later["rev"] != full["rev"] and len(later["data"]["nodes"]) > len(full["data"]["nodes"])
    assert len(_calls()) == 3


def test_the_sandbox_is_the_one_hylo_resolved_never_one_the_builder_finds(session, fake_tooltrace):  # noqa: F811
    session["rt"]._journal.flush()
    box = session["rt"].sandbox_of(session["root"])
    box.mkdir(parents=True, exist_ok=True)
    (box / "result.txt").write_text("x")
    out = json.loads(session["view"].trace())
    assert _calls()[-1]["sandbox"] == str(box.resolve()) and _calls()[-1]["files"] is True
    assert out["files"] is True and [0, "result.txt"] in out["data"]["files"]["rows"]
    # no sandbox known, or one that is not there: a path that does not exist is handed on, so
    # the builder has nothing to go looking with, and no file list is asked for
    out = json.loads(trace.build(session["dir"], sandbox=None, live=False))
    last = _calls()[-1]
    assert out["files"] is False and last["files"] is False
    assert last["sandbox"] == str(session["dir"] / ".no-sandbox") and not Path(last["sandbox"]).exists()
    out = json.loads(trace.build(session["dir"], sandbox=session["dir"] / "gone", live=False))
    assert out["files"] is False and _calls()[-1]["sandbox"] == str(session["dir"] / ".no-sandbox")


def test_a_replay_is_rebuilt_only_when_its_logs_change(session, fake_tooltrace, tmp_path):  # noqa: F811
    session["rt"]._journal.flush()
    copy = tmp_path / "copy" / "s1"
    shutil.copytree(session["dir"], copy, ignore=shutil.ignore_patterns("*.sock"))
    web = WebServer(ReplayCache(copy).at, port=0, live=False).start()
    try:
        first = _req(web, "GET", "/api/trace?files=0")[1]
        assert first["data"]["meta"]["live"] is False
        assert _req(web, "GET", "/api/trace?files=0")[1]["rev"] == first["rev"] and len(_calls()) == 1
        # read at an instant of the replay: still the whole session's trace
        assert _req(web, "GET", "/api/trace?files=0&at=1")[1]["rev"] == first["rev"] and len(_calls()) == 1
        with (copy / "journal.jsonl").open("a") as fh:
            fh.write(json.dumps({"kind": "note", "ts": 1.0, "payload": {}}) + "\n")
        again = _req(web, "GET", "/api/trace?files=0")[1]
        assert again["rev"] != first["rev"] and len(_calls()) == 2
        # a replay refuses every write, this view's included
        assert _req(web, "POST", "/api/trace", body={})[0] in (403, 404, 405)
    finally:
        web.stop()


# ---------- an export carries its trace ----------


def test_an_export_carries_the_trace_and_its_replay_shows_it(session, fake_tooltrace, tmp_path):  # noqa: F811
    """Built at export, where the files are (an agent's own folder is not
    copied into a record), scrubbed like the rest, and shown as data."""
    from hylo.export import export_session

    session["rt"]._journal.flush()
    assert trace.available()
    store = session["dir"].parent.parent
    plain = export_session(session["dir"], tmp_path / "plain", store_dir=store, trace=False)
    assert not (tmp_path / "plain" / "trace.json").exists()
    assert json.loads((tmp_path / "plain" / "manifest.json").read_text())["export"]["contents"]["trace"] is False
    export_session(session["dir"], tmp_path / "rec", store_dir=store)
    assert json.loads((tmp_path / "rec" / "manifest.json").read_text())["export"]["contents"]["trace"] is True
    text = (tmp_path / "rec" / "trace.json").read_text()
    assert str(store) not in text and str(Path.home()) not in text      # paths are scrubbed
    recorded = json.loads(text)
    assert recorded["meta"]["live"] is False and recorded["nodes"]
    made = len(_calls())
    assert _calls()[-1]["files"] is True and _calls()[-1]["live"] is False
    web = WebServer(ReplayCache(tmp_path / "rec").at, port=0, live=False).start()
    try:
        status, out = _req(web, "GET", "/api/trace?files=0")
        assert status == 200 and out["recorded"] is True and out["data"] == recorded and out["rev"].endswith("-r")
        assert _req(web, "GET", f"/api/trace?rev={out['rev']}")[1] == {"ok": True, "rev": out["rev"], "unchanged": True}
        assert len(_calls()) == made                                    # nothing was built for the replay
        # a trace.json that is not the viewer's data, or is a link: the trace is built from the logs
        for bad in ('{"nodes": 3, "edges": []}', "not json", "[]"):
            (tmp_path / "rec" / "trace.json").write_text(bad)
            os.utime(tmp_path / "rec" / "trace.json", (1.0, float(len(bad))))
            out = _req(web, "GET", "/api/trace?files=0")[1]
            assert out["ok"] and "recorded" not in out and out["data"]["nodes"], bad
        (tmp_path / "rec" / "trace.json").unlink()
        (tmp_path / "elsewhere.json").write_text(text)
        os.symlink(tmp_path / "elsewhere.json", tmp_path / "rec" / "trace.json")
        assert "recorded" not in _req(web, "GET", "/api/trace?files=0")[1]
    finally:
        web.stop()


def test_a_running_session_never_shows_a_trace_file(server, session, fake_tooltrace):  # noqa: F811
    session["rt"]._journal.flush()
    (session["dir"] / "trace.json").write_text(json.dumps({"meta": {}, "nodes": [{"id": "x"}], "edges": [], "files": {}}))
    out = _req(server, "GET", "/api/trace?files=0")[1]
    assert "recorded" not in out and out["data"]["meta"]["live"] is True


def test_an_export_without_tooltrace_is_as_it_was(session, no_tooltrace, tmp_path, monkeypatch):  # noqa: F811
    from hylo.export import export_session

    monkeypatch.setitem(sys.modules, "tooltrace", None)                 # importing it fails
    session["rt"]._journal.flush()
    rep = export_session(session["dir"], tmp_path / "rec", store_dir=session["dir"].parent.parent)
    assert rep["agents"] == 3 and not (tmp_path / "rec" / "trace.json").exists()
    assert json.loads((tmp_path / "rec" / "manifest.json").read_text())["export"]["contents"]["trace"] is False


# ---------- under a hub ----------


def test_a_finished_session_and_a_record_have_the_trace(hubenv, fake_tooltrace):  # noqa: F811
    """The record's trace is built from the record itself: its own journal
    and logs, and its own copy of the files."""
    web, sess = hubenv["web"], hubenv["session"]
    assert _req(web, "GET", "/static/trace/viewer.js", token=False)[0] == 200
    assert _req(web, "GET", "/s/s1/api/trace", token=False)[0] == 401
    status, own = _req(web, "GET", "/s/s1/api/trace?files=0")
    assert status == 200 and own["data"]["meta"] == {"session": "s1", "live": False}
    assert _req(web, "GET", "/s/s1/api/meta")[1]["trace"]["js"] == ["/static/trace/viewer.js"]
    rid = _record_id(web, "run1.tar.gz")
    status, rec = _req(web, "GET", f"/r/{rid}/api/trace?files=0")
    assert status == 200 and len(rec["data"]["nodes"]) == len(own["data"]["nodes"])
    work = hubenv["tmp"] / "work"
    assert Path(_calls()[-1]["session"]).resolve().is_relative_to(work.resolve())
    assert str(sess["dir"]) not in _calls()[-1]["session"]


def test_a_records_trace_cannot_list_files_outside_the_record(hubenv, fake_tooltrace):  # noqa: F811
    """A journal names each sandbox by absolute path. A record that names
    a real folder on this machine gets no file list of it."""
    web, records, store, sess = hubenv["web"], hubenv["records"], hubenv["store"], hubenv["session"]
    box = sess["rt"].sandbox_of(sess["root"])
    box.mkdir(parents=True, exist_ok=True)
    (box / "private.txt").write_text("mine")
    # the stored session (the user's own) does list its sandbox
    own = _req(web, "GET", "/s/s1/api/trace")[1]
    assert own["files"] is True and [0, "private.txt"] in own["data"]["files"]["rows"]
    shutil.copytree(store / "sessions" / "s1", records / "raw", ignore=shutil.ignore_patterns("*.sock"))
    rid = _record_id(web, "raw")
    status, out = _req(web, "GET", f"/r/{rid}/api/trace")
    assert status == 200 and out["files"] is False and out["data"]["files"]["rows"] == []
    last = _calls()[-1]
    assert last["files"] is False and str(box) not in last["sandbox"]
    assert Path(last["sandbox"]).parent.resolve().is_relative_to(records.resolve())


# ---------- the page ----------


def test_the_page_mounts_the_viewer_with_the_hosts_tokens_and_no_second_bar():
    js = (STATIC / "app.js").read_text()
    assert 'tokens: "host", brand: false, bar: "sub"' in js
    assert "Trace.init(S.meta.trace)" in js and "themeChanged(next)" in js
    # the viewer's files are added as same-origin elements, never as text
    assert 'h("script", { src })' in js and 'h("link", { rel: "stylesheet", href })' in js
    # a chat call's id and its link to the trace are added only when there is a trace
    assert "if (!this.info || !call.id || !call.agent) return null;" in js
    html = (STATIC / "index.html").read_text()
    assert "trace" not in html.split("<nav id=\"views\"")[1].split("</nav>")[0]   # the tab is added by the script


def test_with_the_real_package_a_session_gives_the_viewer_its_data(session, monkeypatch):  # noqa: F811
    pytest.importorskip("tooltrace.session")
    monkeypatch.setattr(trace, "_available", None)
    monkeypatch.setattr(trace, "_caches", type(trace._caches)())
    session["rt"]._journal.flush()
    assert trace.available() and trace.asset("viewer.js") and trace.asset("viewer.css")
    out = json.loads(session["view"].trace(files_too=False))
    assert set(out["data"]) == {"meta", "nodes", "edges", "files"}
    agents = [n for n in out["data"]["nodes"] if n["kind"] == "agent"]
    assert {session["root"].id, session["a"].id, session["b"].id} <= {n["id"] for n in agents}


# ---------- the calls toolbase captured ----------


def _capture(session_dir: Path, project: Path, name: str | None = None) -> Path:
    """A captured trace where the session's manifest puts it."""
    path = session_dir / "manifest.json"
    manifest = json.loads(path.read_text()) if path.is_file() else {}
    manifest["toolbase"] = {**(manifest.get("toolbase") or {}), "project_root": str(project)}
    path.write_text(json.dumps(manifest))
    captured = project / ".toolbase" / "traces" / (name or session_dir.name)
    captured.mkdir(parents=True)
    (captured / "calls.jsonl").write_text("{}\n")
    return captured


def test_the_captured_trace_is_found_where_the_run_or_the_manifest_puts_it(tmp_path):
    from hylo.trace import captured_dir

    sdir, box = tmp_path / "sessions" / "s1", tmp_path / "box"
    (box / ".hylo").mkdir(parents=True)
    sdir.mkdir(parents=True)
    assert captured_dir(sdir) is None and captured_dir(sdir, [box]) is None
    # the run's own record of it, relative to the sandbox or absolute, when it is this session's
    inside, outside = box / "traces" / "s1", tmp_path / "far"
    for d in (inside, outside):
        d.mkdir(parents=True)
    (box / ".hylo" / "run.json").write_text(json.dumps({"session": "s1", "trace": "traces/s1"}))
    assert captured_dir(sdir, [box]) is None                            # no calls.jsonl there
    (inside / "calls.jsonl").write_text("{}\n")
    (outside / "calls.jsonl").write_text("{}\n")
    assert captured_dir(sdir, [tmp_path / "gone", box]) == inside
    (box / ".hylo" / "run.json").write_text(json.dumps({"session": "s1", "trace": str(outside)}))
    assert captured_dir(sdir, [box]) == outside
    (box / ".hylo" / "run.json").write_text(json.dumps({"session": "another", "trace": str(outside)}))
    assert captured_dir(sdir, [box]) is None                            # a later session's, in a shared sandbox
    # the manifest: the default place under the toolbase project, by this name or an earlier one
    captured = _capture(sdir, tmp_path / "project", name="before")
    assert captured_dir(sdir) is None
    (sdir / "manifest.json").write_text(json.dumps({
        "toolbase": {"project_root": str(tmp_path / "project")}, "previous_names": ["before"]}))
    assert captured_dir(sdir) == captured
    # a configured trace_dir, relative to the project
    (tmp_path / "project" / "kept").mkdir()
    (tmp_path / "project" / "kept" / "calls.jsonl").write_text("{}\n")
    (sdir / "manifest.json").write_text(json.dumps({
        "toolbase": {"project_root": str(tmp_path / "project")}, "config": {"toolbase": {"trace_dir": "kept"}}}))
    assert captured_dir(sdir) == tmp_path / "project" / "kept"
    # a calls.jsonl that is a link is not one
    (tmp_path / "project" / "kept" / "calls.jsonl").unlink()
    os.symlink(outside / "calls.jsonl", tmp_path / "project" / "kept" / "calls.jsonl")
    assert captured_dir(sdir) is None
    (sdir / "manifest.json").write_text("not json")
    assert captured_dir(sdir) is None


def test_a_sessions_trace_and_its_export_are_built_with_the_captured_calls(session, fake_tooltrace, tmp_path):  # noqa: F811
    """A tool's calls inside a background job are only in the capture."""
    from hylo.export import export_session

    session["rt"]._journal.flush()
    trace.build(session["dir"], sandbox=None, live=False)
    assert "trace_dir" not in _calls()[-1]                              # nothing captured: from the logs
    captured = _capture(session["dir"], tmp_path / "project")
    json.loads(session["view"].trace())
    assert _calls()[-1]["trace_dir"] == str(captured)
    # a stopped session is built again when a job's call arrives in the capture
    first = json.loads(trace.build(session["dir"], sandbox=None, live=False, trace_dir=captured))
    made = len(_calls())
    assert json.loads(trace.build(session["dir"], sandbox=None, live=False, trace_dir=captured, rev=first["rev"]))["unchanged"]
    (captured / "calls.jsonl").write_text("{}\n{}\n")
    again = json.loads(trace.build(session["dir"], sandbox=None, live=False, trace_dir=captured, rev=first["rev"]))
    assert again.get("unchanged") is not True and len(_calls()) == made + 1
    export_session(session["dir"], tmp_path / "rec", store_dir=session["dir"].parent.parent)
    assert _calls()[-1]["trace_dir"] == str(captured) and _calls()[-1]["files"] is True


def test_a_records_trace_never_reads_a_capture_its_files_name(hubenv, fake_tooltrace, tmp_path):  # noqa: F811
    web, records, store = hubenv["web"], hubenv["records"], hubenv["store"]
    captured = _capture(store / "sessions" / "s1", tmp_path / "project")
    assert _req(web, "GET", "/s/s1/api/trace")[0] == 200
    assert _calls()[-1]["trace_dir"] == str(captured)                   # the user's own session
    shutil.copytree(store / "sessions" / "s1", records / "raw", ignore=shutil.ignore_patterns("*.sock"))
    assert _req(web, "GET", f"/r/{_record_id(web, 'raw')}/api/trace")[0] == 200
    assert "trace_dir" not in _calls()[-1]                              # the same manifest, in a record


def test_a_record_is_traced_with_the_capture_it_carries(hubenv, fake_tooltrace, tmp_path):  # noqa: F811
    """An export copies the capture into the record, and a record's trace,
    when it has to be built, is built with that one and no other."""
    from hylo.export import export_session

    web, records, store = hubenv["web"], hubenv["records"], hubenv["store"]
    captured = _capture(store / "sessions" / "s1", tmp_path / "project")
    export_session(store / "sessions" / "s1", records / "rec", store_dir=store)
    assert _calls()[-1]["trace_dir"] == str(captured)
    assert (records / "rec" / "capture" / "calls.jsonl").is_file()
    (records / "rec" / "trace.json").unlink()                           # so the replay builds it
    assert _req(web, "GET", f"/r/{_record_id(web, 'rec')}/api/trace")[0] == 200
    assert Path(_calls()[-1]["trace_dir"]).resolve() == (records / "rec" / "capture").resolve()
