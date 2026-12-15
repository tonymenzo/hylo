"""The trace view: every tool call, command, message and file of a
session, drawn by tooltrace's viewer inside hylo's page.

tooltrace is optional. When it is installed (importable where hylo
runs), a session page has a "trace" tab; when it is not, the tab is
absent and nothing else changes. hylo takes three things from it and
nothing more:

  ``tooltrace.viewer.assets()``        where its stylesheet and script
                                       are, served at /static/trace/
  ``tooltrace.session.viewer_data()``  the viewer's data, built in memory
                                       from the session's journal and logs
  ``TooltraceViewer.mount()``          in the browser (static/app.js)

Nothing is written, nothing is fetched from outside, and nothing in a
session or a record is imported or run: the data is built from the
journal and the agents' logs (what ``hylo export`` carries, so a record
shows the same trace) and from the files' names, sizes and hashes.

Building costs time on a large session, so each session keeps its last
build, keyed by the size and time of its journal and logs:

  files=0   agents, calls, commands, messages; the sandbox unread
  files=1   the same with the file list and what each call read or
            wrote; the sandbox is hashed (tooltrace keeps hashes by
            path, size and mtime, so a second build reads only what
            changed)

An export carries its trace (``trace.json``, written by ``hylo export``
where the session's files still were), and a replay of it shows that:
parsed and checked as data, it lists files the record may not hold.

A build runs in the request's thread (the server gives each request its
own), one at a time per session, and never more often than
``MIN_REBUILD_S``: a page polling a running session gets ``unchanged``
or the last build until then.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

# What /static/trace/ may serve: tooltrace's own names for its two files.
_TYPES = {".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8"}
MAX_ASSET_BYTES = 4 * 1024 * 1024
# A running session's trace is rebuilt at most this often.
MIN_REBUILD_S = {False: 2.0, True: 10.0}   # by ``files``
# An export's own trace (``hylo export`` writes it where the files are).
RECORD_TRACE = "trace.json"
MAX_RECORD_TRACE_BYTES = 64 * 1024 * 1024
MAX_SESSIONS = 4                            # builds kept (a few MB each)

_lock = threading.Lock()
_available: bool | None = None
_caches: "OrderedDict[str, _Cache]" = OrderedDict()


def available() -> bool:
    """Whether tooltrace is installed with what this view uses. Checked
    once per process: installing it takes effect at the next start."""
    global _available
    if _available is None:
        ok = False
        try:
            if importlib.util.find_spec("tooltrace") is not None:
                viewer = importlib.import_module("tooltrace.viewer")
                session = importlib.import_module("tooltrace.session")
                ok = callable(getattr(viewer, "assets", None)) and callable(getattr(session, "viewer_data", None))
        except Exception:  # a broken install is the same as none
            ok = False
        _available = ok
    return _available


def asset(name: str) -> tuple[bytes, str] | None:
    """One of the viewer's static files, by the name tooltrace lists for
    it (``viewer.css``, ``viewer.js``): its bytes and content type, or
    None. Only the files ``assets()`` names, only stylesheets and
    scripts, and only from inside tooltrace's own directory."""
    if not available():
        return None
    try:
        info = importlib.import_module("tooltrace.viewer").assets()
        names = [str(n) for n in info.get("files") or []]
        base = Path(info["dir"]).resolve()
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
    """What the page needs to load the viewer, or None without tooltrace."""
    if not available():
        return None
    try:
        a = importlib.import_module("tooltrace.viewer").assets()
        names = [str(n) for n in a.get("files") or []]
        return {
            "css": [f"/static/trace/{n}" for n in names if n.endswith(".css")],
            "js": [f"/static/trace/{n}" for n in names if n.endswith(".js")],
            "global": str(a.get("global") or "TooltraceViewer"),
        }
    except Exception:
        return None


def _signature(session_dir: Path, trace_dir: Path | None = None) -> str:
    """Changes whenever the journal, an agent's log or the captured
    trace does."""
    h = hashlib.sha256()
    logs = sorted((session_dir / "agents").glob("*.jsonl")) if (session_dir / "agents").is_dir() else []
    captured = sorted(Path(trace_dir).glob("*.jsonl")) if trace_dir is not None and Path(trace_dir).is_dir() else []
    for p in [session_dir / "journal.jsonl", *logs, *captured]:
        try:
            st = p.stat()
        except OSError:
            continue
        h.update(f"{p.name}:{st.st_size}:{st.st_mtime_ns};".encode())
    return h.hexdigest()[:16]


class _Cache:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        # by ``files``: (signature, built at (monotonic), build seconds, data as JSON bytes)
        self.built: dict[bool, tuple[str, float, float, bytes]] = {}


def _cache(key: str) -> _Cache:
    with _lock:
        c = _caches.get(key)
        if c is None:
            c = _caches[key] = _Cache()
        _caches.move_to_end(key)
        while len(_caches) > MAX_SESSIONS:
            _caches.popitem(last=False)
        return c


def _recorded(session_dir: Path) -> bytes | None:
    """The trace an export carries, as compact JSON, when it is there and
    has the viewer's shape. It is data from a record: parsed, checked
    and written out again, never trusted further than that."""
    path = session_dir / RECORD_TRACE
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_RECORD_TRACE_BYTES:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not (
        isinstance(data, dict) and isinstance(data.get("nodes"), list) and isinstance(data.get("edges"), list)
        and isinstance(data.get("meta", {}), dict) and isinstance(data.get("files", {}), dict)
    ):
        return None
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def forget(session_dir: Path) -> None:
    """Drop what is kept for a session folder (it was renamed or removed)."""
    prefix = f"{Path(session_dir)}|"
    with _lock:
        for key in [k for k in _caches if k.startswith(prefix)]:
            _caches.pop(key, None)


def build(
    session_dir: Path, *, sandbox: Path | None, live: bool, files: bool = True, rev: str | None = None,
    trace_dir: Path | None = None,
) -> bytes:
    """The ``GET /api/trace`` answer, as JSON bytes: ``{"ok", "rev",
    "files", "build_s", "data"}``, or ``{"ok", "rev", "unchanged": true}``
    when ``rev`` is what the caller already shows.

    ``sandbox`` is where hylo knows the agents' files to be; it is always
    passed on, so tooltrace never goes looking for a directory the
    journal names (a record's journal is untrusted). None, or a
    directory that is not there, gives the trace without files.

    ``trace_dir`` is the trace toolbase captured for the session
    (``hylo.trace.captured_dir``), which has the calls made inside
    background jobs; None builds from the session's logs alone.

    An export that carries its trace (``trace.json``, written by ``hylo
    export`` where the files were) is shown as it is: it lists the files
    the record may not hold."""
    if not available():
        raise ValueError("the trace view needs tooltrace, which is not installed")
    session_dir = Path(session_dir)
    if not live and (session_dir / RECORD_TRACE).exists():
        cache = _cache(f"{session_dir}|{RECORD_TRACE}")
        with cache.lock:
            try:
                st = (session_dir / RECORD_TRACE).stat()
                sig = hashlib.sha256(f"{st.st_size}:{st.st_mtime_ns}".encode()).hexdigest()[:16]
            except OSError:
                sig = ""
            hit = cache.built.get(True)
            if hit is None or hit[0] != sig:
                body = _recorded(session_dir)
                hit = cache.built[True] = (sig, time.monotonic(), 0.0, body or b"")
        if hit[3]:
            full = f"{hit[0]}-r"
            if rev and rev == full:
                return json.dumps({"ok": True, "rev": full, "unchanged": True}).encode("utf-8")
            head = json.dumps({"ok": True, "rev": full, "files": True, "recorded": True, "build_s": 0.0}).encode("utf-8")
            return head[:-1] + b',"data":' + hit[3] + b"}"
    if sandbox is None or not Path(sandbox).is_dir():
        files, sandbox = False, session_dir / ".no-sandbox"
    cache = _cache(f"{session_dir}|{sandbox}")
    with cache.lock:   # one build at a time; the others wait for it
        sig = _signature(session_dir, trace_dir)
        hit = cache.built.get(files)
        fresh = hit is not None and (
            hit[0] == sig or (live and time.monotonic() - hit[1] < MIN_REBUILD_S[files])
        )
        if not fresh:
            t0 = time.monotonic()
            viewer_data = importlib.import_module("tooltrace.session").viewer_data
            options = {"trace_dir": Path(trace_dir)} if trace_dir is not None else {}
            data = viewer_data(session_dir, sandbox=Path(sandbox), live=live, files=files, redact=False, **options)
            body = json.dumps(data, default=str, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            now = time.monotonic()
            hit = cache.built[files] = (sig, now, round(now - t0, 3), body)
        sig, _at, took, body = hit
    full = f"{sig}-{int(files)}"
    if rev and rev == full:
        return json.dumps({"ok": True, "rev": full, "unchanged": True}).encode("utf-8")
    head = json.dumps({"ok": True, "rev": full, "files": files, "build_s": took}).encode("utf-8")
    return head[:-1] + b',"data":' + body + b"}"
