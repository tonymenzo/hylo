"""Loopback streamable-HTTP MCP server: hylo's tools for CLI engines.

Engines that drive an external agent CLI (Codex) can't take an
in-process SDK server the way ``claude_agent`` does, and launching the
stdio ``hylo-mcp`` bridge would cost a Python start per turn plus a
daemon socket the REPL doesn't have. Instead one server per runtime
listens on ``127.0.0.1:<ephemeral>/mcp``, started on first use.

Each request authenticates with the calling agent's runtime token
(``Authorization: Bearer <token>``, which the CLI reads from an env var
so it never appears on a command line). What an agent sees is scoped
to it:

- hylo's orchestration tools (``Spawn``, ``Send``, ... and, with
  toolbase configured, ``ToolCatalog`` / ``GrantToolkits`` /
  ``RequestToolkits``), run as that agent: capability checks,
  journaling, everything as for in-process callers;
- its own toolbase toolkit tools, ``<toolkit>__<tool>``, from the
  ``ToolbaseMount`` its engine registered. A CLI starts a fresh MCP
  session per turn, so a live grant shows up on the next turn.

With ``runtime.script_tool_calls`` on, a script the agent runs calls here
too, with a token of its own (``hylo.script_calls``): it sees the agent's
toolkit tools only, its calls are counted, and the trace says they came
from a script.

A token the runtime doesn't know gets an empty tool list and refused
calls. DNS-rebinding protection (Host / Origin checks) is on.
"""

from __future__ import annotations

import asyncio
import json
import threading
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hylo.runtime import Runtime
    from hylo.toolbase import ToolbaseMount


class McpHttpServer:
    """One per runtime; see the module docstring. Thread-safe."""

    def __init__(self, runtime: "Runtime", *, host: str = "127.0.0.1") -> None:
        self._runtime = runtime
        self._host = host
        self._mounts: dict[str, "ToolbaseMount"] = {}
        self._lock = threading.Lock()
        self._server: Any = None
        self._thread: threading.Thread | None = None
        self._url: str | None = None

    # ----- lifecycle -----

    @property
    def url(self) -> str:
        """The endpoint, starting the server on first use."""
        with self._lock:
            if self._url is None:
                self._start()
            assert self._url is not None
            return self._url

    def register_mount(self, token: str, mount: "ToolbaseMount | None") -> None:
        with self._lock:
            if mount is None:
                self._mounts.pop(token, None)
            else:
                self._mounts[token] = mount

    def close(self) -> None:
        with self._lock:
            server, thread = self._server, self._thread
            self._server = self._thread = None
            self._url = None
        if server is not None:
            server.should_exit = True
        if thread is not None:
            thread.join(timeout=5)

    def _start(self) -> None:
        import uvicorn

        app = self._build_app()
        config = uvicorn.Config(
            app, host=self._host, port=0, log_level="warning", lifespan="on"
        )
        server = uvicorn.Server(config)
        started = threading.Event()

        def run() -> None:
            async def serve() -> None:
                task = asyncio.create_task(server.serve())
                while not server.started and not task.done():
                    await asyncio.sleep(0.02)
                started.set()
                await task

            asyncio.run(serve())

        thread = threading.Thread(target=run, daemon=True, name="hylo-mcp-http")
        thread.start()
        if not started.wait(10) or not server.started:
            server.should_exit = True
            raise RuntimeError("hylo MCP HTTP server failed to start")
        port = server.servers[0].sockets[0].getsockname()[1]
        self._server, self._thread = server, thread
        self._url = f"http://{self._host}:{port}/mcp"

    # ----- MCP -----

    def _build_app(self) -> Any:
        import mcp_types as types
        from mcp.server.lowlevel import Server

        from hylo.mcp_in_process import (
            _HIDDEN_FIELDS,
            orchestration_targets,
            _MODEL_TARGETS,
            _TOOLKIT_TARGETS,
            _build_input_schema,
            tool_failed,
        )

        hylo_tools: dict[str, type] = {}
        for name, cls in orchestration_targets(getattr(self._runtime, "combinators", True)):
            hylo_tools.setdefault(name, cls)
        if getattr(self._runtime, "toolbase", None) is not None:
            for name, cls in _TOOLKIT_TARGETS:
                hylo_tools[name] = cls
        if getattr(self._runtime, "models", None) is not None:
            for name, cls in _MODEL_TARGETS:
                hylo_tools[name] = cls
        hylo_specs = [
            types.Tool(
                name=name,
                description=(cls.__doc__ or name).strip(),
                input_schema=_build_input_schema(cls),
            )
            for name, cls in hylo_tools.items()
        ]

        def caller_token(ctx: Any) -> str | None:
            request = getattr(ctx, "request", None)
            header = request.headers.get("authorization", "") if request is not None else ""
            scheme, _, token = header.partition(" ")
            if scheme.lower() != "bearer" or not token:
                return None
            from hylo.tools._base import resolve_token

            return token if resolve_token(token) is not None else None

        def script_caller(ctx: Any) -> Any:
            """The script this request comes from (``hylo.script_calls``), or None."""
            calls = getattr(self._runtime, "script_calls", None)
            if calls is None:
                return None
            request = getattr(ctx, "request", None)
            header = request.headers.get("authorization", "") if request is not None else ""
            scheme, _, token = header.partition(" ")
            if scheme.lower() != "bearer" or not token.startswith("s-"):
                return None
            return calls.caller(token)

        def request_meta(ctx: Any, params: Any) -> Any:
            for src in (getattr(params, "meta", None), getattr(ctx, "meta", None)):
                if src is None:
                    continue
                if isinstance(src, dict):
                    return src
                dump = getattr(src, "model_dump", None)
                if callable(dump):
                    try:
                        return dump(by_alias=True)
                    except Exception:
                        continue
            return None

        async def call_from_script(caller: Any, ctx: Any, params: Any) -> Any:
            """A script's call: the agent's toolkit tools only, counted,
            recorded in the trace as coming from a script, and answered
            with ``isError`` when it failed, so the script, its exit status
            and the trace's ``ok`` agree."""
            from hylo.script_calls import origin_of

            calls = self._runtime.script_calls
            name, args = params.name, dict(params.arguments or {})
            info = origin_of(request_meta(ctx, params))

            def run() -> Any:
                """``(text, failed, refusal)``."""
                refused = calls.begin(caller)
                if refused is not None:
                    return None, True, {"ok": False, "code": "script_call_refused", "error": refused}
                try:
                    # Chosen once a place is held: the mount as it is now, not as it was while waiting.
                    tool = next((t for t in caller.mount.tools if t.get_name() == name), None)
                    if tool is None:
                        return None, True, {"ok": False, "code": "unknown_tool",
                                            "error": f"no toolkit tool {name!r} is served to this agent's scripts"}
                    try:
                        from toolbase.serve.outcome import capture_outcome
                        from toolbase.trace import origin
                    except Exception:
                        return tool.execute(**args), False, None      # an older toolbase: as any other call
                    with origin(info), capture_outcome() as outcome:
                        text = tool.execute(**args)
                    return text, outcome.ok is False, None
                finally:
                    calls.end(caller)

            try:
                text, failed, refusal = await asyncio.to_thread(run)
            except Exception as exc:
                return text_result(f"{type(exc).__name__}: {exc}", is_error=True)
            calls.show(caller, name, args, refusal if refusal is not None else text, failed, info)
            if refusal is not None:
                return text_result(refusal, is_error=True)
            return text_result(text, is_error=failed)

        def text_result(payload: Any, *, is_error: bool) -> Any:
            text = payload if isinstance(payload, str) else json.dumps(payload, default=str)
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=str(text))], is_error=is_error
            )

        async def list_tools(ctx: Any, params: Any) -> Any:
            script = script_caller(ctx)
            if script is not None:
                return types.ListToolsResult(tools=[
                    types.Tool(
                        name=tool.get_name(),
                        description=tool.get_tool_spec().description or tool.get_name(),
                        input_schema=tool.get_input_schema() or {"type": "object", "properties": {}},
                    )
                    for tool in script.mount.tools
                ])
            token = caller_token(ctx)
            if token is None:
                return types.ListToolsResult(tools=[])
            tools = list(hylo_specs)
            mount = self._mounts.get(token)
            for tool in mount.tools if mount is not None else []:
                spec = tool.get_tool_spec()
                tools.append(
                    types.Tool(
                        # The name calls are matched on (``<toolkit>__<tool>``).
                        name=tool.get_name(),
                        description=spec.description or spec.name,
                        input_schema=tool.get_input_schema() or {"type": "object", "properties": {}},
                    )
                )
            return types.ListToolsResult(tools=tools)

        async def call_tool(ctx: Any, params: Any) -> Any:
            script = script_caller(ctx)
            if script is not None:
                return await call_from_script(script, ctx, params)
            token = caller_token(ctx)
            if token is None:
                return text_result(
                    {"ok": False, "code": "unauthorized", "error": "unknown agent token"},
                    is_error=True,
                )
            name = params.name
            args = dict(params.arguments or {})
            cls = hylo_tools.get(name)
            if cls is not None:
                clean = {k: v for k, v in args.items() if k not in _HIDDEN_FIELDS}
                try:
                    instance = cls(runtime_token=token, **clean)
                except Exception as exc:
                    return text_result(
                        {"ok": False, "code": "bad_args", "error": f"{type(exc).__name__}: {exc}"},
                        is_error=True,
                    )
                try:
                    result = await asyncio.to_thread(instance._run)  # noqa: SLF001
                except Exception as exc:
                    return text_result(
                        {"ok": False, "code": "exec_error", "error": f"{type(exc).__name__}: {exc}"},
                        is_error=True,
                    )
                if not isinstance(result, dict):
                    result = {"ok": True, "result": result}
                return text_result(result, is_error=not result.get("ok", True))
            mount = self._mounts.get(token)
            for tool in mount.tools if mount is not None else []:
                if tool.get_name() == name:
                    try:
                        result = await asyncio.to_thread(tool.execute, **args)
                    except Exception as exc:
                        return text_result(f"{type(exc).__name__}: {exc}", is_error=True)
                    return text_result(result, is_error=tool_failed(result))
            return text_result(
                {"ok": False, "code": "unknown_tool", "error": f"no tool {name!r} for this agent"},
                is_error=True,
            )

        server = Server(
            "hylo",
            on_list_tools=list_tools,
            on_call_tool=call_tool,
        )
        return server.streamable_http_app(host=self._host, stateless_http=True, json_response=True)


def mcp_http_for(runtime: "Runtime") -> McpHttpServer:
    """The runtime's server, created (not yet started) on first call."""
    server = getattr(runtime, "_mcp_http", None)
    if server is None:
        with _CREATE_LOCK:
            server = getattr(runtime, "_mcp_http", None)
            if server is None:
                server = McpHttpServer(runtime)
                runtime._mcp_http = server  # noqa: SLF001
    return server


_CREATE_LOCK = threading.Lock()
