"""Sessions an agent started, shown in the tree of the session it belongs to.

An agent can start hylo sessions of its own: a tool that runs a task under
another configuration and keeps the record. Such a record is an ordinary
session folder (journal, manifest, agents' logs) somewhere in the root
agent's workspace, and nothing in the outer session's journal names it.

Which folder holds them is the business of whoever starts them, so an
extension names it (``"nested"`` in its manifest, web/ext.py) and the page
sends it with each request (``?nested=<folder>``). The sessions found
there are read as replays, whole and read-only, and their agents are added
under the root of the outer session's tree; a request about one of those
agents is answered by the replay that holds it. A session still running is
read as far as it has been written.

Nothing is written, and nothing outside the named folder is looked at.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

from hylo.persistence import JOURNAL_FILENAME
from hylo.web import files

# How far below the folder a session store is looked for, and how long a listing is kept.
MAX_DEPTH = 4
LISTING_TTL_S = 5.0
MAX_VIEWS = 32

_lock = threading.Lock()
_listings: dict[str, tuple[float, list[tuple[str, Path]]]] = {}
_views: "OrderedDict[str, tuple[tuple[int, int], Any]]" = OrderedDict()


def _stores(folder: Path, depth: int = 0) -> list[Path]:
    """The session stores under ``folder`` (directories with a ``sessions``
    folder). Where a directory holds one, the rest of it is not searched:
    that is the sessions' own working space."""
    try:
        subs = sorted(p for p in folder.iterdir() if p.is_dir() and not p.is_symlink() and not p.name.startswith("."))
    except OSError:
        return []
    found = [p for p in subs if (p / "sessions").is_dir()]
    if found or depth >= MAX_DEPTH:
        return found
    return [store for p in subs for store in _stores(p, depth + 1)]


def find(workspace: Path, folder: str | None) -> list[tuple[str, Path]]:
    """``(label, session folder)`` for each session kept under ``folder``
    of ``workspace``, oldest first. The label is where its store is,
    relative to the folder."""
    root = files.resolve(workspace, folder)
    now = time.monotonic()
    with _lock:
        hit = _listings.get(str(root))
        if hit is not None and now - hit[0] < LISTING_TTL_S:
            return hit[1]
    out: list[tuple[float, str, Path]] = []
    for store in _stores(root) if root.is_dir() else []:
        label = store.parent.relative_to(root).as_posix()
        for session in sorted((store / "sessions").iterdir()):
            journal = session / JOURNAL_FILENAME
            if journal.is_file() and not session.is_symlink():
                out.append((journal.stat().st_mtime, label if label != "." else store.name, session))
    listing = [(label, session) for _, label, session in sorted(out, key=lambda r: (r[0], r[1]))]
    with _lock:
        _listings[str(root)] = (now, listing)
    return listing


def view(session_dir: Path) -> Any:
    """A replay of the session in ``session_dir`` as far as it is written,
    rebuilt when its journal has grown."""
    from hylo.web.state import SessionView

    st = (session_dir / JOURNAL_FILENAME).stat()
    stamp = (st.st_size, st.st_mtime_ns)
    key = str(session_dir)
    with _lock:
        hit = _views.get(key)
        if hit is not None and hit[0] == stamp:
            _views.move_to_end(key)
            return hit[1]
    built = SessionView.replay_session(session_dir)
    with _lock:
        _views[key] = (stamp, built)
        while len(_views) > MAX_VIEWS:
            _views.popitem(last=False)
    return built
