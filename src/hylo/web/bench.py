"""Runs in a session's workspace, drawn by toolbench's dashboard inside
hylo's page.

toolbench is optional. When it is installed (importable where hylo
runs), a session's ``/api/meta`` names the dashboard's stylesheet and
script under ``bench`` and the session answers the dashboard's requests;
when it is not, ``bench`` is null and nothing else changes. hylo takes
four things from it and nothing more:

  ``toolbench.dashboard.assets()``        where its stylesheet and script
                                          are, served at /static/bench/
  ``toolbench.dashboard.CampaignReader``  reads a folder of runs
  ``toolbench.dashboard.answer()``        the reply to one request
  ``ToolbenchDashboard.mount()``          in the browser

hylo's own page has no tab for it: which folder of a workspace holds
runs is the business of whoever starts them, so an extension's panel
mounts the dashboard (static/ext.js) and names the folder, inside the
workspace of the session's root agent, with each request:

  GET /api/bench/<route>?dir=<folder>&...   state, trial, events, prompts,
                                            files, file, feedback, summary

Nothing is written and nothing in the folder is imported or run.
"""

from __future__ import annotations

import importlib
import importlib.util
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

from hylo.web import files
from hylo.web.trace import MAX_ASSET_BYTES, _TYPES

# Readers keep what they parsed of finished trials; one a folder, the last few folders.
MAX_READERS = 8

_lock = threading.Lock()
_available: bool | None = None
_readers: "OrderedDict[str, Any]" = OrderedDict()


def _dashboard() -> Any:
    return importlib.import_module("toolbench.dashboard")


def available() -> bool:
    """Whether toolbench is installed with what this view uses. Checked
    once per process: installing it takes effect at the next start."""
    global _available
    if _available is None:
        ok = False
        try:
            if importlib.util.find_spec("toolbench") is not None:
                d = _dashboard()
                ok = all(callable(getattr(d, name, None)) for name in ("assets", "answer", "CampaignReader"))
        except Exception:  # a broken install is the same as none
            ok = False
        _available = ok
    return _available


def _assets() -> tuple[Path, list[str], str]:
    info = _dashboard().assets()
    return Path(info["dir"]).resolve(), [str(n) for n in info.get("files") or []], str(info.get("global") or "ToolbenchDashboard")


def asset(name: str) -> tuple[bytes, str] | None:
    """One of the dashboard's static files, by the name toolbench lists
    for it: its bytes and content type, or None. Only the files
    ``assets()`` names, only stylesheets and scripts, and only from
    inside toolbench's own directory."""
    if not available():
        return None
    try:
        base, names, _ = _assets()
        if name not in names:
            return None
        path = (base / name).resolve()
        ctype = _TYPES.get(path.suffix)
        if ctype is None or path.parent != base or not path.is_file() or path.stat().st_size > MAX_ASSET_BYTES:
            return None
        return path.read_bytes(), ctype
    except Exception:
        return None


def info() -> dict[str, Any] | None:
    """What a panel needs to load the dashboard, or None without toolbench."""
    if not available():
        return None
    try:
        _, names, name = _assets()
        return {
            "css": [f"/static/bench/{n}" for n in names if n.endswith(".css")],
            "js": [f"/static/bench/{n}" for n in names if n.endswith(".js")],
            "global": name,
        }
    except Exception:
        return None


def answer(workspace: Path, route: str, query: dict[str, str]) -> dict[str, Any] | str | None:
    """The dashboard's reply to ``route`` over the runs in ``query["dir"]``,
    a folder inside ``workspace``: JSON as a dict, a run's summary as
    text, None for what is not there. A folder not made yet has no runs."""
    if not available():
        raise ValueError("toolbench is not installed where hylo runs")
    folder = files.resolve(workspace, query.get("dir"))
    with _lock:
        reader = _readers.pop(str(folder), None) or _dashboard().CampaignReader(folder)
        _readers[str(folder)] = reader
        while len(_readers) > MAX_READERS:
            _readers.popitem(last=False)
    return _dashboard().answer(reader, route, {k: v for k, v in query.items() if k != "dir"})
