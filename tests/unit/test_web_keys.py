"""The setup page's API keys: what is listed, what may be written, and
that a key's value never comes back out."""

from __future__ import annotations

import json
import logging
import os
import stat
from pathlib import Path

import pytest

pytest.importorskip("dotenv")

from hylo import env as hylo_env  # noqa: E402
from hylo.web import keys as keys_mod  # noqa: E402
from hylo.web.ext import ExtensionError, load_extension  # noqa: E402
from hylo.web.hub import Hub, HubServer  # noqa: E402
from hylo.web.keys import Keys  # noqa: E402
from hylo.web.logins import EngineLogins  # noqa: E402
from tests.unit.test_web import _req, server, session  # noqa: E402,F401  (fixtures)
from tests.unit.test_web_hub import _make_ext, _start, hubenv  # noqa: E402,F401  (fixtures)

SECRET = "sk-test-VALUE-0123456789abcdef"
PROVIDERS = ["ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GOOGLE_API_KEY", "GROQ_API_KEY"]


@pytest.fixture
def userenv(tmp_path, monkeypatch):
    """hylo's own .env in a scratch folder, and none of the keys set."""
    path = tmp_path / "config" / "hylo" / ".env"
    monkeypatch.setattr(hylo_env, "USER_ENV_PATH", path)
    monkeypatch.setattr(hylo_env, "LEGACY_USER_ENV_PATH", tmp_path / "config" / "conjure" / ".env")
    monkeypatch.setattr(hylo_env, "LOADED", {})
    names = [*PROVIDERS, "LAB_KEY", "GATEWAY_KEY"]
    before = {n: os.environ.get(n) for n in names}
    for name in names:
        os.environ.pop(name, None)
    yield path
    for name, value in before.items():      # what a test set through the page does not outlive it
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


def _rows(web):
    status, out = _req(web, "GET", "/hub/api/keys")
    assert status == 200
    return {r["env"]: r for r in out["keys"]}


def _nowhere(value: str, *things) -> bool:
    return all(value not in (t if isinstance(t, str) else json.dumps(t, default=str)) for t in things)


# ---------- what is listed ----------


def test_the_providers_are_listed_with_state_source_and_use_and_never_a_value(hubenv, userenv, monkeypatch):
    web = hubenv["web"]
    monkeypatch.setenv("GROQ_API_KEY", SECRET)
    monkeypatch.setenv("GOOGLE_API_KEY", SECRET + "-project")
    hylo_env.LOADED["GOOGLE_API_KEY"] = "project"
    status, out = _req(web, "GET", "/hub/api/keys")
    rows = {r["env"]: r for r in out["keys"]}
    assert list(rows)[:4] == PROVIDERS and [rows[n]["label"] for n in PROVIDERS] == ["Anthropic", "OpenAI", "Google", "Groq"]
    assert rows["ANTHROPIC_API_KEY"] | {"uses": None, "notes": None} == {
        "env": "ANTHROPIC_API_KEY", "label": "Anthropic", "uses": None, "notes": None, "engine": "claude_agent", "shared": True,
        "set": False, "use": "", "why": "", "checking": False, "source": None, "source_text": "", "editable": True, "stored": False}
    assert any("Claude Code" in u for u in rows["ANTHROPIC_API_KEY"]["uses"]) and any("Codex" in u for u in rows["OPENAI_API_KEY"]["uses"])
    assert not rows["OPENAI_API_KEY"]["notes"]
    assert (rows["GROQ_API_KEY"]["set"], rows["GROQ_API_KEY"]["source"], rows["GROQ_API_KEY"]["editable"]) == (True, "process", False)
    assert (rows["GOOGLE_API_KEY"]["set"], rows["GOOGLE_API_KEY"]["source"], rows["GOOGLE_API_KEY"]["editable"]) == (True, "project", False)
    assert set(rows["GROQ_API_KEY"]) == {"env", "label", "uses", "notes", "engine", "shared", "set", "use", "why", "checking", "source", "source_text", "editable", "stored"}
    # not the value, nor a prefix, a suffix or its length
    text = json.dumps(out)
    assert SECRET not in text and SECRET[:6] not in text and SECRET[-6:] not in text
    assert str(len(SECRET)) not in json.dumps(out["keys"])      # (the file's path, in a numbered temp folder, is not a row)
    assert out["effect"] == "Used by sessions started from now on." and _req(web, "GET", "/hub/api/info")[1]["keys"] is True
    assert _req(web, "GET", "/hub/api/keys", token=False)[0] == 401 and _req(web, "GET", "/hub/api/keys", host="evil.example")[0] == 421


def test_a_presets_own_key_and_an_extensions_are_listed(hubenv, userenv, tmp_path):
    (hubenv["presets"] / "gate.yaml").write_text(
        "root:\n  role_prompt: idle\nllms:\n  campus:\n    provider: openai_compatible\n    api_key_env: GATEWAY_KEY\n"
        "  odd:\n    provider: openai_compatible\n    api_key_env: 'not a name; rm -rf'\n")
    rows = _rows(hubenv["web"])
    assert rows["GATEWAY_KEY"]["label"] == "campus" and "preset gate.yaml" in rows["GATEWAY_KEY"]["uses"][0]
    assert len(rows) == 5                                              # the name that is not a variable's is not listed
    ext = load_extension(_make_ext(tmp_path / "x", {"id": "x", "api_keys": {
        "extra": [{"env": "LAB_KEY", "label": "Lab search", "purpose": "the lab's search tool"}]}}))
    assert ext.api_keys == {"offer": None, "extra": [{"env": "LAB_KEY", "label": "Lab search", "purpose": "the lab's search tool"}]}
    listed = Keys(extra=ext.api_keys["extra"]).listing()["keys"]
    assert listed[-1]["env"] == "LAB_KEY" and listed[-1]["uses"] == ["the lab's search tool"] and listed[-1]["editable"]


@pytest.mark.parametrize("bad", [
    [], "LAB_KEY", {"extra": "LAB_KEY"}, {"keys": []},
    {"extra": [{"env": "lab_key", "label": "x"}]}, {"extra": [{"env": "LAB KEY", "label": "x"}]},
    {"extra": [{"env": "LAB_KEY=1", "label": "x"}]}, {"extra": [{"env": "1KEY", "label": "x"}]},
    {"extra": [{"env": "LAB_KEY"}]}, {"extra": [{"env": "LAB_KEY", "label": "two\nlines"}]},
    {"extra": [{"env": "LAB_KEY", "label": "x", "purpose": "p" * 161}]},
    {"extra": [{"env": "LAB_KEY", "label": "x", "value": "sk-1"}]},
    {"extra": [{"env": "LAB_KEY", "label": "x"}, {"env": "LAB_KEY", "label": "y"}]},
    {"offer": ["lower"]}, {"offer": "ANTHROPIC_API_KEY"}, {"offer": ["A_KEY", "A_KEY"]},
])
def test_the_manifests_keys_are_names_and_one_line_labels(tmp_path, bad):
    with pytest.raises(ExtensionError):
        load_extension(_make_ext(tmp_path / "x", {"id": "x", "api_keys": bad}))


def test_only_keys_something_offered_can_use_are_listed(userenv):
    """A hub whose harness row offers only engines with their own sign-in
    lists the key each falls back on, one row a provider; an extension
    can name the list itself, or empty it."""
    two = Keys(engines=["claude_agent", "codex"]).listing()["keys"]
    assert [r["env"] for r in two] == ["ANTHROPIC_API_KEY", "OPENAI_API_KEY"]
    assert two[0]["uses"] == ["Claude Code, when it is not signed in to an account"]
    assert two[1]["uses"] == ["Codex, when it is not signed in to an account"] and (two[1]["engine"], two[1]["shared"]) == ("codex", False)
    assert [r["env"] for r in Keys(engines=["codex"]).listing()["keys"]] == ["OPENAI_API_KEY"]
    assert [r["env"] for r in Keys(engines=["orchestral"]).listing()["keys"]] == PROVIDERS
    assert [r["env"] for r in Keys(offer=["GROQ_API_KEY", "OPENAI_API_KEY", "NOT_KNOWN"]).listing()["keys"]] == ["GROQ_API_KEY", "OPENAI_API_KEY"]
    assert Keys(offer=[]).listing()["keys"] == []
    # one row serves Codex and the API keys harness: there is no second OpenAI row, and none an engine keeps
    rows = Keys().listing()["keys"]
    assert [r["env"] for r in rows].count("OPENAI_API_KEY") == 1 and not [r for r in rows if r["env"].startswith("@")]
    assert next(r for r in rows if r["env"] == "OPENAI_API_KEY")["uses"] == [
        "the API keys harness, provider openai", "Codex, when it is not signed in to an account"]


def _use(access, *, engines=None, name="OPENAI_API_KEY"):
    rows = Keys(engines=engines, access=lambda engine: access[engine]).listing()["keys"]
    row = next(r for r in rows if r["env"] == name)
    return row["set"], row["use"]


def test_each_row_says_in_a_few_words_what_is_in_use(userenv, monkeypatch):
    """The same for both engines, in the four states: neither, a key
    only, an account only, both. The account is what is used when both
    exist; the key is the fallback."""
    account, none = {"mode": "account"}, {"mode": "none"}
    for engine, name, label in (("codex", "OPENAI_API_KEY", "Codex"), ("claude_agent", "ANTHROPIC_API_KEY", "Claude Code")):
        only = ["claude_agent", "codex"]
        key = {"mode": "key", "key": name}
        monkeypatch.delenv(name, raising=False)
        assert _use({engine: none}, engines=only, name=name) == (False, "")                  # neither
        assert _use({engine: account}, engines=only, name=name) == (False, "")               # an account only
        monkeypatch.setenv(name, SECRET)
        assert _use({engine: key}, engines=only, name=name) == (True, "in use")              # a key only
        assert _use({engine: account}, engines=only, name=name) == (True, "not used while signed in")      # both
        # where the API keys harness runs on the same key, it says whose account sets it aside
        assert _use({engine: account}, name=name) == (True, f"not used by {label} now")
        assert _use({engine: key}, name=name) == (True, "in use")
        # a key the engine stores itself comes before hylo's
        assert _use({engine: {"mode": "key", "key": f"the key {label} stores itself"}}, name=name) == (True, f"{label} uses its own key")
        monkeypatch.delenv(name)
    # the words fit the pane's column (34 characters with "set · "), and none of this is the key
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    row = next(r for r in Keys(access=lambda e: {"mode": "account"}).listing()["keys"] if r["env"] == "ANTHROPIC_API_KEY")
    assert row["why"] == ("Claude Code is signed in to an account and runs on that; this key is its fallback. The API keys harness uses it.")
    for mode in ({"mode": "account"}, {"mode": "key", "key": "x"}, {"mode": "key", "key": "ANTHROPIC_API_KEY"}, {"mode": "none"}, {"mode": "unknown"}):
        for engines in (None, ["claude_agent", "codex"]):
            for r in Keys(engines=engines, access=lambda e, mode=mode: mode).listing()["keys"]:
                assert len(f"set · {r['use']}") <= 34 and SECRET not in json.dumps(r)
    # a key no engine with a sign-in falls back on says nothing more
    monkeypatch.setenv("GROQ_API_KEY", SECRET)
    assert _use({}, name="GROQ_API_KEY") == (True, "")


def test_a_key_can_be_given_whether_or_not_the_engine_is_signed_in(hubenv, userenv):
    web = hubenv["web"]
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        assert _rows(web)[name]["editable"] is True
        status, out = _req(web, "POST", "/hub/api/keys/set", body={"env": name, "value": SECRET})
        assert status == 200 and _rows(web)[name]["set"] is True and os.environ[name] == SECRET
    # the row an engine kept for itself is gone: it is not a name that can be written
    for route, body in (("set", {"env": "@codex", "value": SECRET}), ("unset", {"env": "@codex"})):
        assert _req(web, "POST", f"/hub/api/keys/{route}", body=body)[0] == 400


# ---------- set, replace, remove ----------


def test_set_replace_and_remove_write_hylos_own_env_and_take_effect_for_new_sessions(hubenv, userenv, caplog):
    web, store = hubenv["web"], hubenv["store"]
    caplog.set_level(logging.DEBUG)
    status, out = _req(web, "POST", "/hub/api/keys/set", body={"env": "OPENAI_API_KEY", "value": f"  {SECRET}\t"})
    assert status == 200 and _nowhere(SECRET, out)
    row = next(r for r in out["keys"] if r["env"] == "OPENAI_API_KEY")
    assert (row["set"], row["source"], row["editable"], row["stored"]) == (True, "user", True, True)
    assert userenv.read_text().strip() == f"OPENAI_API_KEY='{SECRET}'"
    assert stat.S_IMODE(userenv.stat().st_mode) == 0o600
    # in force for what the hub starts from now on: a session is a new process that inherits this
    assert os.environ["OPENAI_API_KEY"] == SECRET and hylo_env.LOADED["OPENAI_API_KEY"] == "user"
    name = _start(web)
    hubenv["backend"].stop(name)
    other = SECRET.replace("VALUE", "OTHER")
    status, out = _req(web, "POST", "/hub/api/keys/set", body={"env": "OPENAI_API_KEY", "value": other})
    assert status == 200 and _nowhere(other, out) and SECRET not in userenv.read_text() and other in userenv.read_text()
    assert os.environ["OPENAI_API_KEY"] == other
    status, out = _req(web, "POST", "/hub/api/keys/unset", body={"env": "OPENAI_API_KEY"})
    row = next(r for r in out["keys"] if r["env"] == "OPENAI_API_KEY")
    assert status == 200 and (row["set"], row["source"], row["stored"]) == (False, None, False)
    assert "OPENAI_API_KEY" not in os.environ and "OPENAI_API_KEY" not in userenv.read_text()
    assert stat.S_IMODE(userenv.stat().st_mode) == 0o600
    assert _req(web, "POST", "/hub/api/keys/unset", body={"env": "OPENAI_API_KEY"})[0] == 200      # removing what is not there is fine
    # the value is in no log line, and in nothing the store holds (journal, manifest, config)
    assert _nowhere(SECRET, caplog.text) and _nowhere(other, caplog.text)
    for path in store.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            assert SECRET.encode() not in data and other.encode() not in data, path


def test_a_file_that_was_readable_by_others_is_made_owner_only(userenv):
    userenv.parent.mkdir(parents=True)
    userenv.write_text("OTHER=1\n")
    os.chmod(userenv, 0o644)
    Keys().set("GROQ_API_KEY", SECRET)
    assert stat.S_IMODE(userenv.stat().st_mode) == 0o600 and "OTHER=1" in userenv.read_text() and SECRET in userenv.read_text()


@pytest.mark.parametrize("route,body", [("keys/set", {"env": "OPENAI_API_KEY", "value": SECRET}), ("keys/unset", {"env": "OPENAI_API_KEY"})])
def test_writing_needs_the_token_and_the_host_and_a_post(hubenv, userenv, route, body):
    web = hubenv["web"]
    assert _req(web, "POST", f"/hub/api/{route}", body=body, token=False)[0] == 401
    assert _req(web, "POST", f"/hub/api/{route}", body=body, token="wrong")[0] == 401
    assert _req(web, "POST", f"/hub/api/{route}", body=body, host="evil.example")[0] == 421
    assert _req(web, "GET", f"/hub/api/{route}?env=OPENAI_API_KEY&value={SECRET}")[0] == 404
    assert not userenv.exists() and "OPENAI_API_KEY" not in os.environ


@pytest.mark.parametrize("name", ["PATH", "HOME", "LD_PRELOAD", "PYTHONPATH", "HYLO_TOKEN", "SOME_OTHER_API_KEY", "openai_api_key",
                                  "OPENAI_API_KEY ", "OPENAI_API_KEY=x", "OPENAI_API_KEY\nPATH", "../OPENAI_API_KEY", "", None, 7,
                                  ["OPENAI_API_KEY"]])
def test_only_the_listed_variables_can_be_written(hubenv, userenv, name, monkeypatch):
    web = hubenv["web"]
    before = dict(os.environ)
    status, out = _req(web, "POST", "/hub/api/keys/set", body={"env": name, "value": SECRET})
    assert status == 400 and out == {"ok": False, "error": "not one of the keys listed here"}
    assert _req(web, "POST", "/hub/api/keys/unset", body={"env": name})[0] == 400
    assert not userenv.exists() and dict(os.environ) == before


@pytest.mark.parametrize("value", [SECRET + "\nPATH=/tmp", "a\rb" + SECRET, SECRET + "\x00", "a\x1bb" + SECRET, SECRET * 200,
                                   "", "   ", None, 5, [SECRET], {"v": SECRET}])
def test_a_value_is_one_bounded_line_and_a_refusal_never_repeats_it(hubenv, userenv, value):
    web = hubenv["web"]
    status, out = _req(web, "POST", "/hub/api/keys/set", body={"env": "OPENAI_API_KEY", "value": value})
    assert status == 400 and out["ok"] is False and _nowhere(SECRET, out)
    assert not userenv.exists() and "OPENAI_API_KEY" not in os.environ


def test_a_key_from_the_environment_or_the_project_is_not_changed(hubenv, userenv, monkeypatch):
    web = hubenv["web"]
    monkeypatch.setenv("GROQ_API_KEY", "from-the-shell")
    monkeypatch.setenv("GOOGLE_API_KEY", "from-the-project")
    hylo_env.LOADED["GOOGLE_API_KEY"] = "project"
    for name, where in [("GROQ_API_KEY", "the hub's environment"), ("GOOGLE_API_KEY", "the project's .env")]:
        for route, body in [("keys/set", {"env": name, "value": SECRET}), ("keys/unset", {"env": name})]:
            status, out = _req(web, "POST", f"/hub/api/{route}", body=body)
            assert status == 409 and where in out["error"] and _nowhere(SECRET, out) and "from-the" not in out["error"]
    assert os.environ["GROQ_API_KEY"] == "from-the-shell" and os.environ["GOOGLE_API_KEY"] == "from-the-project"
    assert not userenv.exists()


def test_a_failed_write_says_nothing_of_what_it_was_writing(hubenv, userenv, monkeypatch, caplog):
    web = hubenv["web"]

    def boom(key, value):
        raise RuntimeError(f"could not write the line {key}={value}")

    monkeypatch.setattr(hylo_env, "set_user_env", boom)
    status, out = _req(web, "POST", "/hub/api/keys/set", body={"env": "OPENAI_API_KEY", "value": SECRET})
    assert status == 500 and out == {"ok": False, "error": "hylo's .env could not be written"}
    assert "OPENAI_API_KEY" not in os.environ and _nowhere(SECRET, caplog.text)
    # a body that is not JSON: the answer does not quote it
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", web.port, timeout=5)
    conn.request("POST", "/hub/api/keys/set", body=f'{{"env": "OPENAI_API_KEY", "value": "{SECRET}'.encode(),
                 headers={"Host": f"127.0.0.1:{web.port}", "X-Hylo-Token": web.token, "Content-Type": "application/json"})
    res = conn.getresponse()
    assert res.status == 400 and SECRET.encode() not in res.read()
    conn.close()


def test_without_python_dotenv_the_rows_are_read_only(userenv, monkeypatch):
    def missing(*_a, **_k):
        raise ImportError("dotenv")

    monkeypatch.setattr(hylo_env, "list_user_env", missing)
    monkeypatch.setattr(hylo_env, "set_user_env", missing)
    out = Keys().listing()
    assert out["writable"] is False and not any(r["editable"] for r in out["keys"])
    with pytest.raises(keys_mod.KeysError) as exc:
        Keys().set("OPENAI_API_KEY", SECRET)
    assert exc.value.status == 501 and SECRET not in str(exc.value)


# ---------- the page ----------


def test_the_page_never_keeps_a_key_and_the_sign_in_footnote_is_gone():
    static = Path(__file__).resolve().parents[2] / "src" / "hylo" / "web" / "static"
    html, css, js = [(static / n).read_text() for n in ("hub.html", "hub.css", "hub.js")]
    assert "signin-note" not in html + css + js and "Sign-ins are kept" not in html
    assert '<h2 class="pane-title">API keys</h2>' in html
    assert 'type: "password", autocomplete: "new-password"' in js
    assert 'input.value = "";                       // gone from the page before the request leaves' in js
    assert "localStorage.setItem" not in js.split("const Keys = {")[1].split("const Engines = {")[0]


def test_a_hub_with_nothing_to_list_has_no_pane(tmp_path, userenv):
    ext = load_extension(_make_ext(tmp_path / "x", {"id": "x", "api_keys": {"offer": []}}))
    hub = Hub(store_dir=tmp_path / "store", extensions=[ext], work_dir=tmp_path / "work", logins=EngineLogins(path=str(tmp_path / "none")))
    web = HubServer(hub, port=0).start()
    try:
        assert _req(web, "GET", "/hub/api/info")[1]["keys"] is False and _req(web, "GET", "/hub/api/keys")[1]["keys"] == []
        assert _req(web, "POST", "/hub/api/keys/set", body={"env": "OPENAI_API_KEY", "value": SECRET})[0] == 400
    finally:
        web.stop()
        hub.close()
