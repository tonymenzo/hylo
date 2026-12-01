"""The hub's rename and delete for past sessions and records: who may
call them, what they refuse, and that everything that names a session
follows a rename."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from hylo import housekeeping
from tests.unit.test_web import _req, server, session  # noqa: F401  (fixtures)
from tests.unit.test_web_hub import _record_id, hubenv  # noqa: F401  (fixtures)

MUTATING = [
    ("sessions/rename", {"name": "old-run", "to": "x"}),
    ("sessions/delete", {"name": "old-run"}),
    ("records/rename", {"id": "0" * 16, "to": "x"}),
    ("records/delete", {"id": "0" * 16}),
    ("trash/restore", {"where": "store", "id": "20260101T000000-00000000"}),
    ("trash/purge", {"all": True}),
]


@pytest.fixture
def past(hubenv):  # noqa: F811
    """The hub with two finished sessions of its own (``old-run``,
    ``other-run``) and one running (``live-run``)."""
    backend, store = hubenv["backend"], hubenv["store"]
    for name in ("old-run", "other-run"):
        backend.launch(name, store, "a task")
        backend.stop(name)
    backend.launch("live-run", store)
    box = store / "sandboxes"
    for sdir in (store / "sessions" / "old-run", store / "sessions" / "other-run"):
        for log in (sdir / "agents").glob("*.jsonl"):
            (box / log.stem).mkdir(parents=True, exist_ok=True)
            (box / log.stem / "result.txt").write_text(f"work of {sdir.name}")
    return hubenv


def _names(web):
    return {r["name"]: r for r in _req(web, "GET", "/hub/api/sessions")[1]["sessions"]}


# ---------- who may call ----------


@pytest.mark.parametrize("route,body", MUTATING)
def test_every_mutating_route_needs_the_token_and_the_host(past, route, body):
    web, store = past["web"], past["store"]
    assert _req(web, "POST", f"/hub/api/{route}", body=body, token=False)[0] == 401
    assert _req(web, "POST", f"/hub/api/{route}", body=body, token="wrong")[0] == 401
    assert _req(web, "POST", f"/hub/api/{route}", body=body, host="evil.example")[0] == 421
    # a GET (what a link or an image on another page can make) changes nothing
    assert _req(web, "GET", f"/hub/api/{route}")[0] == 404
    assert _req(web, "GET", f"/hub/api/{route}?name=old-run&to=x")[0] == 404
    assert (store / "sessions" / "old-run" / "journal.jsonl").is_file() and not (store / "trash").exists()
    assert _req(web, "GET", "/hub/api/trash", token=False)[0] == 401
    assert _req(web, "GET", "/hub/api/sessions/removal?name=old-run", token=False)[0] == 401


# ---------- rename ----------


def test_a_renamed_session_is_found_under_its_new_name_everywhere(past):
    web, store = past["web"], past["store"]
    (store / "sessions" / "old-run" / "manifest.json").write_text(json.dumps({"session": "old-run", "config": {}}))
    before = _req(web, "GET", "/s/old-run/api/snapshot")[1]
    status, out = _req(web, "POST", "/hub/api/sessions/rename", body={"name": "old-run", "to": "paper.fig-2"})
    assert status == 200 and out == {"ok": True, "name": "paper.fig-2", "url": "/s/paper.fig-2/"}
    rows = _names(web)
    assert "old-run" not in rows and rows["paper.fig-2"]["state"] == "finished" and rows["paper.fig-2"]["url"] == "/s/paper.fig-2/"
    assert rows["paper.fig-2"]["agents"] == 1 and rows["paper.fig-2"]["started"] is not None
    assert _req(web, "GET", "/s/old-run/api/meta")[0] == 404
    assert _req(web, "GET", "/s/old-run/", token=False)[0] in (200, 404)        # the page is static; its data is gone
    meta = _req(web, "GET", "/s/paper.fig-2/api/meta")[1]
    assert meta["session"] == "paper.fig-2" and meta["live"] is False
    after = _req(web, "GET", "/s/paper.fig-2/api/snapshot")[1]
    assert after["tree"]["addr"] == before["tree"]["addr"]
    addr = after["tree"]["addr"]
    assert _req(web, "GET", f"/s/paper.fig-2/api/events?addr={addr}")[0] == 200
    # its agents' files are by agent, not by name: the file view still has them
    ws = _req(web, "GET", "/s/paper.fig-2/api/files/workspaces")[1]["workspaces"]
    assert ws and ws[0]["exists"]
    assert _req(web, "GET", f"/s/paper.fig-2/api/files/read?addr={addr}&path=result.txt")[1]["content"] == "work of old-run"
    status, archive = _req(web, "GET", "/s/paper.fig-2/api/export")
    assert status == 200 and archive[:2] == b"\x1f\x8b"
    record = _req(web, "GET", "/s/paper.fig-2/api/run")[1]
    assert record["manifest"]["session"] == "paper.fig-2" and record["manifest"]["previous_names"] == ["old-run"]
    # a replay refuses writes under the new name as under the old
    assert _req(web, "POST", "/s/paper.fig-2/api/send", body={"addr": addr, "body": "x"})[0] == 403
    # and the name is free again
    assert _req(web, "POST", "/hub/api/sessions/rename", body={"name": "other-run", "to": "old-run"})[0] == 200


@pytest.mark.parametrize("to", ["", "..", "../x", "a/b", "a\\b", ".hidden", "-x", "two words", "x" * 65, None, 3,
                                "%2e%2e", "sessions/x", "x\n"])
def test_rename_refuses_what_is_not_a_plain_name(past, to):
    web, store = past["web"], past["store"]
    status, out = _req(web, "POST", "/hub/api/sessions/rename", body={"name": "old-run", "to": to})
    assert status == 400 and out["ok"] is False
    status, out = _req(web, "POST", "/hub/api/sessions/rename", body={"name": to, "to": "fine"})
    assert status == 400
    status, out = _req(web, "POST", "/hub/api/sessions/delete", body={"name": to})
    assert status == 400
    assert _req(web, "GET", "/hub/api/sessions/removal?name=../old-run")[0] == 400
    assert sorted(p.name for p in (store / "sessions").iterdir() if p.is_dir()) == ["live-run", "old-run", "other-run", "s1"]
    assert not (store / "trash").exists()


def test_rename_refuses_a_name_in_use_a_running_session_and_a_missing_one(past):
    web = past["web"]
    for body, why in [
        ({"name": "old-run", "to": "other-run"}, "already"),
        ({"name": "old-run", "to": "live-run"}, "already"),
        ({"name": "old-run", "to": "old-run"}, "already"),
        ({"name": "live-run", "to": "quiet-run"}, "running; stop it first"),
        ({"name": "ghost", "to": "x"}, "no session named ghost"),
    ]:
        status, out = _req(web, "POST", "/hub/api/sessions/rename", body=body)
        assert status == 400 and why in out["error"], (body, out)
    assert set(_names(web)) == {"live-run", "old-run", "other-run", "s1"}
    # once it is stopped it can be renamed
    assert _req(web, "POST", "/hub/api/sessions/stop", body={"name": "live-run"})[0] == 200
    assert _req(web, "POST", "/hub/api/sessions/rename", body={"name": "live-run", "to": "quiet-run"})[0] == 200
    assert _names(web)["quiet-run"]["state"] == "finished"


def test_a_renamed_sessions_trace_is_not_the_old_ones(past, monkeypatch):
    """What is kept per session folder is dropped with the folder's name."""
    from hylo.web import trace

    seen = []
    monkeypatch.setattr(trace, "forget", lambda path: seen.append(Path(path).name))
    web = past["web"]
    assert _req(web, "POST", "/hub/api/sessions/rename", body={"name": "old-run", "to": "new-run"})[0] == 200
    assert {"old-run", "new-run"} <= set(seen)
    assert "old-run" not in past["hub"]._replays and not [k for k in past["hub"]._journal_cache if k.endswith("/old-run")]


# ---------- delete ----------


def test_delete_says_what_goes_then_moves_it_to_the_trash_and_restore_brings_it_back(past):
    web, store = past["web"], past["store"]
    plan = _req(web, "GET", "/hub/api/sessions/removal?name=old-run")[1]
    assert plan["ok"] and plan["running"] is False and len(plan["sandboxes"]) == 1 and plan["outside"] == [] and plan["files"] >= 3
    aid = plan["sandboxes"][0]
    status, out = _req(web, "POST", "/hub/api/sessions/delete", body={"name": "old-run"})
    assert status == 200 and out["trash"]["name"] == "old-run" and out["trash"]["sandboxes"] == 1
    assert "old-run" not in _names(web) and _req(web, "GET", "/s/old-run/api/meta")[0] == 404
    assert not (store / "sessions" / "old-run").exists() and not (store / "sandboxes" / aid).exists()
    entry = store / "trash" / out["trash"]["id"]
    assert (entry / "session" / "old-run" / "journal.jsonl").is_file() and (entry / "sandboxes" / aid / "result.txt").is_file()
    # the other session and its files are where they were
    assert _req(web, "GET", "/s/other-run/api/meta")[0] == 200
    [row] = _req(web, "GET", "/hub/api/trash")[1]["entries"]
    assert row["id"] == out["trash"]["id"] and row["kind"] == "session" and row["where"] == "store"
    # deleting it again, or what is not there: refused
    assert _req(web, "POST", "/hub/api/sessions/delete", body={"name": "old-run"})[0] == 400
    # a new session may take the name; then the old one cannot come back over it
    assert _req(web, "POST", "/hub/api/sessions/rename", body={"name": "other-run", "to": "old-run"})[0] == 200
    status, err = _req(web, "POST", "/hub/api/trash/restore", body={"where": "store", "id": row["id"]})
    assert status == 400 and "named old-run now" in err["error"]
    assert _req(web, "POST", "/hub/api/sessions/rename", body={"name": "old-run", "to": "other-run"})[0] == 200
    status, back = _req(web, "POST", "/hub/api/trash/restore", body={"where": "store", "id": row["id"]})
    assert status == 200 and back["name"] == "old-run"
    assert _req(web, "GET", "/s/old-run/api/meta")[0] == 200 and (store / "sandboxes" / aid / "result.txt").read_text() == "work of old-run"
    assert _req(web, "GET", "/hub/api/trash")[1]["entries"] == []


def test_a_running_session_cannot_be_deleted(past):
    web, store = past["web"], past["store"]
    assert _req(web, "GET", "/hub/api/sessions/removal?name=live-run")[1]["running"] is True
    status, out = _req(web, "POST", "/hub/api/sessions/delete", body={"name": "live-run"})
    assert status == 400 and "running; stop it first" in out["error"]
    assert (store / "sessions" / "live-run").is_dir() and _req(web, "GET", "/s/live-run/api/meta")[1]["live"] is True


def test_delete_leaves_work_outside_the_store_and_says_so(past, tmp_path):
    web, store = past["web"], past["store"]
    outside = tmp_path / "workspace"
    outside.mkdir()
    (outside / "thesis.tex").write_text("years of work")
    journal = store / "sessions" / "old-run" / "journal.jsonl"
    journal.write_text(journal.read_text().replace('"sandbox_dir": null', f'"sandbox_dir": "{outside}"'))
    plan = _req(web, "GET", "/hub/api/sessions/removal?name=old-run")[1]
    assert plan["outside"] == [str(outside)]
    out = _req(web, "POST", "/hub/api/sessions/delete", body={"name": "old-run"})[1]
    assert _req(web, "POST", "/hub/api/trash/purge", body={"where": "store", "id": out["trash"]["id"]})[1] == {"ok": True, "removed": 1}
    assert (outside / "thesis.tex").read_text() == "years of work"
    assert not (store / "trash" / out["trash"]["id"]).exists()


def test_a_session_folder_that_is_a_link_is_refused(past, tmp_path):
    web, store = past["web"], past["store"]
    theirs = tmp_path / "theirs"
    shutil.copytree(store / "sessions" / "old-run", theirs)
    os.symlink(theirs, store / "sessions" / "linked")
    for route, body in [("sessions/delete", {"name": "linked"}), ("sessions/rename", {"name": "linked", "to": "mine"})]:
        status, out = _req(web, "POST", f"/hub/api/{route}", body=body)
        assert status == 400, out
    assert (theirs / "journal.jsonl").is_file() and (store / "sessions" / "linked").is_symlink()


@pytest.mark.parametrize("body", [
    {"where": "store", "id": "../sessions/old-run"}, {"where": "store", "id": ".."}, {"where": "store", "id": ""},
    {"where": "store", "id": "20260101T000000-00000000"}, {"where": "../store", "id": "20260101T000000-00000000"},
    {"where": "records", "id": None}, {"id": 5}, {},
])
def test_the_trash_routes_take_only_an_entry_of_the_trash(past, body):
    web, store = past["web"], past["store"]
    assert _req(web, "POST", "/hub/api/sessions/delete", body={"name": "other-run"})[0] == 200
    for route in ("trash/restore", "trash/purge"):
        status, out = _req(web, "POST", f"/hub/api/{route}", body=body)
        assert status == 400 and out["ok"] is False, (route, out)
    assert (store / "sessions" / "old-run" / "journal.jsonl").is_file()
    assert len(_req(web, "GET", "/hub/api/trash")[1]["entries"]) == 1
    assert _req(web, "POST", "/hub/api/trash/purge", body={"all": True})[1] == {"ok": True, "removed": 1}
    assert _req(web, "GET", "/hub/api/trash")[1]["entries"] == []


# ---------- records ----------


def test_a_record_is_renamed_deleted_and_put_back(past):
    web, records = past["web"], past["records"]
    rid = _record_id(web, "run1.tar.gz")
    assert _req(web, "GET", f"/r/{rid}/api/meta")[0] == 200                  # unpacked once, kept
    row = next(r for r in _req(web, "GET", "/hub/api/records")[1]["records"] if r["id"] == rid)
    assert row["name"] == "run1"
    status, out = _req(web, "POST", "/hub/api/records/rename", body={"id": rid, "to": "figure-3"})
    assert status == 200 and out["path"] == "figure-3.tar.gz" and out["id"] != rid and out["url"] == f"/r/{out['id']}/"
    assert (records / "figure-3.tar.gz").is_file() and not (records / "run1.tar.gz").exists()
    assert _req(web, "GET", f"/r/{rid}/api/meta")[0] == 404 and _req(web, "GET", f"/r/{out['id']}/api/meta")[0] == 200
    assert not (past["tmp"] / "work" / "records" / rid).exists()             # the old copy is dropped
    new = out["id"]
    for to in ("", "../x", "a/b", ".x", None, "x" * 65):
        assert _req(web, "POST", "/hub/api/records/rename", body={"id": new, "to": to})[0] == 400
    (records / "taken.tar.gz").write_bytes(b"x")
    status, err = _req(web, "POST", "/hub/api/records/rename", body={"id": new, "to": "taken"})
    assert status == 400 and "already" in err["error"]
    for bad in ("0" * 16, "../x", "", None, rid):
        assert _req(web, "POST", "/hub/api/records/rename", body={"id": bad, "to": "y"})[0] == 400
        assert _req(web, "POST", "/hub/api/records/delete", body={"id": bad})[0] == 400
    status, gone = _req(web, "POST", "/hub/api/records/delete", body={"id": new})
    assert status == 200 and gone["trash"]["where"] == "records" and gone["trash"]["path"] == "figure-3.tar.gz"
    assert not (records / "figure-3.tar.gz").exists() and _req(web, "GET", f"/r/{new}/api/meta")[0] == 404
    assert (records / ".trash" / gone["trash"]["id"] / "record" / "figure-3.tar.gz").is_file()
    assert "figure-3.tar.gz" not in [r["path"] for r in _req(web, "GET", "/hub/api/records")[1]["records"]]   # the trash is not listed
    # the session it was exported from is untouched
    assert _req(web, "GET", "/s/s1/api/meta")[0] == 200
    assert _req(web, "POST", "/hub/api/trash/restore", body={"where": "records", "id": gone["trash"]["id"]})[0] == 200
    assert _req(web, "GET", f"/r/{new}/api/meta")[0] == 200


def test_a_record_that_is_a_link_is_left_alone(past, tmp_path):
    web, records = past["web"], past["records"]
    theirs = tmp_path / "theirs.tar.gz"
    shutil.copy(records / "run1.tar.gz", theirs)
    os.symlink(theirs, records / "linked.tar.gz")
    rows = [r for r in _req(web, "GET", "/hub/api/records")[1]["records"] if r["path"] == "linked.tar.gz"]
    for row in rows:      # listed or not, it is neither renamed nor moved
        assert _req(web, "POST", "/hub/api/records/delete", body={"id": row["id"]})[0] == 400
        assert _req(web, "POST", "/hub/api/records/rename", body={"id": row["id"], "to": "mine"})[0] == 400
    assert theirs.is_file() and (records / "linked.tar.gz").is_symlink() and not (records / ".trash").exists()


def test_the_pages_script_keeps_the_list_still():
    static = Path(__file__).resolve().parents[2] / "src" / "hylo" / "web" / "static"
    js = (static / "hub.js").read_text()
    assert "if (Rows.hold > 0) return;" in js                        # no redraw under a menu, a rename or a dialog
    assert 'aria-haspopup": "menu"' in js and 'role: "menuitem"' in js and '"aria-modal": "true"' in js
    css = (static / "hub.css").read_text()
    assert ".row-menu {\n  position: fixed;" in css and ".rename-input {\n  position: absolute;" in css
    html = (static / "hub.html").read_text()
    assert html.count('class="small-btn trash-open"') == 2 and '<div id="dialog" class="overlay" hidden></div>' in html
    assert housekeeping.NAME.pattern == r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z"
