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
  any other).

The engine's shell finds the endpoint through ``TOOLBASE_CALL_FILE``, a
file only this user can read, and the client module through PYTHONPATH.
Neither name holds KEY, TOKEN or SECRET, which some CLIs strip from the
environment they give a shell.
"""
from __future__ import annotations

import json
import os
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
        self.slots = threading.BoundedSemaphore(max(1, at_once))


class ScriptCalls:
    """The script callers of one runtime. Thread-safe."""

    def __init__(self, runtime: "Runtime", *, max_calls: int = 500, at_once: int = 4) -> None:
        self._runtime = runtime
        self.max_calls, self.at_once = max_calls, at_once
        self._lock = threading.Lock()
        self._callers: dict[str, _Caller] = {}          # script token -> caller
        self._by_agent: dict[str, str] = {}             # agent token -> script token
        self._dir: Path | None = None

    def _folder(self) -> Path:
        if self._dir is None:
            store = getattr(self._runtime, "store_dir", None)
            if store is not None:
                self._dir = Path(store).expanduser() / "script_calls"
                self._dir.mkdir(parents=True, exist_ok=True)
            else:
                self._dir = Path(tempfile.mkdtemp(prefix="hylo-script-calls-"))
            try:
                os.chmod(self._dir, 0o700)
            except OSError:
                pass
        return self._dir

    def env_for(self, record: "AgentRecord", mount: "ToolbaseMount | None") -> dict[str, str]:
        """What to add to the environment of ``record``'s engine so its
        shell can call its tools: ``{}`` when the agent has no toolkit
        tools, or toolbase has no client. Registers the agent's script
        token and writes its endpoint file on the first call."""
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
                self._by_agent[record.token] = token
            caller = self._callers[token]
            caller.mount = mount
        fd = os.open(str(caller.path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"url": server.url, "token": token}, fh)
        path_var = os.environ.get("PYTHONPATH", "")
        return {CALL_FILE_ENV: str(caller.path),
                "PYTHONPATH": where + (os.pathsep + path_var if path_var else "")}

    def forget(self, agent_token: str) -> None:
        """The agent has ended: its script token stops working."""
        with self._lock:
            token = self._by_agent.pop(agent_token, None)
            caller = self._callers.pop(token, None) if token else None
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
        """Take a place for one call; the reason it is refused, or None."""
        with self._lock:
            if caller.made >= self.max_calls:
                return (f"this agent's scripts have made {caller.made} tool calls, the most a session allows "
                        f"(runtime.max_script_calls); make the remaining calls directly, or fewer of them")
            caller.made += 1
        caller.slots.acquire()
        return None

    def end(self, caller: _Caller) -> None:
        caller.slots.release()


def origin_of(meta: Any) -> dict[str, Any]:
    """What a script said of itself in the request's ``_meta``, as the
    trace keeps it. The kind is always ``script``: the token says so,
    whatever the request claims."""
    said = meta.get(ORIGIN_META) if isinstance(meta, dict) else None
    out: dict[str, Any] = {"kind": "script"}
    if isinstance(said, dict):
        for key in ("script", "cwd"):
            if isinstance(said.get(key), str):
                out[key] = said[key][:1024]
        if isinstance(said.get("argv"), list):
            out["argv"] = [str(a)[:512] for a in said["argv"][:20]]
        if isinstance(said.get("pid"), int) and not isinstance(said.get("pid"), bool):
            out["pid"] = said["pid"]
    return out


def script_calls_for(runtime: "Runtime") -> ScriptCalls | None:
    """The runtime's script callers, or None when the setting is off."""
    return getattr(runtime, "script_calls", None)
