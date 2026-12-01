"""Files attached to a message in the web UI, and files read back from
a sandbox a piece at a time: names, confinement, size caps, replay
refusals, and the same routes through the hub. Scripted engines, no
LLM, loopback only."""

from __future__ import annotations

import http.client
import json
import os
import shutil
from pathlib import Path

import pytest

from hylo.export import export_session
from hylo.web import ReplayCache, SessionView, WebServer
from hylo.web import attach
from hylo.web.hub import Hub, HubServer
from hylo.web.logins import EngineLogins
from tests.unit.test_web import _req, _wait, server, session  # noqa: F401  (fixtures)
from tests.unit.test_web_hub import FakeSessions

PDF = b"%PDF-1.4\n" + bytes(range(256)) * 40 + b"\n%%EOF\n"


def _upload(web, route, data: bytes, *, token=True, host=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", web.port, timeout=10)
    h = {"Host": host or f"127.0.0.1:{web.port}", "Content-Type": "application/octet-stream"}
    if token:
        h["X-Hylo-Token"] = web.token if token is True else token
    h.update(headers or {})
    conn.request("POST", route, body=data, headers=h)
    res = conn.getresponse()
    raw = res.read()
    conn.close()
    try:
        return res.status, json.loads(raw)
    except ValueError:
        return res.status, raw


def _raw(web, route):
    conn = http.client.HTTPConnection("127.0.0.1", web.port, timeout=10)
    conn.request("GET", route, headers={"Host": f"127.0.0.1:{web.port}", "X-Hylo-Token": web.token})
    res = conn.getresponse()
    data = res.read()
    conn.close()
    return res, data


def _box(session) -> Path:  # noqa: F811
    return session["rt"].sandbox_of(session["root"])


# ---------- names ----------


@pytest.mark.parametrize("given, stored", [
    ("report.pdf", "report.pdf"),
    ("My Report (final).pdf", "My_Report_(final).pdf"),
    ("../../etc/passwd", "passwd"),
    ("/etc/passwd", "passwd"),
    ("C:\\Users\\me\\paper.pdf", "paper.pdf"),
    ("..\\..\\boot.ini", "boot.ini"),
    (".bashrc", "bashrc"),
    ("...hidden.pdf", "hidden.pdf"),
    ("..", "file"),
    (".", "file"),
    ("", "file"),
    ("a\x00b.pdf", "a_b.pdf"),
    ("a\nb\tc\x1b[0m.pdf", "a_b_c_0m.pdf"),
    ("r\u00e9sum\u00e9.pdf", "r\u00e9sum\u00e9.pdf"),
    ("~/x.pdf", "x.pdf"),
    ("$(id).pdf", "(id).pdf"),
    ("a;rm -rf x.pdf", "a_rm_-rf_x.pdf"),
    ("trailing.", "trailing"),
    ("inbox/../../x.pdf", "x.pdf"),
    (None, "file"),
    (7, "file"),
])
def test_safe_name(given, stored):
    out = attach.safe_name(given)
    assert out == stored
    assert "/" not in out and "\\" not in out and not out.startswith(".") and out == attach.safe_name(out)


def test_safe_name_is_bounded_and_keeps_the_extension():
    out = attach.safe_name("x" * 500 + ".pdf")
    assert len(out) == attach.MAX_NAME and out.endswith(".pdf")
    assert len(attach.safe_name("y" * 500)) == attach.MAX_NAME
    assert attach.safe_name("a." + "z" * 300) == ("a." + "z" * 300)[: attach.MAX_NAME]


def test_message_text_and_back():
    items = [("inbox/a.pdf", 10), ("inbox/b c.csv", 2048)]
    text = attach.with_attachments("Read these.\n", items)
    assert text == f"Read these.\n\n{attach.HEADER}\n- inbox/a.pdf (10 bytes)\n- inbox/b c.csv (2048 bytes)"
    assert attach.split_attachments(text) == ("Read these.", [{"path": "inbox/a.pdf", "size": 10}, {"path": "inbox/b c.csv", "size": 2048}])
    only = attach.with_attachments("", items[:1])
    assert attach.split_attachments(only) == ("", [{"path": "inbox/a.pdf", "size": 10}])
    # Text that merely looks similar is left as text.
    for plain in ["no files", attach.HEADER, f"x {attach.HEADER}\n- inbox/a.pdf (1 bytes)", f"{attach.HEADER}\n- ../a.pdf (1 bytes)",
                  f"{attach.HEADER}\n- inbox/a.pdf (1 bytes)\nmore text"]:
        assert attach.split_attachments(plain) == (plain, [])
    with pytest.raises(attach.AttachError):
        attach.with_attachments({"structured": 1}, items)


# ---------- the upload route ----------


def test_upload_needs_the_token_the_host_and_a_post(server, session):  # noqa: F811
    route = f"/api/attach?addr={session['root'].id}&name=a.pdf"
    assert _upload(server, route, PDF, token=False)[0] == 401
    assert _upload(server, route, PDF, token="wrong")[0] == 401
    assert _upload(server, route, PDF, host="evil.example")[0] == 421
    assert _req(server, "GET", route)[0] == 400                    # no such GET route
    assert _req(server, "GET", route, token=False)[0] == 401
    assert not (_box(session) / "inbox").exists()
    status, out = _upload(server, route, PDF)
    assert status == 200 and out == {"ok": True, "path": "inbox/a.pdf", "name": "a.pdf", "size": len(PDF)}
    assert (_box(session) / "inbox" / "a.pdf").read_bytes() == PDF


def test_an_upload_lands_in_the_inbox_whatever_it_is_called(server, session):  # noqa: F811
    box, addr = _box(session), session["root"].id
    outside = box.parent / "outside-marker"
    names = ["../../etc/passwd", "/etc/passwd", "..%2f..%2fx", ".profile", "a\x00b", "", "x" * 400 + ".bin",
             "..", "inbox/../../y", "C:\\boot.ini", "sub/dir/z.txt"]
    from urllib.parse import quote

    for name in names:
        status, out = _upload(server, f"/api/attach?addr={addr}&name={quote(name, safe='')}", b"data")
        assert status == 200, name
        stored = box / out["path"]
        assert stored.parent == (box / "inbox").resolve() and stored.read_bytes() == b"data"
        assert out["name"] == stored.name and not stored.name.startswith(".") and len(stored.name) <= attach.MAX_NAME
    # Nothing appeared anywhere but the inbox.
    assert {p.name for p in box.iterdir()} - {".hylo"} == {"inbox"}
    assert not outside.exists() and not list((box / "inbox").glob(".upload-*"))
    assert all(p.is_file() and not p.is_symlink() for p in (box / "inbox").iterdir())


def test_a_name_already_taken_gets_a_number(server, session):  # noqa: F811
    addr = session["root"].id
    got = [_upload(server, f"/api/attach?addr={addr}&name=report.pdf", f"v{i}".encode())[1]["path"] for i in range(3)]
    assert got == ["inbox/report.pdf", "inbox/report-2.pdf", "inbox/report-3.pdf"]
    assert (_box(session) / "inbox" / "report.pdf").read_bytes() == b"v0"       # the first is not replaced
    assert _upload(server, f"/api/attach?addr={addr}&name=notes", b"x")[1]["path"] == "inbox/notes"
    assert _upload(server, f"/api/attach?addr={addr}&name=notes", b"x")[1]["path"] == "inbox/notes-2"


def test_an_inbox_that_leads_elsewhere_is_refused(server, session, tmp_path):  # noqa: F811
    box, addr = _box(session), session["root"].id
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    box.mkdir(parents=True, exist_ok=True)
    os.symlink(elsewhere, box / "inbox")
    status, out = _upload(server, f"/api/attach?addr={addr}&name=a.pdf", PDF)
    assert status == 400 and "inbox" in out["error"] and list(elsewhere.iterdir()) == []
    (box / "inbox").unlink()
    (box / "inbox").write_text("a file, not a folder")
    assert _upload(server, f"/api/attach?addr={addr}&name=a.pdf", PDF)[0] == 400
    (box / "inbox").unlink()
    # A link inside the inbox with the wanted name is not written through.
    (box / "inbox").mkdir()
    target = tmp_path / "target.txt"
    target.write_text("untouched")
    os.symlink(target, box / "inbox" / "a.pdf")
    status, out = _upload(server, f"/api/attach?addr={addr}&name=a.pdf", PDF)
    assert status == 200 and out["path"] == "inbox/a-2.pdf" and target.read_text() == "untouched"


def test_upload_size_caps(session):  # noqa: F811
    web = WebServer(lambda _at: session["view"], port=0, max_attachment_bytes=1000, max_message_attachment_bytes=1500).start()
    try:
        addr = session["root"].id
        status, out = _upload(web, f"/api/attach?addr={addr}&name=big.bin", b"x" * 1001)
        assert status == 413 and "larger" in out["error"]
        assert not (_box(session) / "inbox" / "big.bin").exists()
        assert _upload(web, f"/api/attach?addr={addr}&name=a.bin", b"x" * 1000)[0] == 200
        assert _upload(web, f"/api/attach?addr={addr}&name=b.bin", b"y" * 1000)[0] == 200
        # Each fits; together they are over the cap for one message.
        both = {"addr": addr, "body": "two", "attachments": ["inbox/a.bin", "inbox/b.bin"]}
        status, out = _req(web, "POST", "/api/send", body=both)
        assert status == 413 and "together" in out["error"]
        assert _req(web, "POST", "/api/send", body={**both, "attachments": ["inbox/a.bin"]})[0] == 200
        assert _req(web, "GET", "/api/meta")[1]["attach"] == {"max_file": 1000, "max_message": 1500}
        # No length, no upload.
        conn = http.client.HTTPConnection("127.0.0.1", web.port, timeout=5)
        conn.putrequest("POST", f"/api/attach?addr={addr}&name=c.bin")
        conn.putheader("X-Hylo-Token", web.token)
        conn.endheaders()
        assert conn.getresponse().status == 411
        conn.close()
        # A body longer than it said is read only as far as it said.
        status, out = _upload(web, f"/api/attach?addr={addr}&name=d.bin", b"z" * 50, headers={"Content-Length": "20"})
        assert status == 200 and (_box(session) / "inbox" / "d.bin").read_bytes() == b"z" * 20
    finally:
        web.stop()


def test_upload_to_no_agent_or_an_ended_one_is_refused(server, session):  # noqa: F811
    assert _upload(server, "/api/attach?addr=nope&name=a.pdf", PDF)[0] == 400
    assert _upload(server, "/api/attach?name=a.pdf", PDF)[0] == 400
    assert _upload(server, "/api/attach?addr=@user&name=a.pdf", PDF)[0] == 400
    _req(server, "POST", "/api/terminate", body={"addr": session["b"].id})
    status, out = _upload(server, f"/api/attach?addr={session['b'].id}&name=a.pdf", PDF)
    assert status == 400 and "ended" in out["error"]


# ---------- the message ----------


def test_a_message_names_its_attachments_and_the_journal_keeps_them(server, session):  # noqa: F811
    view, addr = session["view"], session["b"].id
    one = _upload(server, f"/api/attach?addr={addr}&name=paper.pdf", PDF)[1]["path"]
    two = _upload(server, f"/api/attach?addr={addr}&name=data.csv", b"a,b\n1,2\n")[1]["path"]
    status, out = _req(server, "POST", "/api/send", body={"addr": addr, "body": "Summarise these.", "attachments": [one, two]})
    assert status == 200 and out["ok"]
    want = f"Summarise these.\n\n{attach.HEADER}\n- inbox/paper.pdf ({len(PDF)} bytes)\n- inbox/data.csv (8 bytes)"
    # What the agent receives...
    assert _wait(lambda: any(e["body"] == want for e in view.inbox(addr)["inbox"]))
    # ...and what the chat shows, live and in a replay of the journal.
    assert any(e["kind"] == "user_input" and e["text"] == want for e in view.events(addr)["events"])
    session["rt"]._journal.flush()
    replay = SessionView.replay_session(session["dir"])
    texts = [e["text"] for e in replay.events(addr)["events"] if e["kind"] == "user_input"]
    assert attach.split_attachments(texts[-1]) == (
        "Summarise these.", [{"path": "inbox/paper.pdf", "size": len(PDF)}, {"path": "inbox/data.csv", "size": 8}])
    # Files alone are a message too; nothing at all is not.
    assert _req(server, "POST", "/api/send", body={"addr": addr, "body": "", "attachments": [one]})[0] == 200
    assert _req(server, "POST", "/api/send", body={"addr": addr, "body": "", "attachments": []})[0] == 400
    assert _req(server, "POST", "/api/send", body={"addr": addr, "body": ""})[0] == 400
    assert _req(server, "POST", "/api/send", body={"addr": addr, "body": "plain", "attachments": []})[0] == 200


def test_a_message_can_only_attach_files_in_its_agents_inbox(server, session, tmp_path):  # noqa: F811
    box, addr = _box(session), session["root"].id
    good = _upload(server, f"/api/attach?addr={addr}&name=ok.pdf", PDF)[1]["path"]
    (box / "elsewhere.txt").write_text("in the sandbox, not the inbox")
    (box / "inbox" / "sub").mkdir()
    (box / "inbox" / "sub" / "deep.txt").write_text("x")
    (box / "inbox" / ".hidden").write_text("x")
    secret = tmp_path / "secret.txt"
    secret.write_text("private")
    os.symlink(secret, box / "inbox" / "link.txt")
    before = len(session["view"].inbox(addr)["inbox"])
    bad = [
        ["../secret.txt"], ["inbox/../elsewhere.txt"], ["elsewhere.txt"], [str(secret)], ["/etc/passwd"], ["inbox/sub/deep.txt"],
        ["inbox/.hidden"], ["inbox/link.txt"], ["inbox/missing.pdf"], ["inbox/"], ["inbox"], [""], [7], [None], [["inbox/ok.pdf"]],
        ["inbox/ok.pdf\x00"], ["inbox\\ok.pdf"], [good, good], "inbox/ok.pdf", {"path": good}, [good] * 21,
    ]
    for attachments in bad:
        status, out = _req(server, "POST", "/api/send", body={"addr": addr, "body": "x", "attachments": attachments})
        assert status == 400, attachments
        assert "private" not in json.dumps(out)
    assert len(session["view"].inbox(addr)["inbox"]) == before          # none of them was sent
    # Another agent's inbox is not this one's... unless they share a workspace, as here.
    assert _req(server, "POST", "/api/send", body={"addr": addr, "body": "x", "attachments": [good]})[0] == 200
    assert _req(server, "POST", "/api/send", body={"addr": addr, "body": {"k": 1}, "attachments": [good]})[0] == 400


# ---------- replays ----------


def test_a_replay_takes_no_upload(session):  # noqa: F811
    session["rt"]._journal.flush()
    web = WebServer(ReplayCache(session["dir"]).at, port=0, live=False).start()
    try:
        route = f"/api/attach?addr={session['root'].id}&name=a.pdf"
        status, out = _upload(web, route, PDF)
        assert status == 403 and "read-only" in out["error"]
        assert _upload(web, route, PDF, token=False)[0] == 401
        assert _req(web, "POST", "/api/send", body={"addr": session["root"].id, "body": "x", "attachments": ["inbox/a.pdf"]})[0] == 403
        assert not (_box(session) / "inbox").exists()
        with pytest.raises(Exception):
            SessionView.replay_session(session["dir"]).attach(session["root"].id, "a.pdf", None, 0, limit=10)
    finally:
        web.stop()


# ---------- reading a file back, a piece at a time ----------


def test_raw_files_are_sent_whole_and_typed(server, session):  # noqa: F811
    box = _box(session)
    box.mkdir(parents=True, exist_ok=True)
    big = os.urandom(3 * 1024 * 1024 + 17)
    (box / "big.pdf").write_bytes(big)
    (box / "page.html").write_text("<script>alert(1)</script>")
    res, data = _raw(server, f"/api/files/raw?addr={session['root'].id}&path=big.pdf")
    assert res.status == 200 and data == big
    assert res.getheader("Content-Type") == "application/pdf" and res.getheader("Content-Length") == str(len(big))
    assert res.getheader("X-Content-Type-Options") == "nosniff" and res.getheader("Cache-Control") == "no-store"
    res, data = _raw(server, f"/api/files/raw?addr={session['root'].id}&path=page.html")
    assert res.getheader("Content-Type") == "application/octet-stream"          # never served as a page
    assert _req(server, "GET", f"/api/files/raw?addr={session['root'].id}&path=../../etc/passwd")[0] == 400
    assert _req(server, "GET", f"/api/files/raw?addr={session['root'].id}&path=missing.pdf")[0] == 400
    # A rewritten file is the new one on the next read.
    (box / "big.pdf").write_bytes(PDF)
    assert _raw(server, f"/api/files/raw?addr={session['root'].id}&path=big.pdf")[1] == PDF


def test_raw_limit(server, session, monkeypatch):  # noqa: F811
    from hylo.web import files

    box = _box(session)
    box.mkdir(parents=True, exist_ok=True)
    (box / "a.pdf").write_bytes(b"x" * 2000)
    monkeypatch.setattr(files, "RAW_LIMIT", 1000)
    status, out = _req(server, "GET", f"/api/files/raw?addr={session['root'].id}&path=a.pdf")
    assert status == 400 and "larger" in out["error"]


# ---------- through the hub ----------


@pytest.fixture
def hub(session, tmp_path):  # noqa: F811
    session["rt"]._journal.flush()
    store = session["dir"].parent.parent
    records = tmp_path / "records"
    records.mkdir()
    box = _box(session)
    box.mkdir(parents=True, exist_ok=True)
    (box / "report.pdf").write_bytes(PDF)
    export_session(session["dir"], records / "run1", store_dir=store, archive=True)
    backend = FakeSessions()
    backend.launch("hylo-live01", store)
    h = Hub(store_dir=store, records_dir=records, sessions=backend, work_dir=tmp_path / "work",
            logins=EngineLogins(path=str(tmp_path / "none")))
    web = HubServer(h, port=0, max_attachment_bytes=600_000).start()
    rt, _daemon = backend.live["hylo-live01"]
    root = rt.root_addr
    yield {"web": web, "hub": h, "backend": backend, "rt": rt, "root": root, "box": rt.sandbox_of(root), "session": session}
    web.stop()
    backend.close()
    h.close()


def test_upload_and_send_through_the_hub(hub):
    web, addr, box = hub["web"], hub["root"].id, hub["box"]
    route = f"/s/hylo-live01/api/attach?addr={addr}&name=..%2F..%2Fpaper.pdf"
    assert _upload(web, route, PDF, token=False)[0] == 401
    assert _upload(web, route, PDF, host="evil.example")[0] == 421
    assert _req(web, "GET", route)[0] == 400
    data = os.urandom(500_000)                       # several pieces through the proxy
    status, out = _upload(web, route, data)
    assert status == 200 and out["path"] == "inbox/paper.pdf"
    assert (box / "inbox" / "paper.pdf").read_bytes() == data
    assert {p.name for p in box.iterdir()} - {".hylo"} == {"inbox"}
    # The hub has a cap of its own, checked before anything is forwarded.
    status, out = _upload(web, route, b"x" * 600_001)
    assert status == 413 and sorted(p.name for p in (box / "inbox").iterdir()) == ["paper.pdf"]
    # The daemon's refusals come back as they are.
    assert _upload(web, "/s/hylo-live01/api/attach?addr=nope&name=a", b"x")[0] == 400
    status, out = _req(web, "POST", "/s/hylo-live01/api/send", body={"addr": addr, "body": "read it", "attachments": ["inbox/paper.pdf"]})
    assert status == 200
    events = _req(web, "GET", f"/s/hylo-live01/api/events?addr={addr}")[1]["events"]
    assert attach.split_attachments([e["text"] for e in events if e["kind"] == "user_input"][-1])[1] == [{"path": "inbox/paper.pdf", "size": 500_000}]
    assert _req(web, "POST", "/s/hylo-live01/api/send", body={"addr": addr, "body": "x", "attachments": ["../x"]})[0] == 400
    # And the file reads back through the hub, whole.
    res, got = _raw(web, f"/s/hylo-live01/api/files/raw?addr={addr}&path=inbox/paper.pdf")
    assert res.status == 200 and got == data and res.getheader("Content-Type") == "application/pdf"
    assert res.getheader("Content-Length") == "500000" and res.getheader("X-Content-Type-Options") == "nosniff"


def test_replays_and_records_take_no_upload_through_the_hub(hub):
    web, session = hub["web"], hub["session"]  # noqa: F811
    addr = session["root"].id
    rid = next(r["id"] for r in _req(web, "GET", "/hub/api/records")[1]["records"] if r["kind"] == "archive")
    for base in ("/s/s1", f"/r/{rid}"):
        route = f"{base}/api/attach?addr={addr}&name=a.pdf"
        assert _upload(web, route, PDF)[0] == 403, base
        assert _upload(web, route, PDF, token=False)[0] == 401, base
        assert _req(web, "POST", f"{base}/api/send", body={"addr": addr, "body": "x", "attachments": ["inbox/a.pdf"]})[0] == 403
        # Reading is allowed: the same document, from the store and from the record.
        res, got = _raw(web, f"{base}/api/files/raw?addr={addr}&path=report.pdf")
        assert res.status == 200 and got == PDF and res.getheader("Content-Type") == "application/pdf", base
    assert not (_box(session) / "inbox").exists()
    assert _upload(web, "/s/unknown/api/attach?addr=x&name=a", b"x")[0] == 404


def test_a_record_shows_the_attachment_as_part_of_the_message(hub, tmp_path):
    web, backend, addr, box = hub["web"], hub["backend"], hub["root"].id, hub["box"]
    path = _upload(web, f"/s/hylo-live01/api/attach?addr={addr}&name=paper.pdf", PDF)[1]["path"]
    _req(web, "POST", "/s/hylo-live01/api/send", body={"addr": addr, "body": "read it", "attachments": [path]})
    assert _wait(lambda: any(e["kind"] == "user_input" for e in _req(web, "GET", f"/s/hylo-live01/api/events?addr={addr}")[1]["events"]))
    backend.stop("hylo-live01")
    # Finished: the hub replays it, message, attachment and file.
    events = _req(web, "GET", f"/s/hylo-live01/api/events?addr={addr}")[1]["events"]
    text = [e["text"] for e in events if e["kind"] == "user_input"][-1]
    assert attach.split_attachments(text) == ("read it", [{"path": "inbox/paper.pdf", "size": len(PDF)}])
    assert _raw(web, f"/s/hylo-live01/api/files/raw?addr={addr}&path=inbox/paper.pdf")[1] == PDF
    assert _upload(web, f"/s/hylo-live01/api/attach?addr={addr}&name=late.pdf", PDF)[0] == 403
    assert sorted(p.name for p in (box / "inbox").iterdir()) == ["paper.pdf"]
    assert shutil.which("true")  # (nothing here runs a program on the file)


# ---------- uploads whose message does not go out ----------


def test_a_send_that_fails_takes_its_uploads_with_it(server, session):  # noqa: F811
    box, addr = _box(session), session["b"].id
    kept = _upload(server, f"/api/attach?addr={addr}&name=kept.pdf", PDF)[1]["path"]
    assert _req(server, "POST", "/api/send", body={"addr": addr, "body": "first", "attachments": [kept]})[0] == 200
    one = _upload(server, f"/api/attach?addr={addr}&name=one.pdf", PDF)[1]["path"]
    two = _upload(server, f"/api/attach?addr={addr}&name=two.pdf", PDF)[1]["path"]
    _req(server, "POST", "/api/terminate", body={"addr": addr})
    status, out = _req(server, "POST", "/api/send", body={"addr": addr, "body": "second", "attachments": [one, two, kept]})
    assert status == 400 and "ended" in out["error"]
    # What that send had uploaded is gone; what an earlier message carried is not.
    assert sorted(p.name for p in (box / "inbox").iterdir()) == ["kept.pdf"]


def test_discard_removes_only_uploads_that_were_never_sent(server, session):  # noqa: F811
    box, addr = _box(session), session["root"].id
    sent = _upload(server, f"/api/attach?addr={addr}&name=sent.pdf", PDF)[1]["path"]
    assert _req(server, "POST", "/api/send", body={"addr": addr, "body": "x", "attachments": [sent]})[0] == 200
    pending = _upload(server, f"/api/attach?addr={addr}&name=pending.pdf", PDF)[1]["path"]
    (box / "inbox" / "agents-own.txt").write_text("written by the agent")
    route = "/api/attach/discard"
    body = {"addr": addr, "attachments": [pending, sent, "inbox/agents-own.txt"]}
    assert _req(server, "POST", route, token=False, body=body)[0] == 401
    assert _req(server, "POST", route, host="evil.example", body=body)[0] == 421
    assert _req(server, "GET", f"{route}?addr={addr}")[0] == 400
    assert sorted(p.name for p in (box / "inbox").iterdir()) == ["agents-own.txt", "pending.pdf", "sent.pdf"]
    status, out = _req(server, "POST", route, body=body)
    assert status == 200 and out == {"ok": True, "removed": ["inbox/pending.pdf"]}
    assert sorted(p.name for p in (box / "inbox").iterdir()) == ["agents-own.txt", "sent.pdf"]
    assert _req(server, "POST", route, body=body)[0] == 400                              # it is gone: nothing to name
    assert _req(server, "POST", route, body={"addr": addr, "attachments": [sent]})[1]["removed"] == []
    for bad in [["../x"], ["/etc/passwd"], ["inbox/../x"], "inbox/sent.pdf", [7], None]:
        assert _req(server, "POST", route, body={"addr": addr, "attachments": bad})[0] == 400, bad
    assert _req(server, "POST", route, body={"addr": "nope", "attachments": []})[0] == 400
    assert sorted(p.name for p in (box / "inbox").iterdir()) == ["agents-own.txt", "sent.pdf"]


def test_discard_through_the_hub_and_not_on_a_replay(hub):
    web, addr, box = hub["web"], hub["root"].id, hub["box"]
    path = _upload(web, f"/s/hylo-live01/api/attach?addr={addr}&name=draft.pdf", PDF)[1]["path"]
    assert _req(web, "POST", "/s/hylo-live01/api/attach/discard", token=False, body={"addr": addr, "attachments": [path]})[0] == 401
    status, out = _req(web, "POST", "/s/hylo-live01/api/attach/discard", body={"addr": addr, "attachments": [path]})
    assert status == 200 and out["removed"] == [path] and not (box / "inbox" / "draft.pdf").exists()
    session = hub["session"]  # noqa: F811
    assert _req(web, "POST", "/s/s1/api/attach/discard", body={"addr": session["root"].id, "attachments": []})[0] == 403
