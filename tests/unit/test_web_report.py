"""Reporting a problem: the extension's ``report`` field, the scrubber,
the address of a new issue, and the hub's ``POST /hub/api/report``.
Nothing here opens the address or reaches the network: the address is
taken apart and read."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from hylo.toolbase import Catalog, ToolkitInfo
from hylo.web import report
from hylo.web.curation import Curation
from hylo.web.ext import ExtensionError, load_extension
from hylo.web.hub import Hub, HubError, HubServer
from hylo.web.logins import EngineLogins
from hylo.web.report import scrub
from tests.unit.test_web import _req
from tests.unit.test_web_hub import FakeSessions, _make_ext

TRACKER = "https://tracker.example.org/lab/bench/issues/new"


def _parts(url: str) -> tuple[str, str, str]:
    """(base, title, body) of a built address."""
    split = urlsplit(url)
    q = parse_qs(split.query, keep_blank_values=True)
    assert set(q) == {"title", "body"}, q
    return f"{split.scheme}://{split.netloc}{split.path}", q["title"][0], q["body"][0]


# ---------- the manifest field ----------


def _ext(tmp_path: Path, report_field, name="x"):
    return load_extension(_make_ext(tmp_path / name, {"id": "lab", "name": "Lab Bench", "toolkits": ["lab"], "report": report_field}))


def test_report_field_is_read_and_its_label_defaults(tmp_path):
    ext = _ext(tmp_path, {"url": TRACKER})
    assert ext.report == {"url": TRACKER, "label": "Report a problem"}
    assert ext.public()["report"] == {"label": "Report a problem"}     # the address is the hub's to build
    ext = _ext(tmp_path, {"url": TRACKER, "label": "  Tell   us  "}, "y")
    assert ext.report["label"] == "Tell us"
    plain = load_extension(_make_ext(tmp_path / "z", {"id": "z"}))
    assert plain.report is None and plain.public()["report"] is None


@pytest.mark.parametrize("bad", [
    "text", [], {"label": "x"}, {"url": TRACKER, "extra": 1},
    {"url": "http://tracker.example.org/issues/new"},                 # not https
    {"url": "https://user:pw@tracker.example.org/issues/new"},        # credentials
    {"url": "https://user@tracker.example.org/issues/new"},
    {"url": "https://tracker.example.org:8443/issues/new"},           # a port
    {"url": "https://127.0.0.1/issues/new"}, {"url": "https://[::1]/issues/new"},
    {"url": "https://localhost/issues/new"}, {"url": "https://intranet/issues/new"},
    {"url": "https://tracker.example.org/issues/new?labels=bug"},     # a query of its own
    {"url": "https://tracker.example.org/issues/new#x"},
    {"url": "https://tracker.example.org"},                           # no path
    {"url": "https://tracker.example.org/issues new"},
    {"url": "https://tracker.example.org/issues/<new>"},
    {"url": "javascript:alert(1)"}, {"url": "//tracker.example.org/x"}, {"url": "https:///x"},
    {"url": "https://tracker.example.org/" + "a" * 300},
    {"url": "https://-bad.example.org/x"}, {"url": "https://tracker.example.org\n/x"},
    {"url": TRACKER, "label": ""}, {"url": TRACKER, "label": "two\nlines"}, {"url": TRACKER, "label": "x" * 41},
    {"url": TRACKER, "label": "<b>bold</b>"}, {"url": TRACKER, "label": 5}, {"url": 5},
])
def test_report_field_refuses_what_is_not_a_plain_public_https_page(tmp_path, bad):
    with pytest.raises(ExtensionError):
        _ext(tmp_path, bad)


# ---------- the scrubber ----------


HOME_CASES = [
    "cannot create /Users/someone/project: Permission denied",
    "cannot create /home/someone/project: Permission denied",
    "/var/home/someone/x.txt is missing",
    "No such file: '/Users/someone/Library/Application Support/x.json'",
    'open("/home/someone/p")',
    "C:\\Users\\someone\\AppData\\Local\\x.log missing",
    "c:/users/someone/x missing",
    "\\\\fileserver\\someone\\share\\x",
    "~/project/notes.md",
    "~someone/project",
    "PATH=/usr/local/bin:/Users/someone/.local/bin",
    "file:///Users/someone/x.html",
]


@pytest.mark.parametrize("text", HOME_CASES)
def test_paths_with_a_name_in_them_are_taken_out(text):
    out = scrub(text)
    assert "someone" not in out, out
    assert "<path>" in out or "<url>" in out, out


def test_a_home_folder_with_spaces_goes_whole():
    for text in ("/Users/Some One/project/run is missing", "C:\\Users\\Some One\\x.txt is missing"):
        out = scrub(text)
        assert "Some" not in out and "One" not in out, out


def test_every_path_of_two_segments_goes_and_words_with_slashes_stay():
    assert scrub("ran /opt/project/session.py and /usr/bin/env") == "ran <path> and <path>"
    assert scrub("(/opt/x/y), [/srv/a/b]") == "(<path>), [<path>]"
    assert scrub("cannot open /opt/x/y.") == "cannot open <path>."
    # one segment, inside a word, a fraction, a rate: kept
    for kept in ("Please run /login", "and/or", "1/2", "N/A", "12 MB/s", "TCP/IP", "src/hylo/web"):
        assert scrub(kept) == kept, kept


def test_addresses_keep_only_a_public_host():
    assert scrub("see https://inspirehep.net/api/x?q=1.") == "see https://inspirehep.net/...."
    assert scrub("at https://example.org") == "at https://example.org"
    for private in ("http://127.0.0.1:8765/?token=abcdefghijklmnopqrstuvwx", "http://localhost:3000/x",
                    "https://user:pw@example.org/x", "http://machine.local/x", "http://10.0.0.5/x",
                    "ftp://example.org/x", "ssh://git@example.org/x", "file:///etc/passwd", "https://intranet/x"):
        out = scrub(f"[{private}]")
        assert out == "[<url>]", (private, out)


def test_email_addresses_go():
    assert scrub("ask someone.else+tag@example.co.uk now") == "ask <email> now"
    assert scrub("git@example.org:owner/repo") .startswith("<email>")
    # a release name with an @ is not one
    assert scrub("lab@0.13.2 ok") == "lab@0.13.2 ok"


@pytest.mark.parametrize("text,secret", [
    ("ANTHROPIC_API_KEY=sk-ant-api03-abcdefghijklmnopqrstuvwxyz", "sk-ant"),
    ("key sk-ant-api03-Zx9_abcdefghijklmnopqrstu was refused", "Zx9_"),
    ("OPENAI_API_KEY='sk-proj-abcdefghijklmnopqrst'", "proj-abc"),
    ("token ghp_abcdefghijklmnopqrstuvwxyz0123 bad", "ghp_"),
    ("github_pat_11ABCDEFG0123456789_abcdefghijklmnop", "github_pat_"),
    ("AKIAABCDEFGHIJKLMNOP leaked", "AKIA"),
    ("AIzaSyA-abcdefghijklmnopqrstuvwxyz012345", "AIza"),
    ("hf_abcdefghijklmnopqrstuvwxyz", "hf_"),
    ("xoxb-1234567890-abcdefghij", "xoxb"),
    ("glpat-abcdefghijklmnopqrst", "glpat"),
    ("Authorization: Bearer abc.def.ghi1234", "abc.def"),
    ("auth Basic dXNlcjpwYXNzd29yZA==", "dXNlcjp"),
    ('{"api_key": "hunter2hunter2"}', "hunter2"),
    ("password=correct-horse", "correct-horse"),
    ("client_secret: s3cr3t", "s3cr3t"),
    ("session_id=abc123def", "abc123def"),
    ("Cookie: sid=xyz", "sid=xyz"),
    ("jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36", "eyJ"),
    ("the hub at ?token=Qk3xZ9vB2mN8pL4rT6yW1sD5fG7hJ0kA", "Qk3xZ9"),
    ("opaque Qk3xZ9vB2mN8pL4rT6yW1sD5fG7hJ0kA trailing", "Qk3xZ9"),
    ("hex 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08", "9f86d0"),
    ("-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\n-----END OPENSSH PRIVATE KEY-----", "b3Blbn"),
    ("-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA (cut off)", "MIIE"),
])
def test_keys_and_tokens_go(text, secret):
    out = scrub(text)
    assert secret not in out, out
    assert "<redacted>" in out, out


def test_names_that_look_like_secrets_keep_harmless_values():
    assert scrub("max_tokens: 4096") == "max_tokens: 4096"
    assert scrub("(API_KEY=abc123xyz) and [token=q1w2e3]") == "(API_KEY=<redacted>) and [token=<redacted>]"
    assert scrub("auth: true") == "auth: true"
    assert scrub("api_key: missing") == "api_key: missing"
    assert scrub("Authorization: Bearer abcdefghij") == "Authorization: Bearer <redacted>"


def test_model_names_versions_and_words_stay():
    for kept in ("model claude-sonnet-4-5-20250929 not found", "gpt-4o-2024-08-06", "hylo 0.4.4, Python 3.12.13",
                 "ModuleNotFoundError: No module named 'yaml'", "MadGraph5_aMC@NLO 3.6.0", "internationalization",
                 "podman version 5.3.1", "Error: vm did not come up", "429 Too Many Requests"):
        assert scrub(kept) == kept, kept


def test_given_secrets_and_names_go_wherever_they_are():
    token = "Qk3xZ9vB2mN8pL4rT6yW1s"
    out = scrub(f"x{token}y and someone's-machine and someone",
                secrets=[token], words=["someone", "someones-mbp"])
    assert token not in out and "someone" not in out, out
    assert scrub("ab", secrets=["ab"]) == "ab"                  # too short to be one: kept
    assert scrub("someoneelse", words=["someone"]) == "someoneelse"    # whole words only
    # a folder given: it and the path after it, as one, spaces in its name too
    assert scrub("cannot write /data/x y/project/a.txt: no", secrets=["/data/x y"]) == "cannot write <path>: no"
    assert scrub("at C:\\data\\me\\x.txt", secrets=["C:\\data\\me"]) == "at <path>"


def test_ids_and_addresses():
    assert scrub("session 123e4567-e89b-12d3-a456-426614174000 ended") == "session <id> ended"
    assert scrub("from 192.168.1.20 to 127.0.0.1 and 0.0.0.0") == "from <ip> to 127.0.0.1 and 0.0.0.0"
    assert scrub("not an address 999.1.1.1") == "not an address 999.1.1.1"


def test_control_characters_and_reordering_go_and_lines_stay():
    assert scrub("a\x1b[31mred\x1b[0m\r\nb\u202ec\x00d\te") == "a[31mred[0m\nbcd\te"


def test_the_marks_are_not_scrubbed_again():
    # a kept host, then a path rule, then the opaque rule: each sees only what is left
    assert scrub("https://example.org/a/b /opt/a/b") == "https://example.org/... <path>"


def test_a_long_text_keeps_its_head_and_tail():
    out = scrub("start " + "word " * 1000 + " end", limit=300)
    assert out.startswith("start") and out.endswith("end") and "\n...\n" in out and len(out) <= 300


def test_nothing_of_a_mixed_error_survives():
    text = (
        "Traceback (most recent call last):\n"
        '  File "/Users/someone/project/.venv/lib/python3.12/site-packages/x.py", line 3\n'
        "RuntimeError: login for someone@example.org failed with sk-ant-api03-abcdefghijklmnopqrstuvwx "
        "at http://127.0.0.1:8765/?token=abcdefghijklmnopqrstuvwx (C:\\Users\\someone\\x)"
    )
    out = scrub(text, words=["someone"])
    for leak in ("someone", "sk-ant", "token=", "8765", "example.org", "Users"):
        assert leak not in out, (leak, out)
    assert out.startswith("Traceback (most recent call last):\n  File \"<path>\", line 3\nRuntimeError: login for <email>")


# ---------- the address ----------


def test_an_address_has_the_template_the_error_and_the_environment():
    url = report.build(TRACKER, who="Lab Bench", title="Could not start: x", error="boom\nsecond line",
                       environment=["Lab Bench: lab 2.1.0", "hylo 9.9.9"], rows=["`engine` (Setup): `missing`"])
    base, title, body = _parts(url)
    assert base == TRACKER and title == "Could not start: x"
    heads = [line for line in body.splitlines() if line.startswith("### ")]
    assert heads == ["### What happened", "### What you expected", "### Steps to reproduce", "### Error"]
    assert "```text\nboom\nsecond line\n```" in body
    assert body.index("<details>") > body.index("### Error")
    assert "<summary>Environment</summary>" in body and body.rstrip().endswith("</details>")
    assert "- Lab Bench: lab 2.1.0\n- hylo 9.9.9\n- Setup check, not in place:\n  - `engine` (Setup): `missing`" in body
    assert body.startswith("<!-- ") and "Lab Bench" in body.split("-->")[0]


def test_an_address_without_an_error_has_no_error_section():
    _, title, body = _parts(report.build(TRACKER, who="Lab", environment=["hylo 1"]))
    assert title == "" and "### Error" not in body and "- hylo 1" in body


def test_a_fence_in_the_error_does_not_end_its_block():
    _, _, body = _parts(report.build(TRACKER, who="Lab", error="a\n```\nb"))
    assert "````text\na\n```\nb\n````" in body


def test_a_long_report_loses_the_environment_first_and_never_the_template():
    rows = [f"`row {i}` (Group): `{'detail ' * 15}`" for i in range(20)]
    env = [f"line {i} " + "x" * 200 for i in range(10)]
    error = "\u00e9" * 3000                                 # 9 characters each, encoded... twice over
    for limit in (6000, 3000, 1200):
        url = report.build(TRACKER, who="Lab", title="t" * 300, error=error, environment=env, rows=rows, limit=limit)
        assert len(url) <= limit, (limit, len(url))
        _, title, body = _parts(url)
        assert all(h in body for h in ("### What happened", "### What you expected", "### Steps to reproduce"))
    # at the default limit the rows went first, and their count is said
    _, _, body = _parts(report.build(TRACKER, who="Lab", environment=["hylo 1"], rows=rows * 3, error="short"))
    assert "and " in body and "more" in body and "```text\nshort\n```" in body
    # the title is cut to a line
    _, title, _ = _parts(report.build(TRACKER, who="Lab", title="t " * 200))
    assert len(title) <= report.MAX_TITLE


def test_every_character_is_encoded():
    url = report.build(TRACKER, who="Lab", title="a&b=c#d e", error="x?y&z")
    assert " " not in url and "#" not in url.split("?", 1)[1] and url.count("&") == 1
    assert _parts(url)[1] == "a&b=c#d e"


def test_client_words_are_plain_names_or_nothing():
    assert report.client_word("Firefox 128") == "Firefox 128"
    assert report.client_word(" macOS ") == "macOS"
    for bad in (None, 5, "", "a" * 40, "<script>", "x\ny", "/Users/someone", "1abc"):
        assert report.client_word(bad) is None, bad


# ---------- the hub ----------


@pytest.fixture
def labhub(tmp_path, monkeypatch):
    """A hub with an extension that names a tracker, a doctor whose rows
    carry paths and a key, and a catalog with the extension's toolkit."""
    monkeypatch.setattr("getpass.getuser", lambda: "someone")
    monkeypatch.setattr("socket.gethostname", lambda: "someones-laptop.local")
    doctor = tmp_path / "doctor.py"
    doctor.write_text(
        "import json\n"
        "print(json.dumps([\n"
        "  {'name': 'engine', 'ok': True, 'detail': '/Users/someone/bin/engine', 'group': 'Programs'},\n"
        "  {'name': 'Mathematica', 'ok': False, 'detail': 'missing at /Applications/Mathematica.app/Contents', 'required': False, 'group': 'Programs'},\n"
        "  {'name': 'Project directory', 'ok': False, 'detail': '/home/someone/work is not writable', 'group': 'Installation'},\n"
        "  {'name': 'Key', 'ok': False, 'detail': 'LAB_KEY=sk-ant-api03-abcdefghijklmnopqrstuvwx refused', 'group': 'Keys'},\n"
        "]))\n"
    )
    ext = load_extension(_make_ext(tmp_path / "ext", {
        "id": "lab", "name": "Lab Bench", "toolkits": ["lab"], "report": {"url": TRACKER},
    }))
    lab = ToolkitInfo(name="lab", version="2.1.0", description="Bench tools.")
    other = ToolkitInfo(name="private-notes-of-someone", version="1.0", description="Not the extension's.")
    hub = Hub(
        store_dir=tmp_path / "store", doctor=[sys.executable, str(doctor)], extensions=[ext],
        sessions=FakeSessions(), work_dir=tmp_path / "work",
        curation=Curation(tmp_path, catalog_loader=lambda: Catalog(toolkits={"lab": lab, "private-notes-of-someone": other}),
                          loadout_names=dict),
        logins=EngineLogins(path=str(tmp_path / "no-engines")),
    )
    yield hub
    hub.close()


def test_the_hub_builds_a_report_with_what_it_knows_and_nothing_private(labhub):
    labhub.curation.catalog()
    labhub.doctor.result()                    # waits for the rows
    out = labhub.report("session-start", "Could not reach /Users/someone/project with token=abcdefghijklmnopqrstuvwx",
                        {"browser": "Firefox 128", "os": "Linux"}, secrets=("hubtoken-1234567890",))
    assert out["label"] == "Report a problem"
    base, title, body = _parts(out["url"])
    assert base == TRACKER
    assert title == "Could not start a session: Could not reach <path> with token=<redacted>"
    assert "- Lab Bench: lab 2.1.0\n" in body
    assert "\n- hylo " in body and "\n- Browser: Firefox 128 on Linux\n" in body and "\n- Hub: " in body
    # the rows not in place, required first, scrubbed, each a code span
    rows = body[body.index("Setup check, not in place:"):].splitlines()[1:4]
    assert rows[0] == "  - `Project directory` (Installation): `<path> is not writable`"
    assert rows[1] == "  - `Key` (Keys): `LAB_KEY=<redacted> refused`"
    assert rows[2] == "  - `Mathematica` (Programs, optional): `missing at <path>`"
    for leak in ("someone", "sk-ant", "abcdefghijklmnop", "private-notes", "/Users", "/home", "engine`"):
        assert leak not in out["url"] and leak not in body, leak


def test_the_hubs_own_token_and_folders_go(labhub, tmp_path):
    token = "Zz9" + "q" * 29
    out = labhub.report("hub", f"failed at {labhub.store_dir} with {token}", {}, secrets=(token,))
    _, title, body = _parts(out["url"])
    assert title == "" and token not in body and str(labhub.store_dir) not in body and str(tmp_path) not in body


def test_the_permanent_link_carries_no_error(labhub):
    _, title, body = _parts(labhub.report("hub", None, None)["url"])
    assert title == "" and "### Error" not in body and "Browser:" not in body


def test_the_report_refuses_what_it_does_not_know(labhub, tmp_path):
    for where in (None, "", "anywhere", 5):
        with pytest.raises(HubError):
            labhub.report(where)
    with pytest.raises(HubError):
        labhub.report("hub", {"not": "text"})
    # a client word that is not one is left out, not refused
    _, _, body = _parts(labhub.report("hub", None, {"browser": "<b>", "os": "/Users/someone"})["url"])
    assert "Browser:" not in body and "someone" not in body
    plain = Hub(store_dir=tmp_path / "s2", sessions=FakeSessions(), work_dir=tmp_path / "w2",
                logins=EngineLogins(path=str(tmp_path / "no-engines")))
    try:
        with pytest.raises(HubError):
            plain.report("hub")
        assert plain.info()["extensions"] == []
    finally:
        plain.close()


def test_the_report_before_the_check_has_run_and_when_it_failed(labhub, tmp_path):
    _, _, body = _parts(labhub.report("hub")["url"])
    assert "- Setup check: not run yet\n" in body
    broken = Hub(store_dir=tmp_path / "s3", doctor=[str(tmp_path / "no-such-check")], extensions=labhub.extensions,
                 sessions=FakeSessions(), work_dir=tmp_path / "w3", logins=EngineLogins(path=str(tmp_path / "no-engines")))
    try:
        broken.doctor.result()
        _, _, body = _parts(broken.report("hub")["url"])
        assert "Setup check: could not run: `the check could not be run: " in body
        assert str(tmp_path) not in body and "<path>" in body
    finally:
        broken.close()


def test_the_report_route_needs_the_token_and_answers_with_the_address(labhub):
    web = HubServer(labhub, port=0).start()
    try:
        status, out = _req(web, "POST", "/hub/api/report", body={"where": "session-start", "error": f"bad {web.token}"})
        assert status == 200 and out["ok"]
        _, title, body = _parts(out["url"])
        assert web.token not in out["url"] and "<redacted>" in title
        status, out = _req(web, "POST", "/hub/api/report", body={"where": "nowhere"})
        assert status == 400
        status, info = _req(web, "GET", "/hub/api/info")
        assert info["extensions"][0]["report"] == {"label": "Report a problem"}
        assert TRACKER not in json.dumps(info)
        import http.client

        conn = http.client.HTTPConnection("127.0.0.1", web.port, timeout=5)
        conn.request("POST", "/hub/api/report", body="{}", headers={"Host": f"127.0.0.1:{web.port}", "Content-Type": "application/json"})
        assert conn.getresponse().status == 401
        conn.close()
    finally:
        web.stop()
