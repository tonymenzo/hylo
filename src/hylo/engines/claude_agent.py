"""``ClaudeAgentEngine`` — alternate engine using ``claude-agent-sdk``.

Each agent that picks ``engine: "claude_agent"`` in its spec gets a
``ClaudeSDKClient`` of its own, configured with:

- ``cwd`` set to the agent's resolved sandbox directory (same path
  the filesystem tools use).
- ``allowed_tools`` derived from ``spec.tools`` if those are claude-
  code-style tool names; otherwise the SDK's default tool set.
- ``can_use_tool`` callback bridging to ``spec.permissions`` —
  ``deny`` / ``ask`` decisions map to ``PermissionResultDeny`` with
  a clear message; everything else allows the call.
- ``system_prompt`` from the agent's role prompt augmented with the
  same identity + reply-protocol framing the orchestral engine uses.

Sync-from-async bridge: the SDK is async, but spawn's driver
calls ``engine.step`` synchronously. The engine owns a dedicated
event loop running on a daemon thread; ``step`` posts coroutines to
that loop via ``run_coroutine_threadsafe`` and waits for the result.
The client persists across ``step`` calls so the conversation
context is preserved.

The class is intentionally narrow: it mirrors ``OrchestralEngine``'s
interface (``step`` returns the assistant text; ``cost`` returns
USD spent) so the runtime / driver don't need to know which engine
is underneath.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import functools
import json
import os
import shutil
import string
import subprocess
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Sequence

from hylo.llm import api_key_present
from hylo.runtime import PERMISSION_WAIT_S

if TYPE_CHECKING:
    from hylo.record import AgentRecord
    from hylo.runtime import Runtime
    from hylo.toolbase import ToolbaseMount




# Tools whose side effects can mutate the user's environment — file
# writes, shell commands, system-state-changing operations. Default
# permission is ``ask`` so the perm-banner surfaces them; explicit
# per-agent ``spec.permissions[tool_name]`` always wins. Read-only
# tools (Read, Glob, Grep, NotebookRead, WebFetch, WebSearch, etc.)
# stay default-allow so navigation isn't interrupted.
# The largest single message the Claude Code CLI may send the SDK. The SDK's
# default is 1 MiB, and one Read of a figure or a PDF exceeds it, which ends
# the agent with CLIJSONDecodeError.
MAX_MESSAGE_BYTES = 64 * 1024 * 1024

# Claude Code's tools that start its own subagents. Disallowed for every
# hylo agent: delegation goes through hylo's Spawn.
NATIVE_SUBAGENT_TOOLS: tuple[str, ...] = ("Task", "Agent")

# Claude Code's tools whose result arrives later, as a notification to a
# CLI session still in its turn. A hylo agent's turn ends when it stops
# calling tools, and only a message starts the next one, so the
# notification is lost and an agent that ended its turn to wait for it
# sleeps until someone messages it. Disallowed for every hylo agent;
# a background ``Bash`` (``run_in_background``) is refused by a hook.
SESSION_BOUND_TOOLS: tuple[str, ...] = (
    "Monitor",
    "ScheduleWakeup",
    "CronCreate",
    "CronDelete",
    "CronList",
    "RemoteTrigger",
)

BACKGROUND_REFUSAL = (
    "Background commands are not available to hylo agents: when your turn "
    "ends only a message wakes you, so a background command's completion would "
    "never reach you. Run the command in the foreground (it blocks until done, "
    "within the Bash timeout), or poll a long job with short foreground checks."
)


async def _refuse_background_bash(input_data, tool_use_id, context):
    """PreToolUse hook: refuse ``Bash`` with ``run_in_background``."""
    tool_input = (input_data or {}).get("tool_input") or {}
    if tool_input.get("run_in_background"):
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": BACKGROUND_REFUSAL,
        }}
    return {}


def _session_hooks() -> dict:
    from claude_agent_sdk import HookMatcher

    return {"PreToolUse": [HookMatcher(matcher="Bash", hooks=[_refuse_background_bash])]}

_ASK_BY_DEFAULT: frozenset[str] = frozenset({
    "Bash",
    "Edit",
    "MultiEdit",
    "NotebookEdit",
    "Write",
})


def _load_default_system_template() -> string.Template:
    """The shared agent prompt template (``hylo.prompts``)."""
    from hylo.prompts import _template

    return _template()


# The CLI's model table: alias (``default``, ``opus``, ``haiku``, …) →
# the exact model it resolves to for this account, from the
# ``initialize`` handshake. Lets the UI name an agent's model before its
# first reply — an unpinned root runs on ``default``, whose resolution
# depends on the account. Filled by a one-off probe (a CLI startup, no
# prompt, no tokens) and refreshed by every engine's own connect.
_MODEL_MAP: dict[str, str] = {}
_MODEL_PROBE_STARTED = False
_MODEL_PROBE_LOCK = threading.Lock()


def resolve_model_alias(alias: str | None) -> str | None:
    """Exact model for ``alias`` (``None`` = the CLI default), if the
    model table is known."""
    return _MODEL_MAP.get(alias or "default")


def _record_models(info: Any) -> None:
    for entry in (info or {}).get("models") or []:
        if not isinstance(entry, dict):
            continue
        alias, resolved = entry.get("value"), entry.get("resolvedModel")
        if isinstance(alias, str) and isinstance(resolved, str) and resolved:
            _MODEL_MAP[alias] = resolved
            _MODEL_MAP.setdefault(resolved, resolved)


async def _probe_models(env: dict[str, str]) -> None:
    from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient

    global _MODEL_PROBE_STARTED
    client = ClaudeSDKClient(ClaudeAgentOptions(env=env))
    try:
        await asyncio.wait_for(client.connect(), timeout=60)
        _record_models(await client.get_server_info())
    except Exception:
        # Let a later engine try again; until then the UI shows the alias.
        with _MODEL_PROBE_LOCK:
            _MODEL_PROBE_STARTED = False
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


def _settings_above(sandbox_dir: Path | None, runtime: Any) -> str | None:
    """The project settings an agent working below the session's directory
    would otherwise run without.

    Claude Code reads ``.claude/settings.json`` from the directory a session
    starts in and from no directory above it. Whoever starts a hylo session
    puts the session's rules there, in the root's sandbox: what its shell may
    read and reach. An agent spawned with a ``sandbox_dir`` of its own, a
    subdirectory of that one, would start where there is no such file and
    run with none of those rules. So the settings file of the root's sandbox
    is handed to its session directly, where it applies whatever the
    directory.

    ``None`` for an agent in the root's own sandbox (the CLI reads the file
    itself), for one outside it, and where there is no such file.
    """
    if sandbox_dir is None:
        return None
    try:
        root_addr = runtime.root_addr
        top = runtime.sandbox_of(root_addr) if root_addr is not None else None
        here = Path(sandbox_dir).expanduser().resolve()
    except Exception:  # noqa: BLE001 - a runtime stand-in without these; nothing to inherit
        return None
    if top is None or here == top or top not in here.parents:
        return None
    # The root's file and no nearer one: a directory in between is one an
    # agent can write, and its file must not stand in for the session's.
    candidate = top / ".claude" / "settings.json"
    return str(candidate) if candidate.is_file() else None


class ClaudeAgentEngine:
    """Engine that runs each agent as a ``ClaudeSDKClient`` session."""

    def __init__(
        self,
        *,
        record: "AgentRecord",
        runtime: "Runtime",
        sandbox_dir: Path | None,
        allowed_tools: Sequence[str] | None = None,
        system_prompt: str | None = None,
        stream_emit: Callable[[dict[str, Any]], None] | None = None,
        mcp_socket: Path | None = None,
        model: str | None = None,
        toolbase_mount: "ToolbaseMount | None" = None,
        effort: str | None = None,
        auto_compact_window: int | None = None,
    ) -> None:
        # Import lazily so the runtime doesn't hard-require
        # claude-agent-sdk for agents that only use the orchestral
        # engine.
        from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient
        from claude_agent_sdk.types import (
            PermissionResultAllow,
            PermissionResultDeny,
        )

        self._record = record
        self._runtime = runtime
        self._stream_emit = stream_emit
        self._toolbase = toolbase_mount
        self._toolkits_synced = False
        self._grant_note: str | None = None
        # Captured from each turn's ResultMessage; a toolkit change
        # reconnects with ``resume=`` this id so the conversation
        # survives the new tool list.
        self._session_id: str | None = None
        self._cost_used: float = 0.0
        # Summed from each turn's ResultMessage (hylo.provenance.token_usage).
        self._token_usage: dict[str, int] = {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0}
        self._uses_subscription: bool = _detect_subscription()
        # Signed in to an account of either kind: a key is the fallback, never used beside it.
        self._has_account: bool = _detect_account()
        # Actual model the SDK reports on the last AssistantMessage —
        # populated lazily from the response stream so we surface the
        # *real* id (e.g. ``claude-haiku-4-5-20251001``) rather than
        # the alias (``"haiku"``) or ``None`` (when the root falls
        # through to the CLI default).
        self._observed_model: str | None = None

        # Shared sync-from-async bridge: every claude_agent engine in
        # the runtime posts onto the same event loop. Cuts N children's
        # OS-thread + event-loop overhead down to one of each; uvloop
        # picks itself up via the runtime's loop factory when present.
        self._loop = runtime.get_shared_async_loop()

        async def can_use_tool(tool_name, args, ctx):  # type: ignore[no-untyped-def]
            # Diagnostic: emit a chat-log event every time the SDK
            # consults us. If you're hitting Edit / Write / Bash and
            # NOT seeing this event in the chat pane, the SDK isn't
            # routing those tools through ``can_use_tool`` — typically
            # means the CLI's ``permission_mode`` is auto-allowing
            # them at the CLI layer before reaching the SDK.
            self._emit_event(
                {
                    "kind": "perm_probe",
                    "tool": tool_name,
                    "explicit": (record.spec.permissions or {}).get(tool_name),
                }
            )
            # Tools whose side effects can change the user's environment
            # (filesystem writes, shell commands) default to ``ask`` so
            # the perm-banner surfaces them — anyone who configured an
            # explicit decision per agent in ``spec.permissions``
            # overrides this. Read-only tools (Read, Glob, Grep, ...)
            # keep the default-allow.
            explicit = (record.spec.permissions or {}).get(tool_name)
            decision = explicit or (
                "ask" if tool_name in _ASK_BY_DEFAULT else "allow"
            )
            if decision == "deny":
                return PermissionResultDeny(
                    message=f"{tool_name} denied by agent permissions"
                )
            # Session allow-list: when the user previously picked
            # "Allow always" for this tool on this agent, short-
            # circuit the prompt. Resets on ``hylo quit``.
            if decision == "ask" and runtime.session_allow_contains(
                record.addr, tool_name
            ):
                return PermissionResultAllow()
            # Auto-mode: ``ask`` decisions become silent allows. Deny
            # is still honored — auto-mode opens gates, never overrides
            # an explicit deny.
            if decision == "ask" and runtime.auto_mode:
                return PermissionResultAllow()
            if decision == "ask":
                # Submit a request to the runtime's shared permission
                # queue; the UI banner picks it up. Block this async
                # callback on the underlying Event by running the
                # blocking ``wait`` in a worker thread so we don't
                # stall the event loop.
                req = runtime.submit_permission_request(
                    addr=record.addr,
                    tool_name=tool_name,
                    args=dict(args) if isinstance(args, dict) else {},
                )
                previous = record.status
                record.status = "awaiting_permission"
                try:
                    result = await asyncio.to_thread(
                        req.wait, PERMISSION_WAIT_S
                    )
                finally:
                    record.status = previous
                if result == "allow":
                    return PermissionResultAllow()
                if result == "timeout":
                    runtime._discard_permission(req.req_id)  # noqa: SLF001
                    return PermissionResultDeny(
                        message=f"{tool_name} approval timed out"
                    )
                return PermissionResultDeny(
                    message=f"{tool_name} denied by user"
                )
            return PermissionResultAllow()

        # MCP bridge: expose spawn's orchestration surface
        # (spawn, send, recv, agent_map, ...) to claude_agent.
        #
        # Preferred path is the in-process SDK MCP server — tools run
        # as direct Python calls inside this engine's own process,
        # which eliminates the per-child ``hylo-mcp`` subprocess
        # startup (200–500ms cold) and the daemon socket round-trip.
        # For an N-way fan-out that's the difference between several
        # seconds of warmup and milliseconds.
        #
        # Stdio subprocess remains the fallback for when the installed
        # SDK predates ``create_sdk_mcp_server`` or when no in-process
        # server can be constructed for any other reason — pinning the
        # MCP bridge to the daemon socket still works.
        mcp_servers: dict[str, Any] = {}
        bridged_tools: list[str] = []
        in_process_server = None
        if os.environ.get("HYLO_MCP_INPROC", "1") != "0":
            try:
                from hylo.mcp_in_process import (
                    build_in_process_mcp_server,
                )

                in_process_server = build_in_process_mcp_server(
                    record.token,
                    include_toolkits=getattr(runtime, "toolbase", None) is not None,
                    include_models=getattr(runtime, "models", None) is not None,
                    include_combinators=getattr(runtime, "combinators", True),
                )
            except Exception:
                in_process_server = None
        if in_process_server is not None:
            mcp_servers["hylo"] = in_process_server
        elif mcp_socket is not None:
            import shutil

            from claude_agent_sdk.types import McpStdioServerConfig
            mcp_bin = shutil.which("hylo-mcp") or "hylo-mcp"
            mcp_servers["hylo"] = McpStdioServerConfig(
                command=mcp_bin,
                env={
                    "HYLO_TOKEN": record.token,
                    "HYLO_SOCKET": str(mcp_socket),
                    # Propagate PATH so the subprocess can find python
                    # / mcp lib if it shells out.
                    "PATH": os.environ.get("PATH", ""),
                },
            )
        # Toolbase toolkits. Preferred path: the agent's ToolbaseMount
        # serves them in-process and ``_sync_toolkits`` wires them in as
        # an SDK MCP server at connect time (and again after a live
        # grant). Fallback when toolbase isn't importable here (it needs
        # Python >= 3.12): a named loadout can still be served by the
        # ``toolbase`` CLI over stdio, against this process's project.
        if toolbase_mount is None and record.spec.toolbase_loadout:
            import shutil

            from claude_agent_sdk.types import McpStdioServerConfig
            tb_bin = shutil.which("toolbase") or "toolbase"
            mcp_servers["toolbase"] = McpStdioServerConfig(
                command=tb_bin,
                args=["serve", "--loadout", record.spec.toolbase_loadout],
                env={"PATH": os.environ.get("PATH", "")},
            )

        if mcp_servers:
            # Whitelist every bridged tool with the SDK-mandated
            # mcp__<server>__<name> prefix. Names are PascalCase
            # because both bridges expose them in PascalCase to match
            # Claude Code's built-in tool naming convention.
            combinator_names: tuple[str, ...] = ()
            if getattr(runtime, "combinators", True):
                from hylo.tools.combinators import COMBINATOR_TOOL_CLASSES

                combinator_names = tuple(cls.get_name() for cls in COMBINATOR_TOOL_CLASSES)
            for short in (
                "Spawn", "Send", "Recv", "WaitFor",
                "Terminate", "Introduce", "ListInbox",
                "Peek", "Call",
                *combinator_names,
            ):
                bridged_tools.append(f"mcp__hylo__{short}")
            if getattr(runtime, "toolbase", None) is not None:
                from hylo.mcp_in_process import TOOLKIT_TOOL_NAMES

                bridged_tools.extend(
                    f"mcp__hylo__{short}" for short in TOOLKIT_TOOL_NAMES
                )
            if getattr(runtime, "models", None) is not None:
                from hylo.mcp_in_process import MODEL_TOOL_NAMES

                bridged_tools.extend(
                    f"mcp__hylo__{short}" for short in MODEL_TOOL_NAMES
                )

        # When the user is on a subscription, shadow ANTHROPIC_API_KEY
        # in the subprocess env so the CLI doesn't flip to per-token
        # API billing. Without this the env var (often loaded from
        # ~/.config/hylo/.env for the orchestral engine) leaks
        # through and the CLI prefers it over the OAuth subscription.
        sdk_env: dict[str, str] = {}
        if self._has_account and os.environ.get("ANTHROPIC_API_KEY"):
            sdk_env["ANTHROPIC_API_KEY"] = ""
        # With runtime.script_tool_calls: where the agent's scripts find its tools.
        calls = getattr(runtime, "script_calls", None)
        if calls is not None:
            sdk_env.update(calls.env_for(record, toolbase_mount, emit=stream_emit))
        if auto_compact_window:
            sdk_env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = str(int(auto_compact_window))

        # Split the spec's tool list into "pre-approve at the CLI"
        # vs "route through can_use_tool". The CLI's ``--allowedTools``
        # is a *pre-approval* list — anything on it never reaches
        # our callback, even if the spec says ``"ask"``. So we hold
        # back any tool whose effective decision isn't ``allow``:
        # tools that should ask the user, tools that should be
        # denied, and tools in the default-ask set (Bash / Edit /
        # Write / MultiEdit / NotebookEdit) unless the spec
        # explicitly overrides to ``allow``. Built-in tools remain
        # reachable to the model even when absent from
        # ``--allowedTools``; their permission prompt routes through
        # ``--permission-prompt-tool stdio`` → our ``can_use_tool``
        # callback → the perm-modal in the UI. Bridged MCP tools
        # must stay on the list (they're only callable when listed).
        explicit_perms = dict(record.spec.permissions or {})
        preapproved: list[str] = []
        for tool_name in (allowed_tools or []):
            explicit = explicit_perms.get(tool_name)
            effective = explicit or (
                "ask" if tool_name in _ASK_BY_DEFAULT else "allow"
            )
            if effective == "allow":
                preapproved.append(tool_name)

        opts = ClaudeAgentOptions(
            system_prompt=system_prompt or self._build_system_prompt(record, runtime),
            cwd=str(sandbox_dir) if sandbox_dir is not None else None,
            settings=_settings_above(sandbox_dir, runtime),
            # The session's own directory only. Left unset, the CLI also loads
            # ``user``: the human's ~/.claude settings, memory and skills, which
            # are no part of the session and differ from one machine to the next.
            setting_sources=["project"],
            allowed_tools=preapproved + bridged_tools,
            # Claude Code's own subagents would run out of hylo's sight
            # (no grants, no models.allow, no run record); an agent
            # delegates through hylo's Spawn instead.
            disallowed_tools=list(NATIVE_SUBAGENT_TOOLS) + list(SESSION_BOUND_TOOLS),
            hooks=_session_hooks(),
            can_use_tool=can_use_tool,
            # ``default`` consults can_use_tool for every tool call
            # that isn't pre-approved via ``allowed_tools``.
            permission_mode="default",
            mcp_servers=mcp_servers if mcp_servers else {},
            env=sdk_env,
            model=model,
            effort=effort,
            max_buffer_size=MAX_MESSAGE_BYTES,
            **self._partial_messages_option(runtime),
        )
        self._options = opts
        self.system_prompt_text = opts.system_prompt  # provenance
        self._client = ClaudeSDKClient(opts)
        self._last_context: tuple[int, int] | None = None
        self._context_fetch_in_flight: bool = False
        # ``_client.connect()`` shells out to the ``claude`` CLI (and starts
        # the agent's tool servers) and can take 1–30s. It is never done
        # here, so ``Spawn`` over MCP returns immediately and the parent
        # isn't held by a child's CLI startup. A worker connects at its
        # first message: a team does not launch several CLIs at once, and
        # an idle worker holds no process. The session's root is connected
        # in the background as soon as it exists (``_warm_up``), so the
        # user's first message usually finds the CLI up; one that comes
        # sooner waits for that same connect, under one lock.
        # ``HYLO_WARM_CONNECT=0``: the root too connects at its first message.
        self._connected = False
        self._connect_lock: asyncio.Lock | None = None
        self._warm_future: Any = None
        if record.parent is None and os.environ.get("HYLO_WARM_CONNECT", "1") != "0":
            self._warm_up()
        else:
            self._start_model_probe(sdk_env)

    # ----- interface mirroring OrchestralEngine -----

    def step(self, prompt: str) -> str:
        """Run one turn to its end. A delegating agent's turn can wait on
        its children for a long time, so there is no fixed ceiling: the
        turn is bounded only by the run's deadline, if it has one, and is
        interrupted, not abandoned, when that passes."""
        future = asyncio.run_coroutine_threadsafe(
            self._step_async(prompt), self._loop
        )
        remaining = self._runtime.remaining_s() if self._runtime is not None else None
        try:
            return future.result(timeout=remaining)
        except concurrent.futures.TimeoutError:
            # Stop the CLI's turn rather than leave it running unobserved.
            self.interrupt()
            future.cancel()
            raise

    def tool_schemas(self) -> dict[str, dict[str, Any]]:
        """Argument schemas of the toolkit tools this agent is served, by
        the name Claude Code calls them (``mcp__toolbase__...``). The
        CLI's own tools have their own previews."""
        from hylo.tool_schemas import from_tools

        served = getattr(self, "_served_tools", None) or []
        return from_tools(served, name=lambda _spec, tool: f"mcp__toolbase__{tool.get_name()}")

    # ----- a continued session (``hylo.driver.Driver.resumed``) -----

    def resume_state(self) -> dict[str, Any] | None:
        return {"session": self._session_id} if self._session_id else None

    def restore(self, state: dict[str, Any] | None, meta: dict[str, Any] | None = None) -> bool:
        """Pick up the conversation this agent had: the client connects with
        ``resume=`` its id. ``state`` is what ``resume_state`` returned. False
        without one, or when Claude Code no longer holds that conversation;
        the agent then starts a new one."""
        import dataclasses
        import re

        from claude_agent_sdk import ClaudeSDKClient

        session = (state or {}).get("session")
        if not isinstance(session, str) or not re.fullmatch(r"[0-9A-Za-z-]{8,64}", session):
            return False
        projects = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
        try:
            if projects.is_dir() and not any(projects.rglob(f"{session}.jsonl")):
                return False
        except OSError:
            return False
        self._session_id = session
        self._options = dataclasses.replace(self._options, resume=session)
        self._client = ClaudeSDKClient(self._options)
        meta = meta or {}
        before = meta.get("token_usage")
        if isinstance(before, dict):
            for key in self._token_usage:
                self._token_usage[key] = int(before.get(key) or 0)
        spent = meta.get("api_equivalent_cost_usd", meta.get("cost_usd"))
        if isinstance(spent, (int, float)):
            self._cost_used = float(spent)
        return True

    def cost(self) -> float:
        # Subscription sessions are flat-rate — don't bill them.
        if self._uses_subscription:
            return 0.0
        return self._cost_used

    def api_equivalent_cost(self) -> float:
        """What the session's tokens cost at API prices (the SDK's figure),
        whether or not a subscription paid for them."""
        return self._cost_used

    def usage(self) -> dict[str, Any]:
        """Token counts over this agent's turns, from the SDK's per-turn
        totals; ``token_usage`` as :func:`hylo.provenance.token_usage`."""
        t = dict(self._token_usage)
        return {"tokens_in": t["input"], "tokens_out": t["output"], "unpriced_tokens": 0,
                "token_usage": t}

    def model_name(self) -> str | None:
        """The exact model this agent runs on. Prefers the id the SDK
        reports on its last ``AssistantMessage``; before the first
        reply, resolves the configured alias (or the CLI default)
        through the CLI's model table; falls back to the alias itself,
        and ``None`` only when nothing is known yet."""
        return self.model_info()[0]

    def model_info(self) -> tuple[str | None, str]:
        """``(model, source)``: ``observed`` (named by a reply),
        ``resolved`` (alias looked up in the CLI's model table),
        ``configured`` (an alias not yet resolved), or ``default``
        (unpinned, table not loaded yet)."""
        observed = getattr(self, "_observed_model", None)
        if isinstance(observed, str) and observed:
            return observed, "observed"
        alias = getattr(self._options, "model", None) if hasattr(self, "_options") else None
        resolved = resolve_model_alias(alias)
        if resolved:
            return resolved, "resolved"
        if alias:
            return alias, "configured"
        return None, "default"

    def _start_model_probe(self, env: dict[str, str]) -> None:
        global _MODEL_PROBE_STARTED
        if os.environ.get("HYLO_MODEL_PROBE", "1") == "0":
            return
        with _MODEL_PROBE_LOCK:
            if _MODEL_PROBE_STARTED or _MODEL_MAP:
                return
            _MODEL_PROBE_STARTED = True
        try:
            asyncio.run_coroutine_threadsafe(_probe_models(dict(env)), self._loop)
        except Exception:
            pass

    def context_usage(self) -> tuple[int, int] | None:
        """Non-blocking context fetch. Returns the cached value
        immediately and schedules a background refresh on the engine's
        own event loop. The UI's 500ms tick is never blocked waiting
        for the SDK to respond, even when the SDK is mid-turn or
        rate-limited.

        First-ever call returns ``None`` until the background fetch
        completes; subsequent calls return progressively-fresh
        readings."""
        # Skip the fetch entirely until the client has connected
        # (which now happens lazily on first step). No usage to read
        # before then.
        if not self._connected:
            return None
        if not self._context_fetch_in_flight:
            self._context_fetch_in_flight = True
            try:
                asyncio.run_coroutine_threadsafe(
                    self._refresh_context_async(), self._loop
                )
            except Exception:
                self._context_fetch_in_flight = False
        return self._last_context

    async def _refresh_context_async(self) -> None:
        try:
            usage = await self._client.get_context_usage()
        except Exception:
            self._context_fetch_in_flight = False
            return
        # The SDK returns a ``TypedDict`` (i.e. a plain ``dict``), so
        # we read keys with ``.get()``. The older code used
        # ``getattr`` which always returned ``None`` on a dict — that
        # was the bug that kept the context bar empty.
        def _pick(*keys: str) -> Any:
            if isinstance(usage, dict):
                for k in keys:
                    v = usage.get(k)
                    if v is not None:
                        return v
                return None
            for k in keys:
                v = getattr(usage, k, None)
                if v is not None:
                    return v
            return None

        used = _pick("totalTokens", "tokens_used", "input_tokens", "used_tokens")
        total = _pick(
            "maxTokens", "tokens_max", "context_window", "max_tokens"
        ) or 200_000
        try:
            if used is not None:
                self._last_context = (int(used), int(total))
        except (TypeError, ValueError):
            pass
        finally:
            self._context_fetch_in_flight = False

    def uses_subscription(self) -> bool:
        """Whether the underlying ``claude`` CLI is logged into a
        Max/Pro subscription. Resolved at engine construction time via
        ``claude auth status``; falls back to the env-var heuristic
        (no ``ANTHROPIC_API_KEY`` ⇒ probably subscription) only when
        the CLI is unreachable."""
        return self._uses_subscription

    def interrupt(self) -> None:
        """Best-effort abort of the in-flight turn. Fire-and-forget:
        schedules the SDK's ``interrupt()`` on the shared loop and
        returns immediately — the runtime calls this from its
        terminate path and must not block on a hung CLI. The
        interrupted ``receive_response`` ends (or raises) inside
        ``_step_async``; the driver sees the terminated status and
        exits without flagging an error. No-op before the lazy
        connect or on SDK versions without ``interrupt``."""
        if not self._connected:
            return
        fn = getattr(self._client, "interrupt", None)
        if fn is None:
            return
        try:
            asyncio.run_coroutine_threadsafe(fn(), self._loop)
        except Exception:
            pass

    def shutdown(self) -> None:
        """Disconnect the SDK client (if it was ever connected). The
        event loop itself is owned by the runtime; we never stop it
        here. Safe to call multiple times — spawn's terminate
        path may call this more than once."""
        warm, self._warm_future = self._warm_future, None
        if warm is not None and not warm.done():
            # A connect still under way: let it end, so there is a client to close.
            try:
                warm.result(timeout=5)
            except Exception:
                warm.cancel()
        self.close_toolkits()
        if not self._connected:
            return
        try:
            fut = asyncio.run_coroutine_threadsafe(
                self._client.disconnect(), self._loop
            )
            fut.result(timeout=5)
        except Exception:
            pass
        self._connected = False

    def _warm_up(self) -> None:
        """Start the tool servers and the CLI now, in the background, so
        the first message does not wait for them. A failure here is not
        reported: the first turn connects again and says what is wrong."""
        async def warm() -> None:
            try:
                await self._ensure_connected()
            except Exception:
                pass

        try:
            self._warm_future = asyncio.run_coroutine_threadsafe(warm(), self._loop)
        except Exception:
            self._warm_future = None

    async def _ensure_connected(self) -> None:
        """The agent's tool servers in line with its toolset and the CLI
        connected; one caller at a time (the warm-up and a first turn)."""
        from hylo._timing import mark

        if self._connect_lock is None:
            self._connect_lock = asyncio.Lock()
        async with self._connect_lock:
            await self._sync_toolkits()
            if self._connected:
                return
            mark(f"{self._record.addr.id}: connecting to the CLI")
            try:
                await self._client.connect()
            except Exception as exc:
                # Said to the user as it is: what is wrong, not an exception's name.
                if type(exc).__name__ == "CLINotFoundError":
                    raise EngineStartError(
                        "Claude Code is not installed here: the claude program was not found. "
                        "Install it, or choose another harness."
                    ) from exc
                first = (str(exc).strip().splitlines() or ["no reason given"])[0][:300]
                raise EngineStartError(f"Claude Code could not be started: {first}") from exc
            self._connected = True
            mark(f"{self._record.addr.id}: CLI connected (its MCP servers started)")
            try:
                _record_models(await self._client.get_server_info())
            except Exception:
                pass

    def close_toolkits(self) -> None:
        if self._toolbase is not None:
            self._toolbase.close()
        calls = getattr(self._runtime, "script_calls", None)
        if calls is not None:
            calls.forget(self._record.token)

    # ----- internals -----

    async def _sync_toolkits(self) -> None:
        """Bring the session's ``toolbase`` MCP server in line with the
        agent's current toolset. No-op unless it changed — on the first
        step that means starting the toolkit servers; after a live
        grant, restarting them and reconnecting the session with
        ``resume=`` so the conversation carries over."""
        if self._toolbase is None:
            return
        served = await asyncio.to_thread(self._toolbase.sync)
        if served is None:
            return
        self._served_tools = list(served)
        if self._toolkits_synced and served:
            # A live grant: the system prompt only listed the first set.
            self._grant_note = grant_note(served, "mcp__toolbase__", self._toolbase.skill_names())
        self._toolkits_synced = True
        import dataclasses

        from claude_agent_sdk import ClaudeSDKClient

        from hylo.mcp_in_process import build_toolbase_sdk_server

        servers = dict(self._options.mcp_servers or {})
        allowed = [
            t for t in (self._options.allowed_tools or [])
            if not t.startswith("mcp__toolbase__")
        ]
        servers.pop("toolbase", None)
        if served:
            servers["toolbase"] = build_toolbase_sdk_server(served)
            explicit = self._record.spec.permissions or {}
            for tool in served:
                name = f"mcp__toolbase__{tool.get_name()}"
                # The parent's grant is the authorization; an explicit
                # ``ask`` / ``deny`` in the spec still routes the tool
                # through ``can_use_tool`` instead.
                if explicit.get(name, "allow") == "allow":
                    allowed.append(name)
        # Granted skills were surfaced into ``<sandbox>/.claude/skills``.
        # Name them so the CLI allows exactly those. Settings still come
        # from the sandbox project only, as for every agent.
        skills = self._toolbase.skill_names()
        if self._connected:
            await self._client.disconnect()
            self._connected = False
        self._options = dataclasses.replace(
            self._options,
            mcp_servers=servers,
            allowed_tools=allowed,
            resume=self._session_id,
            skills=skills or None,
            setting_sources=["project"],
        )
        self._client = ClaudeSDKClient(self._options)
        # The mount announces the change in the agent's log.

    @staticmethod
    def _partial_messages_option(runtime: Any) -> dict[str, Any]:
        """Ask the CLI for a reply's text as it is written, unless the
        session turned that off (``runtime.stream_replies``) or the
        installed SDK cannot."""
        import dataclasses

        from claude_agent_sdk import ClaudeAgentOptions

        if not getattr(runtime, "stream_replies", True):
            return {}
        if "include_partial_messages" not in {f.name for f in dataclasses.fields(ClaudeAgentOptions)}:
            return {}
        return {"include_partial_messages": True}

    async def _step_async(self, prompt: str) -> str:
        from claude_agent_sdk.types import (
            AssistantMessage,
            ResultMessage,
            UserMessage,
        )

        from hylo._timing import mark

        mark(f"{self._record.addr.id}: a message arrived")
        await self._ensure_connected()
        if self._grant_note:
            prompt = f"{self._grant_note}\n\n{prompt}"
            self._grant_note = None
        first = True

        accumulated = ""
        pending_tool_calls: list[dict[str, Any]] = []
        stream_open = False  # text/tool_calls emitted since last stream_end
        # Powers the chat pane's "thinking…" status line. ``thinking_start``
        # carries the turn's start ts (so the widget can show elapsed
        # time); ``usage`` events update the cumulative token meter as
        # AssistantMessages stream in; ``thinking_end`` removes the
        # status widget when the turn finishes (success or failure).
        self._emit_event({"kind": "thinking_start"})
        # ``turn_tokens_out`` accumulates *output* tokens across all
        # AssistantMessages in this turn (each one is unique new
        # generation, so summing is meaningful). ``turn_tokens_in``
        # is intentionally *not* accumulated — Anthropic's API
        # echoes the whole conversation as input_tokens on each
        # subsequent call within a turn, so summing them double-
        # counts. The per-turn UI shows only output tokens; the
        # bottom gutter's context-window meter covers input.
        turn_tokens_out = 0
        api_error: str | None = None
        # A reply's text as it is written (``include_partial_messages``):
        # deltas are gathered and emitted as chunks a few times a second,
        # so a long reply is some hundreds of events in the log and not
        # one per token. ``live`` is what has gone out and has not yet
        # come back whole; the complete message that follows is the
        # authority for the turn's text, and only what the deltas did
        # not already carry is emitted from it.
        live = _LiveText(self._emit_chunk)
        # A compaction is reported as a boundary, then the summary the agent
        # continues from as the next user message; the event waits for it.
        compaction: dict[str, Any] | None = None
        try:
            await self._client.query(prompt)
            async for msg in self._client.receive_response():
                if first:
                    first = False
                    mark(f"{self._record.addr.id}: first event of the reply")
                if type(msg).__name__ == "StreamEvent":
                    if getattr(msg, "parent_tool_use_id", None) is None and live.delta(getattr(msg, "event", None)):
                        stream_open = True
                    continue
                if type(msg).__name__ == "SystemMessage":
                    if getattr(msg, "subtype", None) == "compact_boundary":
                        if compaction is not None:
                            self._compacted(compaction)
                        compaction = _compaction(getattr(msg, "data", None))
                    continue
                if compaction is not None:
                    summary = _summary_text(msg) if isinstance(msg, UserMessage) else ""
                    if summary:
                        from hylo.events import make_compaction_event

                        compaction = make_compaction_event(**{
                            k: v for k, v in compaction.items() if k != "kind"}, summary=summary)
                    self._compacted(compaction)
                    compaction = None
                    if summary:
                        continue
                if isinstance(msg, AssistantMessage):
                    if getattr(msg, "error", None):
                        # The CLI reports a failed API call (no network, a rate
                        # limit, an outage) as an assistant message whose text is
                        # "API Error: ..."; the turn did no work.
                        api_error = f"{msg.error}: {_extract_text(msg) or 'no text'}"
                    observed = getattr(msg, "model", None)
                    if isinstance(observed, str) and observed and observed != self._observed_model:
                        self._observed_model = observed
                        # Record it now: a long turn (a root's whole task)
                        # would otherwise leave the configured alias in the
                        # run record until the turn ends.
                        try:
                            self._runtime.note_agent_meta(
                                self._record.addr, {"model": observed, "model_source": "observed"})
                        except Exception:
                            pass
                    usage = getattr(msg, "usage", None) or {}
                    _, delta_out = _extract_usage(usage)
                    if delta_out:
                        turn_tokens_out += delta_out
                        self._emit_event(
                            {
                                "kind": "usage",
                                "tokens_in": 0,
                                "tokens_out": turn_tokens_out,
                            }
                        )
                    text = _extract_text(msg)
                    if text:
                        live.whole(text)
                        accumulated += text
                        stream_open = True
                    tool_calls = _extract_tool_calls(msg)
                    if tool_calls:
                        pending_tool_calls.extend(tool_calls)
                    if text or tool_calls:
                        # Close the response block: text on top, tool
                        # calls beneath (chat.py:_response_block).
                        self._emit_stream_end(pending_tool_calls)
                        pending_tool_calls = []
                        stream_open = False
                elif isinstance(msg, UserMessage):
                    for result in _extract_tool_results(msg):
                        self._emit_tool_result(result)
                elif isinstance(msg, ResultMessage):
                    from hylo.provenance import add_usage, token_usage

                    result_usage = getattr(msg, "usage", None)
                    if isinstance(result_usage, dict):
                        turn = token_usage(result_usage)
                        add_usage(self._token_usage, turn)
                        # The turn's full counts, input and cache included, for
                        # reports; the streamed ``usage`` events carry only output.
                        self._emit_event({"kind": "turn_usage", **turn})
                    sid = getattr(msg, "session_id", None)
                    if isinstance(sid, str) and sid:
                        self._session_id = sid
                    cost = getattr(msg, "total_cost_usd", None)
                    if cost is not None:
                        try:
                            self._cost_used += float(cost)
                        except (TypeError, ValueError):
                            pass
                    status = getattr(msg, "api_error_status", None)
                    if getattr(msg, "is_error", False) and (
                            status is not None or getattr(msg, "subtype", None) == "success"):
                        # The agent loop ended on a failed API call.
                        api_error = api_error or (
                            f"HTTP {status}: " if status is not None else "") + (
                            getattr(msg, "result", None) or "API error")
            if api_error is not None:
                # An errored turn, so the driver marks the agent ``error``,
                # tells its parent, and the root's supervisor can retry; a turn
                # that only printed the error would read as finished.
                raise ClaudeAPIError(api_error)
        finally:
            # Close any block left dangling — exception mid-turn, or a
            # final assistant message we never saw the close of.
            live.flush()
            if stream_open or pending_tool_calls:
                self._emit_stream_end(pending_tool_calls)
            if compaction is not None:
                self._compacted(compaction)
            self._emit_event({"kind": "thinking_end"})
        return accumulated

    def _compacted(self, event: dict[str, Any]) -> None:
        """Write a compaction to the agent's log and its count to the journal."""
        self._emit_event(event)
        try:
            count = int(self._record.meta.get("compactions") or 0) + 1
            self._runtime.note_agent_meta(self._record.addr, {"compactions": count})
        except Exception:
            pass

    def _emit_event(self, event: dict[str, Any]) -> None:
        if self._stream_emit is None:
            return
        try:
            self._stream_emit(event)
        except Exception:
            pass

    def _emit_chunk(self, text: str) -> None:
        if self._stream_emit is None or not text:
            return
        try:
            self._stream_emit({"kind": "chunk", "text": text})
        except Exception:
            pass

    def _emit_stream_end(self, tool_calls: list[dict[str, Any]] | None = None) -> None:
        if self._stream_emit is None:
            return
        try:
            self._stream_emit(
                {"kind": "stream_end", "tool_calls": list(tool_calls or [])}
            )
        except Exception:
            pass

    def _emit_tool_result(self, result: dict[str, Any]) -> None:
        if self._stream_emit is None:
            return
        try:
            self._stream_emit(
                {
                    "kind": "tool",
                    "tool_call_id": result.get("tool_call_id"),
                    "text": result.get("text", ""),
                    "failed": bool(result.get("failed")),
                }
            )
        except Exception:
            pass

    @staticmethod
    def _build_system_prompt(
        record: "AgentRecord", runtime: "Runtime", engine: str = "claude_agent"
    ) -> str:
        from hylo.prompts import build_system_prompt

        return build_system_prompt(record, runtime, engine)


class EngineStartError(RuntimeError):
    """The CLI could not be started. The message is for the user."""

    plain = True


class ClaudeAPIError(RuntimeError):
    """A turn the Claude CLI ended on a failed API call."""

    plain = True    # the CLI's own words ("Not logged in · Please run /login"), shown as they are


@functools.cache
def _detect_account() -> bool:
    """Whether the CLI is signed in to an account (a subscription or a
    Console account), going by its status asked without a key."""
    if _detect_subscription():
        return True
    info = _claude_auth_status()
    return bool(info) and info.get("loggedIn") is True and info.get("authMethod") in ("claude.ai", "console")


@functools.cache
def _detect_subscription() -> bool:
    # Authoritative probe: ``claude auth status`` says whether the CLI is
    # signed in to a subscription. It is asked without the API key in
    # its environment: with one, the CLI reports the key (and would use
    # it) even when a subscription is signed in, and the subscription is
    # what hylo runs on when both exist.
    info = _claude_auth_status()
    if info is not None:
        sub = info.get("subscriptionType")
        if isinstance(sub, str) and sub and sub.lower() != "none":
            return True
        if info.get("authMethod") == "claude.ai":
            return True
        return False
    # CLI couldn't tell us — fall back to the env-var heuristic.
    return not api_key_present("anthropic")


# With one of these set the CLI's status names the key, not the account.
_KEY_ENVS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")


def _claude_auth_status() -> dict[str, Any] | None:
    """Return parsed JSON from ``claude auth status``, or ``None`` if
    the CLI is missing, hangs, or emits non-JSON."""
    claude_bin = shutil.which("claude")
    if claude_bin is None:
        return None
    try:
        proc = subprocess.run(
            [claude_bin, "auth", "status"],
            capture_output=True,
            text=True,
            timeout=3.0,
            env={k: v for k, v in os.environ.items() if k not in _KEY_ENVS},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        info = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    return info if isinstance(info, dict) else None


# Text deltas are emitted as one chunk at most this often, or sooner once
# this much has gathered.
STREAM_FLUSH_S = 0.1
STREAM_FLUSH_CHARS = 400


class _LiveText:
    """A reply's text deltas, gathered into chunks, and reconciled with
    the complete message when it arrives."""

    def __init__(self, emit: Callable[[str], None]) -> None:
        self._emit = emit
        self._buffer = ""          # gathered, not yet emitted
        self._sent = ""            # emitted, not yet seen in a complete message
        self._last = 0.0

    def delta(self, event: Any) -> bool:
        """Take one raw stream event; True when it carried text."""
        if not isinstance(event, dict):
            return False
        kind = event.get("type")
        if kind == "content_block_stop":
            self.flush()
            return False
        if kind != "content_block_delta":
            return False
        delta = event.get("delta")
        text = delta.get("text") if isinstance(delta, dict) and delta.get("type") == "text_delta" else None
        if not isinstance(text, str) or not text:
            return False
        self._buffer += text
        now = time.monotonic()
        if now - self._last >= STREAM_FLUSH_S or len(self._buffer) >= STREAM_FLUSH_CHARS:
            self.flush()
        return True

    def flush(self) -> None:
        if self._buffer:
            text, self._buffer = self._buffer, ""
            self._sent += text
            self._last = time.monotonic()
            self._emit(text)

    def whole(self, text: str) -> None:
        """The complete text of a message: emit what its deltas did not."""
        self.flush()
        if self._sent.startswith(text):
            # Its deltas went out in full (and perhaps the start of the next block's).
            self._sent = self._sent[len(text):]
        elif text.startswith(self._sent):
            rest, self._sent = text[len(self._sent):], ""
            if rest:
                self._emit(rest)
        else:
            # The deltas and the message disagree: what went out stays, and
            # nothing is repeated. The turn's own text is the message's.
            self._sent = ""


def _extract_usage(usage: dict[str, Any] | None) -> tuple[int, int]:
    """``AssistantMessage.usage`` is a free-form dict; the SDK uses
    Anthropic-API key names. Read the standard slots, fall back to
    zeros when absent. Returns ``(input_tokens, output_tokens)`` —
    counts that have *just* been billed against this AssistantMessage
    (the caller accumulates across the turn)."""
    if not isinstance(usage, dict):
        return (0, 0)
    inp = usage.get("input_tokens", 0) or 0
    out = usage.get("output_tokens", 0) or 0
    # Cache reads, when present, also count as input tokens that the
    # model "saw" for this turn.
    cache_read = usage.get("cache_read_input_tokens", 0) or 0
    cache_create = usage.get("cache_creation_input_tokens", 0) or 0
    try:
        return (int(inp) + int(cache_read) + int(cache_create), int(out))
    except (TypeError, ValueError):
        return (0, 0)


def _extract_text(msg: Any) -> str:
    """Pull plain text out of an SDK message's content blocks.

    Walks the content list and concatenates ``TextBlock.text`` entries.
    Other block kinds (``ToolUseBlock``, ``ThinkingBlock``, etc.)
    contribute nothing — they're surfaced via dedicated extractors."""
    content = getattr(msg, "content", None)
    if content is None:
        return ""
    parts: list[str] = []
    for block in content:
        # ``ToolUseBlock`` also has a (callable) ``name`` attribute and
        # no ``text``; gate on the block's class name so we don't
        # accidentally pick up non-text blocks that happen to expose a
        # ``text`` attribute via duck typing.
        cls_name = type(block).__name__
        if cls_name not in ("TextBlock",):
            continue
        text = getattr(block, "text", None)
        if isinstance(text, str):
            parts.append(text)
    return "".join(parts)


_MCP_PREFIX = "mcp__hylo__"


def _extract_tool_calls(msg: Any) -> list[dict[str, Any]]:
    """Serialize each ``ToolUseBlock`` on ``msg`` for stream_end.

    The ``mcp__hylo__<name>`` prefix is stripped so the chat
    pane shows the user-meaningful name (``spawn``, ``send``, ...)
    rather than the full MCP-wire identifier."""
    out: list[dict[str, Any]] = []
    for block in getattr(msg, "content", None) or []:
        if type(block).__name__ not in ("ToolUseBlock", "ServerToolUseBlock"):
            continue
        name = getattr(block, "name", "") or "?"
        if name.startswith(_MCP_PREFIX):
            name = name[len(_MCP_PREFIX):]
        args = getattr(block, "input", None) or {}
        out.append({"id": getattr(block, "id", None), "name": name, "args": args})
    return out


def _compaction(data: Any) -> dict[str, Any]:
    """The ``compaction`` event for a ``compact_boundary`` system message."""
    from hylo.events import make_compaction_event

    meta = data.get("compact_metadata") if isinstance(data, dict) else None
    meta = meta if isinstance(meta, dict) else {}
    return make_compaction_event(
        trigger=meta.get("trigger"), tokens_before=meta.get("pre_tokens"),
        tokens_after=meta.get("post_tokens"), duration_ms=meta.get("duration_ms"))


def _summary_text(msg: Any) -> str:
    """A user message's text when it is text alone (the summary that follows
    a compaction), and nothing for one that carries tool results."""
    content = getattr(msg, "content", None)
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list) or not content:
        return ""
    if any(type(block).__name__ != "TextBlock" for block in content):
        return ""
    return "\n".join(getattr(block, "text", "") or "" for block in content).strip()


def _extract_tool_results(msg: Any) -> list[dict[str, Any]]:
    """Serialize each ``ToolResultBlock`` on ``msg`` for ``tool``
    events. ``failed`` reflects ``is_error``; ``text`` is the result
    body coerced to a string (the chat pane's ``_summarize_tool_result``
    parses ``{"ok": False, ...}`` shapes back into a code:reason
    summary)."""
    out: list[dict[str, Any]] = []
    content = getattr(msg, "content", None)
    if not isinstance(content, list):
        return out
    for block in content:
        if type(block).__name__ not in ("ToolResultBlock", "ServerToolResultBlock"):
            continue
        body = getattr(block, "content", None)
        text = _stringify_tool_result(body)
        out.append(
            {
                "tool_call_id": getattr(block, "tool_use_id", None),
                "text": text,
                "failed": bool(getattr(block, "is_error", False)),
            }
        )
    return out


def _stringify_tool_result(body: Any) -> str:
    """Coerce a ``ToolResultBlock.content`` value to a chat-renderable
    string. The SDK delivers either a bare string or a list of
    content-block dicts (with ``"type": "text"`` etc.)."""
    if body is None:
        return ""
    if isinstance(body, str):
        return body
    if isinstance(body, list):
        parts: list[str] = []
        for entry in body:
            if isinstance(entry, dict) and entry.get("type") == "text":
                t = entry.get("text", "")
                if isinstance(t, str):
                    parts.append(t)
            elif isinstance(entry, dict) and entry.get("type") == "tool_reference":
                # A tool search answers with the tools it loaded, not text:
                # named here, or the record shows a search that found nothing.
                parts.append(f"tool_reference: {entry.get('tool_name')}\n")
            elif isinstance(entry, str):
                parts.append(entry)
        return "".join(parts)
    return str(body)


def grant_note(served: list[Any], prefix: str, skills: list[str]) -> str:
    """One line telling the agent which toolkit tools it holds now."""
    names = ", ".join(f"{prefix}{t.get_name()}" for t in served)
    note = f"[hylo] Toolkit tools now available to you (call them directly): {names}."
    if skills:
        note += f" Skills: {', '.join(skills)}."
    return note
