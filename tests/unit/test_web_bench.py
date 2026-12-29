"""toolbench's dashboard over a folder of a session's workspace: optional,
served from an installed package under the UI's own rules. A stand-in
package takes the place of toolbench here, so what is checked is hylo's
side: what is served, what the reader is given, and what stays out of reach."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from hylo.web import bench, files
from tests.unit.test_web import _req, server, session  # noqa: F401  (fixtures)
from tests.unit.test_web_hub import _headers  # noqa: F401

STATIC = Path(__file__).resolve().parents[2] / "src" / "hylo" / "web" / "static"

FAKE = """\
from pathlib import Path
HERE = Path(__file__).resolve().parent
READERS = []
class CampaignReader:
    def __init__(self, root):
        self.root = Path(root)
        READERS.append(str(root))
def assets():
    return {"dir": str(HERE), "files": ["dashboard.css", "dashboard.js"], "global": "ToolbenchDashboard"}
def answer(reader, route, query, poll_s=3.0):
    if route == "state":
        return {"runs": sorted(p.name for p in reader.root.iterdir()) if reader.root.is_dir() else [], "query": query}
    if route == "summary":
        return "all passed"
    return None
"""


@pytest.fixture
def fake_toolbench(tmp_path, monkeypatch):
    """A package named toolbench with the three things hylo uses."""
    pkg = tmp_path / "site" / "toolbench" / "dashboard"
    pkg.mkdir(parents=True)
    (pkg.parent / "__init__.py").write_text("")
    (pkg / "__init__.py").write_text(FAKE)
    (pkg / "dashboard.css").write_text(".tb-app { color: red; }\n")
    (pkg / "dashboard.js").write_text("window.ToolbenchDashboard = { mount() {} };\n")
    (pkg / "index.html").write_text("not served")
    monkeypatch.syspath_prepend(str(tmp_path / "site"))
    for name in [m for m in sys.modules if m == "toolbench" or m.startswith("toolbench.")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setattr(bench, "_available", None)
    monkeypatch.setattr(bench, "_readers", type(bench._readers)())
    yield pkg
    for name in [m for m in sys.modules if m == "toolbench" or m.startswith("toolbench.")]:
        sys.modules.pop(name, None)


def workspace(session) -> Path:  # noqa: F811
    rt = session["rt"]
    root = files.sandbox_dir(rt.record_for(rt.root_addr), rt)
    root.mkdir(parents=True, exist_ok=True)
    return root


def test_without_toolbench_nothing_changes(server, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bench, "_available", False)
    status, meta = _req(server, "GET", "/api/meta")
    assert status == 200 and meta["bench"] is None
    assert _req(server, "GET", "/static/bench/dashboard.js", token=False)[0] == 404
    status, out = _req(server, "GET", "/api/bench/state?dir=trials")
    assert status == 400 and "toolbench" in out["error"]


def test_the_dashboard_is_served_from_the_package_under_the_pages_rules(server, fake_toolbench):  # noqa: F811
    assert _req(server, "GET", "/api/meta")[1]["bench"] == {
        "css": ["/static/bench/dashboard.css"], "js": ["/static/bench/dashboard.js"], "global": "ToolbenchDashboard"}
    res = _headers(server, "/static/bench/dashboard.js", token=False)
    assert res.status == 200 and res.getheader("Content-Type") == "text/javascript; charset=utf-8"
    assert "default-src 'self'" in res.getheader("Content-Security-Policy")
    assert _req(server, "GET", "/static/bench/dashboard.css", token=False)[1] == b".tb-app { color: red; }\n"
    # only what the package lists, and nothing outside its folder
    for name in ("index.html", "__init__.py", "../__init__.py", "nothing.js"):
        assert _req(server, "GET", f"/static/bench/{name}", token=False)[0] == 404
    assert _req(server, "GET", "/static/bench/dashboard.js", token=False, host="evil.example")[0] == 421


def test_the_replies_need_the_token_and_read_one_folder_of_the_root_workspace(server, session, fake_toolbench):  # noqa: F811
    trials = workspace(session) / "trials"
    (trials / "one").mkdir(parents=True)
    assert _req(server, "GET", "/api/bench/state?dir=trials", token=False)[0] == 401
    status, out = _req(server, "GET", "/api/bench/state?dir=trials&run=one")
    assert status == 200 and out == {"runs": ["one"], "query": {"run": "one"}}       # `dir` is hylo's, not the reader's
    assert _req(server, "GET", "/api/bench/state?dir=trials")[0] == 200
    assert sys.modules["toolbench.dashboard"].READERS == [str(trials.resolve())]     # one reader a folder, kept
    status, text = _req(server, "GET", "/api/bench/summary?dir=trials")
    assert status == 200 and text == b"all passed"                                  # a summary is text
    assert _req(server, "GET", "/api/bench/nothing?dir=trials")[0] == 404
    # a folder not made yet has no runs; one outside the workspace is refused
    assert _req(server, "GET", "/api/bench/state?dir=later")[1]["runs"] == []
    for outside in ("..", "../..", "trials/../../.."):
        assert _req(server, "GET", f"/api/bench/state?dir={outside}")[0] == 400, outside
    assert _req(server, "GET", "/api/bench/state?dir=/etc")[1]["runs"] == []       # read as a folder of the workspace
    assert sys.modules["toolbench.dashboard"].READERS[-1] == str((trials.parent / "etc").resolve())


def test_only_the_last_few_folders_keep_a_reader(session, fake_toolbench, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bench, "MAX_READERS", 2)
    root = workspace(session)
    for name in ("a", "b", "c", "a"):
        bench.answer(root, "state", {"dir": name})
    assert [Path(r).name for r in sys.modules["toolbench.dashboard"].READERS] == ["a", "b", "c", "a"]
    assert [Path(k).name for k in bench._readers] == ["c", "a"]


def test_a_panel_is_given_the_dashboard_in_the_pages_colours():
    ext, css = (STATIC / "ext.js").read_text(), (STATIC / "app.css").read_text()
    assert "bench: (dir) => bench(container, session, call" in ext
    assert "/api/bench/${encodeURIComponent(route)}" in ext and "handle.setTheme(theme())" in ext
    assert ".bench-host {" in css and "--ink: var(--fg)" in css
