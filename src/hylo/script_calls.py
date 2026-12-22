"""Tool calls from an agent's own scripts.

An agent calls a toolkit tool by asking for it and reads the result. With
``runtime.script_tool_calls`` on, a script the agent runs in its shell can
call the same tools (``toolbase_client.call`` or ``tb call``), so a scan
over a hundred points costs the model one command and one summary.

The script reaches the runtime's loopback MCP endpoint (``hylo.mcp_http``)
with a token of its own, which names the agent but is not the agent's:

- it lists and calls the agent's toolkit tools only, never hylo's own
  (a script does not spawn agents or grant tools);
- each call is checked against the agent's grants as the agent's own is,
  since it runs the same mounted tool;
- calls are counted: at most ``max_script_calls`` from one agent over the
  session and ``script_calls_at_once`` at a time, so a loop cannot start a
  hundred heavy jobs;
- the trace records the call as the agent's, with ``origin`` saying it came
  from a script (toolbase 0.20 or later; without it the call is recorded as
  any other);
- the agent's chat shows each call and its result as it ends, marked with
  the script that made it, so the conversation stays a full account of
  what was run.

The engine's shell finds the endpoint through ``TOOLBASE_CALL_FILE``, a
file only this user can read, and the client module through PYTHONPATH.
Neither name holds KEY, TOKEN or SECRET, which some CLIs strip from the
environment they give a shell.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hylo.record import AgentRecord
    from hylo.runtime import Runtime
    from hylo.toolbase import ToolbaseMount

CALL_FILE_ENV = "TOOLBASE_CALL_FILE"
ORIGIN_META = "toolbase/origin"
SHOWN_CHARS = 20_000                                  # of one result, in the chat
_CALL_LINE = re.compile(r"\[toolbase call (c-[0-9A-Za-z]+)\]\s*$")


def client_dir() -> str | None:
    """The directory holding toolbase's standard-library client, or None
    with a toolbase that has none (before 0.20)."""
    try:
        from toolbase._client import toolbase_client
    except Exception:
        return None
    return str(Path(toolbase_client.__file__).resolve().parent)


class _Caller:
    def __init__(self, agent_token: str, agent_id: str, mount: "ToolbaseMount", path: Path, at_once: int) -> None:
        self.agent_token, self.agent_id, self.mount, self.path = agent_token, agent_id, mount, path
        self.made = 0
        self.revoked = False
        self.emit: Any = None                          # the agent's event stream, for its chat
        self.slots = threading.BoundedSemaphore(max(1, at_once))


class ScriptCalls:
    """The script callers of one runtime. Thread-safe."""

    def __init__(self, runtime: "Runtime", *, max_calls: int = 500, at_once: int = 4) -> None:
        self._runtime = runtime
        self.max_calls, self.at_once = max_calls, at_once
        self._lock = threading.Lock()
        self._callers: dict[str, _Caller] = {}          # script token -> caller
        self._by_agent: dict[str, str] = {}             # agent token -> script token
        self._env: dict[str, dict[str, str]] = {}       # agent id -> what its shell is given
        self._dir: Path | None = None
        # Calls made so far, by agent id, kept with the session so that a
        # resumed session carries on counting where it stopped.
        session_dir = getattr(runtime, "session_dir", None)
        self._usage_path: Path | None = Path(session_dir) / "script_calls.json" if session_dir is not None else None
        self._usage: dict[str, int] = self._read_usage()

    def _read_usage(self) -> dict[str, int]:
        if self._usage_path is None:
            return {}
        try:
            data = json.loads(self._usage_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {str(k): int(v) for k, v in data.items() if isinstance(v, int) and not isinstance(v, bool)} \
            if isinstance(data, dict) else {}

    def _write_usage(self) -> None:
        """Caller holds the lock."""
        if self._usage_path is None:
            return
        try:
            self._usage_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._usage_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._usage), encoding="utf-8")
            os.replace(tmp, self._usage_path)
        except OSError:
            pass

    def _folder(self) -> Path:
        if self._dir is None:
            store = getattr(self._runtime, "store_dir", None)
            if store is not None:
                # Absolute: the agent's shell opens it from its own directory.
                self._dir = Path(store).expanduser().resolve() / "script_calls"
                self._dir.mkdir(parents=True, exist_ok=True)
            else:
                self._dir = Path(tempfile.mkdtemp(prefix="hylo-script-calls-")).resolve()
            try:
                os.chmod(self._dir, 0o700)
            except OSError:
                pass
        return self._dir

    def env_for(self, record: "AgentRecord", mount: "ToolbaseMount | None", emit: Any = None) -> dict[str, str]:
        """What to add to the environment of ``record``'s engine so its
        shell can call its tools: ``{}`` when the agent has no toolkit
        tools, or toolbase has no client. Registers the agent's script
        token and writes its endpoint file on the first call. ``emit`` is
        the agent's event stream: each call a script makes is shown in the
        agent's chat through it (``show``)."""
        where = client_dir()
        if mount is None or where is None:
            return {}
        from hylo.mcp_http import mcp_http_for

        server = mcp_http_for(self._runtime)
        with self._lock:
            token = self._by_agent.get(record.token)
            if token is None:
                token = "s-" + secrets.token_urlsafe(32)
                path = self._folder() / f"{record.addr.id}.json"
                self._callers[token] = _Caller(record.token, record.addr.id, mount, path, self.at_once)
                self._callers[token].made = self._usage.get(record.addr.id, 0)
                self._by_agent[record.token] = token
            caller = self._callers[token]
            caller.mount = mount
            if emit is not None:
                caller.emit = emit
        fd = os.open(str(caller.path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"url": server.url, "token": token}, fh)
        path_var = os.environ.get("PYTHONPATH", "")
        env = {CALL_FILE_ENV: str(caller.path),
               "PYTHONPATH": where + (os.pathsep + path_var if path_var else "")}
        with self._lock:
            self._env[record.addr.id] = env
        return dict(env)

    def env_of(self, agent_id: str) -> dict[str, str]:
        """What ``env_for`` last gave this agent, for an engine whose shell
        hylo starts itself; ``{}`` for an agent with none."""
        with self._lock:
            return dict(self._env.get(agent_id) or {})

    def forget(self, agent_token: str) -> None:
        """The agent has ended: its script token stops working."""
        with self._lock:
            token = self._by_agent.pop(agent_token, None)
            caller = self._callers.pop(token, None) if token else None
            if caller is not None:
                caller.revoked = True                   # a call already waiting for a place does not run
                self._env.pop(caller.agent_id, None)
        if caller is not None:
            try:
                caller.path.unlink()
            except OSError:
                pass

    def close(self) -> None:
        with self._lock:
            agents = list(self._by_agent)
        for agent in agents:
            self.forget(agent)

    def caller(self, token: str) -> _Caller | None:
        with self._lock:
            return self._callers.get(token)

    def begin(self, caller: _Caller) -> str | None:
        """Take a place for one call; the reason it is refused, or None.
        Waits for a place when the agent's scripts already have as many
        calls running as they may. A caller revoked meanwhile is refused:
        its agent has ended."""
        with self._lock:
            if caller.revoked:
                return REVOKED
            if caller.made >= self.max_calls:
                return (f"this agent's scripts have made {caller.made} tool calls, the most a session allows "
                        f"(runtime.max_script_calls); make the remaining calls directly, or fewer of them")
            caller.made += 1
            self._usage[caller.agent_id] = caller.made
            self._write_usage()
        caller.slots.acquire()
        with self._lock:
            if caller.revoked:
                caller.slots.release()
                return REVOKED
        return None

    def end(self, caller: _Caller) -> None:
        caller.slots.release()

    def show(self, caller: _Caller, name: str, args: dict[str, Any], text: Any, failed: bool,
             info: dict[str, Any]) -> None:
        """Put one call a script made in the agent's chat: a ``script_call``
        event holding the call, its result, the script and the script's
        process. The page draws the calls of one run together, under the
        command that ran the script, marked apart from the agent's own.
        Without it a reader of the conversation sees one shell command and
        nothing of what it called. Emitted when the call has ended; a long
        result is cut (the trace and the script's own output have the
        rest). The model is sent none of this."""
        emit = caller.emit
        if emit is None:
            return
        body = text if isinstance(text, str) else json.dumps(text, default=str)
        found = _CALL_LINE.search(body)
        script = info.get("script")
        if len(body) > SHOWN_CHARS:
            body = body[:SHOWN_CHARS] + f"\n[... {len(body) - SHOWN_CHARS} more characters; the trace has the call]"
        event = {
            "kind": "script_call",
            "id": found.group(1) if found else "s-" + secrets.token_hex(6),
            "name": name,
            "args": args,
            "script": os.path.basename(script) if isinstance(script, str) and script else "a script",
            "text": body,
            "failed": bool(failed),
        }
        if isinstance(info.get("pid"), int):
            event["pid"] = info["pid"]                 # one run of the script: its calls are shown together
        try:
            emit(event)
        except Exception:
            pass


REVOKED = "this agent has ended; its scripts can no longer call its tools"


def origin_of(meta: Any) -> dict[str, Any]:
    """What a script said of itself in the request's ``_meta``, as the
    trace keeps it: which program, where it ran and its process. The kind
    is always ``script`` (the token says so, whatever the request claims),
    and a command line is never kept: it can hold values the trace removes
    from a call's arguments."""
    said = meta.get(ORIGIN_META) if isinstance(meta, dict) else None
    out: dict[str, Any] = {"kind": "script"}
    if isinstance(said, dict):
        for key in ("script", "cwd"):
            if isinstance(said.get(key), str):
                out[key] = said[key][:1024]
        if isinstance(said.get("pid"), int) and not isinstance(said.get("pid"), bool):
            out["pid"] = said["pid"]
    return out


def script_calls_for(runtime: "Runtime") -> ScriptCalls | None:
    """The runtime's script callers, or None when the setting is off."""
    return getattr(runtime, "script_calls", None)
