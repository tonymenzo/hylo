"""``hylo web`` — run a session behind the browser UI, replay a
finished one, or reopen a running one's URL.

- ``hylo web <config>``              live session in the foreground;
                                        Ctrl+C stops it.
- ``hylo web <config> --detach``     live session as a daemon
                                        (``hylo quit`` stops it).
- ``hylo web --replay <session>``    read-only view of a journaled
                                        session, with a time scrubber.
- ``hylo web --attach [<session>]``  print (and open) a running
                                        session's URL.
- ``hylo run <config> --web``        tmux cockpit plus the web UI on
                                        one runtime.
- ``hylo web --hub``                 every session on one port: list,
                                        start from presets, replay
                                        (``hylo.web.hub``).

The URL carries the session token; it's also written, owner-only, to
``~/.hylo/sessions/<session>.url`` for ``--attach``.
"""

from __future__ import annotations

import os
import re
import signal
import threading
import time
import uuid
import webbrowser
from pathlib import Path
from typing import Any

from hylo import _ui
from hylo.daemon import (
    daemonize,
    list_session_names,
    log_path_for,
    pid_path_for,
    session_dir,
)
from hylo.web.server import WebServer
from hylo.web.state import ReplayCache, SessionView

DEFAULT_PORT = 8765
_NAME = re.compile(r"^hylo-[A-Za-z0-9._-]{1,58}\Z")


def url_path_for(session: str) -> Path:
    return session_dir() / f"{session}.url"


def _write_url(session: str, url: str) -> None:
    path = url_path_for(session)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(url + "\n")


def _remove_url(session: str) -> None:
    try:
        url_path_for(session).unlink()
    except OSError:
        pass


def start_live_web(session: Any, *, port: int = DEFAULT_PORT, host: str = "127.0.0.1") -> WebServer:
    """Serve ``session`` (a ``hylo.session.Session``) in a background
    thread and record its URL."""
    view = SessionView.live_session(session.runtime, session.control, name=session.name)
    web = WebServer(lambda _at: view, host=host, port=port, live=True).start()
    _write_url(session.name, web.url)
    return web


def stop_live_web(web: WebServer, session_name: str) -> None:
    try:
        web.stop()
    except Exception:
        pass
    _remove_url(session_name)


# ----- hylo web <config> -----


def cmd_web(
    config_path: Path,
    *,
    port: int = DEFAULT_PORT,
    host: str = "127.0.0.1",
    open_browser: bool = True,
    detach: bool = False,
    name: str | None = None,
    resume: bool = False,
) -> int:
    """``resume`` continues the stored session ``name`` (``Runtime.resume``)
    with ``config_path``, which is the config it ran with."""
    from hylo.config import load_config
    from hylo.env import load_env_files

    from hylo._timing import mark

    console = _ui.make_console()
    mark("hylo imported")
    load_env_files()
    try:
        cfg = load_config(config_path)
    except Exception as exc:
        _ui.print_error(console, f"config invalid: {exc}")
        return 2
    mark("config loaded")

    if resume:
        from hylo.daemon import is_daemon_running
        from hylo.persistence import JOURNAL_FILENAME

        store = Path(cfg.runtime.store_dir or "./.hylo/store")
        if name is None or not _NAME.match(name) or not (store / "sessions" / name / JOURNAL_FILENAME).is_file():
            _ui.print_error(console, f"no stored session named {name!r} in {store} to continue")
            return 2
        if is_daemon_running(pid_path_for(name)):
            _ui.print_error(console, f"session {name} is running")
            return 2
        # What a session that did not stop cleanly (a killed process, a container gone) left behind.
        _cleanup_pid(pid_path_for(name))
        _remove_url(name)
    elif name is None:
        name = f"hylo-{uuid.uuid4().hex[:6]}"
    elif not _NAME.match(name) or pid_path_for(name).exists() or url_path_for(name).exists():
        # ``list_session_names`` finds daemons by the ``hylo-`` prefix.
        _ui.print_error(console, f"session name {name!r} is taken or is not hylo-<letters, digits, . _ ->")
        return 2
    if detach:
        pid_path = pid_path_for(name)
        child = daemonize(log_path=log_path_for(name), pid_path=pid_path)
        if child > 0:
            url = _wait_for_url(name, timeout_s=30.0)
            if url is None:
                _ui.print_error(
                    console,
                    f"session did not come up within 30s (see {log_path_for(name)})",
                )
                return 1
            _announce(console, name, url, detached=True)
            if open_browser:
                webbrowser.open(url)
            return 0
        return _serve_live(cfg, name, port=port, host=host, pid_path=pid_path, resume=resume)
    return _serve_live(
        cfg, name, port=port, host=host, console=console, open_browser=open_browser, resume=resume
    )


def _serve_live(
    cfg: Any,
    name: str,
    *,
    port: int,
    host: str,
    pid_path: Path | None = None,
    console: Any = None,
    open_browser: bool = False,
    resume: bool = False,
) -> int:
    from hylo._timing import mark
    from hylo.session import start_session

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    try:
        session = start_session(cfg, name, resume=resume)
    except Exception as exc:
        msg = f"failed to build runtime: {exc}"
        if console is not None:
            _ui.print_error(console, msg)
        else:
            print(msg, flush=True)
        _cleanup_pid(pid_path)
        return 2
    mark("runtime built (store, toolkits, root agent, control socket)")
    try:
        web = start_live_web(session, port=port, host=host)
    except Exception as exc:
        print(f"web UI failed to start: {exc}", flush=True)
        session.close()
        _cleanup_pid(pid_path)
        return 2
    mark("web server up, URL written")
    if console is not None:
        _announce(console, name, web.url, detached=False)
        if open_browser:
            webbrowser.open(web.url)
    if cfg.mode == "one-shot" and cfg.initial_task and not resume:
        session.runtime.send_external(to=session.root, body=cfg.initial_task)
        # The session takes its title from its first request (hylo.titles): at once, never waited for.
        try:
            from hylo import titles

            titles.on_first_request(
                session.runtime.session_dir, cfg.initial_task, session.runtime.record_for(session.root).spec.engine)
        except Exception:
            pass
    # Until it is stopped, or its root agent is terminated: with the root gone nothing more can
    # happen here, and a session left up would be listed as running for good. The page is given a
    # moment to show the end before the server goes; the session is then one to replay.
    while not stop.wait(1.0):
        if _root_ended(session):
            stop.wait(ROOT_ENDED_GRACE_S)
            break
    stop_live_web(web, name)
    session.close()
    _cleanup_pid(pid_path)
    return 0


ROOT_ENDED_GRACE_S = 3.0


def _root_ended(session: Any) -> bool:
    """Whether the session's root agent has been terminated (by the user, or by itself)."""
    try:
        return session.runtime.record_for(session.root).status == "terminated"
    except Exception:
        return False


def _wait_for_url(name: str, *, timeout_s: float) -> str | None:
    deadline = time.monotonic() + timeout_s
    path = url_path_for(name)
    pid_seen = False
    while time.monotonic() < deadline:
        if path.exists():
            url = path.read_text(encoding="utf-8").strip()
            if url:
                return url
        # The forked child writes its PID file a moment after the fork;
        # only a PID file that appeared and then vanished means the
        # daemon died during startup.
        if pid_path_for(name).exists():
            pid_seen = True
        elif pid_seen:
            return None
        time.sleep(0.02)
    return None


def _announce(console: Any, name: str, url: str, *, detached: bool) -> None:
    _ui.print_system(console, f"session [cyan]{name}[/] up")
    console.print(f"  [bold]{url}[/]")
    if detached:
        console.print(
            "  [dim]`hylo web --attach` reopens it · `hylo quit` stops it[/]"
        )
    else:
        console.print("  [dim]Ctrl+C stops the session[/]")


def _cleanup_pid(pid_path: Path | None) -> None:
    if pid_path is None:
        return
    try:
        pid_path.unlink()
    except OSError:
        pass


# ----- hylo web --replay -----


def resolve_session_dir(target: str, store_dir: Path) -> Path | None:
    """``target`` is a session directory, or a session name under
    ``<store_dir>/sessions/``."""
    direct = Path(target).expanduser()
    if (direct / "journal.jsonl").exists():
        return direct
    named = store_dir / "sessions" / target
    if (named / "journal.jsonl").exists():
        return named
    return None


def cmd_web_replay(
    target: str,
    *,
    store_dir: Path,
    port: int = DEFAULT_PORT,
    host: str = "127.0.0.1",
    open_browser: bool = True,
) -> int:
    console = _ui.make_console()
    sdir = resolve_session_dir(target, store_dir)
    if sdir is None and Path(target).expanduser().is_file():
        # An exported .tar.gz: unpack (safely) to a temp dir and view that.
        import tempfile

        from hylo.export import open_export

        try:
            sdir = open_export(Path(target), Path(tempfile.mkdtemp(prefix="hylo-export-")))
        except FileNotFoundError:
            sdir = None
    if sdir is None:
        sessions = sorted(
            p.name for p in (store_dir / "sessions").glob("*") if (p / "journal.jsonl").exists()
        ) if (store_dir / "sessions").is_dir() else []
        hint = f" (sessions in {store_dir}: {', '.join(sessions[-5:])})" if sessions else ""
        _ui.print_error(console, f"no journaled session at {target!r}{hint}")
        return 1
    cache = ReplayCache(sdir)
    cache.at(None)  # fail fast on a broken journal
    web = WebServer(cache.at, host=host, port=port, live=False)
    _ui.print_system(console, f"replaying [cyan]{sdir.name}[/] (read-only)")
    console.print(f"  [bold]{web.url}[/]")
    console.print("  [dim]Ctrl+C to stop[/]")
    if open_browser:
        webbrowser.open(web.url)
    try:
        web.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        web.stop()
    return 0


# ----- hylo web --attach -----


def cmd_web_attach(session: str | None, *, open_browser: bool = True) -> int:
    console = _ui.make_console()
    if session is None:
        live = [n for n in list_session_names() if url_path_for(n).exists()]
        if not live:
            _ui.print_error(console, "no running session with a web UI")
            return 1
        live.sort(key=lambda n: pid_path_for(n).stat().st_mtime, reverse=True)
        session = live[0]
    path = url_path_for(session)
    if not path.exists():
        _ui.print_error(console, f"session {session} has no web UI running")
        return 1
    url = path.read_text(encoding="utf-8").strip()
    console.print(url)
    if open_browser:
        webbrowser.open(url)
    return 0


# ----- hylo web --hub -----


def hub_url_path() -> Path:
    return session_dir().parent / "hub.url"


def cmd_web_hub(
    *,
    store_dir: Path,
    presets_dir: Path | None = None,
    records_dir: Path | None = None,
    ext_dirs: list[Path] | None = None,
    doctor: str | None = None,
    doctor_set: str | None = None,
    project_root: Path | None = None,
    port: int = DEFAULT_PORT,
    host: str = "127.0.0.1",
    open_browser: bool = True,
) -> int:
    """Serve the hub in the foreground. Sessions it starts are detached
    daemons: they outlive it, and ``hylo quit`` (or the hub's stop
    button) ends them."""
    import shlex

    from hylo.env import load_env_files
    from hylo.web.ext import ExtensionError, load_extensions
    from hylo.web.hub import Hub, HubServer

    console = _ui.make_console()
    load_env_files()
    for label, path in (("presets", presets_dir), ("records", records_dir)):
        if path is not None and not path.is_dir():
            _ui.print_error(console, f"--{label}: {path} is not a directory")
            return 2
    try:
        extensions = load_extensions(list(ext_dirs or []))
        argv = shlex.split(doctor) if doctor else None
        if doctor and not argv:
            raise ValueError("--doctor: empty command")
        set_argv = shlex.split(doctor_set) if doctor_set else None
        if doctor_set and not set_argv:
            raise ValueError("--doctor-set: empty command")
        if set_argv and not argv:
            raise ValueError("--doctor-set needs --doctor")
    except (ExtensionError, ValueError) as exc:
        _ui.print_error(console, str(exc))
        return 2
    if project_root is not None and not project_root.is_dir():
        _ui.print_error(console, f"--project: {project_root} is not a directory")
        return 2
    try:
        hub = Hub(
            store_dir=store_dir, presets_dir=presets_dir, records_dir=records_dir,
            doctor=argv, doctor_set=set_argv, extensions=extensions, project_root=project_root,
        )
    except ExtensionError as exc:
        _ui.print_error(console, str(exc))
        return 2
    try:
        web = HubServer(hub, host=host, port=port)
    except OSError as exc:
        hub.close()
        _ui.print_error(console, f"hub failed to start: {exc}")
        return 2
    hub.warm()        # the setup checks, ready by the time the tab is opened
    url_path = hub_url_path()
    url_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(url_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(web.url + "\n")
    _ui.print_system(console, f"[cyan]{hub.name}[/] hub up")
    console.print(f"  [bold]{web.url}[/]")
    console.print(f"  [dim]URL also in {url_path} · Ctrl+C stops the hub (running sessions keep going)[/]")
    if open_browser:
        webbrowser.open(web.url)

    def _term(*_: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _term)
    try:
        web.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        web.stop()
        hub.close()
        try:
            if url_path.read_text(encoding="utf-8").strip() == web.url:
                url_path.unlink()
        except OSError:
            pass
    return 0
