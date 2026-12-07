"""A new installation has no Codex model cache: the table is asked of the CLI."""
import json
import os
import stat

import pytest

import hylo.models as models
import hylo.web.harness as harness


@pytest.fixture(autouse=True)
def _nothing_asked_yet(monkeypatch):
    models.forget_codex_models()
    yield
    models.forget_codex_models()


def _cli(tmp_path, body):
    exe = tmp_path / "bin" / "codex"
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\n" + body + "\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return str(exe.parent)


def test_models_come_from_the_cli_when_there_is_no_cache(tmp_path, monkeypatch):
    table = json.dumps({"models": [{"slug": "gx-main", "priority": 1}, {"slug": "gx-hidden", "visibility": "hide"}]})
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", _cli(tmp_path, f"[ \"$1 $2\" = \"debug models\" ] && echo '{table}'") + os.pathsep + os.environ["PATH"])
    monkeypatch.setattr(models, "_CODEX_ASKED_AT", 0.0)
    assert models._codex_entries() == []                    # a listing waits on nothing
    assert [e.id for e in models._codex_entries(probe=True)] == ["codex/gx-main"]


def test_a_cli_that_cannot_say_is_not_asked_again_at_once(tmp_path, monkeypatch):
    count = tmp_path / "count"
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", _cli(tmp_path, f"echo x >> {count}; exit 1") + os.pathsep + os.environ["PATH"])
    monkeypatch.setattr(models, "_CODEX_ASKED_AT", 0.0)
    assert models._codex_entries(probe=True) == [] and models._codex_entries(probe=True) == []
    assert count.read_text().count("x") == 1


def test_a_list_from_a_cli_that_writes_no_cache_is_kept(tmp_path, monkeypatch):
    """Codex that is not signed in lists its models and writes no cache:
    what it said is what the next listing has, and it is not asked again."""
    count = tmp_path / "count"
    table = json.dumps({"models": [{"slug": "gx-main", "priority": 1}]})
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", _cli(tmp_path, f"echo x >> {count}; echo '{table}'") + os.pathsep + os.environ["PATH"])
    assert models._codex_entries() == []
    assert models._codex_ask_models() is not None
    assert [e.id for e in models._codex_entries()] == ["codex/gx-main"] and count.read_text().count("x") == 1
    # Codex's own cache, once it writes one, is what is read
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "models_cache.json").write_text(json.dumps({"models": [{"slug": "gx-account", "priority": 1}]}))
    assert [e.id for e in models._codex_entries()] == ["codex/gx-account"]


def test_a_sign_in_lifts_the_wait_after_a_refusal(tmp_path, monkeypatch):
    """Asked while not signed in, the CLI may refuse, and is then left
    alone for a minute: the minute after signing in. A sign-in or a
    sign-out forgets that, and what was listed for the other account."""
    count, ok = tmp_path / "count", tmp_path / "ok"
    table = json.dumps({"models": [{"slug": "gx-main", "priority": 1}]})
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", _cli(tmp_path, f"echo x >> {count}; [ -e {ok} ] || exit 1; echo '{table}'") + os.pathsep + os.environ["PATH"])
    assert models._codex_entries(probe=True) == [] and models._codex_entries(probe=True) == []
    ok.write_text("")                                   # signed in now, but the minute has not passed
    assert models._codex_entries(probe=True) == [] and count.read_text().count("x") == 1
    models.forget_codex_models()
    assert [e.id for e in models._codex_entries(probe=True)] == ["codex/gx-main"] and count.read_text().count("x") == 2
    models.forget_codex_models()                        # a sign-out: the list is the account's, so it goes too
    assert models._codex_entries() == []


class _Logins:
    on_change: list = []

    def recent(self, engine, **_):
        return {"installed": True, "signed_in": True}

    def access(self, engine, **_):
        return {"mode": "account", "key": None, "label": engine}


def _codex_row(h):
    out = h.options({"root": {"engine": "codex"}})
    return next(r for r in out["engines"] if r["id"] == "codex"), out["probing"]


def test_the_form_is_told_a_list_is_on_its_way_and_then_has_it(tmp_path, monkeypatch):
    go = tmp_path / "go"
    table = json.dumps({"models": [{"slug": "gx-main", "priority": 1}, {"slug": "gx-mini", "priority": 2}]})
    body = f"while [ ! -e {go} ]; do sleep 0.05; done; echo '{table}'"
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", _cli(tmp_path, body) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("HYLO_MODEL_PROBE", "1")
    monkeypatch.setattr(harness, "start_claude_probe", lambda: False)      # this test is Codex's
    h = harness.Harness(_Logins())
    row, probing = _codex_row(h)
    assert (row["models"], row["loading"], probing) == ([], True, True)    # asked in the background; the request did not wait
    row, probing = _codex_row(h)
    assert (row["models"], row["loading"], probing) == ([], True, True)    # "none" is not kept while it is on its way
    go.write_text("")
    for _ in range(200):
        row, probing = _codex_row(h)
        if row["models"]:
            break
        import time
        time.sleep(0.05)
    assert [m["id"] for m in row["models"]] == ["codex/gx-main", "codex/gx-mini"] and (row["loading"], probing) == (False, False)


def test_a_changed_sign_in_asks_codex_again_at_once(tmp_path, monkeypatch):
    count, ok = tmp_path / "count", tmp_path / "ok"
    table = json.dumps({"models": [{"slug": "gx-main", "priority": 1}]})
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", _cli(tmp_path, f"echo x >> {count}; [ -e {ok} ] || exit 1; echo '{table}'") + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("HYLO_MODEL_PROBE", "1")
    monkeypatch.setattr(harness, "start_claude_probe", lambda: False)
    h = harness.Harness(_Logins())

    def settle():
        import time
        for _ in range(200):
            if not harness._CODEX_ASK["running"]:
                return
            time.sleep(0.05)

    assert _codex_row(h)[0]["models"] == []
    settle()
    assert count.read_text().count("x") == 1                    # refused, while not signed in
    row, probing = _codex_row(h)
    settle()
    assert (row["models"], row["loading"], probing) == ([], False, False) and count.read_text().count("x") == 1   # left alone: free text
    ok.write_text("")
    h.forget("codex")                                           # what the hub does when a sign-in completes
    settle()
    assert count.read_text().count("x") == 2
    row, probing = _codex_row(h)
    assert [m["id"] for m in row["models"]] == ["codex/gx-main"] and not probing


def test_claude_lists_the_accounts_own_models_after_its_aliases(monkeypatch):
    from hylo import models
    from hylo.engines import claude_agent as ca

    monkeypatch.setenv("HYLO_MODEL_PROBE", "0")
    monkeypatch.setattr(ca, "_MODEL_MAP", {})
    # Before the account's table is known: the aliases, the newest family among them.
    assert [e.model for e in models._claude_entries()] == ["default", "opus", "fable", "sonnet", "haiku"]
    ca._record_models({"models": [
        {"value": "default", "resolvedModel": "claude-opus-9"}, {"value": "opus", "resolvedModel": "claude-opus-9"},
        {"value": "fable", "resolvedModel": "claude-fable-9"}, {"value": "claude-fable-8", "resolvedModel": "claude-fable-8"},
        {"value": "claude-opus-8", "resolvedModel": "claude-opus-8"},
    ]})
    entries = models._claude_entries()
    # An alias's own model is not listed twice; one the account names itself comes after the aliases.
    assert [e.model for e in entries] == ["default", "opus", "fable", "claude-fable-8", "claude-opus-8"]
    assert [e.resolves_to for e in entries][:3] == ["claude-opus-9", "claude-opus-9", "claude-fable-9"]


def test_the_form_waits_for_claudes_own_table(monkeypatch):
    monkeypatch.setattr(harness, "start_claude_probe", lambda: True)
    monkeypatch.setattr(harness, "start_codex_ask", lambda: None)
    h = harness.Harness(_Logins())
    claude = lambda out: next(r for r in out["engines"] if r["id"] == "claude_agent")  # noqa: E731
    monkeypatch.setitem(harness._PROBE, "started", True)
    monkeypatch.setitem(harness._PROBE, "done", False)
    out = h.options({"root": {"engine": "claude_agent"}})
    assert claude(out)["loading"] is True and out["probing"] is True
    monkeypatch.setitem(harness._PROBE, "done", True)
    out = h.options({"root": {"engine": "claude_agent"}})
    assert claude(out)["loading"] is False and out["probing"] is False
