"""Codex's cached model list from before an upgrade is replaced by what the installed CLI says."""
import json
import os
import stat
import time

import pytest

import hylo.models as models
import hylo.web.harness as harness
from hylo.web.logins import EngineLogins


@pytest.fixture(autouse=True)
def _nothing_asked_yet(monkeypatch):
    models.forget_codex_models()
    monkeypatch.setattr(models, "_CLI_VERSIONS", {})
    yield
    models.forget_codex_models()


def _cli(tmp_path, version, slugs, count):
    table = json.dumps({"models": [{"slug": s, "priority": i} for i, s in enumerate(slugs)]})
    exe = tmp_path / "bin" / "codex"
    exe.parent.mkdir()
    exe.write_text(
        "#!/bin/sh\n"
        f'[ "$1" = "--version" ] && {{ echo "codex-cli {version}"; exit 0; }}\n'
        f'[ "$1 $2" = "login status" ] && {{ echo "Logged in using ChatGPT"; exit 0; }}\n'
        f"echo x >> {count}; echo \'{table}\'\n"
    )
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return str(exe.parent)


def _cache(tmp_path, wrote, slugs):
    home = tmp_path / "home"
    home.mkdir()
    (home / "models_cache.json").write_text(json.dumps(
        {"client_version": wrote, "models": [{"slug": s, "priority": i} for i, s in enumerate(slugs)]}
    ))
    return str(home)


def test_a_list_written_by_an_older_codex_is_asked_again(tmp_path, monkeypatch):
    count = tmp_path / "count"
    monkeypatch.setenv("CODEX_HOME", _cache(tmp_path, "1.0.0", ["gx-old"]))
    monkeypatch.setenv("PATH", _cli(tmp_path, "1.1.0", ["gx-new", "gx-old"], count) + os.pathsep + os.environ["PATH"])
    assert [e.model for e in models._codex_entries()] == ["gx-old"]              # a listing waits on nothing
    assert models.codex_list_outdated(wait=False) is None and models.codex_list_outdated() is True
    assert [e.model for e in models._codex_entries(probe=True)] == ["gx-new", "gx-old"]
    assert [e.model for e in models._codex_entries()] == ["gx-new", "gx-old"]    # kept, with the file still the old one
    assert [e.model for e in models._codex_entries(probe=True)] == ["gx-new", "gx-old"]
    assert count.read_text().count("x") == 1 and models.codex_list_outdated() is False


def test_a_list_written_by_the_installed_codex_is_read_as_it_is(tmp_path, monkeypatch):
    count = tmp_path / "count"
    monkeypatch.setenv("CODEX_HOME", _cache(tmp_path, "1.1.0", ["gx-account"]))
    monkeypatch.setenv("PATH", _cli(tmp_path, "1.1.0", ["gx-new"], count) + os.pathsep + os.environ["PATH"])
    assert models.codex_list_outdated() is False
    assert [e.model for e in models._codex_entries(probe=True)] == ["gx-account"] and not count.exists()


class _Logins:
    on_change: list = []

    def recent(self, engine, **_):
        return {"installed": True, "signed_in": True}

    def access(self, engine, **_):
        return {"mode": "account", "key": None, "label": engine}


def test_the_form_replaces_an_old_list_without_being_asked_to(tmp_path, monkeypatch):
    count = tmp_path / "count"
    monkeypatch.setenv("CODEX_HOME", _cache(tmp_path, "1.0.0", ["gx-old"]))
    monkeypatch.setenv("PATH", _cli(tmp_path, "1.1.0", ["gx-new", "gx-old"], count) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("HYLO_MODEL_PROBE", "1")
    monkeypatch.setattr(harness, "start_claude_probe", lambda: False)
    h = harness.Harness(_Logins())
    for _ in range(200):
        out = h.options({"root": {"engine": "codex"}})
        row = next(r for r in out["engines"] if r["id"] == "codex")
        if [m["model"] for m in row["models"]] == ["gx-new", "gx-old"] and not row["loading"]:
            break
        time.sleep(0.05)
    assert [m["model"] for m in row["models"]] == ["gx-new", "gx-old"] and not out["probing"]
    for _ in range(200):
        if not harness._CODEX_ASK["running"]:
            break
        time.sleep(0.05)
    h.options({"root": {"engine": "codex"}})
    assert count.read_text().count("x") == 1                                    # and it is not asked again


def test_an_engines_row_says_which_version_is_installed(tmp_path):
    logins = EngineLogins(path=_cli(tmp_path, "1.1.0", [], tmp_path / "count"))
    try:
        rows = {r["id"]: r for r in logins.listing(wait=True)["engines"]}
    finally:
        logins.close()
    assert rows["codex"]["version"] == "1.1.0"
    assert all(r["version"] is None for r in rows.values() if not r["installed"])
