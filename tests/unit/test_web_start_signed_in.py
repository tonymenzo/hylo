"""What a session starts on: an account, an API key (asked first), or
nothing (refused). The scripted CLIs stand in for the engines' own."""
import json

import pytest

from tests.unit.test_web_harness import Env, _req

KEY = "sk-test-0123456789abcdefKEY"
KEYS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")


@pytest.fixture
def env(tmp_path, monkeypatch):
    for name in KEYS:
        monkeypatch.delenv(name, raising=False)
    e = Env(tmp_path)
    e.hub._check_access = e.gate          # the rule itself, which the form's own tests switch off
    yield e
    e.close()


def _fresh(env):
    env.hub.logins._status.clear()


def test_an_engine_with_neither_an_account_nor_a_key_is_refused(env):
    for preset, label in (("codex", "Codex"), ("claude", "Claude Code")):
        status, out = env.start(preset, api_key_ok=True)
        assert status == 400 and out["error"] == f"{label} is not signed in. Sign in on the setup tab, then start the session."
    assert not env.backend.configs
    assert env.start("custom")[0] == 200            # an engine with no sign-in is not held back


@pytest.mark.parametrize("preset,program,label,name", [
    ("codex", "codex", "Codex", "OPENAI_API_KEY"), ("claude", "claude", "Claude Code", "ANTHROPIC_API_KEY"),
])
def test_a_session_on_a_key_starts_only_once_that_is_accepted(env, monkeypatch, preset, program, label, name):
    monkeypatch.setenv(name, KEY)
    _fresh(env)
    for body in ({}, {"api_key_ok": False}, {"api_key_ok": "true"}, {"api_key_ok": 1}, {"api_key_ok": None}):
        status, out = env.start(preset, **body)
        assert status == 409 and out["ok"] is False and out["needs"] == "api_key_ok", body
        assert out["engines"] == [{"id": {"codex": "codex", "claude": "claude_agent"}[preset], "label": label, "key": name}]
        assert "billed per use by the provider and not covered by a subscription" in out["error"]
        assert KEY not in json.dumps(out) and "sk-test" not in json.dumps(out)
    assert not env.backend.configs                    # nothing was launched
    assert env.start(preset, api_key_ok=True)[0] == 200 and len(env.backend.configs) == 1
    # signed in to an account: the key is never used, so nothing is asked
    env.sign_in(program)
    assert env.start(preset)[0] == 200 and len(env.backend.configs) == 2


def test_the_account_is_read_without_the_key_in_the_way(env, monkeypatch):
    """With a key in its environment the CLI reports the key and hides
    the account (the scripted one does as the real one), so the status
    is asked without it."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    env.sign_in("claude")
    row = env.hub.logins.engine("claude_agent", fresh=True)
    assert (row["signed_in"], row["how"]) == (True, "subscription")
    assert env.hub.logins.access("claude_agent") == {"mode": "account", "key": None, "label": "Claude Code", "checking": False}


def test_a_state_that_cannot_be_read_counts_as_not_signed_in(env, monkeypatch):
    (env.tmp / "bin" / "codex").write_text("#!/bin/sh\nexit 3\n")
    _fresh(env)
    assert env.start("codex")[0] == 400               # and no key: refused
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    status, out = env.start("codex")
    assert status == 409 and out["engines"][0]["key"] == "OPENAI_API_KEY"


def test_a_key_codex_stores_itself_is_a_key_too(env, monkeypatch):
    """Given to Codex's own command outside hylo: it still works, and it
    is still billed per use, so it is asked about like any other key."""
    (env.tmp / "state" / "codex.in").write_text("Logged in using an API key - sk-test***")
    _fresh(env)
    status, out = env.start("codex")
    assert status == 409 and out["engines"] == [{"id": "codex", "label": "Codex", "key": "the key Codex stores itself"}]
    assert "sk-test" not in json.dumps(out)
    assert env.start("codex", api_key_ok=True)[0] == 200


def test_the_workers_default_model_on_another_engine_is_asked_about_too(env, monkeypatch):
    env.sign_in("claude")
    workers = {"harness": {"engine": "claude_agent", "workers": {"default": "codex/gx-mini"}}}
    assert env.start("claude", **workers)[0] == 200            # Codex has neither: its workers would fail, the session is not held
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    _fresh(env)
    status, out = env.start("claude", **workers)
    assert status == 409 and out["engines"] == [{"id": "codex", "label": "Codex", "key": "OPENAI_API_KEY"}]
    assert env.start("claude", api_key_ok=True, **workers)[0] == 200
    assert env.start("claude")[0] == 200                        # no worker named on Codex: nothing to ask


def test_the_form_is_told_what_each_engine_would_run_on(env, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    env.sign_in("claude")
    for _ in range(100):
        rows = {r["id"]: r for r in _req(env.web, "GET", "/hub/api/models?preset=codex.yaml")[1]["engines"]}
        if rows["codex"]["access"] != "unknown":
            break
    assert (rows["codex"]["access"], rows["codex"]["key"], rows["codex"]["signed_in"]) == ("key", "OPENAI_API_KEY", False)
    assert (rows["claude_agent"]["access"], rows["claude_agent"]["key"]) == ("account", None)
    assert KEY not in json.dumps(rows)


def test_the_page_asks_before_it_sends_the_acknowledgement():
    from pathlib import Path

    static = Path(__file__).resolve().parents[2] / "src" / "hylo" / "web" / "static"
    js = (static / "hub.js").read_text()
    composer = js.split("const Composer = {", 1)[1].split("// ---------- records", 1)[0]
    # the acknowledgement is sent only by a start the dialog's own button made
    assert composer.count("api_key_ok = true") == 1 and "if (accepted) body.api_key_ok = true;" in composer
    assert composer.count("this.start(true)") == 1 and "onYes: async () => { setTimeout(() => this.start(true), 0); }" in composer
    assert 'res.status === 409 && res.data.needs === "api_key_ok"' in composer and 'title: "Start on an API key?", action: "Start"' in composer
    assert "billed per use by the provider and is not covered by a subscription" in composer
    # the keys pane no longer hands a key to an engine, and the menu says when a list is on its way
    assert 'startsWith("@")' not in js and "Loading models…" in js
    css = (static / "hub.css").read_text()
    assert ".signin-row > a.open, .signin-row > button { justify-content: center; text-align: center; white-space: nowrap; }" in css
