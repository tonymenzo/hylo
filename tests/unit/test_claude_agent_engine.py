"""Smoke tests for the ClaudeAgentEngine wiring.

These do NOT make API calls — they verify:

  1. The dispatch in ``build_runtime`` routes ``engine: "claude_agent"``
     to the right factory and ``engine: "orchestral"`` stays unchanged.
  2. ``ClaudeAgentEngine`` can be imported (i.e. the optional
     ``claude-agent-sdk`` dependency is wired correctly) when present;
     skip otherwise so CI without the SDK doesn't fail.
  3. The tool-call / tool-result extractors produce the shapes the
     chat pane expects.
  4. The bundled CLAUDE.md system prompt loads and templates cleanly.
"""

from __future__ import annotations

import pytest


def test_claude_agent_sdk_importable_or_skip():
    """If the SDK is installed in this env, importing the engine
    module shouldn't crash."""
    pytest.importorskip("claude_agent_sdk")
    from hylo.engines import claude_agent
    assert hasattr(claude_agent, "ClaudeAgentEngine")


def test_extract_tool_calls_strips_mcp_prefix():
    """Tool calls bridged through MCP show up as
    ``mcp__hylo__<name>`` on the wire. The chat pane expects the
    user-friendly bare name."""
    pytest.importorskip("claude_agent_sdk")
    from claude_agent_sdk.types import (
        AssistantMessage,
        TextBlock,
        ToolUseBlock,
    )
    from hylo.engines.claude_agent import (
        _extract_text,
        _extract_tool_calls,
    )

    msg = AssistantMessage(
        content=[
            TextBlock(text="spawning"),
            ToolUseBlock(
                id="t1",
                name="mcp__hylo__spawn",
                input={"role_prompt": "x", "label": "y"},
            ),
            ToolUseBlock(
                id="t2",
                name="Read",
                input={"path": "foo.py"},
            ),
        ],
        model="claude-sonnet-4-5",
    )
    assert _extract_text(msg) == "spawning"
    calls = _extract_tool_calls(msg)
    assert [c["name"] for c in calls] == ["spawn", "Read"]
    assert calls[0]["args"]["role_prompt"] == "x"
    assert calls[1]["args"]["path"] == "foo.py"
    assert [c["id"] for c in calls] == ["t1", "t2"]


def test_extract_tool_results_handles_str_and_list_bodies():
    """``ToolResultBlock.content`` is either a string or a list of
    content-block dicts. Both should reduce to a single text string."""
    pytest.importorskip("claude_agent_sdk")
    from claude_agent_sdk.types import ToolResultBlock, UserMessage
    from hylo.engines.claude_agent import _extract_tool_results

    msg = UserMessage(
        content=[
            ToolResultBlock(
                tool_use_id="t1",
                content='{"ok": true, "address": "ag-x"}',
                is_error=False,
            ),
            ToolResultBlock(
                tool_use_id="t2",
                content=[{"type": "text", "text": "rate limit"}],
                is_error=True,
            ),
        ],
    )
    results = _extract_tool_results(msg)
    assert results[0]["failed"] is False
    assert "ag-x" in results[0]["text"]
    assert results[1]["failed"] is True
    assert results[1]["text"] == "rate limit"
    assert [r["tool_call_id"] for r in results] == ["t1", "t2"]


def test_default_system_frame_loads_and_templates():
    """The bundled system prompt loads as a ``string.Template`` whose
    ``safe_substitute`` doesn't choke on the JSON examples (literal
    ``{...}``) in the markdown."""
    from hylo.engines.claude_agent import (
        ClaudeAgentEngine,
        _load_default_system_template,
    )
    from hylo.address import Address
    from hylo.capability import CapabilitySet
    from hylo.mailbox import Mailbox
    from hylo.record import AgentRecord, AgentSpec

    template = _load_default_system_template()
    frame = template.template
    assert "Spawn" in frame
    assert "$addr_id" in frame
    assert "$role_prompt" in frame
    assert "spawn" in frame.lower()
    assert "send" in frame.lower()

    addr = Address(id="ag-test", label="probe")
    record = AgentRecord(
        addr=addr,
        spec=AgentSpec(role_prompt="run a benchmark sweep"),
        inbox=Mailbox(),
        capabilities=CapabilitySet(self_addr=addr),
        token="t",
        depth=0,
    )

    class _RT:
        max_depth = 3

    rendered = ClaudeAgentEngine._build_system_prompt(record, _RT())
    assert "ag-test" in rendered
    assert "run a benchmark sweep" in rendered
    assert "{addr_id}" not in rendered  # placeholder substituted


def test_preapproved_tools_excludes_ask_and_deny(tmp_path):
    """Tools whose effective decision isn't ``allow`` must NOT land
    in the SDK's ``allowed_tools`` (= CLI's ``--allowedTools``).
    Otherwise the CLI pre-approves them at the wire level and our
    ``can_use_tool`` callback never sees the request — which is the
    bug that kept the perm-modal from ever popping for Bash even
    when the spec said ``Bash: ask``."""
    pytest.importorskip("claude_agent_sdk")
    from unittest.mock import patch

    from hylo.address import Address
    from hylo.capability import CapabilitySet
    from hylo.engines.claude_agent import ClaudeAgentEngine
    from hylo.mailbox import Mailbox
    from hylo.record import AgentRecord, AgentSpec
    from hylo.runtime import Runtime

    rt = Runtime(store_dir=tmp_path)

    addr = Address(id="ag-test", label="root")
    record = AgentRecord(
        addr=addr,
        spec=AgentSpec(
            role_prompt="x",
            tools=["Read", "Write", "Edit", "Bash", "Grep"],
            permissions={
                "Read": "allow",
                "Write": "ask",
                "Edit": "ask",
                "Bash": "ask",
                "Grep": "allow",
            },
        ),
        inbox=Mailbox(),
        capabilities=CapabilitySet(self_addr=addr),
        token="t",
        depth=0,
    )

    # ClaudeSDKClient(opts) shells out to the CLI on construction in
    # some SDK paths — patch the client so this test stays offline.
    with patch("claude_agent_sdk.ClaudeSDKClient") as MockClient:
        engine = ClaudeAgentEngine(
            record=record,
            runtime=rt,
            sandbox_dir=tmp_path,
            allowed_tools=record.spec.tools,
        )
        allowed = list(engine._options.allowed_tools)

    # Tools whose spec says "ask" must not be in the CLI's allow list.
    assert "Write" not in allowed
    assert "Edit" not in allowed
    assert "Bash" not in allowed
    # Explicitly-allowed tools stay (no point routing through the
    # callback just to return allow).
    assert "Read" in allowed
    assert "Grep" in allowed
    # Bridged MCP tools must stay (they're only callable when listed).
    assert any(t.startswith("mcp__hylo__") for t in allowed)


def test_preapproved_tools_default_ask_set_held_back(tmp_path):
    """With no spec-level permissions, tools in ``_ASK_BY_DEFAULT``
    (Bash / Edit / Write / MultiEdit / NotebookEdit) still get held
    back from ``--allowedTools`` — the engine's safety default."""
    pytest.importorskip("claude_agent_sdk")
    from unittest.mock import patch

    from hylo.address import Address
    from hylo.capability import CapabilitySet
    from hylo.engines.claude_agent import ClaudeAgentEngine
    from hylo.mailbox import Mailbox
    from hylo.record import AgentRecord, AgentSpec
    from hylo.runtime import Runtime

    rt = Runtime(store_dir=tmp_path)
    addr = Address(id="ag-test", label="root")
    record = AgentRecord(
        addr=addr,
        spec=AgentSpec(
            role_prompt="x",
            tools=["Read", "Write", "Edit", "Bash"],
            permissions={},  # no explicit decisions
        ),
        inbox=Mailbox(),
        capabilities=CapabilitySet(self_addr=addr),
        token="t",
        depth=0,
    )
    with patch("claude_agent_sdk.ClaudeSDKClient"):
        engine = ClaudeAgentEngine(
            record=record,
            runtime=rt,
            sandbox_dir=tmp_path,
            allowed_tools=record.spec.tools,
        )
        allowed = list(engine._options.allowed_tools)

    assert "Read" in allowed
    assert "Write" not in allowed
    assert "Edit" not in allowed
    assert "Bash" not in allowed


def test_toolbase_loadout_stdio_fallback(tmp_path):
    """Without a toolbase hub (toolbase not importable here), a named
    loadout is still served by the ``toolbase`` CLI over stdio — with
    ``--loadout``: toolbase 0.12 renamed profiles to loadouts and
    ``serve --profile`` now exits with "No such option". The legacy
    ``toolbase_profile`` key still validates, so old journals replay.
    """
    pytest.importorskip("claude_agent_sdk")
    from unittest.mock import patch

    from hylo.address import Address
    from hylo.capability import CapabilitySet
    from hylo.engines.claude_agent import ClaudeAgentEngine
    from hylo.mailbox import Mailbox
    from hylo.record import AgentRecord, AgentSpec
    from hylo.runtime import Runtime

    rt = Runtime(store_dir=tmp_path)
    addr = Address(id="ag-tb", label="root")
    record = AgentRecord(
        addr=addr,
        spec=AgentSpec(
            role_prompt="x",
            tools=["Read"],
            toolbase_profile="research",
        ),
        inbox=Mailbox(),
        capabilities=CapabilitySet(self_addr=addr),
        token="t",
        depth=0,
    )
    with patch("claude_agent_sdk.ClaudeSDKClient"):
        engine = ClaudeAgentEngine(
            record=record,
            runtime=rt,
            sandbox_dir=tmp_path,
            allowed_tools=record.spec.tools,
        )
        servers = dict(engine._options.mcp_servers or {})

    assert "toolbase" in servers
    tb_cfg = servers["toolbase"]
    # The SDK's McpStdioServerConfig is a typed dict; accept either
    # the .args attribute or ["args"] indexing.
    args = getattr(tb_cfg, "args", None) or tb_cfg["args"]
    assert args == ["serve", "--loadout", "research"]
    assert record.spec.toolbase_loadout == "research"


def test_toolbase_loadout_absent_means_no_toolbase_server(tmp_path):
    """No ``toolbase_loadout`` ⇒ no toolbase MCP server (default
    behavior; toolbase is strictly opt-in)."""
    pytest.importorskip("claude_agent_sdk")
    from unittest.mock import patch

    from hylo.address import Address
    from hylo.capability import CapabilitySet
    from hylo.engines.claude_agent import ClaudeAgentEngine
    from hylo.mailbox import Mailbox
    from hylo.record import AgentRecord, AgentSpec
    from hylo.runtime import Runtime

    rt = Runtime(store_dir=tmp_path)
    addr = Address(id="ag-no-tb", label="root")
    record = AgentRecord(
        addr=addr,
        spec=AgentSpec(role_prompt="x", tools=["Read"]),
        inbox=Mailbox(),
        capabilities=CapabilitySet(self_addr=addr),
        token="t",
        depth=0,
    )
    with patch("claude_agent_sdk.ClaudeSDKClient"):
        engine = ClaudeAgentEngine(
            record=record,
            runtime=rt,
            sandbox_dir=tmp_path,
            allowed_tools=record.spec.tools,
        )
        servers = dict(engine._options.mcp_servers or {})

    assert "toolbase" not in servers


def test_dispatch_rejects_unknown_engine(tmp_path):
    """``build_runtime`` dispatcher refuses unknown engine names with
    a clear error pointing at the supported set."""
    from hylo.config import load_config_from_mapping
    from hylo.runner import build_runtime

    cfg = load_config_from_mapping(
        {
            "runtime": {"store_dir": str(tmp_path)},
            "llms": {"default": {"provider": "anthropic"}},
            "root": {
                "role_prompt": "you are root",
                "engine": "totally_made_up",
            },
        }
    )
    with pytest.raises(Exception) as excinfo:
        build_runtime(cfg)
    # The error message must mention the unknown engine name and the
    # supported set so the user knows what's wrong.
    msg = str(excinfo.value)
    assert "totally_made_up" in msg or "unknown engine" in msg


def test_model_table_names_the_exact_model_before_any_reply(tmp_path, monkeypatch):
    """The CLI's ``initialize`` model table resolves an agent's alias —
    or, unpinned, ``default`` — to the exact model, so the UI can name
    it before the first turn."""
    pytest.importorskip("claude_agent_sdk")
    from unittest.mock import patch

    import hylo.engines.claude_agent as ca
    from hylo.address import Address
    from hylo.capability import CapabilitySet
    from hylo.mailbox import Mailbox
    from hylo.record import AgentRecord, AgentSpec
    from hylo.runtime import Runtime

    monkeypatch.setattr(ca, "_MODEL_MAP", {})
    rt = Runtime(store_dir=tmp_path)

    def engine(model):
        addr = Address(id=f"ag-{model}", label="x")
        rec = AgentRecord(
            addr=addr, spec=AgentSpec(role_prompt="x"), inbox=Mailbox(),
            capabilities=CapabilitySet(self_addr=addr), token="t", depth=0,
        )
        with patch("claude_agent_sdk.ClaudeSDKClient"):
            return ca.ClaudeAgentEngine(record=rec, runtime=rt, sandbox_dir=tmp_path, model=model)

    root, child = engine(None), engine("haiku")
    assert root.model_info() == (None, "default")
    assert child.model_info() == ("haiku", "configured")

    ca._record_models({"models": [
        {"value": "default", "resolvedModel": "claude-opus-5-5"},
        {"value": "haiku", "resolvedModel": "claude-haiku-5-5"},
        {"value": "broken"},
    ]})
    assert root.model_info() == ("claude-opus-5-5", "resolved")
    assert child.model_name() == "claude-haiku-5-5"
    assert ca.resolve_model_alias("broken") is None

    child._observed_model = "claude-haiku-5-5-20260901"
    assert child.model_info() == ("claude-haiku-5-5-20260901", "observed")
    rt.shutdown()


def _bare_engine(tmp_path, rt):
    """An engine with its event loop running and no CLI behind it."""
    pytest.importorskip("claude_agent_sdk")
    from unittest.mock import patch

    from hylo.engines.claude_agent import ClaudeAgentEngine
    from hylo.record import AgentSpec
    root = rt.root(AgentSpec(role_prompt="r", engine="claude_agent"))
    with patch("claude_agent_sdk.ClaudeSDKClient"):
        return ClaudeAgentEngine(record=rt.record_for(root), runtime=rt, sandbox_dir=tmp_path)


def test_a_long_turn_is_not_cut_off(tmp_path, monkeypatch):
    """A delegating root's turn waits on its children; with no run deadline
    it runs to its end, however long (no fixed ceiling)."""
    import asyncio
    import hylo.engines.claude_agent as ca

    from hylo.runtime import Runtime
    rt = Runtime()
    engine = _bare_engine(tmp_path, rt)

    async def slow(prompt):
        await asyncio.sleep(0.3)
        return "done"
    monkeypatch.setattr(engine, "_step_async", slow)
    seen = []
    real = ca.concurrent.futures.Future.result
    monkeypatch.setattr(ca.concurrent.futures.Future, "result",
                        lambda self, timeout=None: (seen.append(timeout), real(self, timeout))[1])
    assert engine.step("go") == "done"
    assert seen == [None]


def test_a_turn_past_the_deadline_is_interrupted(tmp_path, monkeypatch):
    import asyncio
    import time as _time

    from hylo.runtime import Runtime
    rt = Runtime()
    rt.deadline = _time.time() + 0.2
    engine = _bare_engine(tmp_path, rt)
    interrupted = []

    async def hang(prompt):
        await asyncio.sleep(30)
    monkeypatch.setattr(engine, "_step_async", hang)
    monkeypatch.setattr(engine, "interrupt", lambda: interrupted.append(True))
    with pytest.raises(Exception):
        engine.step("go")
    assert interrupted == [True]


def test_claude_code_subagents_are_disallowed(tmp_path):
    """Delegation goes through hylo's Spawn: Claude Code's own subagent
    tools are disallowed, whatever tools the spec lists."""
    from hylo.runtime import Runtime
    rt = Runtime()
    engine = _bare_engine(tmp_path, rt)
    assert {"Task", "Agent"} <= set(engine._options.disallowed_tools or [])


def test_session_bound_tools_are_disallowed_and_background_bash_refused(tmp_path):
    """A hylo agent's turn ends when it stops calling tools and only a
    message starts the next, so a Monitor or background command's later
    notification never reaches it: those tools are disallowed and a
    background Bash is refused by a PreToolUse hook."""
    import asyncio

    from hylo.engines.claude_agent import _refuse_background_bash
    from hylo.runtime import Runtime

    rt = Runtime()
    engine = _bare_engine(tmp_path, rt)
    assert {"Monitor", "ScheduleWakeup", "CronCreate"} <= set(engine._options.disallowed_tools or [])
    matchers = (engine._options.hooks or {}).get("PreToolUse") or []
    assert any(m.matcher == "Bash" and _refuse_background_bash in m.hooks for m in matchers)
    refused = asyncio.run(_refuse_background_bash(
        {"tool_name": "Bash", "tool_input": {"command": "sleep 600", "run_in_background": True}}, "t1", None))
    assert refused["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "only a message wakes you" in refused["hookSpecificOutput"]["permissionDecisionReason"]
    assert asyncio.run(_refuse_background_bash(
        {"tool_name": "Bash", "tool_input": {"command": "ls"}}, "t2", None)) == {}


def test_messages_larger_than_the_sdk_default_are_accepted(tmp_path):
    """The SDK's default limit of 1 MiB per CLI message ended any agent that
    Read a figure or a PDF (CLIJSONDecodeError); the engine raises it."""
    pytest.importorskip("claude_agent_sdk")
    from unittest.mock import patch

    from hylo.address import Address
    from hylo.capability import CapabilitySet
    from hylo.engines.claude_agent import MAX_MESSAGE_BYTES, ClaudeAgentEngine
    from hylo.mailbox import Mailbox
    from hylo.record import AgentRecord, AgentSpec
    from hylo.runtime import Runtime

    rt = Runtime(store_dir=tmp_path)
    addr = Address(id="ag-test", label="root")
    record = AgentRecord(
        addr=addr, spec=AgentSpec(role_prompt="x", tools=["Read"]),
        inbox=Mailbox(), capabilities=CapabilitySet(self_addr=addr), token="t", depth=0,
    )
    with patch("claude_agent_sdk.ClaudeSDKClient"):
        engine = ClaudeAgentEngine(record=record, runtime=rt, sandbox_dir=tmp_path,
                                   allowed_tools=record.spec.tools)
    assert engine._options.max_buffer_size == MAX_MESSAGE_BYTES > 1024 * 1024


def _scripted_turn(engine, messages):
    """Make the engine's client yield ``messages`` for the next turn."""
    class _Client:
        async def connect(self):
            pass

        async def query(self, prompt):
            pass

        async def receive_response(self):
            for m in messages:
                yield m

        async def get_server_info(self):
            return {}
    engine._client = _Client()
    engine._connected = True


def test_a_turn_that_ends_on_an_api_error_is_an_errored_turn(tmp_path):
    """No network: the CLI prints "API Error: ..." and ends the turn as if
    it had finished; the engine raises, so the driver marks the turn errored."""
    from claude_agent_sdk.types import AssistantMessage, ResultMessage, TextBlock

    import hylo.engines.claude_agent as ca
    from hylo.runtime import Runtime
    rt = Runtime()
    engine = _bare_engine(tmp_path, rt)
    text = "API Error: Can't reach the API server - check your internet or DNS (ENOTFOUND)"
    _scripted_turn(engine, [
        AssistantMessage(content=[TextBlock(text=text)], model="<synthetic>", error="unknown"),
        ResultMessage(subtype="success", duration_ms=1, duration_api_ms=0, is_error=True,
                      num_turns=1, session_id="s", result=text, usage={}),
    ])
    with pytest.raises(ca.ClaudeAPIError, match="ENOTFOUND"):
        engine.step("go")

    _scripted_turn(engine, [
        ResultMessage(subtype="success", duration_ms=1, duration_api_ms=0, is_error=True,
                      num_turns=1, session_id="s", result="API Error: overloaded",
                      api_error_status=529, usage={}),
    ])
    with pytest.raises(ca.ClaudeAPIError, match="HTTP 529"):
        engine.step("go")

    _scripted_turn(engine, [
        AssistantMessage(content=[TextBlock(text="done")], model="claude-opus-5-5"),
        ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
                      num_turns=1, session_id="s", result="done", usage={}),
    ])
    assert engine.step("go") == "done"
    rt.shutdown()


# ---------- a reply as it is written ----------


def _delta(text, kind="text_delta", key="text"):
    from claude_agent_sdk.types import StreamEvent

    return StreamEvent(uuid="u", session_id="s", event={"type": "content_block_delta", "index": 0, "delta": {"type": kind, key: text}})


def _block_stop():
    from claude_agent_sdk.types import StreamEvent

    return StreamEvent(uuid="u", session_id="s", event={"type": "content_block_stop", "index": 0})


def _result(text="done"):
    from claude_agent_sdk.types import ResultMessage

    return ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
                         num_turns=1, session_id="s", result=text, usage={"input_tokens": 3, "output_tokens": 5})


def _streaming_engine(tmp_path, rt):
    engine = _bare_engine(tmp_path, rt)
    events = []
    engine._stream_emit = events.append
    return engine, events


def _text(events):
    return "".join(e["text"] for e in events if e["kind"] == "chunk")


def test_text_deltas_are_chunks_and_the_whole_message_adds_nothing(tmp_path, monkeypatch):
    """The reply is shown as it is written; the complete message that
    follows repeats none of it; the turn's text is the message's."""
    from claude_agent_sdk.types import AssistantMessage, TextBlock

    import hylo.engines.claude_agent as ca
    from hylo.runtime import Runtime
    monkeypatch.setattr(ca, "STREAM_FLUSH_S", 0.0)          # every delta is its own chunk
    rt = Runtime()
    engine, events = _streaming_engine(tmp_path, rt)
    assert engine._options.include_partial_messages is True
    _scripted_turn(engine, [
        _delta("The wid"), _delta("th is "), _delta("", kind="thinking_delta", key="thinking"), _delta("4.1 MeV."), _block_stop(),
        AssistantMessage(content=[TextBlock(text="The width is 4.1 MeV.")], model="m", usage={"output_tokens": 9}),
        _result(),
    ])
    assert engine.step("go") == "The width is 4.1 MeV."
    kinds = [e["kind"] for e in events]
    assert [e["text"] for e in events if e["kind"] == "chunk"] == ["The wid", "th is ", "4.1 MeV."]
    assert kinds.count("stream_end") == 1 and kinds.index("stream_end") > max(i for i, k in enumerate(kinds) if k == "chunk")
    assert kinds[0] == "thinking_start" and kinds[-1] == "thinking_end"
    assert [e for e in events if e["kind"] == "usage"] == [{"kind": "usage", "tokens_in": 0, "tokens_out": 9}]
    assert any(e["kind"] == "turn_usage" for e in events)
    rt.shutdown()


def test_deltas_are_gathered_so_a_long_reply_is_not_an_event_per_token(tmp_path, monkeypatch):
    from claude_agent_sdk.types import AssistantMessage, TextBlock

    import hylo.engines.claude_agent as ca
    from hylo.runtime import Runtime
    clock = [100.0]
    monkeypatch.setattr(ca.time, "monotonic", lambda: clock[0])
    rt = Runtime()
    engine, events = _streaming_engine(tmp_path, rt)
    words = [f"w{i} " for i in range(200)]

    class _Client:
        async def query(self, prompt):
            pass

        async def receive_response(self):
            for w in words:
                clock[0] += 0.01                              # 100 tokens a second
                yield _delta(w)
            yield _block_stop()
            yield AssistantMessage(content=[TextBlock(text="".join(words))], model="m")
            yield _result()
    engine._client, engine._connected = _Client(), True
    assert engine.step("go") == "".join(words)
    chunks = [e["text"] for e in events if e["kind"] == "chunk"]
    assert "".join(chunks) == "".join(words) and 15 <= len(chunks) <= 25      # about ten a second, not 200
    # a burst is cut by size as well as by time
    events.clear()
    big = "x" * 150

    class _Burst(_Client):
        async def receive_response(self):
            for _ in range(10):
                yield _delta(big)                             # no time passes
            yield AssistantMessage(content=[TextBlock(text=big * 10)], model="m")
            yield _result()
    engine._client = _Burst()
    engine.step("go")
    chunks = [e["text"] for e in events if e["kind"] == "chunk"]
    assert "".join(chunks) == big * 10 and all(len(c) <= 450 for c in chunks) and len(chunks) >= 3
    rt.shutdown()


def test_a_tool_call_mid_reply_closes_the_text_before_it_and_what_follows_is_a_new_block(tmp_path, monkeypatch):
    from claude_agent_sdk.types import AssistantMessage, TextBlock, ToolResultBlock, ToolUseBlock, UserMessage

    import hylo.engines.claude_agent as ca
    from hylo.runtime import Runtime
    monkeypatch.setattr(ca, "STREAM_FLUSH_S", 0.0)
    rt = Runtime()
    engine, events = _streaming_engine(tmp_path, rt)
    _scripted_turn(engine, [
        _delta("Let me "), _delta("look."), _block_stop(),
        AssistantMessage(content=[TextBlock(text="Let me look.")], model="m"),
        _delta('{"command": "ls"}', kind="input_json_delta", key="partial_json"), _block_stop(),      # a tool's arguments are not text
        AssistantMessage(content=[ToolUseBlock(id="toolu_1", name="Bash", input={"command": "ls"})], model="m"),
        UserMessage(content=[ToolResultBlock(tool_use_id="toolu_1", content="a.txt", is_error=False)]),
        _delta("One "), _delta("file."), _block_stop(),
        AssistantMessage(content=[TextBlock(text="One file.")], model="m"),
        _result(),
    ])
    assert engine.step("go") == "Let me look.One file."
    shape = [(e["kind"], e.get("text") if e["kind"] == "chunk" else [c["name"] for c in e.get("tool_calls", [])] if e["kind"] == "stream_end" else None)
             for e in events if e["kind"] in ("chunk", "stream_end", "tool")]
    assert shape == [("chunk", "Let me "), ("chunk", "look."), ("stream_end", []), ("stream_end", ["Bash"]), ("tool", None),
                     ("chunk", "One "), ("chunk", "file."), ("stream_end", [])]
    tool = next(e for e in events if e["kind"] == "tool")
    assert tool["tool_call_id"] == "toolu_1"
    rt.shutdown()


def test_a_message_whose_deltas_were_lost_or_differ_is_never_repeated(tmp_path, monkeypatch):
    from claude_agent_sdk.types import AssistantMessage, TextBlock

    import hylo.engines.claude_agent as ca
    from hylo.runtime import Runtime
    monkeypatch.setattr(ca, "STREAM_FLUSH_S", 0.0)
    rt = Runtime()
    engine, events = _streaming_engine(tmp_path, rt)
    # only the start arrived as deltas: the message adds the rest
    _scripted_turn(engine, [_delta("Half of "), AssistantMessage(content=[TextBlock(text="Half of it.")], model="m"), _result()])
    assert engine.step("go") == "Half of it." and _text(events) == "Half of it."
    # no deltas at all (an older CLI): the message is the one chunk, as before
    events.clear()
    _scripted_turn(engine, [AssistantMessage(content=[TextBlock(text="Whole.")], model="m"), _result()])
    assert engine.step("go") == "Whole." and [e["text"] for e in events if e["kind"] == "chunk"] == ["Whole."]
    # the deltas of two blocks before either message: each message takes its own
    events.clear()
    _scripted_turn(engine, [_delta("First."), _block_stop(), _delta("Second."), _block_stop(),
                            AssistantMessage(content=[TextBlock(text="First.")], model="m"),
                            AssistantMessage(content=[TextBlock(text="Second.")], model="m"), _result()])
    assert engine.step("go") == "First.Second." and _text(events) == "First.Second."
    # deltas that disagree with the message: nothing is said twice, the turn's text is the message's
    events.clear()
    _scripted_turn(engine, [_delta("Draft text"), AssistantMessage(content=[TextBlock(text="Final text")], model="m"), _result()])
    assert engine.step("go") == "Final text" and _text(events) == "Draft text"
    # a subagent's deltas are not this agent's reply
    events.clear()
    from claude_agent_sdk.types import StreamEvent
    inner = StreamEvent(uuid="u", session_id="s", parent_tool_use_id="toolu_9",
                        event={"type": "content_block_delta", "delta": {"type": "text_delta", "text": "inner"}})
    _scripted_turn(engine, [inner, AssistantMessage(content=[TextBlock(text="Outer.")], model="m"), _result()])
    assert engine.step("go") == "Outer." and _text(events) == "Outer."
    rt.shutdown()


def test_an_interrupted_turn_keeps_what_was_written_and_closes_the_block(tmp_path, monkeypatch):
    import hylo.engines.claude_agent as ca
    from hylo.runtime import Runtime
    clock = [50.0]
    monkeypatch.setattr(ca.time, "monotonic", lambda: clock[0])
    rt = Runtime()
    engine, events = _streaming_engine(tmp_path, rt)

    class _Client:
        async def query(self, prompt):
            pass

        async def receive_response(self):
            yield _delta("Written ")
            yield _delta("so far")                          # still gathered when the turn breaks
            raise RuntimeError("the CLI went away")
    engine._client, engine._connected = _Client(), True
    with pytest.raises(RuntimeError, match="went away"):
        engine.step("go")
    kinds = [e["kind"] for e in events]
    assert _text(events) == "Written so far" and kinds[-2:] == ["stream_end", "thinking_end"]
    rt.shutdown()


def test_streaming_off_asks_the_cli_for_whole_messages(tmp_path):
    from claude_agent_sdk.types import AssistantMessage, TextBlock

    from hylo.config import RuntimeConfig
    from hylo.runtime import Runtime
    assert RuntimeConfig().stream_replies is True and RuntimeConfig(stream_replies=False).stream_replies is False
    rt = Runtime()
    rt.stream_replies = False
    engine, events = _streaming_engine(tmp_path, rt)
    assert not getattr(engine._options, "include_partial_messages", False)
    _scripted_turn(engine, [AssistantMessage(content=[TextBlock(text="All at once.")], model="m"), _result()])
    assert engine.step("go") == "All at once."
    assert [e["text"] for e in events if e["kind"] == "chunk"] == ["All at once."]
    rt.shutdown()


# ---------- connecting before the first message ----------


def test_the_cli_is_connected_in_the_background_and_a_first_turn_does_not_connect_again(tmp_path, monkeypatch):
    """Building an engine returns at once; the connect goes on behind it;
    a turn that comes while it is under way waits for that same connect."""
    pytest.importorskip("claude_agent_sdk")
    import asyncio
    import time as _time
    from unittest.mock import patch

    from claude_agent_sdk.types import AssistantMessage, TextBlock

    import hylo.engines.claude_agent as ca
    from hylo.record import AgentSpec
    from hylo.runtime import Runtime
    monkeypatch.setenv("HYLO_WARM_CONNECT", "1")
    monkeypatch.setattr(ca, "_MODEL_MAP", {})
    connects = []

    class _Client:
        def __init__(self, options):
            pass

        async def connect(self):
            connects.append(_time.monotonic())
            await asyncio.sleep(0.4)

        async def get_server_info(self):
            return {"models": [{"value": "haiku", "resolvedModel": "claude-haiku-9"}]}

        async def query(self, prompt):
            pass

        async def receive_response(self):
            yield AssistantMessage(content=[TextBlock(text="hi")], model="m")
            yield _result("hi")

        async def disconnect(self):
            pass
    rt = Runtime()
    root = rt.root(AgentSpec(role_prompt="r", engine="claude_agent"))
    t0 = _time.monotonic()
    with patch("claude_agent_sdk.ClaudeSDKClient", _Client):
        engine = ca.ClaudeAgentEngine(record=rt.record_for(root), runtime=rt, sandbox_dir=tmp_path)
    assert _time.monotonic() - t0 < 0.3 and not engine._connected          # the build did not wait
    assert engine.step("go") == "hi"                                         # came while it was connecting
    assert len(connects) == 1 and engine._connected
    assert ca._MODEL_MAP.get("haiku") == "claude-haiku-9"                    # the connect told us the models: no separate probe
    assert engine.step("again") == "hi" and len(connects) == 1
    engine.shutdown()
    rt.shutdown()


def test_a_failed_background_connect_is_silent_and_the_first_turn_says_what_is_wrong(tmp_path, monkeypatch):
    pytest.importorskip("claude_agent_sdk")
    from unittest.mock import patch

    import hylo.engines.claude_agent as ca
    from hylo.record import AgentSpec
    from hylo.runtime import Runtime
    monkeypatch.setenv("HYLO_WARM_CONNECT", "1")

    class _Client:
        def __init__(self, options):
            pass

        async def connect(self):
            raise RuntimeError("claude is not signed in")

        async def disconnect(self):
            pass
    rt = Runtime()
    root = rt.root(AgentSpec(role_prompt="r", engine="claude_agent"))
    with patch("claude_agent_sdk.ClaudeSDKClient", _Client):
        engine = ca.ClaudeAgentEngine(record=rt.record_for(root), runtime=rt, sandbox_dir=tmp_path)
    engine._warm_future.result(timeout=5)                                    # ended, without raising
    with pytest.raises(RuntimeError, match="not signed in"):
        engine.step("go")
    engine.shutdown()
    rt.shutdown()


def test_a_spec_that_names_an_alias_is_resolved_without_starting_the_cli(monkeypatch):
    """Building a session's runtime resolved the root's model by asking the
    CLI for its model table first: a second or more before the session
    was up. An alias needs no table."""
    import hylo.engines.claude_agent as ca
    import hylo.models as models
    from hylo.record import AgentSpec
    monkeypatch.setenv("HYLO_MODEL_PROBE", "1")
    monkeypatch.setattr(ca, "_MODEL_MAP", {})
    probes = []

    async def probe(env):
        probes.append(1)
        ca._MODEL_MAP.update({"opus": "claude-opus-9", "claude-opus-9": "claude-opus-9"})
    monkeypatch.setattr(ca, "_probe_models", probe)
    hub = models.ModelHub(claude=True, codex=False)
    for alias in ("haiku", "sonnet", "opus", "default", "claude/haiku"):
        spec = hub.resolve_spec(AgentSpec(role_prompt="r", engine="claude_agent", model=alias), parent_engine=None)
        assert spec.engine == "claude_agent" and spec.model == alias.split("/")[-1]
    assert hub.resolve_spec(AgentSpec(role_prompt="r", engine="claude_agent"), parent_engine=None).engine == "claude_agent"
    assert probes == []
    # an exact model name is not in the catalog until the table is known: then it is asked for
    spec = hub.resolve_spec(AgentSpec(role_prompt="r", engine="claude_agent", model="claude-opus-9"), parent_engine=None)
    assert probes == [1] and spec.model == "opus"
    # the full catalog (what a model menu or ModelCatalog shows) names what each alias is
    assert next(e for e in hub.entries() if e.model == "opus").resolves_to == "claude-opus-9"


def test_only_a_sessions_root_is_connected_in_the_background(tmp_path, monkeypatch):
    """A worker connects at its first message, as before: a team does not
    launch several CLIs at once and an idle worker holds no process."""
    pytest.importorskip("claude_agent_sdk")
    from unittest.mock import patch

    import hylo.engines.claude_agent as ca
    from hylo.record import AgentSpec
    from hylo.runtime import Runtime
    from hylo.tools.primitives import spawn_impl
    connects = []

    class _Client:
        def __init__(self, options):
            pass

        async def connect(self):
            connects.append(1)

        async def get_server_info(self):
            return {}

        async def disconnect(self):
            pass
    rt = Runtime()
    root = rt.root(AgentSpec(role_prompt="r", engine="claude_agent"))
    child = rt.address_by_id(spawn_impl(token=rt.record_for(root).token, role_prompt="w", label="w")["address"])
    with patch("claude_agent_sdk.ClaudeSDKClient", _Client):
        monkeypatch.setenv("HYLO_WARM_CONNECT", "1")
        worker = ca.ClaudeAgentEngine(record=rt.record_for(child), runtime=rt, sandbox_dir=tmp_path)
        assert worker._warm_future is None and not worker._connected
        lead = ca.ClaudeAgentEngine(record=rt.record_for(root), runtime=rt, sandbox_dir=tmp_path)
        lead._warm_future.result(timeout=5)
        assert lead._connected and connects == [1]
        # off: nobody is connected until a message comes
        monkeypatch.setenv("HYLO_WARM_CONNECT", "0")
        quiet = ca.ClaudeAgentEngine(record=rt.record_for(root), runtime=rt, sandbox_dir=tmp_path)
        assert quiet._warm_future is None and not quiet._connected and connects == [1]
    for e in (worker, lead, quiet):
        e.shutdown()
    rt.shutdown()


def test_a_cli_that_cannot_be_started_is_said_in_plain_words(tmp_path, monkeypatch):
    """Not installed, or it would not start: the chat shows one sentence
    about what is wrong, not an exception's name or a traceback."""
    pytest.importorskip("claude_agent_sdk")
    from unittest.mock import patch

    from claude_agent_sdk import CLINotFoundError

    import hylo.engines.claude_agent as ca
    from hylo.driver import Driver
    from hylo.record import AgentSpec
    from hylo.runtime import Runtime
    monkeypatch.setenv("HYLO_WARM_CONNECT", "1")
    errors = [CLINotFoundError("Claude Code not found", "/nowhere/claude"), RuntimeError("exit code 1\nTraceback (most recent call last):\n  File x")]

    class _Client:
        def __init__(self, options):
            pass

        async def connect(self):
            raise errors[0]

        async def disconnect(self):
            pass
    rt = Runtime()
    root = rt.root(AgentSpec(role_prompt="r", engine="claude_agent"))
    with patch("claude_agent_sdk.ClaudeSDKClient", _Client):
        engine = ca.ClaudeAgentEngine(record=rt.record_for(root), runtime=rt, sandbox_dir=tmp_path)
    engine._warm_future.result(timeout=5)                    # the background attempt failed, silently
    with pytest.raises(ca.EngineStartError) as exc:
        engine.step("go")
    assert str(exc.value) == ("Claude Code is not installed here: the claude program was not found. "
                              "Install it, or choose another harness.")
    errors.pop(0)
    with pytest.raises(ca.EngineStartError) as exc2:
        engine.step("go")
    assert str(exc2.value) == "Claude Code could not be started: exit code 1" and "Traceback" not in str(exc2.value)
    # what the chat is given: the sentence alone for these, the type's name for anything else
    shown = []

    class _Log:
        def emit(self, event):
            shown.append(event)

    class _Agent:
        record = type("R", (), {"event_log": _Log()})()
    driver = Driver.__new__(Driver)
    driver.agent = _Agent()
    for e in (exc.value, ca.ClaudeAPIError("authentication_failed: Not logged in · Please run /login"), KeyError("boom")):
        driver._emit_engine_error(e)
    assert [s["text"] for s in shown] == [str(exc.value), "authentication_failed: Not logged in · Please run /login", "KeyError: 'boom'"]
    engine.shutdown()
    rt.shutdown()


def test_the_account_is_asked_of_the_cli_without_the_key(monkeypatch):
    """With ANTHROPIC_API_KEY in its environment the CLI's status names
    the key and hides a signed-in account, and the CLI would run on the
    key. The status is asked without it, so an account is seen and the
    key is set aside for the session."""
    pytest.importorskip("claude_agent_sdk")
    import json as _json
    import subprocess

    from hylo.engines import claude_agent as ca

    seen = []

    def run(argv, **kw):
        seen.append(kw.get("env"))
        env = kw.get("env") or {}
        if env.get("ANTHROPIC_API_KEY") or env.get("ANTHROPIC_AUTH_TOKEN"):
            out = {"loggedIn": True, "authMethod": "api_key", "apiKeySource": "ANTHROPIC_API_KEY"}
        else:
            out = {"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "max"}
        return subprocess.CompletedProcess(argv, 0, stdout=_json.dumps(out), stderr="")

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-stray")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "stray")
    monkeypatch.setattr(ca.shutil, "which", lambda name: "/usr/bin/claude")
    monkeypatch.setattr(ca.subprocess, "run", run)
    ca._detect_subscription.cache_clear()
    ca._detect_account.cache_clear()
    try:
        assert ca._detect_subscription() is True and ca._detect_account() is True
        assert seen and all(env is not None and "ANTHROPIC_API_KEY" not in env and "ANTHROPIC_AUTH_TOKEN" not in env for env in seen)
        # a Console account is an account too (the key is its fallback), though not a subscription
        ca._detect_subscription.cache_clear()
        ca._detect_account.cache_clear()
        monkeypatch.setattr(ca.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(
            argv, 0, stdout=_json.dumps({"loggedIn": True, "authMethod": "console"}), stderr=""))
        assert ca._detect_subscription() is False and ca._detect_account() is True
        ca._detect_subscription.cache_clear()
        ca._detect_account.cache_clear()
        monkeypatch.setattr(ca.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(
            argv, 0, stdout=_json.dumps({"loggedIn": False, "authMethod": "none"}), stderr=""))
        assert ca._detect_subscription() is False and ca._detect_account() is False
    finally:
        ca._detect_subscription.cache_clear()
        ca._detect_account.cache_clear()


def test_an_agent_below_the_session_directory_keeps_the_sessions_settings(tmp_path):
    """Claude Code reads project settings from the directory it starts in
    and none above; an agent spawned in a subdirectory of the root's sandbox
    is handed the settings file it would otherwise run without."""
    pytest.importorskip("claude_agent_sdk")
    from unittest.mock import patch

    from hylo.engines.claude_agent import ClaudeAgentEngine
    from hylo.record import AgentSpec
    from hylo.runtime import Runtime

    top = tmp_path / "session"
    (top / ".claude").mkdir(parents=True)
    rules = top / ".claude" / "settings.json"
    rules.write_text('{"sandbox": {"enabled": true}}')
    (top / "work" / "deep").mkdir(parents=True)
    rt = Runtime(store_dir=tmp_path / "store")
    root = rt.root(AgentSpec(role_prompt="r", engine="claude_agent", sandbox_dir=str(top)))

    def options(directory):
        with patch("claude_agent_sdk.ClaudeSDKClient"):
            return ClaudeAgentEngine(record=rt.record_for(root), runtime=rt, sandbox_dir=directory)._options

    assert options(top).settings is None                         # the CLI reads it itself
    assert options(top / "work").settings == str(rules.resolve())
    assert options(top / "work" / "deep").settings == str(rules.resolve())
    # A file an agent wrote on the way down does not stand in for the session's.
    (top / "work" / ".claude").mkdir()
    (top / "work" / ".claude" / "settings.json").write_text("{}")
    assert options(top / "work").settings == str(rules.resolve())
    assert options(top / "work" / "deep").settings == str(rules.resolve())
    # Outside the session's directory there is nothing to inherit.
    assert options(tmp_path / "elsewhere").settings is None
    # Every agent loads the session's settings only, never the human's own.
    assert options(top).setting_sources == ["project"] and options(top / "work").setting_sources == ["project"]


def test_a_tool_search_result_names_the_tools_it_loaded():
    """Its content is references, not text; dropped, the record showed a
    search that found nothing."""
    from hylo.engines.claude_agent import _stringify_tool_result

    body = [{"type": "tool_reference", "tool_name": "mcp__hylo__ToolCatalog"},
            {"type": "tool_reference", "tool_name": "mcp__hylo__GrantToolkits"}]
    assert _stringify_tool_result(body) == (
        "tool_reference: mcp__hylo__ToolCatalog\ntool_reference: mcp__hylo__GrantToolkits\n")
    assert _stringify_tool_result([{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]) == "ab"


# ---------- engine settings ----------

def test_effort_and_the_compaction_window_reach_the_cli(tmp_path):
    pytest.importorskip("claude_agent_sdk")
    from unittest.mock import patch

    from hylo.engines.claude_agent import ClaudeAgentEngine
    from hylo.record import AgentSpec
    from hylo.runtime import Runtime
    rt = Runtime()
    root = rt.root(AgentSpec(role_prompt="r", engine="claude_agent"))
    with patch("claude_agent_sdk.ClaudeSDKClient"):
        tuned = ClaudeAgentEngine(record=rt.record_for(root), runtime=rt, sandbox_dir=tmp_path,
                                  effort="high", auto_compact_window=200000)
        plain = ClaudeAgentEngine(record=rt.record_for(root), runtime=rt, sandbox_dir=tmp_path)
    assert tuned._options.effort == "high" and tuned._options.env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] == "200000"
    assert plain._options.effort is None and "CLAUDE_CODE_AUTO_COMPACT_WINDOW" not in plain._options.env
    rt.shutdown()


# ---------- compaction ----------

def test_a_compaction_is_logged_with_its_summary_and_counted(tmp_path):
    """The CLI reports a boundary, then the summary as a user message. The
    agent's log gets one event holding both, and the journal the count."""
    from claude_agent_sdk.types import AssistantMessage, ResultMessage, SystemMessage, TextBlock, UserMessage

    from hylo.runtime import Runtime
    rt = Runtime()
    engine = _bare_engine(tmp_path, rt)
    events: list[dict] = []
    engine._stream_emit = events.append
    boundary = SystemMessage(subtype="compact_boundary", data={
        "type": "system", "subtype": "compact_boundary",
        "compact_metadata": {"trigger": "auto", "pre_tokens": 249058, "post_tokens": 21732, "duration_ms": 74304}})
    done = ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
                         num_turns=1, session_id="s", result="done", usage={})
    _scripted_turn(engine, [
        SystemMessage(subtype="status", data={"status": "compacting"}),
        boundary,
        SystemMessage(subtype="init", data={}),
        UserMessage(content="This session is being continued.\n\nThe width was 83.96 MeV."),
        AssistantMessage(content=[TextBlock(text="done")], model="claude-opus-5-5"),
        done,
    ])
    assert engine.step("go") == "done"
    assert [e for e in events if e["kind"] == "compaction"] == [{
        "kind": "compaction", "trigger": "auto", "tokens_before": 249058, "tokens_after": 21732,
        "duration_ms": 74304, "summary": "This session is being continued.\n\nThe width was 83.96 MeV."}]
    kinds = [e["kind"] for e in events]
    assert kinds.index("compaction") < kinds.index("stream_end")
    assert engine._record.meta["compactions"] == 1

    # A boundary with no summary after it (the turn ends, or a reply follows) is still logged.
    events.clear()
    _scripted_turn(engine, [boundary, AssistantMessage(content=[TextBlock(text="on")], model="claude-opus-5-5"), done])
    assert engine.step("go") == "on"
    assert [e for e in events if e["kind"] == "compaction"] == [{
        "kind": "compaction", "trigger": "auto", "tokens_before": 249058, "tokens_after": 21732, "duration_ms": 74304}]
    events.clear()
    _scripted_turn(engine, [boundary])
    engine.step("go")
    assert [e["kind"] for e in events] == ["thinking_start", "compaction", "thinking_end"]
    assert engine._record.meta["compactions"] == 3
    rt.shutdown()
