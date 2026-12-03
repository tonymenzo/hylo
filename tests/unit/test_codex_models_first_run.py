"""A new installation has no Codex model cache: the table is asked of the CLI."""
import json
import os
import stat

import hylo.models as models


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
