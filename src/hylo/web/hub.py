"""The web hub: every session behind one port.

``hylo web --hub`` serves a home page that lists sessions, starts new
ones from presets, replays finished ones and exported records, and
shows a setup checklist. Each session's own page and API are reached
under a prefix on the hub's port:

  GET  /                           the hub page (static)
  GET  /static/<file>              scripts and stylesheets
  GET  /ext/<ext>/<file>           an extension's static files
  GET  /s/<session>/               the session page (static)
  *    /s/<session>/api/...        that session's API (see ``server``)
  GET  /r/<record>/                the session page, for a record
  GET  /r/<record>/api/...         the record's API, read-only
  GET  /hub/api/info               name, version, what is configured, extensions
  GET  /hub/api/sessions           running and finished sessions
  GET  /hub/api/presets            configs a session can be started from
  GET  /hub/api/records            exports in the records directory
  GET  /hub/api/doctor             the setup checklist (cached briefly)
  POST /hub/api/doctor             run the checks again
  POST /hub/api/doctor/set         {key, value} -> apply one row's edit (--doctor-set), then check again
  POST /hub/api/doctor/choose      {key} -> {path}: this machine's file dialog, for a row whose edit names a pick
  POST /hub/api/report             {where, error, client} -> the address of a new issue (an extension's ``report``)
  GET  /hub/api/catalog            toolkits, bundles, tools and skills to pick from
  GET  /hub/api/loadouts           named loadouts of the toolbase project
  GET  /hub/api/loadout?name=      one loadout, as a selection
  POST /hub/api/loadouts           {name, selection, overwrite} -> save one
  GET  /hub/api/models?preset=&engine=   engines a preset can run on, and their models
  GET  /hub/api/engines            engines with a sign-in, and their state
  POST /hub/api/engines/login      {engine, method} -> run its login command
  POST /hub/api/engines/code       {engine, code} -> the pasted code, to its stdin
  POST /hub/api/engines/cancel     {engine}
  POST /hub/api/engines/logout     {engine}
  POST /hub/api/sessions           {preset, task, fields, harness, advanced, curation} -> start one
  POST /hub/api/sessions/stop      {name}
  GET  /hub/api/keys               provider keys: set or not, from where, used by what (never a value)
  POST /hub/api/keys/set           {env, value}   into hylo's own .env
  POST /hub/api/keys/unset         {env}
  GET  /hub/api/sessions/removal?name=   what deleting it takes and leaves
  POST /hub/api/sessions/title     {name, title}  its display title; running or not
  POST /hub/api/sessions/rename    {name, to}     a stopped session (its id)
  POST /hub/api/sessions/delete    {name}         a stopped session, to the trash
  POST /hub/api/records/rename     {id, to}
  POST /hub/api/records/delete     {id}           to the records' trash
  GET  /hub/api/trash              what was deleted and can be put back
  POST /hub/api/trash/restore      {where, id}
  POST /hub/api/trash/purge        {where, id} | {all: true}   for good

How sessions are hosted. A live session is a detached ``hylo web``
daemon (the one ``hylo web <config> --detach`` starts) bound to
loopback on a port of its own; the hub forwards ``/s/<name>/api/...``
to it. The session API is plain request and response, so the proxy is a
few lines of ``http.client``; a session keeps its own process, log and
lifetime (it survives a hub restart, ``hylo quit`` still stops it), and
a crashed engine can't take the hub or another session down. Replays
build no engine and write nothing, so the hub serves those in-process.
The hub lists, forwards to and stops only sessions in its own store: a
daemon of the same user that journals elsewhere is not its business.

Security. The hub has its own token, generated like a session's, and
every ``/hub/api`` and proxied call needs it in ``X-Hylo-Token``; the
Host check and response headers are the single-session server's. The
browser never sees a session daemon's token: the hub reads it from the
daemon's owner-only URL file and adds it when forwarding, and forwards
only to loopback. Presets and records are named by a path relative to
the directory the operator configured, and anything that resolves
outside it (``..``, an absolute path, a symlink) is refused. The doctor
command and the extensions are fixed when the hub starts; no request
changes them. Records are untrusted: archives are unpacked with the
``data`` filter under a size limit, nothing in one is imported or run,
and a record's file view cannot leave the record's own directory.
"""

from __future__ import annotations

import copy
import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import parse_qs, urlparse

from hylo.daemon import (
    is_daemon_running,
    list_session_names,
    log_path_for,
    pid_path_for,
    stop_daemon,
)
from hylo import housekeeping, titles
from hylo.persistence import JOURNAL_FILENAME
from hylo.web import choose, files, report
from hylo.web.curation import Curation, CurationError, LoadoutExists
from hylo.web.ext import Extension, ExtensionError
from hylo.web.harness import Harness, HarnessError
from hylo.web.keys import KeysError, Keys
from hylo.web.logins import EngineLogins, LoginError
from hylo.web.server import _MAX_BODY, _SECURITY_HEADERS, WebServer, _content_length, _Handler
from hylo.web.state import ReplayCache, SessionView, toolkit_items

SESSION_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
RECORD_ID = re.compile(r"^[0-9a-f]{16}\Z")
PRESET_SUFFIXES = (".yaml", ".yml")
ARCHIVE_SUFFIXES = (".tar.gz", ".tgz")
LOOPBACK = {"127.0.0.1", "localhost", "::1"}

MAX_PRESET_BYTES = 1024 * 1024
MAX_TASK_CHARS = 200_000
MAX_LISTED = 500                       # presets, records, sessions shown
RECORD_SCAN_DEPTH = 3                  # folders below the records directory
MAX_RECORD_BYTES = 4 * 1024**3         # an archive's unpacked size
MAX_RECORD_MEMBERS = 200_000
LINK_SCAN_LIMIT = 200_000              # entries checked in a record folder
DOCTOR_TIMEOUT_S = 60.0
DOCTOR_MAX_OUTPUT = 1024 * 1024
DOCTOR_MAX_ROWS = 200
DOCTOR_SET_TIMEOUT_S = 30.0
DOCTOR_VALUE_MAX = 4096
DOCTOR_ERROR_MAX = 300
# A row's ``edit``: what the setup page may change through ``--doctor-set``.
EDIT_KEY = re.compile(r"^[a-z][a-z0-9_]{0,63}\Z")
EDIT_KINDS = ("path",)
PROXY_TIMEOUT_S = 120.0
START_TIMEOUT_S = 60.0
LIVE_INFO_CACHE_S = 3.0
OPEN_REPLAYS = 8

# What a proxied response keeps of the session daemon's headers.
_PROXY_HEADERS = ("Content-Disposition",)
_PROXY_CHUNK = 256 * 1024


# The settings of one session the form's Advanced section may change, with
# the range each may take: hylo's own ``runtime`` block. A preset's value
# stands where the form leaves one empty. Nothing here is a path or a
# command; the engine and the models are ``hylo.web.harness``'s.
ADVANCED_LIMITS = {
    "max_workers": (0, 64),                   # workers at once
    "max_depth": (0, 8),                      # generations below the root
    "max_tool_iterations": (1, 5000),         # tool rounds in one turn
    "wall_clock_s": (60, 30 * 24 * 3600),     # the whole run, in seconds
    "max_wait_s": (0, 24 * 3600),             # one wait; 0 is uncapped
    "tool_output_max_chars": (0, 10_000_000), # a tool result handed to a model; 0 is uncapped
}
_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,119}\Z")


def apply_advanced(config: dict[str, Any], advanced: Any) -> None:
    """Apply the form's advanced settings to a preset's config, in place.
    Every value is checked here; nothing is taken as a path or a command."""
    if advanced is None:
        return
    if not isinstance(advanced, dict) or set(advanced) - {"model", "auto_approve", "script_tool_calls", *ADVANCED_LIMITS}:
        raise HubError("advanced: unknown setting")
    runtime = config.get("runtime") if isinstance(config.get("runtime"), dict) else {}
    root = config.get("root") if isinstance(config.get("root"), dict) else {}
    for key, (low, high) in ADVANCED_LIMITS.items():
        value = advanced.get(key)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise HubError(f"advanced: {key} must be a whole number from {low} to {high}")
        runtime[key] = value
    if advanced.get("auto_approve") is not None:
        if not isinstance(advanced["auto_approve"], bool):
            raise HubError("advanced: auto_approve must be true or false")
        runtime["auto_approve"] = advanced["auto_approve"]
    if advanced.get("script_tool_calls") is not None:
        if not isinstance(advanced["script_tool_calls"], bool):
            raise HubError("advanced: script_tool_calls must be true or false")
        runtime["script_tool_calls"] = advanced["script_tool_calls"]
    if advanced.get("model") is not None:
        # Free text, for an engine hylo lists no models for. The form's
        # model control goes through ``Harness.apply``, which checks it
        # against the catalogue.
        if not isinstance(advanced["model"], str) or not _MODEL.match(advanced["model"]):
            raise HubError("advanced: that is not a model name")
        root["model"] = advanced["model"]
    config["runtime"], config["root"] = runtime, root


class HubError(ValueError):
    """A request the hub refuses; the message goes to the browser."""


class ApiKeyNotAccepted(HubError):
    """A session that would run on an API key, asked for without the
    acknowledgement. ``engines``: ``[{"id", "label", "key"}]``, the
    engines that would and the name of each one's key (never a value)."""

    def __init__(self, engines: list[dict[str, Any]]) -> None:
        self.engines = engines
        names = " and ".join(e["label"] for e in engines)
        super().__init__(
            f"{names} would run on an API key, billed per use by the provider and not covered by a subscription. "
            "Send api_key_ok: true to start it."
        )


# ---------- live sessions: detached daemons ----------


@dataclass(frozen=True)
class Endpoint:
    """Where a live session's own server listens (always loopback)."""

    port: int
    token: str


class SessionBackend(Protocol):
    def running(self) -> dict[str, Endpoint | None]:
        """Running sessions; ``None`` for one with no web server."""

    def start(self, name: str, config_path: Path, *, resume: bool = False) -> None:
        """Start ``name`` from a config; ``resume`` continues the stored
        session of that name instead of starting a new one."""

    def stop(self, name: str) -> bool: ...


def parse_session_url(text: str) -> Endpoint | None:
    """The endpoint in a session's URL file, or ``None`` when it does
    not name a loopback server: the hub forwards nowhere else."""
    try:
        url = urlparse(text.strip())
        token = (parse_qs(url.query).get("token") or [""])[-1]
        if url.scheme != "http" or (url.hostname or "").lower() not in LOOPBACK:
            return None
        if not url.port or not token:
            return None
        return Endpoint(port=int(url.port), token=token)
    except ValueError:
        return None


class DaemonSessions:
    """Live sessions as ``hylo web <config> --detach`` daemons, found
    through their PID and URL files under ``~/.hylo/sessions``."""

    # Added to a started session's environment (the hub's own, otherwise).
    extra_env: dict[str, str] = {}

    def running(self) -> dict[str, Endpoint | None]:
        from hylo.web.launch import url_path_for

        out: dict[str, Endpoint | None] = {}
        for name in list_session_names():
            if not SESSION_NAME.match(name):
                continue
            try:
                out[name] = parse_session_url(url_path_for(name).read_text(encoding="utf-8"))
            except OSError:
                out[name] = None
        return out

    def start(self, name: str, config_path: Path, *, resume: bool = False) -> None:
        # A fresh interpreter: the daemon forks, and a fork of this
        # threaded server would carry its locks along.
        cmd = [
            sys.executable, "-c", "import sys; from hylo.cli import main; sys.exit(main())",
            "web", str(config_path), "--detach", "--no-browser",
            "--host", "127.0.0.1", "--port", "0", "--resume" if resume else "--name", name,
        ]
        try:
            done = subprocess.run(
                cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                timeout=START_TIMEOUT_S, env={**os.environ, **self.extra_env} if self.extra_env else None,
            )
        except subprocess.TimeoutExpired as exc:
            raise HubError(f"the session did not start within {START_TIMEOUT_S:.0f}s") from exc
        except OSError as exc:
            raise HubError(f"could not start the session: {exc}") from exc
        if done.returncode != 0:
            tail = (done.stdout + done.stderr).strip()[-600:]
            raise HubError(f"the session failed to start (log: {log_path_for(name)}): {tail}")

    def stop(self, name: str) -> bool:
        from hylo.web.launch import _remove_url

        pid_path = pid_path_for(name)
        if not is_daemon_running(pid_path):
            return True
        stopped = stop_daemon(pid_path, timeout_s=10.0)
        if stopped:
            _remove_url(name)
        return stopped


# ---------- paths the browser may name ----------


def resolve_inside(root: Path, rel: Any) -> Path:
    """``rel`` (a relative, ``/``-separated path the browser sent)
    inside ``root``. Refuses an absolute path, ``..``, and anything a
    symlink takes outside ``root``."""
    if not isinstance(rel, str) or not rel or len(rel) > 1024 or "\x00" in rel or "\\" in rel:
        raise HubError("bad path")
    if rel.startswith("/") or any(part in ("", ".", "..") for part in rel.split("/")):
        raise HubError("bad path")
    try:
        base = root.resolve()
        target = (base / rel).resolve()
    except OSError as exc:
        raise HubError("bad path") from exc
    if base not in target.parents:
        raise HubError("path is outside the configured directory")
    return target


def _is_archive(path: Path) -> bool:
    return path.name.endswith(ARCHIVE_SUFFIXES)


_PRESET_META = re.compile(r"^#+\s*(title|description)\s*:\s*(.*)$", re.IGNORECASE)


def preset_summary(path: Path) -> tuple[str, str]:
    """``(title, description)`` of a preset, from ``# title: ...`` and
    ``# description: ...`` lines among the comments that open the file.
    No other comment is read. Without a title, the file's name tidied
    up; without a description, none."""
    found: dict[str, str] = {}
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for count, raw in enumerate(fh):
                line = raw.strip()
                if count >= 200 or (line and not line.startswith("#")):
                    break
                match = _PRESET_META.match(line)
                if match and match.group(2).strip():
                    found.setdefault(match.group(1).lower(), " ".join(match.group(2).split()))
    except OSError:
        pass
    title = found.get("title") or tidy_name(path.stem)
    return title[:80], found.get("description", "")[:200]


def tidy_name(stem: str) -> str:
    """``two_agents-fast`` -> ``Two agents fast``."""
    words = " ".join(re.split(r"[\s_\-.]+", stem)).strip()
    return (words[:1].upper() + words[1:]) if words else stem


def preset_details(path: Path) -> dict[str, Any]:
    """A few facts read from a preset's config, for the form's
    disclosure: what the root runs on and which toolkits it starts
    with and may take."""
    import yaml

    out: dict[str, Any] = {}
    try:
        if path.stat().st_size > MAX_PRESET_BYTES:
            return out
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return out
    if not isinstance(config, dict):
        return out
    root = config.get("root") if isinstance(config.get("root"), dict) else {}
    runtime = config.get("runtime") if isinstance(config.get("runtime"), dict) else {}
    toolbase = config.get("toolbase") if isinstance(config.get("toolbase"), dict) else None
    for key, value in (("engine", root.get("engine")), ("model", root.get("model")), ("max_depth", runtime.get("max_depth")),
                       *((key, runtime.get(key)) for key in ADVANCED_LIMITS if key != "max_depth")):
        if isinstance(value, (str, int, float)) and not isinstance(value, bool):
            out[key] = value
    if isinstance(runtime.get("auto_approve"), bool):
        out["auto_approve"] = runtime["auto_approve"]
    if isinstance(runtime.get("script_tool_calls"), bool):
        out["script_tool_calls"] = runtime["script_tool_calls"]
    out["toolkits"] = _toolkit_items(root.get("toolkits"))
    if isinstance(root.get("toolbase_loadout"), str):
        out["loadout"] = root["toolbase_loadout"]
    if toolbase is not None and toolbase.get("enabled") is not False:
        authority = toolbase.get("authority", "loadout")
        out["ceiling"] = authority if isinstance(authority, str) else _toolkit_items(authority)
        # The named loadout that is the ceiling, when the preset names one.
        if authority == "loadout" and isinstance(toolbase.get("loadout"), str):
            out["ceiling_loadout"] = toolbase["loadout"]
    return out


def _toolkit_items(raw: Any) -> list[str]:
    """A config's toolset as short ``toolkit/bundle`` items, or nothing
    when it does not parse."""
    from hylo.toolbase import parse_toolkits

    try:
        return toolkit_items(parse_toolkits(raw))[:50]
    except Exception:
        return []


def journal_info(session_dir: Path) -> dict[str, Any]:
    """Start, last event, agent count and recorded cost of a session,
    from one pass over its journal."""
    started = last = None
    agents: set[str] = set()
    cost: dict[str, float] = {}
    try:
        with (session_dir / JOURNAL_FILENAME).open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(entry, dict):
                    continue
                ts = entry.get("ts")
                if isinstance(ts, (int, float)):
                    started = ts if started is None else min(started, ts)
                    last = ts if last is None else max(last, ts)
                payload = entry.get("payload")
                if not isinstance(payload, dict):
                    continue
                if entry.get("kind") == "spawn":
                    addr = payload.get("addr")
                    if isinstance(addr, dict) and isinstance(addr.get("id"), str):
                        agents.add(addr["id"])
                elif entry.get("kind") == "agent_meta":
                    meta = payload.get("meta")
                    value = meta.get("cost_usd") if isinstance(meta, dict) else None
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        cost[str(payload.get("addr"))] = float(value)
    except OSError:
        pass
    return {
        "started": started,
        "last_event": last,
        "agents": len(agents) or None,
        "cost": round(sum(cost.values()), 6) if cost else None,
    }


# ---------- records: untrusted input ----------


def check_archive(path: Path) -> None:
    """Refuse an archive that would unpack to more than the limits
    (extraction itself uses tarfile's ``data`` filter, which refuses
    absolute paths, ``..``, links out of the tree and devices)."""
    total = members = 0
    try:
        with tarfile.open(path) as tar:
            for member in tar:
                members += 1
                total += max(0, member.size)
                if members > MAX_RECORD_MEMBERS or total > MAX_RECORD_BYTES:
                    raise HubError("this record is too large to open")
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise HubError(f"not a readable archive: {exc}") from exc


def check_links(root: Path) -> None:
    """Refuse a record folder holding a symlink that leads outside it."""
    base = root.resolve()
    seen = 0
    stack = [base]
    while stack:
        folder = stack.pop()
        try:
            with os.scandir(folder) as it:
                entries = list(it)
        except OSError:
            continue
        for entry in entries:
            seen += 1
            if seen > LINK_SCAN_LIMIT:
                raise HubError("this record has too many files to check")
            if entry.is_symlink():
                try:
                    target = Path(entry.path).resolve()
                except OSError as exc:
                    raise HubError("this record holds a broken link") from exc
                if base != target and base not in target.parents:
                    raise HubError("this record holds a link that leaves it")
            elif entry.is_dir(follow_symlinks=False):
                stack.append(Path(entry.path))


class ConfinedReplay(ReplayCache):
    """A record's replay whose file view stays inside the record. A
    journal names each agent's sandbox by absolute path; left alone, a
    record made elsewhere (or made to mislead) would point the file
    view at whatever sits at that path on this machine."""

    def __init__(self, session_dir: Path, *, root: Path) -> None:
        super().__init__(session_dir)
        self._root = root.resolve()
        self._confine = threading.Lock()

    def at(self, until: float | None) -> SessionView:
        # Under one lock, so no request reads a view before it is confined.
        with self._confine:
            view = super().at(until)
            if not getattr(view, "_confined", False):
                for addr, rec in view._records().items():  # noqa: SLF001
                    box = files.sandbox_dir(rec, view.runtime)
                    if box is None or (box != self._root and self._root not in box.parents):
                        # Inside the record, and not there: "not in this copy".
                        missing = self._root / ".not-in-this-record" / hashlib.sha256(addr.id.encode()).hexdigest()[:16]
                        rec.spec = rec.spec.model_copy(update={"sandbox_dir": str(missing)})
                view._confined = True  # type: ignore[attr-defined]
            return view


# ---------- the doctor ----------


class Doctor:
    """Runs the operator's check command and reads its rows. The argv
    is fixed at construction; nothing here takes anything from a
    request. A run happens on a thread of its own, one at a time:
    ``start`` begins one (or does nothing while one is under way) and
    ``snapshot`` says at once what is known."""

    def __init__(self, argv: list[str] | tuple[str, ...], *, timeout_s: float = DOCTOR_TIMEOUT_S) -> None:
        if not argv or not all(isinstance(a, str) and a for a in argv):
            raise ValueError("the doctor command is empty")
        self._argv = tuple(argv)
        self._timeout_s = timeout_s
        self._lock = threading.Lock()
        self._last: dict[str, Any] | None = None
        self._running = False
        self._idle = threading.Event()
        self._idle.set()
        self.runs = 0

    def start(self) -> bool:
        """Begin a run in the background. ``False``: one is under way."""
        with self._lock:
            if self._running:
                return False
            self._running = True
            self._idle.clear()
            self.runs += 1
        threading.Thread(target=self._work, name="hylo-doctor", daemon=True).start()
        return True

    def _work(self) -> None:
        try:
            result = self._run()
        except Exception as exc:  # never leave "running" set
            result = {"ok": False, "configured": True, "ran_at": time.time(), "rows": [], "error": f"the check failed: {type(exc).__name__}"}
        with self._lock:
            self._last = result
            self._running = False
            self._idle.set()

    def snapshot(self) -> dict[str, Any]:
        """What is known now: the last result (its rows stay while a
        new run is under way) and whether a run is under way. Before
        the first result ``ok`` is ``None`` and there are no rows."""
        with self._lock:
            last, running = self._last, self._running
        if last is None:
            return {"ok": None, "configured": True, "running": running, "ran_at": None, "rows": [], "error": None}
        return {**last, "running": running}

    def result(self, *, refresh: bool = False) -> dict[str, Any]:
        """The result, waiting for it: a run is started when there is
        none yet (or ``refresh``)."""
        if refresh or self.snapshot()["ran_at"] is None:
            self.start()
        self._idle.wait(self._timeout_s + 10)
        return self.snapshot()

    def _run(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": False, "configured": True, "ran_at": time.time(), "rows": [], "error": None}
        try:
            done = subprocess.run(
                list(self._argv), stdin=subprocess.DEVNULL, capture_output=True,
                timeout=self._timeout_s, shell=False,
            )
        except subprocess.TimeoutExpired:
            out["error"] = f"the check did not finish within {self._timeout_s:.0f}s"
            return out
        except OSError as exc:
            out["error"] = f"the check could not be run: {exc}"
            return out
        out["exit_code"] = done.returncode
        try:
            out["rows"] = parse_doctor_rows(done.stdout[:DOCTOR_MAX_OUTPUT].decode("utf-8", errors="replace"))
        except ValueError as exc:
            out["error"] = f"the check's output is not the expected JSON: {exc}"
            return out
        out["ok"] = all(r["ok"] for r in out["rows"] if r["required"])
        return out


def parse_doctor_rows(text: str) -> list[dict[str, Any]]:
    """Rows ``{name, ok, detail, required, group}`` from a JSON array, or
    from one JSON object per line. ``required`` defaults to true. ``group``
    is optional: rows that name one are shown under that heading, in the
    order the groups first appear. ``url`` is optional too: an https
    address the row's name links to; one that is anything else is dropped."""
    text = text.strip()
    if not text:
        return []
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            data = [data]
    except ValueError:
        data = [json.loads(line) for line in text.splitlines() if line.strip()]
    if not isinstance(data, list):
        raise ValueError("expected a list of rows")
    rows = []
    for row in data[:DOCTOR_MAX_ROWS]:
        if not isinstance(row, dict) or "name" not in row:
            raise ValueError("each row needs a name")
        detail = row.get("detail")
        rows.append({
            "name": str(row["name"])[:200],
            "ok": row.get("ok") is True,
            "detail": "" if detail is None else str(detail)[:2000],
            "required": row.get("required") is not False,
        })
        if isinstance(row.get("group"), str) and row["group"].strip():
            rows[-1]["group"] = " ".join(row["group"].split())[:60]
        edit = _edit(row.get("edit"))
        if edit is not None:
            rows[-1]["edit"] = edit
        url = row.get("url")
        if isinstance(url, str) and ROW_URL.match(url):
            rows[-1]["url"] = url
    return rows


# A row's ``url``: where its name leads (a program's home page). https only, and plain.
ROW_URL = re.compile(r"https://[A-Za-z0-9.-]{1,120}(?:/[A-Za-z0-9._~%/#?=&+@-]{0,200})?\Z")


def _edit(raw: Any) -> dict[str, str] | None:
    """A row's ``edit``, ``{"key", "value", "kind"}``, or None when it is
    absent or not one this hub knows how to show (the row is then
    read-only): the key a plain lowercase name, the kind a known one,
    the value a string of bounded length with no control character."""
    if not isinstance(raw, dict):
        return None
    key, kind, value = raw.get("key"), raw.get("kind"), raw.get("value")
    if not isinstance(key, str) or not EDIT_KEY.match(key) or kind not in EDIT_KINDS:
        return None
    value = "" if value is None else value
    if not isinstance(value, str) or len(value) > DOCTOR_VALUE_MAX or _has_control(value):
        return None
    edit = {"key": key, "value": value, "kind": kind}
    if raw.get("pick") in choose.PICKS:                   # a file or a folder: what "Choose…" opens
        edit["pick"] = raw["pick"]
    hint = raw.get("hint")                               # what the empty field shows, such as path/to/solver
    if isinstance(hint, str) and hint.strip() and len(hint) <= 120 and not _has_control(hint):
        edit["hint"] = hint.strip()
    return edit


def _has_control(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _one_line(text: Any) -> str:
    """What a command said, as one bounded line of plain characters."""
    line = " ".join(str(text).split())
    return "".join(ch for ch in line if ch.isprintable())[:DOCTOR_ERROR_MAX]


class DoctorSet:
    """Runs the operator's command that applies one edit. The argv is
    fixed at construction; a request adds two arguments to it, the key
    and the value, each as one argument (there is no shell, so nothing
    in a value is interpreted). The value is not logged."""

    def __init__(self, argv: list[str] | tuple[str, ...], *, timeout_s: float = DOCTOR_SET_TIMEOUT_S) -> None:
        if not argv or not all(isinstance(a, str) and a for a in argv):
            raise ValueError("the doctor-set command is empty")
        self._argv = tuple(argv)
        self._timeout_s = timeout_s
        self._lock = threading.Lock()

    def apply(self, key: str, value: str) -> str | None:
        """Apply ``key = value``. None when the command took it; else
        why it did not, in one line."""
        with self._lock:      # one at a time
            try:
                done = subprocess.run(
                    [*self._argv, key, value], stdin=subprocess.DEVNULL, capture_output=True,
                    timeout=self._timeout_s, shell=False,
                )
            except subprocess.TimeoutExpired:
                return f"not saved: no answer within {self._timeout_s:g}s"
            except OSError as exc:
                return _one_line(f"not saved: the command could not be run ({type(exc).__name__})")
        answer: Any = None
        try:
            answer = json.loads(done.stdout[:DOCTOR_MAX_OUTPUT].decode("utf-8", errors="replace"))
        except ValueError:
            pass
        if done.returncode == 0 and isinstance(answer, dict) and answer.get("ok") is True:
            return None
        if isinstance(answer, dict) and isinstance(answer.get("error"), str) and answer["error"].strip():
            return _one_line(answer["error"])
        return f"not saved (exit status {done.returncode})" if done.returncode else "not saved"


# ---------- the hub ----------


class Hub:
    """What the hub page reads and does. Everything it can reach is
    fixed here, at construction: the store, the presets and records
    directories, the doctor command and the extensions."""

    def __init__(
        self,
        *,
        store_dir: Path,
        presets_dir: Path | None = None,
        records_dir: Path | None = None,
        doctor: list[str] | None = None,
        doctor_set: list[str] | None = None,
        extensions: list[Extension] | None = None,
        sessions: SessionBackend | None = None,
        work_dir: Path | None = None,
        curation: Curation | None = None,
        project_root: Path | None = None,
        logins: EngineLogins | None = None,
        harness: Harness | None = None,
    ) -> None:
        self.store_dir = Path(store_dir).expanduser().resolve()
        self.presets_dir = Path(presets_dir).expanduser().resolve() if presets_dir else None
        self.records_dir = Path(records_dir).expanduser().resolve() if records_dir else None
        self.doctor = Doctor(doctor) if doctor else None
        # Without it, rows are read-only even when they carry ``edit``.
        self.doctor_setter = DoctorSet(doctor_set) if doctor_set and doctor else None
        self.extensions = list(extensions or [])
        self.sessions: SessionBackend = sessions or DaemonSessions()
        offered = {k for ext in self.extensions for k in ext.toolkits}
        self.curation = curation or Curation(project_root, only=offered or None)
        self.logins = logins or EngineLogins()
        policies = [e for e in self.extensions if e.harness]
        if len(policies) > 1:
            raise ExtensionError("only one extension may declare harness")
        self.harness = harness or Harness(self.logins)
        if policies:
            self.harness.policy = dict(policies[0].harness)
        offers = [e.api_keys for e in self.extensions if e.api_keys]
        self.keys = Keys(
            engines=(self.harness.policy or {}).get("offer") if self.harness.policy else None,
            extra=[item for block in offers for item in block["extra"]],
            offer=next((block["offer"] for block in offers if block["offer"] is not None), None),
            preset_keys=self._preset_keys,
            access=lambda engine: self.logins.access(engine, wait=False),
        )
        # A sign-in or sign-out changes which models an engine lists.
        self.logins.on_change.append(self.harness.forget)
        for ext in self.extensions:
            for engine, hint in (ext.signin_hints or {}).items():
                self.logins.hints.setdefault(engine, []).append(hint)
        # An extension's choice of how sessions are titled, unless the operator set the variable.
        chosen = next((e.session_titles for e in self.extensions if e.session_titles), None)
        if chosen and "HYLO_SESSION_TITLES" not in os.environ and isinstance(self.sessions, DaemonSessions):
            self.sessions.extra_env = {**self.sessions.extra_env, "HYLO_SESSION_TITLES": chosen}
        self._check_axes()
        self._owned: dict[tuple[str, int, str], bool] = {}
        self._own_work_dir = work_dir is None
        self.work_dir = Path(work_dir) if work_dir else Path(tempfile.mkdtemp(prefix="hylo-hub-"))
        self.work_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.work_dir, 0o700)
        self._lock = threading.Lock()
        self._start_lock = threading.Lock()
        self._record_lock = threading.Lock()
        self._replays: OrderedDict[str, tuple[tuple[int, int], ReplayCache]] = OrderedDict()
        self._records: dict[str, tuple[Path, tuple[int, int], ReplayCache]] = {}
        self._journal_cache: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}
        self._live_cache: dict[str, tuple[float, dict[str, Any]]] = {}

    def close(self) -> None:
        self.logins.close()
        if self._own_work_dir:
            shutil.rmtree(self.work_dir, ignore_errors=True)

    def _check_axes(self) -> None:
        """Every preset an extension's axes name must exist here."""
        with_axes = [e for e in self.extensions if e.preset_axes]
        if len(with_axes) > 1:
            raise ExtensionError("only one extension may declare preset_axes")
        for ext in with_axes:
            if self.presets_dir is None:
                raise ExtensionError(f"extension {ext.id}: preset_axes needs a presets directory")
            for entry in ext.preset_axes["presets"]:
                if "preset" not in entry:
                    continue
                try:
                    self._preset_path(entry["preset"])
                except HubError as exc:
                    raise ExtensionError(
                        f"extension {ext.id}: preset_axes names {entry['preset']!r}, "
                        f"which is not a preset in {self.presets_dir}"
                    ) from exc

    # ----- API keys (hylo.web.keys) -----

    def _preset_keys(self) -> dict[str, tuple[str, list[str]]]:
        """The variables the presets' ``llms`` entries name as their
        key, with which entry of which preset names each."""
        import yaml

        out: dict[str, tuple[str, list[str]]] = {}
        for rel, path in _walk(self.presets_dir, depth=0):
            if path.suffix not in PRESET_SUFFIXES or not path.is_file():
                continue
            try:
                if path.stat().st_size > MAX_PRESET_BYTES:
                    continue
                config = yaml.safe_load(path.read_text(encoding="utf-8"))
            except (OSError, yaml.YAMLError):
                continue
            llms = config.get("llms") if isinstance(config, dict) else None
            for entry, spec in (llms.items() if isinstance(llms, dict) else []):
                name = spec.get("api_key_env") if isinstance(spec, dict) else None
                if isinstance(name, str) and name:
                    out.setdefault(name, (str(entry), []))[1].append(f"the llms entry {str(entry)[:40]} of preset {rel[:60]}")
        return out

    # ----- info -----

    @property
    def name(self) -> str:
        return next((e.name for e in self.extensions if e.name), "hylo")

    def info(self) -> dict[str, Any]:
        from hylo import __version__

        return {
            "ok": True,
            "name": self.name,
            "version": __version__,
            "presets": self.presets_dir is not None,
            "records": self.records_dir is not None,
            "doctor": self.doctor is not None,
            "engines": self.logins.any_installed(),
            "keys": bool(self.keys.listing()["keys"]),
            "extensions": [e.public() for e in self.extensions],
        }

    # ----- reporting a problem -----

    # Where a report link stands, and the title it starts the issue with.
    REPORT_PLACES = {"hub": "", "session-start": "Could not start a session"}

    def report(self, where: Any, error: Any = None, client: Any = None, *, secrets: tuple[str, ...] = ()) -> dict[str, Any]:
        """The address of a new issue on the tracker an extension names
        (``report`` in its manifest): a template for the user, the error
        when the link stands beside one, and a collapsed environment. See
        ``hylo.web.report``; ``secrets`` are strings to take out wherever
        they appear (the hub's token)."""
        import getpass
        import platform
        import socket

        from hylo import __version__

        ext = next((e for e in self.extensions if e.report), None)
        if ext is None:
            raise HubError("no extension names where problems are reported")
        if where not in self.REPORT_PLACES:
            raise HubError("unknown place for a report")
        if error is not None and not isinstance(error, str):
            raise HubError("error must be text")
        client = client if isinstance(client, dict) else {}
        hidden = [*secrets, str(Path.home()), str(self.store_dir), str(self.work_dir),
                  *(str(d) for d in (self.presets_dir, self.records_dir) if d is not None)]
        own = {"root", "user", "admin", "localhost", "hylo", self.name.lower()}
        for e in self.extensions:
            own.update({e.id, (e.name or "").lower(), *(k.lower() for k in e.toolkits)})
        names = []
        for name in (getpass.getuser(), socket.gethostname(), socket.gethostname().split(".")[0]):
            if name and name.lower() not in own:
                names.append(name)
        clean = lambda text, limit=None: report.scrub(text, secrets=hidden, words=names, limit=limit)  # noqa: E731

        environment = []
        versions = []
        catalog = self.curation.cached()
        for kit in ext.toolkits:
            info = catalog.toolkits.get(kit) if catalog is not None else None
            if info is not None and info.version:
                versions.append(f"{kit} {clean(str(info.version))[:40]}")
        name = re.sub(r"[<>`*_\[\]&]", "", clean(self.name))[:60] or "hub"
        environment.append(name + (f": {', '.join(versions)}" if versions else ""))
        environment.append(f"hylo {__version__}")
        browser, system = report.client_word(client.get("browser")), report.client_word(client.get("os"))
        if browser or system:
            environment.append(f"Browser: {browser or 'unknown'} on {system or 'an unknown system'}")
        environment.append(f"Hub: {platform.system() or 'unknown'} {platform.machine()}, Python {platform.python_version()}".replace("  ", " "))
        rows: list[str] = []
        if self.doctor is not None:
            snap = self.doctor.snapshot()
            if snap.get("error"):
                environment.append(f"Setup check: could not run: {report.code_span(clean(snap['error'], limit=report.MAX_DETAIL))}")
            elif snap.get("ran_at") is None:
                environment.append("Setup check: not run yet")
            else:
                rows = report.doctor_rows(snap.get("rows") or [], clean)
                if not rows:
                    environment.append("Setup check: everything in place")
        error_text = clean(error[:20_000], limit=report.MAX_ERROR).strip() if error else ""
        first = next((line.strip() for line in error_text.splitlines() if line.strip()), "")
        prefix = self.REPORT_PLACES[where]
        title = f"{prefix}: {first}" if prefix and first else prefix or ""
        url = report.build(ext.report["url"], who=self.name, title=title, error=error_text, environment=environment, rows=rows)
        return {"ok": True, "url": url, "label": ext.report["label"]}

    def extension(self, ext_id: str) -> Extension | None:
        return next((e for e in self.extensions if e.id == ext_id), None)

    # ----- sessions -----

    def _stored(self, name: str) -> Path | None:
        """The directory of the journaled session ``name`` in the store."""
        if not SESSION_NAME.match(name):
            return None
        base = self.store_dir / "sessions"
        try:
            path = (base / name).resolve()
            if base.resolve() not in path.parents or not (path / JOURNAL_FILENAME).is_file():
                return None
        except OSError:
            return None
        return path

    def _session_dir(self, name: str) -> Path | None:
        """``name``'s folder in this hub's store, journal or not."""
        if not SESSION_NAME.match(name):
            return None
        base = self.store_dir / "sessions"
        try:
            path = (base / name).resolve()
            if base.resolve() not in path.parents or not path.is_dir():
                return None
        except OSError:
            return None
        return path

    def _running(self) -> dict[str, Endpoint | None]:
        """The running sessions that are this store's. A daemon is
        taken as ours when its folder is in the store and, if it has a
        web server, that server says it journals there."""
        out: dict[str, Endpoint | None] = {}
        for name, endpoint in self.sessions.running().items():
            sdir = self._session_dir(name)
            if sdir is None:
                continue
            if endpoint is not None and not self._serves(name, endpoint, sdir):
                continue
            out[name] = endpoint
        return out

    def _serves(self, name: str, endpoint: Endpoint, sdir: Path) -> bool:
        key = (name, endpoint.port, endpoint.token)
        with self._lock:
            known = self._owned.get(key)
        if known is not None:
            return known
        try:
            status, _headers, body = forward(endpoint, "GET", "/api/meta", timeout=3.0)
            claimed = json.loads(body).get("session_dir") if status == 200 else None
            owned = bool(claimed) and Path(claimed).resolve() == sdir
        except (OSError, ValueError, http.client.HTTPException):
            return False  # not answering yet: ask again next time
        with self._lock:
            if len(self._owned) > 1000:
                self._owned.clear()
            self._owned[key] = owned
        return owned

    def _journal_info(self, sdir: Path) -> dict[str, Any]:
        try:
            st = (sdir / JOURNAL_FILENAME).stat()
        except OSError:
            return {}
        key = (st.st_mtime_ns, st.st_size)
        with self._lock:
            hit = self._journal_cache.get(str(sdir))
        if hit and hit[0] == key:
            return hit[1]
        info = journal_info(sdir)
        # What the root started with, from the config frozen at start.
        from hylo.provenance import read_manifest

        config = read_manifest(sdir).get("config")
        root = config.get("root") if isinstance(config, dict) else None
        info["toolkits"] = _toolkit_items(root.get("toolkits")) if isinstance(root, dict) else []
        with self._lock:
            self._journal_cache[str(sdir)] = (key, info)
        return info

    def _live_info(self, name: str, endpoint: Endpoint) -> dict[str, Any]:
        """Agent count and cost as the running session reports them."""
        now = time.monotonic()
        with self._lock:
            hit = self._live_cache.get(name)
        if hit and now - hit[0] < LIVE_INFO_CACHE_S:
            return hit[1]
        info: dict[str, Any] = {}
        try:
            status, _headers, body = forward(endpoint, "GET", "/api/snapshot", timeout=3.0)
            snap = json.loads(body) if status == 200 else {}
            count, working, stack = 0, 0, [snap.get("tree")]
            while stack:
                node = stack.pop()
                if isinstance(node, dict):
                    count += 1
                    working += node.get("status") == "running"
                    stack.extend(node.get("children") or [])
            # ``working``: agents in a turn now (the page's activity dot).
            info = {"agents": count or None, "cost": (snap.get("cost") or {}).get("total"), "working": working}
        except (OSError, ValueError, http.client.HTTPException):
            info = {}
        with self._lock:
            self._live_cache[name] = (now, info)
        return info

    def list_sessions(self) -> dict[str, Any]:
        running = self._running()
        rows: dict[str, dict[str, Any]] = {}
        base = self.store_dir / "sessions"
        names: list[str] = []
        try:
            names = [p.name for p in base.iterdir()]
        except OSError:
            pass
        for name in names:
            sdir = self._stored(name)
            if sdir is None:
                continue
            rows[name] = {
                "name": name, "state": "finished", "live": False, "stored": True,
                "started": None, "last_event": None, "agents": None, "cost": None, "toolkits": [],
                **self._journal_info(sdir),
            }
        for name, endpoint in running.items():
            row = rows.setdefault(name, {
                "name": name, "stored": False, "started": _mtime(pid_path_for(name)),
                "last_event": None, "agents": None, "cost": None, "toolkits": [],
            })
            row["state"] = "running"
            row["live"] = endpoint is not None
            if endpoint is not None:
                row.update({k: v for k, v in self._live_info(name, endpoint).items() if v is not None})
        ordered = sorted(
            rows.values(),
            key=lambda r: (r["state"] != "running", -(r.get("started") or 0), r["name"]),
        )
        for row in ordered:
            # A session with no web server and no journal here has no page.
            row["url"] = f"/s/{row['name']}/" if row["live"] or row["stored"] else None
            # Its display title (hylo.titles), apart from the name, which is its id.
            title = titles.read(base / row["name"])
            row["title"], row["title_source"] = (title["title"], title["source"]) if title else (None, None)
        return {"ok": True, "sessions": ordered[:MAX_LISTED], "truncated": len(ordered) > MAX_LISTED}

    def session_target(self, name: str) -> Endpoint | ReplayCache | None:
        """Where ``/s/<name>/api`` goes: a running session's own server,
        or a read-only replay of the journal in the store."""
        if not SESSION_NAME.match(name):
            return None
        endpoint = self._running().get(name)
        if endpoint is not None:
            return endpoint
        sdir = self._stored(name)
        if sdir is None:
            return None
        try:
            st = (sdir / JOURNAL_FILENAME).stat()
        except OSError:
            return None
        key = (st.st_mtime_ns, st.st_size)
        with self._lock:
            hit = self._replays.get(name)
            if hit and hit[0] == key:
                self._replays.move_to_end(name)
                return hit[1]
            cache = ReplayCache(sdir)
            self._replays[name] = (key, cache)
            while len(self._replays) > OPEN_REPLAYS:
                self._replays.popitem(last=False)
            return cache

    def _preset_config(self, preset: Any) -> dict[str, Any]:
        """A preset's config, parsed."""
        import yaml

        path = self._preset_path(preset)
        try:
            if path.stat().st_size > MAX_PRESET_BYTES:
                raise HubError("preset is too large")
            config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as exc:
            raise HubError(f"cannot read preset: {exc}") from exc
        if not isinstance(config, dict):
            raise HubError("preset is not a config mapping")
        return config

    def models(self, preset: Any, engine: Any = None) -> dict[str, Any]:
        """The engines ``preset`` can run on here, and their models
        (``engine``: the one the form is on)."""
        return self.harness.options(self._preset_config(preset), engine)

    def _engines_of(self, config: dict[str, Any]) -> list[str]:
        """The engines a session from ``config`` is known to run on when
        it starts: the root's, then the one of the workers' default model
        when that is another. A worker given some other model later is
        the agent's choice at run time and is not known here."""
        from hylo.engines import resolve_engine_name

        root = config.get("root") if isinstance(config.get("root"), dict) else {}
        engine = root.get("engine")
        out: list[str] = []
        if isinstance(engine, str) and engine:
            try:
                out.append(resolve_engine_name(engine))
            except Exception:
                out.append(engine)
        models = config.get("models") if isinstance(config.get("models"), dict) else {}
        default = models.get("default")
        if isinstance(default, str):
            other = self.harness.engine_of(default, config)
            if other and other not in out:
                out.append(other)
        return out

    def _check_access(self, config: dict[str, Any], api_key_ok: Any) -> None:
        """Refuse to start a session an engine could not answer, or one
        that would be paid by an API key without that having been
        accepted. An engine the sign-in pane knows, installed, with
        neither an account nor a key is refused. One that is not signed
        in to an account (or whose state cannot be read) and has a key
        would run on that key, billed per use: started only when the
        request says ``api_key_ok: true``. An engine signed in to an
        account never uses a key and nothing is asked; one the pane does
        not know is let through."""
        on_key = []
        for at, engine in enumerate(self._engines_of(config)):
            try:
                access = self.logins.access(engine)
            except Exception:
                continue          # not an engine with a sign-in
            if access["mode"] == "none" and at == 0:
                raise HubError(f"{access['label']} is not signed in. Sign in on the setup tab, then start the session.")
            if access["mode"] == "key":
                on_key.append({"id": engine, "label": access["label"], "key": access["key"]})
        if on_key and api_key_ok is not True:
            raise ApiKeyNotAccepted(on_key)

    def _choices(self, preset: Any, choices: Any) -> dict[str, str]:
        """The axis choices a start was made with: a combination the axes
        hold, and one that starts this preset. None is no choices."""
        if choices is None:
            return {}
        axes = next((e.preset_axes for e in self.extensions if e.preset_axes), None)
        if axes is None or not isinstance(choices, dict):
            raise HubError("choices: there are no axes to choose on")
        entry = next((e for e in axes["presets"] if e["when"] == choices), None)
        if entry is None or entry.get("preset") != preset:
            raise HubError("choices: not a combination that starts this preset")
        return dict(entry["when"])

    def start_session(
        self, preset: Any, task: Any = None, fields: Any = None, curation: Any = None, advanced: Any = None,
        harness: Any = None, api_key_ok: Any = None, choices: Any = None,
    ) -> dict[str, Any]:
        """Start a session from a preset. ``choices`` says which options of
        the preset axes led to it, for an extension's hook. ``api_key_ok`` accepts that
        the session is paid by an API key (see ``_check_access``). ``fields`` maps an extension's
        id to the values of the fields it declared. ``harness`` (the
        engine and the models), ``advanced`` (hylo's own limits) and
        ``curation`` (the tools) are the form's own controls; each is
        checked and written into the config before any extension hook
        sees it."""
        import yaml

        from hylo.config import load_config_from_mapping

        self._preset_path(preset)
        choices = self._choices(preset, choices)
        if task is not None and not isinstance(task, str):
            raise HubError("task must be text")
        task = (task or "").strip()
        if len(task) > MAX_TASK_CHARS:
            raise HubError("task is too long")
        if fields is None:
            fields = {}
        if not isinstance(fields, dict):
            raise HubError("fields must be an object keyed by extension")
        unknown = sorted(set(fields) - {e.id for e in self.extensions})
        if unknown:
            raise HubError(f"unknown extension {unknown[0]!r}")
        try:
            values = {e.id: e.clean_fields(fields.get(e.id)) for e in self.extensions}
        except ValueError as exc:
            raise HubError(str(exc)) from exc
        from hylo._timing import mark

        mark("hub: start asked")
        config = self._preset_config(preset)
        if task:
            config["mode"] = "one-shot"
            config["initial_task"] = task
        try:
            self.harness.apply(config, harness)
        except HarnessError as exc:
            raise HubError(str(exc)) from exc
        apply_advanced(config, advanced)
        try:
            curated = self.curation.apply(config, curation)
        except CurationError as exc:
            raise HubError(f"tools: {exc}") from exc
        name = f"hylo-{uuid.uuid4().hex[:6]}"
        root = config.get("root") if isinstance(config.get("root"), dict) else {}
        self._check_access(config, api_key_ok)
        context = {
            "preset": str(preset), "task": task, "session": name, "store_dir": str(self.store_dir),
            "engine": root.get("engine"), "choices": choices,
        }
        for ext in self.extensions:
            if ext.hook is None:
                continue
            try:
                config = ext.hook(copy.deepcopy(config), dict(values[ext.id]), dict(context))
            except Exception as exc:
                raise HubError(f"extension {ext.id}: {type(exc).__name__}: {exc}") from exc
            if not isinstance(config, dict):
                raise HubError(f"extension {ext.id}: build_config must return a config mapping")
        # Sessions started here are journaled where the hub lists them.
        runtime = config.get("runtime")
        config["runtime"] = {**(runtime if isinstance(runtime, dict) else {}), "store_dir": str(self.store_dir)}
        try:
            load_config_from_mapping(config)
        except Exception as exc:
            raise HubError(f"config invalid: {exc}") from exc
        configs = self.work_dir / "configs"
        configs.mkdir(exist_ok=True)
        config_path = configs / f"{name}.yaml"
        fd = os.open(config_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            yaml.safe_dump(config, fh, sort_keys=False)
        mark("hub: config built (preset, harness, tools, extension hooks), checked and written")
        with self._start_lock:
            self.sessions.start(name, config_path)
        mark("hub: the session's own process is up and answering")
        return {"ok": True, "name": name, "url": f"/s/{name}/", "curation": curated}

    # ----- renaming and removing (hylo.housekeeping) -----

    def _stopped(self, name: Any) -> str:
        """``name``, a stored session of this hub that is not running."""
        if not isinstance(name, str) or not SESSION_NAME.match(name):
            raise HubError("bad session name")
        if name in self._running() or name in self.sessions.running():
            raise HubError(f"{name} is running; stop it first")
        housekeeping.session_dir(self.store_dir, name)
        return name

    def _forget(self, name: str) -> None:
        """Drop what the hub keeps about a session's folder."""
        from hylo.web import trace

        sdir = self.store_dir / "sessions" / name
        with self._lock:
            self._replays.pop(name, None)
            self._live_cache.pop(name, None)
            for key in [k for k in self._journal_cache if Path(k).name == name]:
                self._journal_cache.pop(key, None)
            for key in [k for k in self._owned if k[0] == name]:
                self._owned.pop(key, None)
        for path in {sdir, sdir.resolve() if sdir.exists() else sdir}:
            trace.forget(path)

    def session_removal(self, name: Any) -> dict[str, Any]:
        """What deleting ``name`` would take and leave, for the page to
        say before the user confirms."""
        if not isinstance(name, str) or not SESSION_NAME.match(name):
            raise HubError("bad session name")
        plan = housekeeping.session_files(self.store_dir, name)
        running = name in self._running() or name in self.sessions.running()
        return {"ok": True, **plan, "running": running}

    def set_title(self, name: Any, title: Any) -> dict[str, Any]:
        """The user's own title for a session of this store, running or
        not (empty: none). The id, and so the folder and the address,
        are untouched."""
        if not isinstance(name, str) or not SESSION_NAME.match(name):
            raise HubError("bad session name")
        sdir = self._session_dir(name)
        if sdir is None or (self.store_dir / "sessions" / name).is_symlink():
            raise HubError(f"no session named {name}")
        if not isinstance(title, str) or len(title) > 400 or any(ch in title for ch in "\x00"):
            raise HubError("a title is a short line of text")
        try:
            now = titles.write(sdir, title, "user")
        except OSError as exc:
            raise HubError("the title could not be saved") from exc
        return {"ok": True, "name": name, "title": now["title"] if now else None, "title_source": now["source"] if now else None}

    def rename_session(self, name: Any, to: Any) -> dict[str, Any]:
        with self._start_lock:
            name = self._stopped(name)
            if isinstance(to, str) and to in self.sessions.running():
                raise HubError(f"there is a session named {to} already")
            housekeeping.rename_session(self.store_dir, name, to)
            self._forget(name)
            self._forget(to)
        return {"ok": True, "name": to, "url": f"/s/{to}/"}

    def delete_session(self, name: Any) -> dict[str, Any]:
        with self._start_lock:
            name = self._stopped(name)
            row = housekeeping.trash_session(self.store_dir, name)
            self._forget(name)
        return {"ok": True, "name": name, "trash": row}

    def _record_rel(self, record_id: Any) -> str:
        if self.records_dir is None or not isinstance(record_id, str) or not RECORD_ID.match(record_id):
            raise HubError("no such record")
        row = next((r for r in self._record_rows() if r["id"] == record_id), None)
        if row is None:
            raise HubError("no such record")
        return row["path"]

    def _forget_record(self, record_id: str) -> None:
        with self._record_lock:
            self._records.pop(record_id, None)
            shutil.rmtree(self.work_dir / "records" / record_id, ignore_errors=True)

    def rename_record(self, record_id: Any, to: Any) -> dict[str, Any]:
        rel = self._record_rel(record_id)
        new_rel = housekeeping.rename_record(self.records_dir, rel, to)
        self._forget_record(record_id)
        new_id = hashlib.sha256(new_rel.encode()).hexdigest()[:16]
        return {"ok": True, "id": new_id, "path": new_rel, "url": f"/r/{new_id}/"}

    def delete_record(self, record_id: Any) -> dict[str, Any]:
        rel = self._record_rel(record_id)
        row = housekeeping.trash_record(self.records_dir, rel)
        self._forget_record(record_id)
        return {"ok": True, "path": rel, "trash": row}

    def trash(self) -> dict[str, Any]:
        return {"ok": True, "entries": housekeeping.list_trash(self.store_dir, self.records_dir)}

    def restore(self, where: Any, entry_id: Any) -> dict[str, Any]:
        with self._start_lock:
            row = next((r for r in housekeeping.list_trash(self.store_dir, self.records_dir)
                        if r["id"] == entry_id and r["where"] == where), None)
            if row and row["kind"] == "session" and row["name"] in self.sessions.running():
                raise HubError(f"a session named {row['name']} is running now")
            out = housekeeping.restore(self.store_dir, self.records_dir, where, entry_id)
        return {"ok": True, **out}

    def purge(self, where: Any, entry_id: Any, everything: bool = False) -> dict[str, Any]:
        if everything:
            return {"ok": True, "removed": housekeeping.empty_trash(self.store_dir, self.records_dir)}
        housekeeping.purge(self.store_dir, self.records_dir, where, entry_id)
        return {"ok": True, "removed": 1}

    def resume_session(self, name: Any, api_key_ok: Any = None) -> dict[str, Any]:
        """Continue a stored session that is not running: the same id and
        folder, its agents rebuilt from its journal (``Runtime.resume``),
        with the config its manifest recorded. No extension hook runs: the
        session goes on as it was configured."""
        import yaml

        from hylo.config import load_config_from_mapping
        from hylo.provenance import read_manifest

        name = self._stopped(name)
        sdir = self._stored(name)
        if sdir is None:
            raise HubError(f"{name} has no record in the store")
        config = read_manifest(sdir).get("config")
        if not isinstance(config, dict) or not isinstance(config.get("root"), dict):
            raise HubError(f"{name} cannot be continued: its record does not hold the config it ran with")
        config = copy.deepcopy(config)
        runtime = config.get("runtime")
        config["runtime"] = {**(runtime if isinstance(runtime, dict) else {}), "store_dir": str(self.store_dir)}
        # The request the session opened with was made then, and is in its journal.
        config["mode"], config["initial_task"] = "repl", None
        self._check_access(config, api_key_ok)
        try:
            load_config_from_mapping(config)
        except Exception as exc:
            raise HubError(f"{name} cannot be continued: its recorded config is not valid here: {exc}") from exc
        configs = self.work_dir / "configs"
        configs.mkdir(exist_ok=True)
        config_path = configs / f"{name}.yaml"
        fd = os.open(config_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            yaml.safe_dump(config, fh, sort_keys=False)
        with self._start_lock:
            self.sessions.start(name, config_path, resume=True)
        self._forget(name)
        return {"ok": True, "name": name, "url": f"/s/{name}/"}

    def stop_session(self, name: Any) -> dict[str, Any]:
        if not isinstance(name, str) or not SESSION_NAME.match(name):
            raise HubError("bad session name")
        if name not in self._running():
            raise HubError(f"no running session named {name}")
        if not self.sessions.stop(name):
            raise HubError(f"session {name} did not stop in time")
        with self._lock:
            self._live_cache.pop(name, None)
        return {"ok": True, "name": name}

    # ----- presets -----

    def _preset_path(self, rel: Any) -> Path:
        if self.presets_dir is None:
            raise HubError("no presets directory is configured")
        # A preset is a file directly in the directory: a folder beside
        # them holds parts that presets are made of, not presets.
        if not isinstance(rel, str) or "/" in rel:
            raise HubError("no such preset")
        path = resolve_inside(self.presets_dir, rel)
        if path.suffix not in PRESET_SUFFIXES or not path.is_file():
            raise HubError("no such preset")
        return path

    def list_presets(self) -> dict[str, Any]:
        rows = []
        for rel, path in _walk(self.presets_dir, depth=0):
            if path.suffix in PRESET_SUFFIXES and path.is_file():
                title, description = preset_summary(path)
                rows.append({"id": rel, "title": title, "description": description, "details": preset_details(path)})
        rows.sort(key=lambda r: r["id"])
        return {"ok": True, "configured": self.presets_dir is not None, "presets": rows[:MAX_LISTED]}

    # ----- records -----

    def _record_rows(self) -> list[dict[str, Any]]:
        rows = []
        for rel, path in _walk(self.records_dir, depth=RECORD_SCAN_DEPTH, stop_at=_is_record_dir):
            is_dir = _is_record_dir(path)
            if not is_dir and not (_is_archive(path) and path.is_file()):
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            rows.append({
                "id": hashlib.sha256(rel.encode()).hexdigest()[:16],
                "path": rel,
                # What a rename edits: the file's own name, less an archive's suffix.
                "name": next((path.name[: -len(s)] for s in ARCHIVE_SUFFIXES if path.name.endswith(s)), path.name)
                if not is_dir else path.name,
                "kind": "folder" if is_dir else "archive",
                "modified": st.st_mtime,
                "size": None if is_dir else st.st_size,
                "url": None,
            })
        for row in rows:
            row["url"] = f"/r/{row['id']}/"
        rows.sort(key=lambda r: -r["modified"])
        return rows[:MAX_LISTED]

    def list_records(self) -> dict[str, Any]:
        return {"ok": True, "configured": self.records_dir is not None, "records": self._record_rows()}

    def record_target(self, record_id: str) -> ReplayCache | None:
        """The replay of one record, named by the id its listing gave.
        An archive is unpacked (once) into the hub's working folder."""
        if self.records_dir is None or not RECORD_ID.match(record_id):
            return None
        with self._record_lock:
            hit = self._records.get(record_id)
        if hit is not None:
            # Already open and unchanged: no need to walk the directory.
            try:
                st = hit[0].stat()
                if (st.st_mtime_ns, st.st_size) == hit[1]:
                    return hit[2]
            except OSError:
                pass
        row = next((r for r in self._record_rows() if r["id"] == record_id), None)
        if row is None:
            return None
        path = resolve_inside(self.records_dir, row["path"])
        st = path.stat()
        key = (st.st_mtime_ns, st.st_size)
        with self._record_lock:
            hit = self._records.get(record_id)
            if hit and hit[1] == key:
                return hit[2]
            if path.is_dir():
                check_links(path)
                root = sdir = path
            else:
                from hylo.export import open_export

                check_archive(path)
                root = self.work_dir / "records" / record_id
                shutil.rmtree(root, ignore_errors=True)
                try:
                    sdir = open_export(path, root)
                except (FileNotFoundError, tarfile.TarError, OSError) as exc:
                    shutil.rmtree(root, ignore_errors=True)
                    raise HubError(f"not a hylo export: {exc}") from exc
            cache = ConfinedReplay(sdir, root=root)
            cache.at(None)  # fail now on a broken journal
            self._records[record_id] = (path, key, cache)
            return cache

    # ----- doctor -----

    def doctor_result(self, *, refresh: bool = False) -> dict[str, Any]:
        """The setup checks as known now, without waiting. A run is
        started in the background when none has been made yet, or on
        ``refresh`` ("Check again")."""
        if self.doctor is None:
            return {"ok": True, "configured": False, "rows": []}
        if refresh or self.doctor.snapshot()["ran_at"] is None:
            self.doctor.start()
        return self._doctor_view()

    def _doctor_view(self) -> dict[str, Any]:
        """The doctor's result as the page gets it: a row's ``edit`` is
        passed on only when this hub can apply one."""
        snap = self.doctor.snapshot()
        if self.doctor_setter is None:
            snap = {**snap, "rows": [{k: v for k, v in row.items() if k != "edit"} for row in snap["rows"]]}
        return {**snap, "editable": self.doctor_setter is not None,
                "choose": self.doctor_setter is not None and choose.available()}

    def doctor_choose(self, key: Any) -> dict[str, Any]:
        """Open this machine's file dialog for one editable row and
        answer with the path chosen (None when it was closed). Nothing
        is saved: the page saves it as it would a typed value."""
        if self.doctor is None or self.doctor_setter is None:
            raise HubError("this hub cannot change its setup: it was started without --doctor-set")
        rows = {row["edit"]["key"]: row for row in self.doctor.snapshot()["rows"] if "edit" in row}
        row = rows.get(key) if isinstance(key, str) else None
        if row is None or "pick" not in row["edit"]:
            raise HubError("not a setting this page can choose a path for")
        try:
            path = choose.choose(row["edit"]["pick"], row["name"], row["edit"]["value"])
        except choose.ChooseError as exc:
            raise HubError(str(exc)) from None
        return {"path": path}

    def doctor_set(self, key: Any, value: Any) -> dict[str, Any]:
        """Apply one edit of a setup row through the operator's
        ``--doctor-set`` command, then run the checks again. Only a key
        the last result offered for editing; an empty value clears it."""
        if self.doctor is None or self.doctor_setter is None:
            raise HubError("this hub cannot change its setup: it was started without --doctor-set")
        offered = {row["edit"]["key"] for row in self.doctor.snapshot()["rows"] if "edit" in row}
        if not isinstance(key, str) or not EDIT_KEY.match(key) or key not in offered:
            raise HubError("not a setting this page can change")
        if not isinstance(value, str):
            raise HubError("a value is text")
        if len(value) > DOCTOR_VALUE_MAX:
            raise HubError(f"a value is at most {DOCTOR_VALUE_MAX} characters")
        if _has_control(value):
            raise HubError("a value is one line, with no control characters")
        error = self.doctor_setter.apply(key, value)
        if error is not None:
            raise HubError(error)
        self.doctor.start()
        return self._doctor_view()

    def warm(self) -> None:
        """Start, in the background, what the setup tab will ask for:
        the doctor command and the engines' sign-in states. Called when
        the hub starts, so they are there when the tab is opened."""
        if self.doctor is not None:
            self.doctor.start()
        self.logins.warm()


def _mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _is_record_dir(path: Path) -> bool:
    try:
        return path.is_dir() and (path / JOURNAL_FILENAME).is_file()
    except OSError:
        return False


def _walk(root: Path | None, *, depth: int, stop_at: Any = None) -> list[tuple[str, Path]]:
    """``(relative path, resolved path)`` of what is under ``root``, to
    ``depth`` folders down, leaving out dotfiles and anything a symlink
    takes outside ``root``. A folder ``stop_at`` accepts is listed and
    not entered."""
    if root is None:
        return []
    try:
        base = root.resolve()
    except OSError:
        return []
    out: list[tuple[str, Path]] = []
    stack: list[tuple[Path, str, int]] = [(base, "", 0)]
    while stack and len(out) < 20 * MAX_LISTED:
        folder, prefix, level = stack.pop()
        try:
            with os.scandir(folder) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            continue
        for entry in entries:
            if entry.name.startswith("."):
                continue
            rel = f"{prefix}{entry.name}"
            try:
                path = Path(entry.path).resolve()
            except OSError:
                continue
            if base not in path.parents:
                continue
            out.append((rel, path))
            if path.is_dir() and level < depth and not (stop_at and stop_at(path)):
                stack.append((path, rel + "/", level + 1))
    return out


# ---------- forwarding to a session daemon ----------


def forward(
    endpoint: Endpoint, method: str, path: str, *, body: bytes | None = None,
    timeout: float = PROXY_TIMEOUT_S,
) -> tuple[int, dict[str, str], bytes]:
    """One request to a session's own server on loopback, carrying that
    session's token. ``path`` is the session API path (``/api/...``)."""
    conn = http.client.HTTPConnection("127.0.0.1", endpoint.port, timeout=timeout)
    try:
        headers = {"Host": f"127.0.0.1:{endpoint.port}", "X-Hylo-Token": endpoint.token}
        if body is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=headers)
        res = conn.getresponse()
        data = res.read()
        kept = {"Content-Type": res.getheader("Content-Type") or "application/octet-stream"}
        for key in _PROXY_HEADERS:
            value = res.getheader(key)
            if value:
                kept[key] = value
        return res.status, kept, data
    finally:
        conn.close()


# ---------- HTTP ----------


class HubServer(WebServer):
    """Serves a ``Hub``. Binding, the token and its URL are
    ``WebServer``'s; there is no session of its own to provide."""

    def __init__(
        self, hub: Hub, *, host: str = "127.0.0.1", port: int = 8765, token: str | None = None,
        **limits: int,
    ) -> None:
        self.hub = hub
        # ``limits``: max_attachment_bytes, max_message_attachment_bytes.
        super().__init__(_no_session, host=host, port=port, token=token, live=True, **limits)


def _no_session(_at: float | None) -> SessionView:
    raise ValueError("the hub has no session of its own")


_SESSION_ROUTE = re.compile(r"^/(s|r)/([^/]+)(/.*)?\Z")


class _HubHandler(_Handler):
    app: HubServer

    # ----- routing -----

    def do_GET(self) -> None:  # noqa: N802
        if not self._host_ok():
            return self._error(HTTPStatus.MISDIRECTED_REQUEST, "bad Host header")
        url = urlparse(self.path)
        path = url.path
        if path in ("/", "/index.html"):
            return self._page("hub.html")
        if path.startswith("/static/"):
            return self._static(path[len("/static/"):])
        if path.startswith("/ext/"):
            return self._ext_static(path[len("/ext/"):])
        if path.startswith("/hub/api/"):
            if not self._authed():
                return self._error(HTTPStatus.UNAUTHORIZED, "missing or bad token")
            q = {k: v[-1] for k, v in parse_qs(url.query).items()}
            return self._hub_get(path[len("/hub/api/"):], q)
        route = _SESSION_ROUTE.match(path)
        if route is None:
            return self._error(HTTPStatus.NOT_FOUND, "not found")
        kind, name, rest = route.group(1), route.group(2), route.group(3)
        if not (SESSION_NAME if kind == "s" else RECORD_ID).match(name):
            return self._error(HTTPStatus.NOT_FOUND, "not found")
        if rest is None:
            return self._redirect(f"/{kind}/{name}/")
        if rest in ("/", "/index.html"):
            return self._page("index.html")  # holds no session data
        if not rest.startswith("/api/"):
            return self._error(HTTPStatus.NOT_FOUND, "not found")
        if not self._authed():
            return self._error(HTTPStatus.UNAUTHORIZED, "missing or bad token")
        target = self._target(kind, name)
        if target is None:
            return None
        if isinstance(target, Endpoint):
            return self._proxy(target, "GET", rest + (f"?{url.query}" if url.query else ""))
        q = {k: v[-1] for k, v in parse_qs(url.query).items()}
        return self._api_get(target.at, rest, q)

    def do_POST(self) -> None:  # noqa: N802
        if not self._host_ok():
            return self._error(HTTPStatus.MISDIRECTED_REQUEST, "bad Host header")
        if not self._authed():
            return self._error(HTTPStatus.UNAUTHORIZED, "missing or bad token")
        path = urlparse(self.path).path
        if path.startswith("/hub/api/"):
            return self._hub_post(path[len("/hub/api/"):])
        route = _SESSION_ROUTE.match(path)
        if route is None or not (route.group(3) or "").startswith("/api/"):
            return self._error(HTTPStatus.NOT_FOUND, "not found")
        kind, name, rest = route.group(1), route.group(2), route.group(3)
        if kind == "r":
            self._drain(_content_length(self.headers))
            return self._error(HTTPStatus.FORBIDDEN, "records are read-only")
        if not SESSION_NAME.match(name):
            return self._error(HTTPStatus.NOT_FOUND, "not found")
        target = self._target(kind, name)
        if target is None:
            return None
        if not isinstance(target, Endpoint):
            self._drain(_content_length(self.headers))
            return self._error(HTTPStatus.FORBIDDEN, "replayed sessions are read-only")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._error(HTTPStatus.BAD_REQUEST, "bad Content-Length")
        # An attachment is one file's bytes; everything else is small JSON.
        cap = self.app.max_attachment_bytes if rest == "/api/attach" else _MAX_BODY
        if length > cap:
            self._drain(length)
            return self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "body too large")
        query = urlparse(self.path).query
        return self._proxy(target, "POST", rest + (f"?{query}" if query else ""), length=max(0, length))

    # ----- pieces -----

    def _redirect(self, location: str) -> None:
        self.send_response(HTTPStatus.FOUND)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        for k, v in _SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()

    def _target(self, kind: str, name: str) -> Endpoint | ReplayCache | None:
        """The session or record behind a route; answers 404 (or why it
        cannot be opened) itself and returns ``None`` when there is none."""
        hub = self.app.hub
        try:
            target = hub.session_target(name) if kind == "s" else hub.record_target(name)
        except HubError as exc:
            self._error(HTTPStatus.BAD_REQUEST, str(exc))
            return None
        except Exception as exc:
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR, f"{type(exc).__name__}: {exc}")
            return None
        if target is None:
            self._error(HTTPStatus.NOT_FOUND, "no such session" if kind == "s" else "no such record")
        return target

    def _proxy(self, endpoint: Endpoint, method: str, path: str, *, length: int | None = None) -> None:
        """Forward one request to a session's own server and pass its
        answer back, both a piece at a time: an attached file going in
        and a PDF coming out are never held whole in the hub.
        ``length`` is the size of the request body still to be read."""
        conn = http.client.HTTPConnection("127.0.0.1", endpoint.port, timeout=PROXY_TIMEOUT_S)
        try:
            try:
                conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
                conn.putheader("Host", f"127.0.0.1:{endpoint.port}")
                conn.putheader("X-Hylo-Token", endpoint.token)
                if length is not None:
                    binary = path.split("?", 1)[0] == "/api/attach"
                    conn.putheader("Content-Type", "application/octet-stream" if binary else "application/json")
                    conn.putheader("Content-Length", str(length))
                conn.endheaders()
                left = length or 0
                while left > 0:
                    chunk = self.rfile.read(min(_PROXY_CHUNK, left))
                    if not chunk:
                        break
                    conn.send(chunk)
                    left -= len(chunk)
                res = conn.getresponse()
            except (OSError, http.client.HTTPException) as exc:
                return self._error(HTTPStatus.BAD_GATEWAY, f"the session is not answering: {exc}")
            if res.status == HTTPStatus.UNAUTHORIZED:
                # The daemon refused the hub's copy of its token; the
                # browser's own token was fine, so don't send it to the gate.
                return self._error(HTTPStatus.BAD_GATEWAY, "the session refused the hub")
            size = res.getheader("Content-Length")
            if size is None or not size.isdigit():
                data = res.read()
                extra = {k: v for k in _PROXY_HEADERS if (v := res.getheader(k))}
                return self._send(res.status, data, res.getheader("Content-Type") or "application/octet-stream", extra=extra)
            self.send_response(res.status)
            self.send_header("Content-Type", res.getheader("Content-Type") or "application/octet-stream")
            self.send_header("Content-Length", size)
            for key in _PROXY_HEADERS:
                value = res.getheader(key)
                if value:
                    self.send_header(key, value)
            self.send_header("Cache-Control", "no-store")
            for k, v in _SECURITY_HEADERS.items():
                self.send_header(k, v)
            self.end_headers()
            try:
                while True:
                    chunk = res.read(_PROXY_CHUNK)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            except (OSError, http.client.HTTPException):
                pass    # either side went away mid-way; the length tells the browser
        finally:
            conn.close()

    def _page(self, name: str) -> None:
        """One of hylo's two pages, with the extensions' look written in
        (``hylo.web.skin``) so its first paint is the skin's. Never kept
        by the browser, so a changed extension is not shown stale; with
        no extension it is the file as it is."""
        from hylo.web import skin
        from hylo.web.server import STATIC_DIR

        hub = self.app.hub
        if not hub.extensions:
            return self._static(name)
        try:
            page = (STATIC_DIR / name).read_text(encoding="utf-8")
        except OSError:
            return self._error(HTTPStatus.NOT_FOUND, "not found")
        body = skin.apply(page, hub.extensions, hub.name).encode("utf-8")
        return self._send(HTTPStatus.OK, body, "text/html; charset=utf-8")

    def _ext_static(self, rest: str) -> None:
        ext_id, _, rel = rest.partition("/")
        ext = self.app.hub.extension(ext_id)
        found = ext.static_file(rel) if ext is not None else None
        if found is None:
            return self._error(HTTPStatus.NOT_FOUND, "not found")
        self._send(HTTPStatus.OK, found[0], found[1])

    def _hub_get(self, route: str, q: dict[str, str]) -> None:
        hub = self.app.hub
        try:
            if route == "catalog":
                return self._json(hub.curation.payload())
            if route == "loadouts":
                return self._json(hub.curation.loadout_list())
            if route == "loadout":
                return self._json(hub.curation.loadout_selection(q.get("name", "")))
            if route == "info":
                return self._json(hub.info())
            if route == "sessions":
                return self._json(hub.list_sessions())
            if route == "sessions/removal":
                return self._json(hub.session_removal(q.get("name", "")))
            if route == "trash":
                return self._json(hub.trash())
            if route == "presets":
                return self._json(hub.list_presets())
            if route == "records":
                return self._json(hub.list_records())
            if route == "doctor":
                return self._json(hub.doctor_result())
            if route == "engines":
                return self._json(hub.logins.listing())
            if route == "keys":
                return self._json(hub.keys.listing())
            if route == "models":
                return self._json(hub.models(q.get("preset", ""), q.get("engine")))
            return self._error(HTTPStatus.NOT_FOUND, "not found")
        except (HubError, CurationError, housekeeping.HousekeepingError) as exc:
            return self._error(HTTPStatus.BAD_REQUEST, str(exc))
        except Exception as exc:
            return self._error(HTTPStatus.INTERNAL_SERVER_ERROR, f"{type(exc).__name__}: {exc}")

    def _engines_post(self, action: str, data: dict[str, Any]) -> None:
        """Sign-in actions. Only an engine id, a method id and the
        pasted code are read from the body; an error says nothing of
        what was sent."""
        logins = self.app.hub.logins
        try:
            engine = data.get("engine")
            if action == "login":
                row = logins.start(engine, data.get("method"))
            elif action == "code":
                row = logins.submit(engine, data.get("code"))
            elif action == "cancel":
                row = logins.cancel(engine)
            elif action == "logout":
                row = logins.logout(engine)
            else:
                return self._error(HTTPStatus.NOT_FOUND, "not found")
        except LoginError as exc:
            return self._error(exc.status, str(exc))
        except Exception as exc:
            return self._error(HTTPStatus.INTERNAL_SERVER_ERROR, f"sign-in failed ({type(exc).__name__})")
        return self._json({"ok": True, "engine": row})

    def _hub_post(self, route: str) -> None:
        hub = self.app.hub
        data = self._read_json()
        if data is None:
            return None
        try:
            if route == "sessions":
                return self._json(hub.start_session(
                    data.get("preset"), data.get("task"), data.get("fields"), data.get("curation"), data.get("advanced"),
                    data.get("harness"), data.get("api_key_ok"), data.get("choices"),
                ))
            if route == "loadouts":
                try:
                    return self._json(hub.curation.save_loadout(
                        data.get("name"), data.get("selection"), overwrite=data.get("overwrite") is True,
                    ))
                except LoadoutExists as exc:
                    return self._json({"ok": False, "exists": True, "error": str(exc)}, HTTPStatus.CONFLICT)
            if route in ("keys/set", "keys/unset"):
                try:
                    if route == "keys/set":
                        return self._json(hub.keys.set(data.get("env"), data.get("value")))
                    return self._json(hub.keys.unset(data.get("env")))
                except KeysError as exc:
                    return self._error(exc.status, str(exc))
                except Exception:
                    # Never the exception's own text: it could quote the body.
                    return self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "the key could not be changed")
            if route == "sessions/stop":
                return self._json(hub.stop_session(data.get("name")))
            if route == "sessions/resume":
                return self._json(hub.resume_session(data.get("name"), data.get("api_key_ok")))
            if route == "sessions/title":
                return self._json(hub.set_title(data.get("name"), data.get("title")))
            if route == "sessions/rename":
                return self._json(hub.rename_session(data.get("name"), data.get("to")))
            if route == "sessions/delete":
                return self._json(hub.delete_session(data.get("name")))
            if route == "records/rename":
                return self._json(hub.rename_record(data.get("id"), data.get("to")))
            if route == "records/delete":
                return self._json(hub.delete_record(data.get("id")))
            if route == "trash/restore":
                return self._json(hub.restore(data.get("where"), data.get("id")))
            if route == "trash/purge":
                return self._json(hub.purge(data.get("where"), data.get("id"), data.get("all") is True))
            if route == "doctor":
                # The body is read and dropped: the command is the hub's.
                return self._json(hub.doctor_result(refresh=True))
            if route == "doctor/choose":
                return self._json(hub.doctor_choose(data.get("key")))
            if route == "doctor/set":
                return self._json(hub.doctor_set(data.get("key"), data.get("value")))
            if route == "report":
                return self._json(hub.report(data.get("where"), data.get("error"), data.get("client"), secrets=(self.app.token,)))
            if route.startswith("engines/"):
                return self._engines_post(route[len("engines/"):], data)
            return self._error(HTTPStatus.NOT_FOUND, "not found")
        except ApiKeyNotAccepted as exc:
            return self._json({"ok": False, "error": str(exc), "needs": "api_key_ok", "engines": exc.engines}, HTTPStatus.CONFLICT)
        except (HubError, CurationError, housekeeping.HousekeepingError) as exc:
            return self._error(HTTPStatus.BAD_REQUEST, str(exc))
        except Exception as exc:
            return self._error(HTTPStatus.INTERNAL_SERVER_ERROR, f"{type(exc).__name__}: {exc}")


HubServer.handler_class = _HubHandler
