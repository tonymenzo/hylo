"""Sessions an agent started, kept in the root workspace, are in the tree
of the session they belong to and are read through it (web/nested.py)."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from hylo.web import files, nested
from hylo.web.ext import ExtensionError, load_extension
from tests.unit.test_web import _req, server, session  # noqa: F401  (fixtures)

STATIC = Path(__file__).resolve().parents[2] / "src" / "hylo" / "web" / "static"


@pytest.fixture
def inner(session, monkeypatch):  # noqa: F811
    """A second session's record under trials/portal/baseline of the root
    workspace: a copy of the outer one's, its agents given other ids."""
    monkeypatch.setattr(nested, "_listings", {})
    monkeypatch.setattr(nested, "_views", type(nested._views)())
    rt = session["rt"]
    rt._journal.flush()  # noqa: SLF001
    root = files.sandbox_dir(rt.record_for(rt.root_addr), rt)
    kept = root / "trials" / "portal" / "baseline"
    dst = kept / "store" / "sessions" / "inner-1"
    (kept / "workspace" / "deep" / "store" / "sessions").mkdir(parents=True)     # the session's own space: not searched
    shutil.copytree(rt.session_dir, dst, ignore=shutil.ignore_patterns("*.sock", "sandboxes"))
    swap = lambda text: re.sub(r"ag-([a-z0-9]+)", lambda m: "ag-" + m.group(1)[::-1], text)      # noqa: E731
    for path in [p for p in dst.rglob("*") if p.is_file()]:
        text = swap(path.read_text())
        path.unlink()
        (path.parent / swap(path.name)).write_text(text)
    return {"dir": dst, "root": swap(rt.root_addr.id), "echo": swap(session["a"].id)}


def nodes(tree):
    return [tree, *[n for c in tree["children"] for n in nodes(c)]]


def test_without_a_folder_the_tree_is_the_sessions_own(server, inner):  # noqa: F811
    tree = _req(server, "GET", "/api/snapshot")[1]["tree"]
    assert not any(n.get("nested") for n in nodes(tree))
    assert _req(server, "GET", f"/api/agent?addr={inner['root']}")[1]["ok"] is False


def test_the_sessions_kept_in_the_folder_are_under_the_root(server, session, inner):  # noqa: F811
    tree = _req(server, "GET", "/api/snapshot?nested=trials")[1]["tree"]
    own = [n for n in nodes(tree) if not n.get("nested")]
    kept = [n for n in nodes(tree) if n.get("nested")]
    assert {n["addr"] for n in own} == {a.id for a in session["rt"]._records if a.id.startswith("ag-")}  # noqa: SLF001
    top = tree["children"][-1]
    assert top["addr"] == inner["root"] and top["label"] == "portal/baseline" and top["parent"] == tree["addr"]
    assert top["depth"] == 1 and {n["depth"] for n in top["children"]} == {2}
    assert len(kept) == len(own)                                   # the one copied record, and not the folder beside it
    # a folder that is not there, or outside the workspace, adds nothing
    for folder in ("nothing", "..", "../.."):
        assert not any(n.get("nested") for n in nodes(_req(server, "GET", f"/api/snapshot?nested={folder}")[1]["tree"]))


def test_a_nested_agent_is_read_through_the_session_and_cannot_be_written_to(server, session, inner):  # noqa: F811
    status, agent = _req(server, "GET", f"/api/agent?addr={inner['echo']}&nested=trials")
    assert status == 200 and agent["addr"] == inner["echo"]
    status, events = _req(server, "GET", f"/api/events?addr={inner['echo']}&nested=trials")
    own = _req(server, "GET", f"/api/events?addr={session['a'].id}")[1]
    assert status == 200 and len(events["events"]) == len(own["events"]) > 0
    assert _req(server, "GET", f"/api/agent?addr={session['a'].id}&nested=trials")[1]["addr"] == session["a"].id
    out = _req(server, "POST", "/api/send", body={"addr": inner["echo"], "body": "hello"})[1]
    assert out["ok"] is False                                      # not this session's agent: nothing is sent


def test_a_record_that_grows_is_read_again(session, inner):  # noqa: F811
    first = nested.view(inner["dir"])
    assert nested.view(inner["dir"]) is first
    with (inner["dir"] / "journal.jsonl").open("a") as f:
        f.write('{"kind": "note", "ts": 1.0, "payload": {}}\n')
    assert nested.view(inner["dir"]) is not first


def test_an_extension_names_the_folder(tmp_path):
    (tmp_path / "manifest.json").write_text('{"id": "lab", "nested": "trials/"}')
    assert load_extension(tmp_path).public()["nested"] == "trials"
    for bad in ('"../x"', '""', "3"):
        (tmp_path / "manifest.json").write_text('{"id": "lab", "nested": %s}' % bad)
        with pytest.raises(ExtensionError):
            load_extension(tmp_path)


def test_the_page_sends_the_folder_and_keeps_nested_agents_read_only():
    app = (STATIC / "app.js").read_text()
    assert 'if (S.nested) q.set("nested", S.nested);' in app and "S.nested = (info.extensions" in app
    assert "|| !!node?.nested" in app and "!node.nested && node.status" in app
