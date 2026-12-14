"""Bring up a daemon-style session: runtime, per-agent event logs,
control server. Front-end agnostic — the tmux cockpit and the web UI
both start here and differ only in what they attach on top.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hylo.address import Address
from hylo.control import ControlServer
from hylo.daemon import socket_path_for
from hylo.event_log import EventLog
from hylo.events import make_system_prompt_event
from hylo.record import AgentRecord
from hylo.runner import build_runtime
from hylo.runtime import Runtime


@dataclass
class Session:
    name: str
    runtime: Runtime
    root: Address
    control: ControlServer
    control_path: Path
    session_dir: Path

    def close(self) -> None:
        try:
            self.control.stop()
        except Exception:
            pass
        for record in list(self.runtime._records.values()):  # noqa: SLF001
            log = getattr(record, "event_log", None)
            if log is not None:
                try:
                    log.close()
                except Exception:
                    pass
        try:
            self.runtime.shutdown()
        except Exception:
            pass


def start_session(cfg: Any, name: str, *, resume: bool = False) -> Session:
    """Build the runtime with an event log per agent under
    ``<store_dir>/sessions/<name>/agents/`` and start the control
    server on the session's socket.

    ``resume`` continues the stored session ``name`` (``Runtime.resume``):
    its agents come back with their logs, which are added to, and its
    manifest is kept, with the time of the continuation noted in it.

    The session name doubles as the on-disk session id, so what a UI
    shows and what's on disk always agree. Child agents' logs open with
    their ``system_prompt`` (the role they were spawned with) so a chat
    view starts with that context; the root's is the user's own config
    and isn't echoed back.
    """
    store_dir = Path(cfg.runtime.store_dir or "./.hylo/store")
    session_dir = store_dir / "sessions" / name
    agents_dir = session_dir / "agents"
    agents_dir.mkdir(parents=True, exist_ok=True)

    def spawn_listener(record: AgentRecord) -> None:
        log_path = agents_dir / f"{record.addr.id}.jsonl"
        fresh = not log_path.exists() or log_path.stat().st_size == 0
        record.event_log = EventLog(log_path)
        if record.status == "terminated":
            return  # an agent of a continued session that had ended: its log is read, not written
        if not fresh:
            record.event_log.emit({"kind": "resumed"})
        elif record.parent is not None:
            record.event_log.emit(
                make_system_prompt_event(
                    text=record.spec.role_prompt or "",
                    label=record.spec.label or record.addr.label,
                )
            )

    def event_log_router(record: AgentRecord) -> EventLog | None:
        return record.event_log

    control_path = socket_path_for(name)
    runtime, root = build_runtime(
        cfg,
        session_id=name,
        event_log_router=event_log_router,
        spawn_listener=spawn_listener,
        stream=True,  # agent text streams into chat views
        control_socket=control_path,
        resume=resume,
        last_turn=lambda record: _last_turn(agents_dir / f"{record.addr.id}.jsonl"),
    )
    _session_logging(Path(runtime.session_dir or session_dir))
    try:
        from hylo.provenance import note_resumed, write_manifest

        if resume:
            note_resumed(Path(runtime.session_dir or session_dir))
        else:
            write_manifest(Path(runtime.session_dir or session_dir), name=name, config=cfg, runtime=runtime)
    except Exception as exc:
        print(f"couldn't write the session manifest: {exc}", file=sys.stderr)
    control = ControlServer(runtime=runtime, socket_path=control_path)
    try:
        control.start()
    except Exception as exc:
        # The web UI works without the socket; tmux windows and the
        # claude_agent stdio MCP fallback don't. Say so and go on.
        print(f"control server failed to start: {exc}", file=sys.stderr)
    return Session(
        name=name,
        runtime=runtime,
        root=root,
        control=control,
        control_path=control_path,
        session_dir=Path(runtime.session_dir or session_dir),
    )


def _last_turn(log_path: Path) -> tuple[float | None, bool] | None:
    """How an agent's last turn stood in its event log: ``(started, ended)``,
    the time it began (``None``: no turn yet) and whether it finished.
    ``None`` when the log cannot be read."""
    import json

    started: float | None = None
    ended = True
    try:
        with open(log_path, encoding="utf-8") as fh:
            for line in fh:
                if '"turn_' not in line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("kind") == "turn_start" and isinstance(event.get("ts"), (int, float)):
                    started, ended = float(event["ts"]), False
                elif event.get("kind") == "turn_end":
                    ended = True
    except OSError:
        return None
    return started, ended


def _session_logging(session_dir: Path) -> None:
    """``hylo.*`` logs: everything (tracebacks included) to
    ``<session>/hylo.log``; warnings and up to the console, one line
    each. Without this, Python's fallback handler printed full
    tracebacks for every transient gateway error."""
    import logging

    log = logging.getLogger("hylo")
    if getattr(log, "_hylo_session_logging", False):
        return
    log.setLevel(logging.DEBUG)
    log.propagate = False
    try:
        session_dir.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(session_dir / "hylo.log", encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        log.addHandler(fh)
    except OSError:
        pass
    console = logging.StreamHandler()
    console.setLevel(logging.WARNING)
    console.setFormatter(logging.Formatter("hylo: %(message)s"))
    log.addHandler(console)
    log._hylo_session_logging = True  # type: ignore[attr-defined]
