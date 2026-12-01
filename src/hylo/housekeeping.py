"""Renaming and removing what a store holds: past sessions, and records.

A session is the folder ``<store>/sessions/<name>`` (its journal, its
agents' logs, its manifest) and, for agents that worked in the store,
their folders ``<store>/sandboxes/<agent id>``. A record is an export
folder or archive in a records directory. Used by the hub
(``hylo.web.hub``) and by ``hylo sessions``.

Removing is moving to a trash folder on the same filesystem, so it is
one rename, and it can be undone until the trash is emptied:

  <store>/trash/<entry>/info.json           what was removed, and when
  <store>/trash/<entry>/session/<name>      the session folder
  <store>/trash/<entry>/sandboxes/<id>      its agents' working files
  <records>/.trash/<entry>/record/<file>    a record

What these functions will not do: touch a running session (the caller
says which are running), act on a name that is not a plain name, move
or delete anything outside the store or the records directory, or
follow a symbolic link. An agent's work in a folder of its own choosing
(``sandbox_dir`` outside ``<store>/sandboxes``) is never touched; it is
reported, so the user is told it stays.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Any

from hylo.persistence import JOURNAL_FILENAME

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
AGENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
ENTRY_ID = re.compile(r"^\d{8}T\d{6}-[0-9a-f]{8}\Z")
ARCHIVE_SUFFIXES = (".tar.gz", ".tgz")
STORE_TRASH = "trash"
RECORDS_TRASH = ".trash"
INFO_FILE = "info.json"
MAX_INFO_BYTES = 256 * 1024
SIZE_SCAN_LIMIT = 200_000       # files counted for "how much is removed"


class HousekeepingError(ValueError):
    """A request that is refused; the message is shown to the user."""


# ---------- paths ----------


def _plain_dir(path: Path) -> bool:
    """A real directory: there, and not a symbolic link."""
    try:
        return not path.is_symlink() and path.is_dir()
    except OSError:
        return False


def _child(parent: Path, name: str) -> Path:
    """``parent/name`` for a single plain component."""
    if not isinstance(name, str) or name in ("", ".", "..") or "/" in name or "\\" in name or "\x00" in name:
        raise HousekeepingError("bad name")
    return parent / name


def check_name(name: Any, what: str = "name") -> str:
    if not isinstance(name, str) or not NAME.match(name):
        raise HousekeepingError(
            f"a {what} is 1 to 64 letters, digits, dots, dashes or underscores, starting with a letter or digit"
        )
    return name


def session_dir(store: Path, name: Any) -> Path:
    """The folder of the stored session ``name``: a real folder directly
    in ``<store>/sessions`` that holds a journal."""
    check_name(name, "session name")
    base = Path(store) / "sessions"
    path = base / name
    if path.is_symlink():
        raise HousekeepingError(f"{name} is a link, not a session folder; it is left alone")
    if not path.is_dir() or not (path / JOURNAL_FILENAME).is_file():
        raise HousekeepingError(f"no session named {name}")
    return path


def _inside(root: Path, rel: Any) -> Path:
    """``root/rel`` for a relative ``/``-separated path with no ``..``
    and no symbolic link on the way or at the end."""
    if not isinstance(rel, str) or not rel or len(rel) > 1024 or rel.startswith("/"):
        raise HousekeepingError("bad path")
    path = Path(root)
    for part in rel.split("/"):
        if part.startswith("."):
            raise HousekeepingError("bad path")
        path = _child(path, part)
        if path.is_symlink():
            raise HousekeepingError(f"{rel} is, or is under, a link; it is left alone")
    return path


# ---------- what a session owns ----------


def session_files(store: Path, name: Any) -> dict[str, Any]:
    """What removing ``name`` takes and what it leaves: ``{"name",
    "agents", "sandboxes": [agent ids whose folder is in the store],
    "outside": [working folders elsewhere, left alone], "bytes",
    "files"}`` (the last two counted up to a limit)."""
    store = Path(store)
    sdir = session_dir(store, name)
    ids: list[str] = []
    named: list[str] = []
    try:
        with (sdir / JOURNAL_FILENAME).open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(entry, dict) or entry.get("kind") != "spawn":
                    continue
                payload = entry.get("payload") if isinstance(entry.get("payload"), dict) else {}
                addr = payload.get("addr")
                aid = addr.get("id") if isinstance(addr, dict) else None
                if isinstance(aid, str) and AGENT_ID.match(aid) and aid not in ids:
                    ids.append(aid)
                spec = payload.get("spec") if isinstance(payload.get("spec"), dict) else {}
                box = spec.get("sandbox_dir")
                if isinstance(box, str) and box and box not in named:
                    named.append(box)
    except OSError:
        pass
    boxes = store / "sandboxes"
    try:
        boxes_real = boxes.resolve()
    except OSError:
        boxes_real = boxes
    mine = [aid for aid in ids if _plain_dir(boxes / aid)]
    outside: list[str] = []
    for raw in named:
        try:
            real = Path(raw).expanduser().resolve()
        except OSError:
            continue
        # A folder the journal names counts as the store's only when it is
        # one of this session's own agents' folders there.
        if real.parent == boxes_real and real.name in mine:
            continue
        if raw not in outside:
            outside.append(raw)
    files, size = _measure([sdir, *(boxes / aid for aid in mine)])
    return {"name": name, "agents": len(ids), "sandboxes": mine, "outside": outside, "bytes": size, "files": files}


def _measure(roots: list[Path]) -> tuple[int, int]:
    files = size = 0
    for root in roots:
        for folder, _dirs, names in os.walk(root, followlinks=False):
            for n in names:
                try:
                    st = os.lstat(os.path.join(folder, n))
                except OSError:
                    continue
                files += 1
                size += st.st_size
                if files >= SIZE_SCAN_LIMIT:
                    return files, size
    return files, size


# ---------- rename ----------


def rename_session(store: Path, old: Any, new: Any) -> Path:
    """Rename a stored session that is not running. The folder is the
    name, so its page, its replay and its export follow; the manifest's
    own ``session`` is set to the new name and the old one is kept
    under ``previous_names``."""
    store = Path(store)
    sdir = session_dir(store, old)
    check_name(new, "session name")
    if new == old:
        raise HousekeepingError("that is its name already")
    target = sdir.parent / new
    if os.path.lexists(target):
        raise HousekeepingError(f"there is a session named {new} already")
    os.rename(sdir, target)
    _rename_in_manifest(target, old, new)
    return target


def _rename_in_manifest(sdir: Path, old: str, new: str) -> None:
    path = sdir / "manifest.json"
    try:
        if path.is_symlink() or not path.is_file():
            return
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return
        before = data.get("previous_names")
        data["previous_names"] = [*(before if isinstance(before, list) else []), old]
        data["session"] = new
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, default=str) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except (OSError, ValueError):
        pass    # the folder is the name; the manifest's copy is a courtesy


def record_path(records: Path, rel: Any) -> Path:
    """A record in ``records`` by its relative path: an export folder or
    an archive, neither a link nor under one."""
    path = _inside(Path(records), rel)
    is_folder = path.is_dir() and (path / JOURNAL_FILENAME).is_file()
    if not is_folder and not (path.is_file() and path.name.endswith(ARCHIVE_SUFFIXES)):
        raise HousekeepingError("no such record")
    return path


def rename_record(records: Path, rel: Any, new: Any) -> str:
    """Rename a record in its own folder; an archive keeps its suffix.
    Returns the new relative path."""
    path = record_path(records, rel)
    check_name(new, "record name")
    suffix = next((s for s in ARCHIVE_SUFFIXES if path.name.endswith(s)), "") if path.is_file() else ""
    if suffix and new.endswith(suffix):
        new = new[: -len(suffix)]
        check_name(new, "record name")
    name = new + suffix
    if name == path.name:
        raise HousekeepingError("that is its name already")
    target = path.parent / name
    if os.path.lexists(target):
        raise HousekeepingError(f"there is a record named {name} already")
    os.rename(path, target)
    return "/".join([*str(rel).split("/")[:-1], name])


# ---------- the trash ----------


def _new_entry(trash: Path) -> Path:
    if trash.is_symlink():
        raise HousekeepingError("the trash folder is a link; nothing was removed")
    trash.mkdir(mode=0o700, parents=True, exist_ok=True)
    entry = trash / f"{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}-{secrets.token_hex(4)}"
    entry.mkdir(mode=0o700)
    return entry


def _write_info(entry: Path, info: dict[str, Any]) -> None:
    (entry / INFO_FILE).write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")


def trash_session(store: Path, name: Any) -> dict[str, Any]:
    """Move a stored session that is not running, and its agents'
    folders in the store, to ``<store>/trash``. Returns the trash entry
    (``list_trash``'s row)."""
    store = Path(store)
    plan = session_files(store, name)
    sdir = session_dir(store, name)
    entry = _new_entry(store / STORE_TRASH)
    info = {"kind": "session", "name": name, "deleted_at": time.time(), "sandboxes": [],
            "left": plan["outside"], "bytes": plan["bytes"], "files": plan["files"]}
    _write_info(entry, info)
    (entry / "session").mkdir()
    os.rename(sdir, entry / "session" / name)
    for aid in plan["sandboxes"]:
        src = store / "sandboxes" / aid
        if not _plain_dir(src):
            continue
        (entry / "sandboxes").mkdir(exist_ok=True)
        try:
            os.rename(src, entry / "sandboxes" / aid)
            info["sandboxes"].append(aid)
        except OSError:
            continue
    _write_info(entry, info)
    return _row(entry, "store")


def trash_record(records: Path, rel: Any) -> dict[str, Any]:
    """Move a record to ``<records>/.trash``."""
    records = Path(records)
    path = record_path(records, rel)
    files, size = _measure([path]) if path.is_dir() else (1, path.lstat().st_size)
    entry = _new_entry(records / RECORDS_TRASH)
    _write_info(entry, {"kind": "record", "name": path.name, "path": rel, "deleted_at": time.time(),
                        "bytes": size, "files": files})
    (entry / "record").mkdir()
    os.rename(path, entry / "record" / path.name)
    return _row(entry, "records")


def _info(entry: Path) -> dict[str, Any] | None:
    path = entry / INFO_FILE
    try:
        if path.is_symlink() or path.stat().st_size > MAX_INFO_BYTES:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _row(entry: Path, where: str) -> dict[str, Any]:
    info = _info(entry) or {}
    kind = info.get("kind") if info.get("kind") in ("session", "record") else None
    num = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) else None  # noqa: E731
    return {
        "id": entry.name, "where": where, "kind": kind,
        "name": info.get("name") if isinstance(info.get("name"), str) else entry.name,
        "path": info.get("path") if isinstance(info.get("path"), str) else None,
        "deleted_at": num(info.get("deleted_at")),
        "bytes": num(info.get("bytes")), "files": num(info.get("files")),
        "sandboxes": len(info["sandboxes"]) if isinstance(info.get("sandboxes"), list) else 0,
    }


def _trash_dirs(store: Path | None, records: Path | None) -> list[tuple[str, Path]]:
    out = []
    if store is not None:
        out.append(("store", Path(store) / STORE_TRASH))
    if records is not None:
        out.append(("records", Path(records) / RECORDS_TRASH))
    return out


def list_trash(store: Path | None, records: Path | None = None) -> list[dict[str, Any]]:
    """What is in the trash, newest first."""
    rows = []
    for where, trash in _trash_dirs(store, records):
        if not _plain_dir(trash):
            continue
        try:
            names = sorted(os.listdir(trash))
        except OSError:
            continue
        for n in names:
            if ENTRY_ID.match(n) and _plain_dir(trash / n):
                rows.append(_row(trash / n, where))
    rows.sort(key=lambda r: r["id"], reverse=True)
    return rows


def _entry(store: Path | None, records: Path | None, where: Any, entry_id: Any) -> Path:
    if not isinstance(entry_id, str) or not ENTRY_ID.match(entry_id):
        raise HousekeepingError("no such entry in the trash")
    trash = dict(_trash_dirs(store, records)).get(where) if isinstance(where, str) else None
    if trash is None or not _plain_dir(trash) or not _plain_dir(trash / entry_id):
        raise HousekeepingError("no such entry in the trash")
    return trash / entry_id


def restore(store: Path | None, records: Path | None, where: Any, entry_id: Any) -> dict[str, Any]:
    """Put a trash entry back where it was. Refused, with nothing
    moved, when a session or record of that name is there now."""
    entry = _entry(store, records, where, entry_id)
    info = _info(entry)
    if info is None:
        raise HousekeepingError("this entry does not say what it was; it can only be deleted")
    if where == "store" and info.get("kind") == "session":
        store = Path(store)  # type: ignore[arg-type]
        name = check_name(info.get("name"), "session name")
        src = entry / "session" / name
        if not _plain_dir(src):
            raise HousekeepingError("this entry holds no session folder")
        dst = store / "sessions" / name
        if os.path.lexists(dst):
            raise HousekeepingError(f"there is a session named {name} now; rename it first")
        boxes = [a for a in info.get("sandboxes") or [] if isinstance(a, str) and AGENT_ID.match(a)
                 and _plain_dir(entry / "sandboxes" / a)]
        taken = [a for a in boxes if os.path.lexists(store / "sandboxes" / a)]
        if taken:
            raise HousekeepingError(f"a working folder of that session is there again ({taken[0]})")
        (store / "sessions").mkdir(parents=True, exist_ok=True)
        os.rename(src, dst)
        for a in boxes:
            (store / "sandboxes").mkdir(exist_ok=True)
            os.rename(entry / "sandboxes" / a, store / "sandboxes" / a)
        out = {"kind": "session", "name": name}
    elif where == "records" and info.get("kind") == "record":
        records = Path(records)  # type: ignore[arg-type]
        rel = info.get("path")
        dst = _inside(records, rel)
        src = entry / "record" / dst.name
        if src.is_symlink() or not src.exists():
            raise HousekeepingError("this entry holds no record")
        if os.path.lexists(dst):
            raise HousekeepingError(f"there is a record at {rel} now; rename it first")
        if not _plain_dir(dst.parent):
            raise HousekeepingError(f"the folder {rel} was in is gone")
        os.rename(src, dst)
        out = {"kind": "record", "name": dst.name, "path": rel}
    else:
        raise HousekeepingError("this entry does not say what it was; it can only be deleted")
    shutil.rmtree(entry, ignore_errors=True)
    return out


def purge(store: Path | None, records: Path | None, where: Any, entry_id: Any) -> None:
    """Delete one trash entry for good. Links inside it are removed as
    links; nothing they point to is touched."""
    shutil.rmtree(_entry(store, records, where, entry_id))


def empty_trash(store: Path | None, records: Path | None = None) -> int:
    """Delete every trash entry for good; how many went."""
    n = 0
    for row in list_trash(store, records):
        try:
            purge(store, records, row["where"], row["id"])
            n += 1
        except (OSError, HousekeepingError):
            continue
    return n
