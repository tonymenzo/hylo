"""Renaming and removing past sessions and records: what moves, what is
refused, and that nothing outside the store or behind a link is touched."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from hylo import housekeeping as hk
from hylo.cli import main


def _session(store: Path, name: str, *, agents=("ag-aaaa1111",), outside: Path | None = None) -> Path:
    sdir = store / "sessions" / name
    (sdir / "agents").mkdir(parents=True)
    lines = []
    for i, aid in enumerate(agents):
        spec = {"label": aid, "sandbox_dir": str(outside) if outside and i == 0 else None}
        lines.append({"kind": "spawn", "ts": 1000.0 + i, "payload": {"addr": {"id": aid}, "spec": spec}})
        (sdir / "agents" / f"{aid}.jsonl").write_text('{"kind": "chunk", "text": "hi"}\n')
        if not (outside and i == 0):
            box = store / "sandboxes" / aid
            box.mkdir(parents=True, exist_ok=True)
            (box / "work.txt").write_text("work")
    (sdir / "journal.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    (sdir / "manifest.json").write_text(json.dumps({"session": name, "config": {"root": {}}}))
    return sdir


@pytest.fixture
def store(tmp_path):
    s = tmp_path / "store"
    _session(s, "one")
    _session(s, "two", agents=("ag-bbbb2222", "ag-cccc3333"))
    return s


# ---------- rename ----------


def test_rename_moves_the_folder_and_keeps_the_old_name_in_the_manifest(store):
    hk.rename_session(store, "one", "first.run-1")
    assert not (store / "sessions" / "one").exists()
    sdir = store / "sessions" / "first.run-1"
    assert (sdir / "journal.jsonl").is_file() and (sdir / "agents" / "ag-aaaa1111.jsonl").is_file()
    manifest = json.loads((sdir / "manifest.json").read_text())
    assert manifest["session"] == "first.run-1" and manifest["previous_names"] == ["one"] and manifest["config"] == {"root": {}}
    assert (store / "sandboxes" / "ag-aaaa1111" / "work.txt").read_text() == "work"     # the files are by agent, not by name
    hk.rename_session(store, "first.run-1", "again")
    assert json.loads((store / "sessions" / "again" / "manifest.json").read_text())["previous_names"] == ["one", "first.run-1"]


@pytest.mark.parametrize("bad", ["", ".", "..", "../x", "a/b", "a\\b", ".hidden", "-dash", "has space", "x" * 65,
                                 "nul\x00", "é", None, 3, ["one"], "sessions/one"])
def test_rename_refuses_what_is_not_a_plain_name(store, bad):
    with pytest.raises(hk.HousekeepingError):
        hk.rename_session(store, "one", bad)
    with pytest.raises(hk.HousekeepingError):
        hk.rename_session(store, bad, "fine")
    assert sorted(p.name for p in (store / "sessions").iterdir()) == ["one", "two"]
    assert not (store / "x").exists() and not (store.parent / "x").exists()


def test_rename_refuses_a_name_in_use_its_own_name_and_a_missing_session(store):
    with pytest.raises(hk.HousekeepingError, match="already"):
        hk.rename_session(store, "one", "two")
    (store / "sessions" / "afile").write_text("x")
    with pytest.raises(hk.HousekeepingError, match="already"):
        hk.rename_session(store, "one", "afile")
    os.symlink(store / "sessions" / "two", store / "sessions" / "dangling")
    with pytest.raises(hk.HousekeepingError, match="already"):
        hk.rename_session(store, "one", "dangling")
    with pytest.raises(hk.HousekeepingError, match="its name already"):
        hk.rename_session(store, "one", "one")
    with pytest.raises(hk.HousekeepingError, match="no session named ghost"):
        hk.rename_session(store, "ghost", "x")
    (store / "sessions" / "nojournal").mkdir()
    with pytest.raises(hk.HousekeepingError, match="no session named"):
        hk.rename_session(store, "nojournal", "x")
    assert (store / "sessions" / "two" / "journal.jsonl").is_file()


def test_a_session_that_is_a_link_is_left_alone(store, tmp_path):
    elsewhere = _session(tmp_path / "other", "theirs")
    os.symlink(elsewhere, store / "sessions" / "linked")
    for act in (lambda: hk.rename_session(store, "linked", "mine"), lambda: hk.trash_session(store, "linked"),
                lambda: hk.session_files(store, "linked")):
        with pytest.raises(hk.HousekeepingError, match="link"):
            act()
    assert (elsewhere / "journal.jsonl").is_file() and (store / "sessions" / "linked").is_symlink()


# ---------- delete, restore, purge ----------


def test_delete_moves_the_session_and_its_agents_folders_to_the_trash_and_restore_puts_them_back(store):
    plan = hk.session_files(store, "two")
    assert plan["agents"] == 2 and plan["sandboxes"] == ["ag-bbbb2222", "ag-cccc3333"] and plan["outside"] == []
    assert plan["files"] == 6 and plan["bytes"] > 0
    row = hk.trash_session(store, "two")
    assert row["kind"] == "session" and row["name"] == "two" and row["sandboxes"] == 2 and hk.ENTRY_ID.match(row["id"])
    assert not (store / "sessions" / "two").exists() and not (store / "sandboxes" / "ag-bbbb2222").exists()
    assert (store / "sandboxes" / "ag-aaaa1111" / "work.txt").is_file()            # another session's files stay
    entry = store / "trash" / row["id"]
    assert (entry / "session" / "two" / "journal.jsonl").is_file() and (entry / "sandboxes" / "ag-cccc3333" / "work.txt").is_file()
    assert [r["id"] for r in hk.list_trash(store)] == [row["id"]]
    assert hk.restore(store, None, "store", row["id"]) == {"kind": "session", "name": "two"}
    assert (store / "sessions" / "two" / "journal.jsonl").is_file() and (store / "sandboxes" / "ag-bbbb2222" / "work.txt").is_file()
    assert hk.list_trash(store) == [] and not entry.exists()


def test_work_outside_the_store_is_reported_and_never_touched(tmp_path):
    store, outside = tmp_path / "store", tmp_path / "workspace"
    outside.mkdir()
    (outside / "thesis.tex").write_text("years of work")
    _session(store, "proj", agents=("ag-dddd4444", "ag-eeee5555"), outside=outside)
    # a folder in the store with the first agent's id that is a link out: not this session's to move
    os.symlink(outside, store / "sandboxes" / "ag-dddd4444")
    plan = hk.session_files(store, "proj")
    assert plan["outside"] == [str(outside)] and plan["sandboxes"] == ["ag-eeee5555"]
    row = hk.trash_session(store, "proj")
    assert (outside / "thesis.tex").read_text() == "years of work"
    assert (store / "sandboxes" / "ag-dddd4444").is_symlink()
    hk.purge(store, None, "store", row["id"])
    assert (outside / "thesis.tex").read_text() == "years of work" and hk.list_trash(store) == []


def test_purge_removes_links_as_links(store, tmp_path):
    keep = tmp_path / "keep"
    keep.mkdir()
    (keep / "mine.txt").write_text("mine")
    os.symlink(keep, store / "sandboxes" / "ag-aaaa1111" / "shortcut")
    os.symlink(keep / "mine.txt", store / "sessions" / "one" / "pointer")
    row = hk.trash_session(store, "one")
    hk.purge(store, None, "store", row["id"])
    assert (keep / "mine.txt").read_text() == "mine" and not (store / "trash" / row["id"]).exists()


def test_a_journal_cannot_name_another_folder_to_take(tmp_path):
    store = tmp_path / "store"
    _session(store, "victim")
    sdir = _session(store, "liar", agents=("ag-ffff6666",))
    lines = [{"kind": "spawn", "ts": 1.0, "payload": {"addr": {"id": bad}, "spec": {}}}
             for bad in ("../sessions/victim", "..", "ag-aaaa1111/../../sessions/victim", "", ".", "a/b")]
    lines.append({"kind": "spawn", "ts": 2.0, "payload": {"addr": {"id": "ag-ffff6666"},
                                                            "spec": {"sandbox_dir": str(store / "sessions" / "victim")}}})
    (sdir / "journal.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    plan = hk.session_files(store, "liar")
    assert plan["sandboxes"] == ["ag-ffff6666"] and plan["outside"] == [str(store / "sessions" / "victim")]
    hk.trash_session(store, "liar")
    assert (store / "sessions" / "victim" / "journal.jsonl").is_file()
    assert (store / "sandboxes" / "ag-aaaa1111" / "work.txt").is_file()


def test_restore_is_refused_when_the_name_is_taken_and_moves_nothing(store):
    row = hk.trash_session(store, "one")
    _session(store, "one", agents=("ag-zzzz9999",))
    with pytest.raises(hk.HousekeepingError, match="named one now"):
        hk.restore(store, None, "store", row["id"])
    assert (store / "trash" / row["id"] / "session" / "one").is_dir()
    hk.rename_session(store, "one", "newer")
    hk.restore(store, None, "store", row["id"])
    assert (store / "sessions" / "one" / "agents" / "ag-aaaa1111.jsonl").is_file()


@pytest.mark.parametrize("bad", ["", "..", "../x", "20260101T000000-zzzzzzzz", "20260101T000000-0000000a/..", None, 7])
def test_trash_entries_are_named_only_by_their_id(store, bad):
    row = hk.trash_session(store, "one")
    for act in (hk.restore, hk.purge):
        with pytest.raises(hk.HousekeepingError):
            act(store, None, "store", bad)
        with pytest.raises(hk.HousekeepingError):
            act(store, None, "elsewhere", row["id"])
    assert (store / "trash" / row["id"]).is_dir() and (store / "sessions" / "two").is_dir()


def test_an_entry_that_lies_about_itself_can_only_be_deleted(store):
    row = hk.trash_session(store, "one")
    entry = store / "trash" / row["id"]
    for info in ({"kind": "session", "name": "../../escaped"}, {"kind": "record", "path": "../x"}, "nonsense", {"kind": "session"}):
        (entry / "info.json").write_text(json.dumps(info))
        with pytest.raises(hk.HousekeepingError):
            hk.restore(store, None, "store", row["id"])
    assert not (store.parent / "escaped").exists() and (entry / "session" / "one").is_dir()
    assert hk.list_trash(store)[0]["id"] == row["id"]
    assert hk.empty_trash(store) == 1 and hk.list_trash(store) == []


def test_a_trash_folder_that_is_a_link_is_not_used(store, tmp_path):
    away = tmp_path / "away"
    away.mkdir()
    os.symlink(away, store / "trash")
    with pytest.raises(hk.HousekeepingError, match="link"):
        hk.trash_session(store, "one")
    assert (store / "sessions" / "one").is_dir() and list(away.iterdir()) == [] and hk.list_trash(store) == []


# ---------- records ----------


@pytest.fixture
def records(tmp_path):
    r = tmp_path / "records"
    (r / "deep").mkdir(parents=True)
    (r / "run1.tar.gz").write_bytes(b"archive")
    (r / "deep" / "run2.tgz").write_bytes(b"archive two")
    (r / "folder" / "agents").mkdir(parents=True)
    (r / "folder" / "journal.jsonl").write_text("{}\n")
    (r / "notes.txt").write_text("not a record")
    return r


def test_records_rename_in_place_and_keep_their_suffix(records):
    assert hk.rename_record(records, "run1.tar.gz", "paper-v2") == "paper-v2.tar.gz"
    assert hk.rename_record(records, "deep/run2.tgz", "second.tgz") == "deep/second.tgz"
    assert hk.rename_record(records, "folder", "study") == "study"
    assert sorted(p.name for p in records.iterdir()) == ["deep", "notes.txt", "paper-v2.tar.gz", "study"]
    with pytest.raises(hk.HousekeepingError, match="already"):
        hk.rename_record(records, "study", "deep")
    for bad in ("../out", "a/b", ".x", "", None):
        with pytest.raises(hk.HousekeepingError):
            hk.rename_record(records, "study", bad)
    for rel in ("notes.txt", "../records/study", "/etc", "missing.tar.gz", ".trash", "deep"):
        with pytest.raises(hk.HousekeepingError):
            hk.rename_record(records, rel, "x")
        with pytest.raises(hk.HousekeepingError):
            hk.trash_record(records, rel)


def test_a_record_goes_to_the_records_own_trash_and_comes_back(records, tmp_path):
    row = hk.trash_record(records, "deep/run2.tgz")
    assert row["where"] == "records" and row["kind"] == "record" and row["path"] == "deep/run2.tgz" and row["bytes"] == 11
    assert not (records / "deep" / "run2.tgz").exists() and (records / ".trash" / row["id"] / "record" / "run2.tgz").is_file()
    assert [r["id"] for r in hk.list_trash(None, records)] == [row["id"]]
    (records / "deep" / "run2.tgz").write_bytes(b"newer")
    with pytest.raises(hk.HousekeepingError, match="now"):
        hk.restore(None, records, "records", row["id"])
    (records / "deep" / "run2.tgz").unlink()
    assert hk.restore(None, records, "records", row["id"])["path"] == "deep/run2.tgz"
    assert (records / "deep" / "run2.tgz").read_bytes() == b"archive two"
    # a record that is a link, or under one, is left alone
    out = tmp_path / "out"
    out.mkdir()
    (out / "theirs.tar.gz").write_bytes(b"x")
    os.symlink(out / "theirs.tar.gz", records / "linked.tar.gz")
    os.symlink(out, records / "via")
    for rel in ("linked.tar.gz", "via/theirs.tar.gz"):
        with pytest.raises(hk.HousekeepingError, match="link"):
            hk.trash_record(records, rel)
        with pytest.raises(hk.HousekeepingError, match="link"):
            hk.rename_record(records, rel, "mine")
    assert (out / "theirs.tar.gz").read_bytes() == b"x"


# ---------- hylo sessions ----------


def test_the_command_line_does_the_same(store, capsys, monkeypatch):
    monkeypatch.setenv("HOME", str(store.parent / "home"))
    run = lambda *a: main(["sessions", "--store", str(store), *a])  # noqa: E731
    assert run("ls") == 0 and "finished one" in " ".join(capsys.readouterr().out.split())
    assert run("mv", "one", "two") == 1 and "already" in capsys.readouterr().out
    assert run("mv", "one", "../x") == 1
    assert run("mv", "one", "uno") == 0 and (store / "sessions" / "uno").is_dir()
    assert run("rm", "ghost") == 1
    assert run("rm", "uno") == 0 and not (store / "sessions" / "uno").exists()
    capsys.readouterr()
    assert run("trash") == 0 and "uno" in capsys.readouterr().out
    assert run("restore", "nothing") == 1
    assert run("restore", "uno") == 0 and (store / "sandboxes" / "ag-aaaa1111" / "work.txt").is_file()
    assert run("rm", "two") == 0
    monkeypatch.setattr("builtins.input", lambda _prompt: "n")
    assert run("empty-trash") == 1 and len(hk.list_trash(store)) == 1
    assert run("empty-trash", "--yes") == 0 and hk.list_trash(store) == []
