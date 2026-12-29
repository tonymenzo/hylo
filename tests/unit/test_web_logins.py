"""Signing in to an engine from the hub. The engines' CLIs are small
scripts in a temporary directory that print what the real ones print;
the real CLIs and the network are never touched."""

from __future__ import annotations

import json
import logging
import os
import stat
import sys
import time
from pathlib import Path

import pytest

from hylo.web.hub import Hub, HubServer
from hylo.web.logins import (
    ADAPTERS,
    BAD_OUTPUT,
    GENERIC_FAILURE,
    EngineLogins,
    safe_link,
    valid_code,
)
from tests.unit.test_web import _req, _wait
from tests.unit.test_web_hub import FakeSessions

GOOD_CODE = "good#code-4f9a"
API_KEY = "sk-test-0123456789abcdefKEY"
CLAUDE_URL = "https://claude.ai/oauth/authorize?code=true&client_id=abc&state=xyz"
CODEX_URL = "https://auth.openai.com/codex/device"
NOISE = "NOISE-LINE-7c1e"      # printed by the fakes; must never reach a response

FAKE_CLAUDE = r'''
import json, os, subprocess, sys, time
from pathlib import Path
D = Path(__file__).resolve().parent.parent / "state"
args = sys.argv[1:]
with (D / "argv.log").open("a") as fh:
    fh.write(json.dumps(["claude", *args]) + "\n")
mode = (D / "mode").read_text().strip() if (D / "mode").exists() else "ok"
if args == ["auth", "status", "--json"]:
    if os.environ.get("ANTHROPIC_API_KEY"):      # as the real CLI: a key in its environment hides the account
        print(json.dumps({"loggedIn": True, "authMethod": "api_key", "apiKeySource": "ANTHROPIC_API_KEY"})); sys.exit(0)
    on = (D / "claude.in").exists()
    print(json.dumps({"loggedIn": on, "authMethod": (D / "claude.in").read_text() if on else "none", "email": "someone@example.org"}))
    sys.exit(0 if on else 1)
if args == ["auth", "logout"]:
    (D / "claude.in").unlink(missing_ok=True)
    print("Successfully logged out"); sys.exit(0)
if args[:2] == ["auth", "login"] and args[2:] in (["--claudeai"], ["--console"]):
    url = {
        "ok": "URL", "reject": "URL", "hang": "URL",
        "offlist": "https://evil.example/oauth/authorize?x=1",
        "http": "http://claude.ai/oauth/authorize?x=1",
        "creds": "https://user:secret@claude.ai/oauth/authorize",
        "lookalike": "https://claude.ai.evil.example/oauth",
        "port": "https://claude.ai:8443/oauth",
    }.get(mode)
    if args[2] == "--console" and url == "URL":
        url = "https://platform.claude.com/oauth/authorize?code=true"
    elif url == "URL":
        url = "CLAUDE_URL"
    if mode == "hang":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        (D / "pids").write_text(f"{os.getpid()} {child.pid}")
    print("Opening browser to sign in…\nNOISE\nIf the browser didn't open, visit:", flush=True)
    if url is None:          # "nourl": never prints one
        time.sleep(120)
    print(url, flush=True)
    sys.stdout.write("Paste code here if prompted > "); sys.stdout.flush()
    line = sys.stdin.readline()
    with (D / "claude.stdin").open("a") as fh:
        fh.write(line)
    if line.strip() == "GOOD_CODE" and mode != "reject":
        (D / "claude.in").write_text("console" if args[2] == "--console" else "claude.ai")
        print("Login successful."); sys.exit(0)
    print("Login failed: invalid code " + line.strip()); sys.exit(1)
sys.exit(64)
'''.replace("CLAUDE_URL", CLAUDE_URL).replace("GOOD_CODE", GOOD_CODE).replace("NOISE", NOISE)

FAKE_CODEX = r'''
import json, sys, time
from pathlib import Path
D = Path(__file__).resolve().parent.parent / "state"
args = sys.argv[1:]
with (D / "argv.log").open("a") as fh:
    fh.write(json.dumps(["codex", *args]) + "\n")
if args == ["debug", "models"]:
    # As the real CLI: a list whether or not it is signed in (the account's own when it is).
    with (D / "models.asked").open("a") as fh:
        fh.write("in\n" if (D / "codex.in").exists() else "out\n")
    if (D / "models.wait").exists():
        time.sleep(float((D / "models.wait").read_text()))
    if (D / "models.fail").exists() and not (D / "codex.in").exists():
        print("error: could not reach the model service", file=sys.stderr); sys.exit(1)
    names = ["gx-large", "gx-small", "gx-mini"] if (D / "codex.in").exists() else ["gx-large", "gx-small"]
    print(json.dumps({"models": [{"slug": n, "priority": i, "description": n + " model"} for i, n in enumerate(names)]})); sys.exit(0)
if args == ["login", "status"]:
    if (D / "codex.in").exists():
        print((D / "codex.in").read_text()); sys.exit(0)
    print("Not logged in", file=sys.stderr); sys.exit(1)
if args == ["logout"]:
    (D / "codex.in").unlink(missing_ok=True); sys.exit(0)
mode = (D / "mode").read_text().strip() if (D / "mode").exists() else "ok"
if args == ["login", "--device-auth"] and mode == "no-device":
    print("\nWelcome to Codex\nNOISE\nError: Please contact your workspace admin to enable device code authentication. SECRET-DETAIL", file=sys.stderr)
    sys.exit(1)
if args == ["login", "--device-auth"] and mode == "fail":
    print("Error: something else went wrong SECRET-DETAIL", file=sys.stderr); sys.exit(1)
if args == ["login", "--device-auth"]:
    print("\nWelcome to Codex [v\x1b[90m0.0.0\x1b[0m]\nNOISE\n\nFollow these steps to sign in with ChatGPT using device code authorization:\n\n"
          "1. Open this link in your browser and sign in to your account\n   \x1b[94mCODEX_URL\x1b[0m\n\n"
          "2. Enter this one-time code \x1b[90m(expires in 15 minutes)\x1b[0m\n   \x1b[94mWXYZ-12345\x1b[0m\n\n", flush=True)
    for _ in range(600):
        if (D / "approve").exists():
            (D / "codex.in").write_text("Logged in using ChatGPT"); sys.exit(0)
        time.sleep(0.05)
    sys.exit(1)
if args == ["login", "--with-api-key"]:
    if mode == "bad-key":
        sys.stdin.read(); print("Error: invalid key SECRET-DETAIL", file=sys.stderr); sys.exit(1)
    key = sys.stdin.read()
    with (D / "codex.stdin").open("a") as fh:
        fh.write(key)
    (D / "codex.in").write_text("Logged in using an API key - " + key.strip()[:8] + "***")
    sys.exit(0)
sys.exit(64)
'''.replace("CODEX_URL", CODEX_URL).replace("NOISE", NOISE)


# As the real `gh` without a terminal: the code and the link on stderr, then it waits to be approved.
FAKE_GH = r'''
import json, os, sys, time
from pathlib import Path
D = Path(__file__).resolve().parent.parent / "state"
args = sys.argv[1:]
with (D / "argv.log").open("a") as fh:
    fh.write(json.dumps(["gh", *args]) + "\n")
if args == ["auth", "status", "--hostname", "github.com"]:
    if os.environ.get("GH_TOKEN"):               # a token in the environment answers for the account
        print("github.com\n  Logged in to github.com account token-holder (GH_TOKEN)"); sys.exit(0)
    on = (D / "gh.in").exists()
    print("github.com\n  Logged in to github.com account someone (keyring)" if on else "You are not logged into any GitHub hosts.", file=sys.stderr)
    sys.exit(0 if on else 1)
if args == ["auth", "logout", "--hostname", "github.com"]:
    (D / "gh.in").unlink(missing_ok=True); sys.exit(0)
if args == ["auth", "login", "--hostname", "github.com", "--git-protocol", "https", "--web", "--skip-ssh-key"]:
    print("\n! First copy your one-time code: AB12-CD34\nNOISE\nOpen this URL to continue in your web browser: https://github.com/login/device", file=sys.stderr, flush=True)
    for _ in range(600):
        if (D / "approve").exists():
            (D / "gh.in").write_text("in"); print("Logged in as someone", file=sys.stderr); sys.exit(0)
        time.sleep(0.05)
    sys.exit(1)
sys.exit(64)
'''.replace("NOISE", NOISE)
FAKES = {"gh": FAKE_GH}


def _install(bin_dir: Path, name: str, source: str) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    path = bin_dir / name
    path.write_text(f"#!{sys.executable}\n{source}")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class Env:
    def __init__(self, tmp: Path, *, engines=("claude", "codex"), **timeouts) -> None:
        self.tmp, self.state = tmp, tmp / "state"
        self.state.mkdir()
        (tmp / "bin").mkdir()
        for name in engines:
            _install(tmp / "bin", name, FAKES.get(name) or (FAKE_CLAUDE if name == "claude" else FAKE_CODEX))
        self.logins = EngineLogins(path=str(tmp / "bin"), **timeouts)
        self.hub = Hub(store_dir=tmp / "store", sessions=FakeSessions(), work_dir=tmp / "work", logins=self.logins)
        self.web = HubServer(self.hub, port=0).start()
        self.bodies: list[str] = []      # every response body seen, to search for leaks

    def req(self, method, path, **kw):
        status, out = _req(self.web, method, path, **kw)
        self.bodies.append(out if isinstance(out, str) else json.dumps(out) if not isinstance(out, bytes) else out.decode("utf-8", "replace"))
        return status, out

    def post(self, action, **body):
        status, out = self.req("POST", f"/hub/api/engines/{action}", body=body)
        return status, out.get("engine") if status == 200 else out

    def engines(self):
        """The listing once nothing in it is still being checked (the
        route itself never waits)."""
        for _ in range(400):
            out = self.req("GET", "/hub/api/engines")[1]
            if not any(r["checking"] for r in out["engines"] + out["hosting"]):
                return out
            time.sleep(0.02)
        raise AssertionError("an engine's state never arrived")

    def engine(self, name):
        return next(r for r in self.engines()["engines"] if r["id"] == name)

    def engine_row(self, name):
        out = self.engines()
        return next(r for r in out["engines"] + out["hosting"] if r["id"] == name)

    def mode(self, mode):
        (self.state / "mode").write_text(mode)

    def argv(self):
        log = self.state / "argv.log"
        # (Each program is also asked its version, once: not what these tests count.)
        calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return [c for c in calls if c[1:] != ["--version"]]

    def close(self):
        self.web.stop()
        self.hub.close()


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.close()


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A finished child of ours that is not yet reaped still answers.
    try:
        done, _status = os.waitpid(pid, os.WNOHANG)
        return done == 0
    except ChildProcessError:
        return True


def _pids(env) -> list[int]:
    assert _wait(lambda: (env.state / "pids").exists())
    return [int(p) for p in (env.state / "pids").read_text().split()]


# ---------- the routes ----------


POSTS = ["login", "code", "cancel", "logout"]


def test_every_engine_route_needs_the_token_and_the_host(env):
    assert _req(env.web, "GET", "/hub/api/engines", token=False)[0] == 401
    assert _req(env.web, "GET", "/hub/api/engines", token="wrong")[0] == 401
    assert _req(env.web, "GET", "/hub/api/engines", host="evil.example")[0] == 421
    for action in POSTS:
        body = {"engine": "claude_agent", "code": GOOD_CODE}
        assert _req(env.web, "POST", f"/hub/api/engines/{action}", token=False, body=body)[0] == 401, action
        assert _req(env.web, "POST", f"/hub/api/engines/{action}", token="wrong", body=body)[0] == 401, action
        assert _req(env.web, "POST", f"/hub/api/engines/{action}", host="evil.example:80", body=body)[0] == 421, action
    assert env.argv() == []          # nothing was run for any of them
    assert env.req("GET", "/hub/api/engines")[0] == 200


def test_a_get_cannot_start_a_sign_in(env):
    for route in [
        "/hub/api/engines/login", "/hub/api/engines/login?engine=claude_agent", "/hub/api/engines/logout?engine=codex",
        "/hub/api/engines/code?engine=claude_agent&code=x", "/hub/api/engines/cancel", "/hub/api/engines?login=claude_agent",
    ]:
        assert env.req("GET", route)[0] in (200, 404), route
    assert [a for a in env.argv() if "status" not in a] == []
    assert all(row["attempt"] is None for row in env.req("GET", "/hub/api/engines")[1]["engines"])


def test_engines_are_listed_with_their_state(env):
    out = env.engines()
    assert out["any_installed"] is True
    claude, codex = out["engines"]
    assert claude == {
        "id": "claude_agent", "label": "Claude Code", "kind": "engine", "installed": True, "version": None, "signed_in": False, "how": "", "checking": False,
        "methods": [{"id": "subscription", "label": "Claude subscription"}, {"id": "console", "label": "Anthropic Console account"}],
        "attempt": None,
    }
    assert codex["id"] == "codex" and codex["installed"] and not codex["signed_in"]
    assert env.hub.info()["engines"] is True
    assert sorted(env.argv()) == [["claude", "auth", "status", "--json"], ["codex", "login", "status"]]
    # What a status command prints beyond the state is not passed on.
    assert "someone@example.org" not in json.dumps(out)


def test_engines_come_from_hylos_engine_names():
    assert set(ADAPTERS) == {"claude_agent", "codex"}
    for name, adapter in ADAPTERS.items():
        assert adapter.engine == name and adapter.hosts and adapter.methods
        for method in adapter.methods:
            assert all(isinstance(a, str) for a in method.args)


# ---------- an account where code is kept ----------


def test_a_hosting_account_is_listed_apart_and_is_no_engine(tmp_path, monkeypatch):
    from hylo.web.logins import HOSTING

    assert set(HOSTING) == {"github"} and not set(HOSTING) & set(ADAPTERS)
    for name, adapter in HOSTING.items():
        assert adapter.engine == name and adapter.kind == "hosting" and adapter.hosts
        # One host, named in every command line: a request cannot choose another.
        for line in (adapter.status_args, adapter.logout_args, *(m.args for m in adapter.methods)):
            assert line[line.index("--hostname") + 1] in adapter.hosts
    monkeypatch.setenv("GH_TOKEN", "ghp_notTheAccount0123456789")       # must not be taken for the account
    env = Env(tmp_path, engines=("claude", "gh"))
    try:
        out = env.engines()
        assert [r["id"] for r in out["engines"]] == ["claude_agent", "codex"]
        (github,) = out["hosting"]
        assert github["kind"] == "hosting" and github["installed"] and not github["signed_in"]
        assert github["methods"] == [{"id": "device", "label": "GitHub account"}]

        status, row = env.post("login", engine="github")
        assert status == 200 and row["attempt"]["state"] == "waiting"
        assert row["attempt"]["url"] == "https://github.com/login/device" and row["attempt"]["user_code"] == "AB12-CD34"
        (env.state / "approve").write_text("")
        assert _wait(lambda: env.engine_row("github")["signed_in"])
        status, row = env.post("logout", engine="github")
        assert status == 200 and not row["signed_in"]
        assert NOISE not in "".join(env.bodies) and "someone" not in "".join(env.bodies)
    finally:
        env.close()


# ---------- signing in with a pasted code ----------


def test_sign_in_with_a_pasted_code(env, caplog):
    caplog.set_level(logging.DEBUG)
    status, row = env.post("login", engine="claude_agent")
    assert 0 < row["attempt"].pop("expires_in") <= 300
    assert status == 200 and row["attempt"] == {
        "state": "waiting", "method": "subscription", "url": CLAUDE_URL, "user_code": None,
        "needs_code": True, "code_label": "Code", "error": None, "hints": [],
    }
    assert env.engine("claude_agent")["attempt"]["url"] == CLAUDE_URL       # polling shows the same
    status, row = env.post("code", engine="claude_agent", code=GOOD_CODE)
    assert status == 200 and row["attempt"]["state"] in ("verifying", "signed_in")
    assert row["attempt"]["url"] is None or row["attempt"]["state"] == "verifying"
    assert _wait(lambda: env.engine("claude_agent")["attempt"]["state"] == "signed_in", timeout=10)
    row = env.engine("claude_agent")
    assert row["signed_in"] is True and row["how"] == "subscription"
    assert row["attempt"] == {
        "state": "signed_in", "method": "subscription", "url": None, "user_code": None,
        "needs_code": False, "code_label": "Code", "error": None, "hints": [], "expires_in": None,
    }
    # The code went to the CLI's stdin, once, and nowhere else.
    assert (env.state / "claude.stdin").read_text() == GOOD_CODE + "\n"
    assert all(GOOD_CODE not in body for body in env.bodies)
    assert GOOD_CODE not in caplog.text
    attempt = env.logins._attempts["claude_agent"]
    assert GOOD_CODE not in repr(vars(attempt)) and attempt.output == b""
    # Nothing the CLI printed was relayed either.
    assert all(NOISE not in body and "Paste code" not in body for body in env.bodies)
    # The command lines are the adapter's, whatever else the request said.
    assert [a for a in env.argv() if "status" not in a] == [["claude", "auth", "login", "--claudeai"]]
    # It is over: a code now has nowhere to go.
    assert env.post("code", engine="claude_agent", code=GOOD_CODE)[0] == 409


def test_the_request_chooses_only_an_engine_and_a_method_by_name(env):
    extra = {"argv": ["sh", "-c", "id"], "program": "/bin/sh", "args": ["--evil"], "env": {"HOME": "/tmp"}, "cwd": "/", "path": "/tmp"}
    for engine in ["../claude", "claude", "/bin/sh", "", None, 7, ["claude_agent"], {"id": "claude_agent"}, "claude_agent; id"]:
        for action in POSTS:
            assert env.post(action, engine=engine, code="x", **extra)[0] == 400, (action, engine)
    for method in ["--console", "console; id", "../x", 7, ["console"], "api-key"]:
        assert env.post("login", engine="claude_agent", method=method, **extra)[0] == 400, method
    assert [a for a in env.argv() if "status" not in a] == []
    status, row = env.post("login", engine="claude_agent", method="console", **extra)
    assert status == 200 and row["attempt"]["url"] == "https://platform.claude.com/oauth/authorize?code=true"
    assert [a for a in env.argv() if "status" not in a] == [["claude", "auth", "login", "--console"]]
    env.post("code", engine="claude_agent", code=GOOD_CODE)
    assert _wait(lambda: env.engine("claude_agent")["how"] == "API billing", timeout=10)


def test_a_code_must_be_plain_characters(env):
    env.post("login", engine="claude_agent")
    bad = ["", " ", "a b", "ab\n", "\nab", "a\tb", "a\x00b", "a\x1b[0mb", "café", "x" * 4097, None, 7, ["a"], {"code": "a"}, True]
    for code in bad:
        status, out = env.post("code", engine="claude_agent", code=code)
        assert status == 400 and "code" in out["error"], repr(code)
        assert all(not isinstance(code, str) or len(code) < 3 or code not in body for body in env.bodies)
    assert _nothing_sent(env.state / "claude.stdin")
    assert env.engine("claude_agent")["attempt"]["state"] == "waiting"      # still waiting for a real one
    assert env.post("code", engine="claude_agent")[0] == 400                # no code at all
    assert valid_code("abc#DEF-_~!") and valid_code("x" * 4096)
    assert not valid_code("x" * 4097) and not valid_code("a b") and not valid_code("") and not valid_code(b"abc")


def test_a_second_attempt_is_refused_while_one_is_under_way(env):
    assert env.post("login", engine="claude_agent")[0] == 200
    status, out = env.post("login", engine="claude_agent")
    assert status == 409 and "already" in out["error"]
    assert env.post("login", engine="claude_agent", method="console")[0] == 409
    assert env.post("logout", engine="claude_agent")[0] == 409
    assert len([a for a in env.argv() if "login" in a and "auth" in a]) == 1
    # Another engine is its own matter.
    assert env.post("login", engine="codex")[0] == 200
    env.post("cancel", engine="codex")
    env.post("cancel", engine="claude_agent")
    assert env.post("login", engine="claude_agent")[0] == 200               # and afterwards one may start again


def test_a_refused_code_ends_the_attempt_as_failed(env):
    env.post("login", engine="claude_agent")
    env.post("code", engine="claude_agent", code="wrong-code-1234")
    assert _wait(lambda: env.engine("claude_agent")["attempt"]["state"] == "failed", timeout=10)
    row = env.engine("claude_agent")
    assert row["signed_in"] is False and row["attempt"]["error"] == GENERIC_FAILURE
    # The CLI echoed the code in its error; the hub does not repeat the CLI.
    assert all("wrong-code-1234" not in body and "invalid code" not in body for body in env.bodies)
    assert env.post("login", engine="claude_agent")[1]["attempt"]["state"] == "waiting"


def _nothing_sent(record: Path) -> bool:
    """The stand-in CLI records what it read from stdin. When its attempt is
    ended, it may be killed before it writes that record, or see its stdin
    closed and record the empty read; either way nothing was sent to it."""
    return not record.exists() or record.read_text() == ""


# ---------- the link the page is given ----------


@pytest.mark.parametrize("mode, shown", [
    ("offlist", "evil.example"),
    ("http", "http://claude.ai"),
    ("creds", "secret@"),
    ("lookalike", "claude.ai.evil"),
    ("port", ":8443"),
])
def test_a_link_that_is_not_the_engines_own_is_refused(env, mode, shown):
    env.mode(mode)
    status, row = env.post("login", engine="claude_agent")
    assert status == 200 and row["attempt"]["state"] == "failed"
    assert row["attempt"]["url"] is None and row["attempt"]["error"] == BAD_OUTPUT and not row["attempt"]["needs_code"]
    assert all(shown not in body for body in env.bodies)
    assert env.post("code", engine="claude_agent", code=GOOD_CODE)[0] == 409
    assert _nothing_sent(env.state / "claude.stdin")
    proc = env.logins._attempts["claude_agent"].proc
    assert _wait(lambda: proc.poll() is not None)


def test_safe_link():
    hosts = frozenset({"claude.ai", "auth.openai.com"})
    assert safe_link(CLAUDE_URL, hosts) == CLAUDE_URL
    assert safe_link("https://AUTH.openai.com/codex/device", hosts)
    assert safe_link("https://claude.ai:443/x", hosts)
    for bad in [
        "http://claude.ai/x", "https://evil.example/x", "https://claude.ai.evil.example/x", "https://evil.example/claude.ai",
        "https://user@claude.ai/x", "https://user:pw@claude.ai/x", "https://claude.ai@evil.example/x", "https://claude.ai:8443/x",
        "https://claude.ai:x/", "javascript:alert(1)", "//claude.ai/x", "claude.ai/x", "https:///x", "ftp://claude.ai/x",
        "https://claude.ai/x y", "https://claude.ai/\nx", "https://clаude.ai/x", "https://claude.ai/" + "a" * 5000, "",
    ]:
        assert safe_link(bad, hosts) is None, bad
    assert safe_link("https://platform.claude.com/x", hosts) is None        # on the list or not, nothing else


def test_a_cli_that_never_gives_a_link_is_stopped(tmp_path):
    env = Env(tmp_path, start_timeout_s=0.6)
    try:
        env.mode("nourl")
        status, row = env.post("login", engine="claude_agent")
        assert status == 200 and row["attempt"]["state"] == "failed" and row["attempt"]["error"] == BAD_OUTPUT
        proc = env.logins._attempts["claude_agent"].proc
        assert _wait(lambda: proc.poll() is not None)
        assert all(NOISE not in body for body in env.bodies)
    finally:
        env.close()


# ---------- a device code, and an API key ----------


def test_sign_in_with_a_device_code(env):
    status, row = env.post("login", engine="codex")
    assert 0 < row["attempt"].pop("expires_in") <= 300
    assert status == 200 and row["attempt"] == {
        "state": "waiting", "method": "chatgpt", "url": CODEX_URL, "user_code": "WXYZ-12345",
        "needs_code": False, "code_label": "Code", "error": None, "hints": [],
    }
    assert env.post("code", engine="codex", code="WXYZ-12345")[0] == 409     # this flow takes nothing on stdin
    assert env.engine("codex")["signed_in"] is False
    (env.state / "approve").write_text("")                                   # the user finishes on the provider's page
    assert _wait(lambda: env.engine("codex")["signed_in"], timeout=10)
    row = env.engine("codex")
    assert row["how"] == "subscription" and row["attempt"]["state"] == "signed_in" and row["attempt"]["user_code"] is None
    assert [a for a in env.argv() if "status" not in a] == [["codex", "login", "--device-auth"]]
    assert all(NOISE not in body and "\x1b" not in body for body in env.bodies)


def test_an_api_key_is_not_a_way_to_sign_in_and_no_engine_is_handed_one(env, monkeypatch):
    """The sign-in pane is for accounts. A key is held by hylo (one row a
    provider in the keys pane) and never written into an engine's own
    sign-in: the CLI's command that stores one is not run."""
    for name in ("OPENAI_API_KEY", "CODEX_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert [m["id"] for m in env.engine("codex")["methods"]] == ["chatgpt"]
    assert [m["id"] for m in env.engine("claude_agent")["methods"]] == ["subscription", "console"]
    for engine in ("codex", "claude_agent"):
        status, out = env.post("login", engine=engine, method="api-key")
        assert status == 400 and out["error"] == "No such sign-in method."
    rows = {r["env"]: r for r in env.req("GET", "/hub/api/keys")[1]["keys"]}
    assert "@codex" not in rows and "@claude_agent" not in rows and rows["OPENAI_API_KEY"]["engine"] == "codex"
    for route, body in (("set", {"env": "@codex", "value": API_KEY}), ("unset", {"env": "@codex"})):
        assert env.req("POST", f"/hub/api/keys/{route}", body=body)[0] == 400
    assert [a for a in env.argv() if "status" not in a] == [] and not (env.state / "codex.stdin").exists()
    assert not hasattr(env.logins, "set_key") and not hasattr(env.logins, "clear_key")


def test_what_an_engine_would_run_on(env, monkeypatch):
    for name in ("OPENAI_API_KEY", "CODEX_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    access = lambda: env.logins.access("codex")          # noqa: E731
    fresh = lambda: env.logins._status.clear()           # noqa: E731
    assert access() == {"mode": "none", "key": None, "label": "Codex", "checking": False}
    monkeypatch.setenv("OPENAI_API_KEY", API_KEY)
    assert access() == {"mode": "key", "key": "OPENAI_API_KEY", "label": "Codex", "checking": False}
    (env.state / "codex.in").write_text("Logged in using ChatGPT")
    fresh()
    assert access()["mode"] == "account" and access()["key"] is None          # both: the account
    monkeypatch.delenv("OPENAI_API_KEY")
    assert access()["mode"] == "account"
    (env.state / "codex.in").write_text("Logged in using an API key - sk-test***")
    fresh()
    assert (access()["mode"], access()["key"]) == ("key", "the key Codex stores itself")
    # not read yet, nothing waited for: unknown without a key, the key with one
    fresh()
    (env.state / "codex.in").unlink()
    first = env.logins.access("codex", wait=False)
    assert first["mode"] in ("unknown", "none") and API_KEY not in json.dumps(first)
    with pytest.raises(ValueError):
        env.logins.access("nope")


def test_a_sign_in_or_a_sign_out_is_told_to_whoever_asked(env):
    seen = []
    env.logins.on_change.append(seen.append)
    env.logins.on_change.append(lambda engine: 1 / 0)          # one that fails holds nothing up
    assert env.post("login", engine="codex", method="chatgpt")[0] == 200
    assert _wait(lambda: env.engine("codex")["attempt"]["state"] == "waiting") and seen == []
    (env.state / "approve").write_text("")
    assert _wait(lambda: env.engine("codex")["signed_in"]) and seen == ["codex"]
    assert env.post("logout", engine="codex")[0] == 200 and seen == ["codex", "codex"]
    # a sign-in given up changes nothing
    (env.state / "approve").unlink()
    assert env.post("login", engine="codex", method="chatgpt")[0] == 200
    assert env.post("cancel", engine="codex")[0] == 200 and seen == ["codex", "codex"]


# ---------- a failure with a next step ----------


def test_a_reason_the_engine_is_known_to_give_is_named_with_what_to_do(env):
    """The sentence and the next step are hylo's own, chosen by what the
    CLI's output matched; nothing the CLI printed is passed on."""
    env.mode("no-device")
    status, row = env.post("login", engine="codex")
    assert status == 200 and row["attempt"]["state"] == "failed"
    assert row["attempt"]["error"] == "Please contact your workspace admin to enable device code authentication."
    assert row["attempt"]["hints"] == ["Ask your ChatGPT workspace admin to enable device code authentication for Codex, or set an OpenAI API key below."]
    assert all("SECRET-DETAIL" not in body and NOISE not in body for body in env.bodies)
    # any other failure is the one generic sentence, with no hint
    env.mode("fail")
    row = env.post("login", engine="codex")[1]
    assert row["attempt"]["state"] == "failed" and row["attempt"]["error"] in (GENERIC_FAILURE, BAD_OUTPUT) and row["attempt"]["hints"] == []
    assert all("SECRET-DETAIL" not in body for body in env.bodies)
    from hylo.web.logins import ADAPTERS
    assert ADAPTERS["codex"].explain("x\nError: please contact your Workspace Admin to enable device code authentication.\n")
    assert ADAPTERS["codex"].explain("some other error") is None and ADAPTERS["claude_agent"].explain("workspace admin to enable device code auth") is None


def test_an_extension_adds_a_line_under_a_failed_sign_in(tmp_path):
    from hylo.web.ext import ExtensionError, load_extension
    from tests.unit.test_web_hub import _make_ext

    ext = load_extension(_make_ext(tmp_path / "x", {"id": "x", "signin_hints": {"codex": "  Or sign in on this computer   and restart. "}}))
    assert ext.signin_hints == {"codex": "Or sign in on this computer and restart."}
    for bad in ("text", [], {}, {"codex": ""}, {"codex": "   "}, {"codex": 5}, {"codex": "two\nlines"}, {"codex": "x" * 241},
                {"codex": "esc\x1b[0m"}, {"Codex!": "x"}, {"../x": "y"}, {str(i): "x" for i in range(17)}):
        with pytest.raises(ExtensionError):
            load_extension(_make_ext(tmp_path / "bad", {"id": "bad", "signin_hints": bad}))
    (tmp_path / "e").mkdir()
    env = Env(tmp_path / "e")
    try:
        hub = Hub(store_dir=tmp_path / "s", sessions=FakeSessions(), work_dir=tmp_path / "w", logins=env.logins, extensions=[ext])
        env.mode("no-device")
        row = env.post("login", engine="codex")[1]
        assert row["attempt"]["hints"] == ["Ask your ChatGPT workspace admin to enable device code authentication for Codex, or set an OpenAI API key below.",
                                           "Or sign in on this computer and restart."]
        env.mode("fail")
        assert env.post("login", engine="codex")[1]["attempt"]["hints"] == ["Or sign in on this computer and restart."]
        env.mode("ok")
        assert env.post("login", engine="claude_agent")[1]["attempt"]["hints"] == []        # another engine, and not a failure
        env.post("cancel", engine="claude_agent")
        assert env.engine("claude_agent")["attempt"]["hints"] == []                          # a cancel is not a failure
        hub.close()
    finally:
        env.close()


# ---------- ending an attempt ----------


def test_cancel_kills_the_login_and_what_it_started(env):
    env.mode("hang")
    assert env.post("login", engine="claude_agent")[1]["attempt"]["state"] == "waiting"
    pids = _pids(env)
    assert len(pids) == 2 and all(_alive(p) for p in pids)
    status, row = env.post("cancel", engine="claude_agent")
    assert status == 200 and row["attempt"]["state"] == "cancelled" and row["attempt"]["url"] is None
    assert _wait(lambda: not any(_alive(p) for p in pids), timeout=6), "the login or its child outlived the cancel"
    assert env.post("code", engine="claude_agent", code=GOOD_CODE)[0] == 409
    assert env.post("cancel", engine="claude_agent")[0] == 200               # cancelling twice is harmless
    assert env.post("cancel", engine="codex")[0] == 200                      # so is cancelling nothing


def test_an_attempt_that_takes_too_long_is_killed(tmp_path):
    env = Env(tmp_path, attempt_timeout_s=0.8)
    try:
        env.mode("hang")
        assert env.post("login", engine="claude_agent")[1]["attempt"]["state"] == "waiting"
        pids = _pids(env)
        assert _wait(lambda: env.engine("claude_agent")["attempt"]["state"] == "timed_out", timeout=6)
        assert "too long" in env.engine("claude_agent")["attempt"]["error"]
        assert _wait(lambda: not any(_alive(p) for p in pids), timeout=6)
        assert env.engine("claude_agent")["signed_in"] is False
    finally:
        env.close()


def test_closing_the_hub_kills_an_attempt(tmp_path):
    env = Env(tmp_path)
    env.mode("hang")
    env.post("login", engine="claude_agent")
    env.post("login", engine="codex")
    pids = _pids(env) + [env.logins._attempts["codex"].proc.pid]
    env.close()
    assert _wait(lambda: not any(_alive(p) for p in pids), timeout=6)
    with pytest.raises(Exception, match="shutting down"):
        env.logins.start("claude_agent")


def test_a_finished_login_leaves_no_process(env):
    env.post("login", engine="claude_agent")
    proc = env.logins._attempts["claude_agent"].proc
    env.post("code", engine="claude_agent", code=GOOD_CODE)
    assert _wait(lambda: proc.poll() == 0, timeout=10)
    assert _wait(lambda: env.engine("claude_agent")["attempt"]["state"] == "signed_in")


# ---------- signing out ----------


def test_sign_out(env):
    env.post("login", engine="claude_agent")
    env.post("code", engine="claude_agent", code=GOOD_CODE)
    assert _wait(lambda: env.engine("claude_agent")["signed_in"], timeout=10)
    status, row = env.post("logout", engine="claude_agent", argv=["rm", "-rf", "x"])
    assert status == 200 and row["signed_in"] is False and row["attempt"] is None
    assert env.argv()[-2:] == [["claude", "auth", "logout"], ["claude", "auth", "status", "--json"]]
    assert env.engine("claude_agent")["signed_in"] is False
    # Codex, signed in by other means, signs out with its own command.
    (env.state / "codex.in").write_text("Logged in using ChatGPT")
    env.logins._status.clear()
    assert env.engine("codex")["signed_in"] is True
    assert env.post("logout", engine="codex")[1]["signed_in"] is False
    assert ["codex", "logout"] in env.argv()


# ---------- engines that are not there ----------


def test_an_engine_whose_cli_is_not_installed_has_no_controls(tmp_path):
    env = Env(tmp_path, engines=("claude",))
    try:
        rows = {r["id"]: r for r in env.engines()["engines"]}
        assert rows["claude_agent"]["installed"] and not rows["codex"]["installed"]
        assert rows["codex"]["signed_in"] is False and rows["codex"]["attempt"] is None
        for action in ("login", "logout"):
            status, out = env.post(action, engine="codex")
            assert status == 400 and "not installed" in out["error"]
        assert all("codex" != a[0] for a in env.argv())
    finally:
        env.close()


def test_with_no_engine_cli_there_is_nothing_to_show(tmp_path):
    env = Env(tmp_path, engines=())
    try:
        out = env.req("GET", "/hub/api/engines")[1]
        assert out["any_installed"] is False and all(not r["installed"] for r in out["engines"])
        assert env.req("GET", "/hub/api/info")[1]["engines"] is False
    finally:
        env.close()


def test_a_status_command_that_misbehaves_reads_as_signed_out(tmp_path):
    env = Env(tmp_path, engines=())
    try:
        _install(tmp_path / "bin", "claude", "print('not json'); raise SystemExit(0)")
        _install(tmp_path / "bin", "codex", "import sys; print('Not logged in'); sys.exit(0)")
        rows = env.engines()["engines"]
        assert [r["signed_in"] for r in rows] == [False, False] and all(r["installed"] for r in rows)
    finally:
        env.close()


# ---------- states are checked in the background ----------


SLOW_STATUS = r'''
import json, sys, time
from pathlib import Path
D = Path(__file__).resolve().parent.parent / "state"
with (D / "argv.log").open("a") as fh:
    fh.write(json.dumps(["claude", *sys.argv[1:]]) + "\n")
time.sleep(0.8)
print(json.dumps({"loggedIn": True, "authMethod": "claude.ai"}))
'''


def test_the_listing_never_waits_for_a_status_command(tmp_path):
    env = Env(tmp_path, engines=())
    try:
        _install(tmp_path / "bin", "claude", SLOW_STATUS)
        t0 = time.monotonic()
        rows = [env.req("GET", "/hub/api/engines")[1]["engines"][0] for _ in range(5)]
        assert time.monotonic() - t0 < 0.6, "the route waited for the status command"
        assert all(r["checking"] and r["installed"] and not r["signed_in"] for r in rows)
        row = env.engine("claude_agent")                     # once it is in
        assert row["signed_in"] is True and row["checking"] is False and row["how"] == "subscription"
        assert len(env.argv()) == 1, "one check at a time: five requests, one status command"
    finally:
        env.close()


def test_warm_checks_the_engines_before_anyone_asks(tmp_path):
    env = Env(tmp_path)
    try:
        assert env.argv() == []
        env.hub.warm()
        assert _wait(lambda: len(env.argv()) == 2)
        assert _wait(lambda: len(env.logins._status) == 2)
        out = env.req("GET", "/hub/api/engines")[1]          # known at the first request
        assert not any(r["checking"] for r in out["engines"]) and len(env.argv()) == 2
    finally:
        env.close()
