"""``hylo export``: a session as a portable, read-only record.

A session directory is a working artifact: absolute paths from the
machine that ran it, and the sandboxes live elsewhere in the store.
An export is what you can hand to a collaborator, attach to a paper,
or keep as the audit trail of a benchmark run:

  manifest.json   the session manifest (frozen config, software and
                  toolkit versions, start time) plus an ``export`` block
                  saying what this bundle contains and how it was made
  summary.json    session and per-agent totals: turns, errored turns,
                  tool calls and failures, output tokens, active and
                  wall time, messages, cost
  agents.jsonl    one flat, schema-versioned row per agent (engine,
                  model, system prompt, toolkits, totals) — what a
                  results table consumes without knowing hylo
  journal.jsonl   the raw journal: spawns, messages, terminations,
                  grants, per-agent provenance
  title.json      the session's display title, when it has one
  agents/         each agent's event log: every reply, tool call and
                  result, turn and token count
  sandboxes/      each agent's working files (optional; large files
                  are listed in the manifest, not copied)
  trace.json      the web UI's trace view of the session (every tool
                  call, command, message and file, with hashes), when
                  tooltrace is installed: built here, where the files
                  are, so the record shows it without them
  capture/        the trace toolbase captured for the session, when
                  there is one: every toolkit call as it was made,
                  those inside background jobs included, so the trace
                  can be built again from the record alone

``hylo web --replay <export dir or .tar.gz>`` opens it in the web UI,
read-only, with the scrubber, graph, timeline and files.

A session that was moved since it ran (an archive, another machine's
copy) names its agents' files where they were. ``sandbox`` says where
they are now, and ``trace_dir`` where the captured trace is; the record
is then the same as one exported in place.

Paths in the record files are scrubbed by default: the session and
store directories and your home become ``${SESSION}``, ``${STORE}`` and
``${HOME}`` (and ``-HOME`` where a tool wrote the home path with dashes
for slashes, as in a temporary folder's name). Sandbox files are copied verbatim (they're the work
itself). Credentials never leave: Codex homes (which link your login)
are not part of an export.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tarfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from hylo.provenance import SCHEMA_VERSION, read_manifest, summarize

_RECORD_SUFFIXES = {".json", ".jsonl", ".md", ".txt", ".yaml", ".yml"}
# Inside sandboxes: harness plumbing, not the agent's work.
_SKIP_IN_SANDBOX = {".claude", ".codex_home", ".hylo", "__pycache__", ".DS_Store"}


def export_session(
    session_dir: Path,
    out_dir: Path,
    *,
    store_dir: Path | None = None,
    sandboxes: bool = True,
    max_file_mb: float = 50.0,
    scrub: bool = True,
    archive: bool = False,
    trace: bool = True,
    sandbox: Path | None = None,
    trace_dir: Path | None = None,
) -> dict[str, Any]:
    session_dir = Path(session_dir).resolve()
    if not (session_dir / "journal.jsonl").is_file():
        raise FileNotFoundError(f"no journal in {session_dir}")
    if sandbox is not None:
        sandbox = Path(sandbox).expanduser().resolve()
        if not sandbox.is_dir():
            raise FileNotFoundError(f"no directory at {sandbox}")
    if trace_dir is not None:
        trace_dir = Path(trace_dir).expanduser().resolve()
        if not (trace_dir / CALLS_FILE).is_file():
            raise FileNotFoundError(f"no {CALLS_FILE} in {trace_dir}")
    store = Path(store_dir).resolve() if store_dir else session_dir.parent.parent
    out_dir = Path(out_dir)
    if out_dir.exists() and any(out_dir.iterdir()):
        raise FileExistsError(f"{out_dir} exists and isn't empty")
    out_dir.mkdir(parents=True, exist_ok=True)
    clean = _scrubber(session_dir, store) if scrub else (lambda text: text)

    summary = summarize(session_dir)
    agent_ids = [a["id"] for a in summary["agents"]]

    _copy_text(session_dir / "journal.jsonl", out_dir / "journal.jsonl", clean)
    # The session's display title (hylo.titles), when it has one.
    if (session_dir / "title.json").is_file() and not (session_dir / "title.json").is_symlink():
        _copy_text(session_dir / "title.json", out_dir / "title.json", clean)
    (out_dir / "agents").mkdir(exist_ok=True)
    for aid in agent_ids:
        src = session_dir / "agents" / f"{aid}.jsonl"
        if src.is_file():
            _copy_text(src, out_dir / "agents" / f"{aid}.jsonl", clean)

    copied: dict[str, int] = {}
    omitted: list[dict[str, Any]] = []
    shared: dict[str, str] = {}
    recorded = _recorded_sandboxes(session_dir)
    # Where the run worked, as it recorded it: the first agent's folder.
    # ``sandbox`` is that folder now, and the others' are found under it.
    moved = (next(iter(recorded.values()), None), sandbox) if sandbox is not None else None
    if sandboxes:
        owner_of: dict[Path, str] = {}
        for a in summary["agents"]:
            src = _sandbox_of(a, session_dir, store, _present(recorded.get(a["id"]), moved), out_dir)
            if src is None:
                continue
            # Agents given no directory of their own work in their parent's:
            # those files are copied once, under the first agent that has them.
            real = src.resolve()
            if real in owner_of:
                shared[a["id"]] = owner_of[real]
                continue
            owner_of[real] = a["id"]
            n = _copy_sandbox(src, out_dir / "sandboxes" / a["id"], max_file_mb, omitted, a["id"])
            if n:
                copied[a["id"]] = n

    rows = [_agent_row(a, summary) for a in summary["agents"]]
    (out_dir / "agents.jsonl").write_text(
        "".join(clean(json.dumps(r, default=str)) + "\n" for r in rows), encoding="utf-8"
    )
    (out_dir / "summary.json").write_text(clean(json.dumps(summary, indent=2, default=str)) + "\n", encoding="utf-8")

    from hylo.trace import captured_dir

    captured = trace_dir or captured_dir(session_dir, [_present(p, moved) or p for p in recorded.values()])
    has_capture = captured is not None and _copy_capture(captured, out_dir / CAPTURE_DIR, clean)
    has_trace = trace and _write_trace(session_dir, out_dir / TRACE_FILE, clean, sandbox=sandbox, captured=captured)

    manifest = read_manifest(session_dir) or {"schema_version": SCHEMA_VERSION, "session": session_dir.name}
    from hylo import __version__

    now = time.time()
    manifest["export"] = {
        "schema_version": SCHEMA_VERSION,
        "exported_at": now,
        "exported_at_iso": datetime.fromtimestamp(now, timezone.utc).isoformat(),
        "hylo": __version__,
        "scrubbed": scrub,
        "contents": {
            "agents": len(agent_ids),
            "event_logs": sum(1 for _ in (out_dir / "agents").glob("*.jsonl")),
            "sandbox_files": copied,
            "shared_sandboxes": shared,
            "omitted_files": omitted,
            "trace": has_trace,
            "capture": has_capture,
        },
        "view": "hylo web --replay <this directory or its .tar.gz>",
    }
    (out_dir / "manifest.json").write_text(clean(json.dumps(manifest, indent=2, default=str)) + "\n", encoding="utf-8")
    (out_dir / "README.md").write_text(_readme(manifest, summary), encoding="utf-8")

    report: dict[str, Any] = {
        "out": str(out_dir),
        "session": session_dir.name,
        "agents": len(agent_ids),
        "sandbox_files": sum(copied.values()),
        "omitted": len(omitted),
        "scrubbed": scrub,
    }
    if archive:
        tar_path = out_dir.with_name(out_dir.name + ".tar.gz")
        with tarfile.open(tar_path, "w:gz") as tar:
            tar.add(out_dir, arcname=out_dir.name)
        report["archive"] = str(tar_path)
        report["archive_bytes"] = tar_path.stat().st_size
    return report


TRACE_FILE = "trace.json"
CAPTURE_DIR = "capture"
CALLS_FILE = "calls.jsonl"
MAX_CAPTURE_BYTES = 256 * 1024 * 1024


def _copy_capture(captured: Path, out: Path, clean: Callable[[str], str]) -> bool:
    """The trace toolbase captured (its ``.jsonl`` files), scrubbed like
    the rest. Without it a record's trace cannot be built again with the
    calls made inside background jobs: only the capture has those."""
    try:
        files = [p for p in sorted(captured.glob("*.jsonl")) if p.is_file() and not p.is_symlink()]
        if not any(p.name == CALLS_FILE for p in files) or sum(p.stat().st_size for p in files) > MAX_CAPTURE_BYTES:
            return False
        for p in files:
            _copy_text(p, out / p.name, clean)
        return True
    except OSError:
        shutil.rmtree(out, ignore_errors=True)
        return False


def _present(recorded: str | None, moved: tuple[str | None, Path] | None) -> str | None:
    """Where a recorded working directory is now, when the run's folder
    was moved: itself, or its place under the folder's new location."""
    if moved is None or not recorded or not moved[0]:
        return recorded
    was, now = Path(moved[0]), moved[1]
    try:
        return str(now / Path(recorded).relative_to(was))
    except ValueError:
        return recorded


def _write_trace(
    session_dir: Path, out: Path, clean: Callable[[str], str], *,
    sandbox: Path | None = None, captured: Path | None = None,
) -> bool:
    """The trace view's data (``hylo.web.trace``), written where the
    session's files still are: an agent's work in a folder of its own
    choosing (``sandbox_dir``) is not copied into an export, so a record
    could not list those files or say which call wrote them. Names,
    sizes and hashes only; paths scrubbed like the rest. Optional: no
    tooltrace, or any failure, and the export simply has no trace.json
    (the web UI then builds the trace from the record's logs)."""
    try:
        from tooltrace.session import viewer_data
    except Exception:
        return False
    try:
        # With the calls toolbase captured, when there are any: the
        # session's logs lack the ones made inside background jobs. And
        # with the folder the files are in now, when the run's has moved
        # (tooltrace reads the recorded path as another name for it).
        options: dict[str, Any] = {}
        if captured is not None:
            options["trace_dir"] = captured
        if sandbox is not None:
            options["sandbox"] = sandbox
        data = viewer_data(session_dir, live=False, files=True, redact=False, **options)
        text = clean(json.dumps(data, default=str, ensure_ascii=False, separators=(",", ":")))
        json.loads(text)  # scrubbing left it JSON
        out.write_text(text + "\n", encoding="utf-8")
        return True
    except Exception:
        out.unlink(missing_ok=True)
        return False


def open_export(path: Path, workdir: Path) -> Path:
    """The session directory inside an export: the directory itself, or
    a ``.tar.gz`` unpacked (safely) under ``workdir``."""
    path = Path(path).expanduser()
    if path.is_dir():
        return path
    if path.is_file() and tarfile.is_tarfile(path):
        workdir.mkdir(parents=True, exist_ok=True)
        with tarfile.open(path) as tar:
            # Refuse absolute paths, .., links out of the tree, devices.
            tar.extractall(workdir, filter="data")
        found = sorted(workdir.rglob("journal.jsonl"), key=lambda p: len(p.parts))
        if found:
            return found[0].parent
    raise FileNotFoundError(f"{path} isn't a hylo export")


# ----- helpers -----


def _scrubber(session_dir: Path, store: Path) -> Callable[[str], str]:
    subs: list[tuple[re.Pattern[str], str]] = []
    for path, label in ((session_dir, "${SESSION}"), (store, "${STORE}"), (Path.home(), "${HOME}")):
        for form in {str(path), str(path.resolve())}:
            if form and form != "/":
                subs.append((re.compile(re.escape(form)), label))
    # The home path with dashes for slashes, as some tools name a folder
    # after the directory they ran in (``/tmp/x/-Users-ada-work``).
    for form in {str(Path.home()), str(Path.home().resolve())}:
        dashed = form.replace("/", "-")
        if dashed.count("-") >= 2:
            subs.append((re.compile(re.escape(dashed) + r"(?![A-Za-z0-9_.])"), "-HOME"))
    subs.sort(key=lambda s: -len(s[0].pattern))  # longest (most specific) first

    def scrub(text: str) -> str:
        for pat, rep in subs:
            text = pat.sub(rep, text)
        return text

    return scrub


def _copy_text(src: Path, dst: Path, clean: Callable[[str], str]) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(clean(src.read_text(encoding="utf-8", errors="replace")), encoding="utf-8")


def _recorded_sandboxes(session_dir: Path) -> dict[str, str]:
    """Each agent's working directory as its spawn recorded it: the
    ``sandbox_dir`` a config or a parent gave it, which need not be in the
    store (a run that works in its project's own directory, say)."""
    out: dict[str, str] = {}
    try:
        lines = (session_dir / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("kind") != "spawn":
            continue
        payload = entry.get("payload") or {}
        aid = (payload.get("addr") or {}).get("id")
        path = (payload.get("spec") or {}).get("sandbox_dir")
        if aid and isinstance(path, str) and path:
            out[aid] = path
    return out


def _sandbox_of(
    agent: dict[str, Any],
    session_dir: Path,
    store: Path,
    recorded: str | None = None,
    out_dir: Path | None = None,
) -> Path | None:
    for cand in (session_dir / "sandboxes" / agent["id"], store / "sandboxes" / agent["id"]):
        if cand.is_dir():
            return cand
    # Outside the store: where the journal says the agent worked, if that
    # is still a directory here. Never one that holds the store or the export
    # being written (it would copy the record into itself), and never a
    # filesystem root or a home directory.
    if recorded and os.path.isabs(recorded):
        cand = Path(recorded)
        try:
            real = cand.resolve()
        except OSError:
            return None
        if not real.is_dir() or real == Path(real.anchor) or real == Path.home().resolve():
            return None
        for inner in (store, session_dir, out_dir):
            if inner is not None and _within(Path(inner).resolve(), real):
                return None
        return cand
    return None


def _within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _copy_sandbox(src: Path, dst: Path, max_mb: float, omitted: list, aid: str) -> int:
    n = 0
    limit = max_mb * 1024 * 1024
    for path in sorted(src.rglob("*")):
        rel = path.relative_to(src)
        if any(part in _SKIP_IN_SANDBOX for part in rel.parts) or path.is_symlink():
            continue
        if not path.is_file():
            continue
        size = path.stat().st_size
        if size > limit:
            omitted.append({"agent": aid, "path": str(rel), "bytes": size})
            continue
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        n += 1
    return n


def _agent_row(a: dict[str, Any], summary: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "session": summary["session"],
        "agent": a["id"],
        "label": a.get("label"),
        "parent": a.get("parent"),
        "engine": a.get("engine"),
        "model": a.get("model"),
        "model_source": a.get("model_source"),
        "role_prompt": a.get("role_prompt"),
        "system_prompt": a.get("system_prompt"),
        "toolkits": a.get("toolkits"),
        "spawned_at": a.get("spawned_at"),
        "terminated_at": a.get("terminated_at"),
        "turns": a.get("turns"),
        "errored_turns": a.get("errored_turns"),
        "tool_calls": a.get("tool_calls"),
        "tool_errors": a.get("tool_errors"),
        "tokens_out": a.get("tokens_out"),
        "compactions": a.get("compactions"),
        "compaction_log": a.get("compaction_log"),
        "active_s": a.get("active_s"),
        "messages_sent": a.get("messages_sent"),
        "messages_received": a.get("messages_received"),
        "cost_usd": a.get("cost_usd"),
    }


def _compactions(summary: dict[str, Any]) -> str:
    """"none", or the count with each agent's share."""
    rows = [(a.get("label") or a.get("id"), a.get("compactions") or 0) for a in summary.get("agents") or []]
    rows = [(name, n) for name, n in rows if n]
    if not rows:
        return "none"
    return f"{sum(n for _, n in rows)} ({', '.join(f'{name} {n}' for name, n in rows)})"


def _readme(manifest: dict[str, Any], summary: dict[str, Any]) -> str:
    t = summary["totals"]
    lines = [
        f"# hylo session {summary['session']}",
        "",
        f"Exported {manifest['export']['exported_at_iso']} by hylo {manifest['export']['hylo']}.",
        "",
        "View it (read-only): `hylo web --replay <this directory or its .tar.gz>`",
        "",
        f"- agents: {summary['agent_count']}, messages: {summary['messages']}",
        f"- wall time: {summary.get('wall_s')} s, agent active time: {t['active_s']} s",
        f"- turns: {t['turns']} ({t['errored_turns']} errored), tool calls: {t['tool_calls']} ({t['tool_errors']} failed)",
        f"- output tokens: {t['tokens_out']}, cost: ${t['cost_usd']}",
        f"- context compactions: {_compactions(summary)}",
        "",
        "Files: manifest.json (config, versions), summary.json, agents.jsonl (one row per",
        "agent), journal.jsonl, agents/ (event logs), sandboxes/ (working files).",
        "",
    ]
    return "\n".join(lines)
