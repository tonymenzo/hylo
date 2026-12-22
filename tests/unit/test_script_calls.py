"""With runtime.script_tool_calls, a script an agent runs calls the agent's toolkit tools through the
runtime's endpoint: its own token, the toolkit tools only, counted, and marked in the trace."""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import pytest

from hylo.record import AgentSpec
from hylo.mcp_http import mcp_http_for
from hylo.runtime import Runtime
from hylo.script_calls import CALL_FILE_ENV, ScriptCalls, client_dir, origin_of
from tests.unit.test_toolbase import _fake_tool

needs_client = pytest.mark.skipif(client_dir() is None, reason="toolbase has no script client (before 0.20)")


def _rpc(url, token, method, params):
    req = urllib.request.Request(
        url, data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                 "Authorization": f"Bearer {token}"})
    return json.loads(urllib.request.urlopen(req, timeout=10).read())["result"]


class _Mount:
    def __init__(self, *tools):
        self.tools = list(tools)


def _setup(tmp_path, monkeypatch, *, max_calls=500, at_once=4, tools=None):
    monkeypatch.setattr("hylo.script_calls.client_dir", lambda: str(tmp_path / "client"))
    rt = Runtime(store_dir=tmp_path / "store")
    rt.script_calls = ScriptCalls(rt, max_calls=max_calls, at_once=at_once)
    root = rt.record_for(rt.root(AgentSpec(role_prompt="r")))
    mount = _Mount(*(tools or [_fake_tool("calc__add")]))
    env = rt.script_calls.env_for(root, mount)
    where = json.loads(Path(env[CALL_FILE_ENV]).read_text())
    return rt, root, mount, env, where


def test_a_script_has_its_own_token_and_sees_the_toolkit_tools_only(tmp_path, monkeypatch):
    rt, root, mount, env, where = _setup(tmp_path, monkeypatch)
    try:
        assert where["token"] != root.token and where["token"].startswith("s-")
        assert oct(os.stat(env[CALL_FILE_ENV]).st_mode & 0o777) == "0o600"
        assert env["PYTHONPATH"].split(os.pathsep)[0] == str(tmp_path / "client")
        assert not any(word in name for name in env for word in ("KEY", "TOKEN", "SECRET"))
        assert rt.script_calls.env_for(root, mount)[CALL_FILE_ENV] == env[CALL_FILE_ENV]      # the same token again
        assert json.loads(Path(env[CALL_FILE_ENV]).read_text())["token"] == where["token"]
        names = [t["name"] for t in _rpc(where["url"], where["token"], "tools/list", {})["tools"]]
        assert names == ["calc__add"]                                     # none of hylo's own: no Spawn, no grants
        out = _rpc(where["url"], where["token"], "tools/call", {"name": "calc__add", "arguments": {}})
        assert out["content"][0]["text"] == "ran calc__add" and not out["isError"]
        spawn = _rpc(where["url"], where["token"], "tools/call", {"name": "Spawn", "arguments": {}})
        assert spawn["isError"] and "unknown_tool" in spawn["content"][0]["text"]
        # The agent's own token still reaches hylo's tools, as before.
        mcp_http_for(rt).register_mount(root.token, mount)
        assert "Spawn" in [t["name"] for t in _rpc(where["url"], root.token, "tools/list", {})["tools"]]
        # An agent with no toolkit tools gets nothing to call with.
        assert rt.script_calls.env_for(root, None) == {}
    finally:
        mcp_http_for(rt).close()
        rt.shutdown()
    assert not Path(env[CALL_FILE_ENV]).exists()                          # the file goes with the runtime


def test_script_calls_are_counted_and_held_to_a_few_at_once(tmp_path, monkeypatch):
    running, most = [0], [0]
    lock = threading.Lock()

    class Slow:
        def get_name(self): return "calc__slow"
        def get_tool_spec(self):
            from types import SimpleNamespace
            return SimpleNamespace(description="slow", name="slow")
        def get_input_schema(self): return {"type": "object", "properties": {}}
        def execute(self, **kw):
            with lock:
                running[0] += 1
                most[0] = max(most[0], running[0])
            time.sleep(0.15)
            with lock:
                running[0] -= 1
            return "done"

    rt, root, mount, env, where = _setup(tmp_path, monkeypatch, max_calls=5, at_once=2, tools=[Slow()])
    try:
        results = []
        def one():
            results.append(_rpc(where["url"], where["token"], "tools/call", {"name": "calc__slow", "arguments": {}}))
        threads = [threading.Thread(target=one) for _ in range(7)]
        for t in threads: t.start()
        for t in threads: t.join(20)
        done = [r for r in results if not r["isError"]]
        refused = [r for r in results if r["isError"]]
        assert len(done) == 5 and len(refused) == 2 and most[0] <= 2
        assert "script_call_refused" in refused[0]["content"][0]["text"] and "max_script_calls" in refused[0]["content"][0]["text"]
        rt.script_calls.forget(root.token)                                 # the agent ended
        gone = _rpc(where["url"], where["token"], "tools/call", {"name": "calc__slow", "arguments": {}})
        assert gone["isError"] and "unauthorized" in gone["content"][0]["text"]
    finally:
        mcp_http_for(rt).close()
        rt.shutdown()


def test_what_a_script_says_of_itself_is_kept_short_and_its_kind_is_fixed():
    said = {"toolbase/origin": {"kind": "agent", "script": "/w/scan.py", "argv": ["a", "--key", "SECRET_MARKER"], "pid": 7,
                                "cwd": "/w", "x": {"y": "SECRET_MARKER"}}}
    assert origin_of(said) == {"kind": "script", "script": "/w/scan.py", "cwd": "/w", "pid": 7}     # never a command line
    assert origin_of(None) == {"kind": "script"} and origin_of({"toolbase/origin": "nonsense"}) == {"kind": "script"}


def test_the_setting_is_off_unless_asked_for():
    from hylo.config import RuntimeConfig
    from hylo.web.hub import HubError, apply_advanced

    assert RuntimeConfig().script_tool_calls is False
    on = RuntimeConfig.model_validate({"script_tool_calls": True, "max_script_calls": 9})
    assert on.script_tool_calls is True and on.max_script_calls == 9 and on.script_calls_at_once == 4
    # The form's Advanced section turns it on for one session.
    config = {"runtime": {}, "root": {}}
    apply_advanced(config, {"script_tool_calls": True})
    assert config["runtime"]["script_tool_calls"] is True
    with pytest.raises(HubError):
        apply_advanced({"runtime": {}, "root": {}}, {"script_tool_calls": "yes"})


@needs_client
def test_toolbases_client_calls_through_from_a_script_and_the_trace_says_so(tmp_path, monkeypatch):
    """The whole path with the real client, run as a script under a bare interpreter."""
    from toolbase.trace import current_origin

    seen = []

    class Width:
        def get_name(self): return "kit__ComputeWidthTool"
        def get_tool_spec(self):
            from types import SimpleNamespace
            return SimpleNamespace(description="a width", name="ComputeWidth")
        def get_input_schema(self): return {"type": "object", "properties": {"mass": {"type": "number"}}}
        def execute(self, **kw):
            seen.append(current_origin())
            return json.dumps({"status": "ok", "width": 2 * kw["mass"]}) + "\n[toolbase call c-abc]"

    real = client_dir()
    rt, root, mount, env, where = _setup(tmp_path, monkeypatch, tools=[Width()])
    try:
        script = tmp_path / "scan.py"
        script.write_text("from toolbase_client import call\n"
                          "rows = [call('ComputeWidth', mass=m) for m in (1, 2, 3)]\n"
                          "print(sum(r['width'] for r in rows), rows[0].call_id)\n")
        done = subprocess.run([sys.executable, "-S", str(script)], capture_output=True, text=True, timeout=60,
                              env={"PATH": "/usr/bin:/bin", CALL_FILE_ENV: env[CALL_FILE_ENV], "PYTHONPATH": real})
        assert done.stdout.split() == ["12", "c-abc"], done.stderr
        assert len(seen) == 3 and all(o["kind"] == "script" and o["script"] == str(script) for o in seen)
    finally:
        mcp_http_for(rt).close()
        rt.shutdown()


def test_a_skill_about_script_calls_is_served_only_while_they_are_on(tmp_path):
    """A preset names the skill (toolbase.script_call_skills); it is held back until the session has script
    calls on, and the agent's instructions then say how a script calls a tool and name the skill."""
    from hylo.toolbase import parse_toolkits, toolkit_brief
    from tests.unit.test_toolbase_skills import _hub, _write_toolkit

    kit = _write_toolkit(tmp_path / "src")
    hub = _hub(kit, script_call_skills=["hep__start"])
    spec = AgentSpec(role_prompt="c", toolkits=parse_toolkits(["hep"]))
    held = lambda: [f"{k}__{s.slug}" for k, s in hub.skills_for(hub.toolset_of(spec))]  # noqa: E731
    assert "hep__start" not in held() and "hep__mg5" in held()
    off = toolkit_brief(hub, spec, "codex")
    assert "tb call" not in off and "hep__start" not in off
    hub.script_calls_on = True
    assert "hep__start" in held()
    on = toolkit_brief(hub, spec, "codex")
    assert "`tb call <Tool> '<JSON arguments>'`" in on and "from toolbase_client import call" in on
    assert "Read the `hep__start` skill before the first use." in on
    # A preset that names no such skill still tells the agent how.
    plain = _hub(kit)
    plain.script_calls_on = True
    assert "tb call --describe" in toolkit_brief(plain, spec, "codex") and "before the first use" not in toolkit_brief(plain, spec, "codex")


class _Gate:
    """A tool that waits to be released, and records each run."""

    def __init__(self):
        self.started, self.release, self.ran = threading.Event(), threading.Event(), []

    def get_name(self): return "calc__gate"
    def get_tool_spec(self):
        from types import SimpleNamespace
        return SimpleNamespace(description="waits", name="gate")
    def get_input_schema(self): return {"type": "object", "properties": {}}
    def execute(self, **kw):
        self.started.set()
        self.release.wait(10)
        self.ran.append(kw.get("job"))
        return "done"


def test_a_call_waiting_for_a_place_does_not_run_once_its_agent_has_ended(tmp_path, monkeypatch):
    gate = _Gate()
    rt, root, mount, env, where = _setup(tmp_path, monkeypatch, at_once=1, tools=[gate])
    try:
        out = {}
        def one(job):
            out[job] = _rpc(where["url"], where["token"], "tools/call", {"name": "calc__gate", "arguments": {"job": job}})
        first = threading.Thread(target=one, args=(1,)); first.start()
        assert gate.started.wait(5)
        second = threading.Thread(target=one, args=(2,)); second.start()
        caller = rt.script_calls.caller(where["token"])
        for _ in range(200):
            if caller.made == 2:
                break
            time.sleep(0.01)
        assert caller.made == 2                                   # the second is admitted and waiting
        rt.script_calls.forget(root.token)                        # the agent ends
        gate.release.set()
        first.join(10); second.join(10)
        assert gate.ran == [1]                                    # only the call that was already running
        assert not out[1]["isError"]
        assert out[2]["isError"] and "this agent has ended" in out[2]["content"][0]["text"]
    finally:
        mcp_http_for(rt).close()
        rt.shutdown()


def test_the_tool_is_the_mounts_at_the_time_the_call_runs(tmp_path, monkeypatch):
    gate = _Gate()
    rt, root, mount, env, where = _setup(tmp_path, monkeypatch, at_once=1, tools=[gate])
    try:
        out = {}
        def one(job):
            out[job] = _rpc(where["url"], where["token"], "tools/call", {"name": "calc__gate", "arguments": {"job": job}})
        first = threading.Thread(target=one, args=(1,)); first.start()
        assert gate.started.wait(5)
        second = threading.Thread(target=one, args=(2,)); second.start()
        time.sleep(0.2)
        mount.tools = []                                          # the grant is withdrawn while the second waits
        gate.release.set()
        first.join(10); second.join(10)
        assert gate.ran == [1] and out[2]["isError"] and "unknown_tool" in out[2]["content"][0]["text"]
    finally:
        mcp_http_for(rt).close()
        rt.shutdown()


def test_a_resumed_session_goes_on_counting(tmp_path, monkeypatch):
    monkeypatch.setattr("hylo.script_calls.client_dir", lambda: str(tmp_path / "client"))
    mount = _Mount(_fake_tool("calc__add"))
    for resumed in (False, True):
        rt = Runtime(store_dir=tmp_path / "store", session_id="one")
        rt.script_calls = ScriptCalls(rt, max_calls=1)
        record = rt.record_for(rt.resume() if resumed else rt.root(AgentSpec(role_prompt="r")))
        env = rt.script_calls.env_for(record, mount)
        caller = rt.script_calls.caller(json.loads(Path(env[CALL_FILE_ENV]).read_text())["token"])
        if not resumed:
            assert rt.script_calls.begin(caller) is None
            rt.script_calls.end(caller)
        refused = rt.script_calls.begin(caller)                   # one call was the session's whole allowance
        assert refused is not None and "max_script_calls" in refused, resumed
        mcp_http_for(rt).close()
        rt.shutdown()


def test_the_endpoint_file_is_found_from_any_directory(tmp_path, monkeypatch):
    monkeypatch.setattr("hylo.script_calls.client_dir", lambda: str(tmp_path / "client"))
    monkeypatch.chdir(tmp_path)
    rt = Runtime(store_dir=Path("store"))                         # a relative store, as a config may give
    rt.script_calls = ScriptCalls(rt)
    try:
        root = rt.record_for(rt.root(AgentSpec(role_prompt="r")))
        path = rt.script_calls.env_for(root, _Mount(_fake_tool("calc__add")))[CALL_FILE_ENV]
        assert os.path.isabs(path)
        (tmp_path / "elsewhere").mkdir()
        seen = subprocess.run([sys.executable, "-c", "import json,sys;print(sorted(json.load(open(sys.argv[1]))))", path],
                              cwd=tmp_path / "elsewhere", capture_output=True, text=True)
        assert seen.stdout.strip() == "['token', 'url']", seen.stderr
    finally:
        mcp_http_for(rt).close()
        rt.shutdown()


def test_an_agent_whose_shell_hylo_starts_gets_the_same_environment(tmp_path, monkeypatch):
    """Orchestral agents run Bash through hylo: their shell is given what a CLI engine's is."""
    from hylo.tools.filesystem import _shell_env

    rt, root, mount, env, where = _setup(tmp_path, monkeypatch)
    try:
        shell = _shell_env(rt, root)
        assert shell[CALL_FILE_ENV] == env[CALL_FILE_ENV] and shell["PYTHONPATH"] == env["PYTHONPATH"]
        other = rt.record_for(rt._spawn(parent=root.addr, spec=AgentSpec(role_prompt="c")))
        assert CALL_FILE_ENV not in _shell_env(rt, other)            # an agent never registered has none
        rt.script_calls.forget(root.token)
        assert CALL_FILE_ENV not in _shell_env(rt, root)
        rt.script_calls = None
        assert CALL_FILE_ENV not in _shell_env(rt, root)             # and none with the setting off
    finally:
        mcp_http_for(rt).close()
        rt.shutdown()


def test_the_endpoint_stops_with_the_runtime(tmp_path, monkeypatch):
    rt, root, mount, env, where = _setup(tmp_path, monkeypatch)
    server = mcp_http_for(rt)
    assert _rpc(where["url"], where["token"], "tools/list", {})["tools"]
    thread = server._thread
    assert thread is not None and thread.is_alive()
    rt.shutdown()
    thread.join(10)
    assert not thread.is_alive() and server._thread is None
    rt.shutdown()                                                    # twice is safe
    with pytest.raises(OSError):
        _rpc(where["url"], where["token"], "tools/list", {})


def test_nothing_is_advertised_where_toolbase_has_no_client(tmp_path, monkeypatch, capsys):
    """With the setting on and a toolbase from before the client, a session runs as with it off: no token,
    no instruction lines, no skill, and a line saying why."""
    import hylo.runner as runner
    import hylo.script_calls as sc
    from hylo.config import load_config_from_mapping

    class Hub:
        script_calls_on = False
        session_trace = None
        trace_error = None
        def start_trace(self, *_a, **_k): return None

    hub = Hub()
    monkeypatch.setattr(runner, "build_hub_from_config", lambda cfg: hub)
    monkeypatch.setattr(sc, "client_dir", lambda: None)
    config = load_config_from_mapping({"llms": {}, "root": {"role_prompt": "r", "engine": "codex"},
                                       "runtime": {"script_tool_calls": True, "store_dir": str(tmp_path / "store")}})
    rt = None
    try:
        rt, _root = runner.build_runtime(config)
        assert rt.script_calls is None and hub.script_calls_on is False
        assert "no script client" in capsys.readouterr().err
    finally:
        if rt is not None:
            rt.shutdown()
    monkeypatch.setattr(sc, "client_dir", lambda: str(tmp_path / "client"))
    rt = None
    try:
        rt, _root = runner.build_runtime(config)
        assert rt.script_calls is not None and hub.script_calls_on is True
    finally:
        if rt is not None:
            rt.shutdown()


@needs_client
def test_a_failed_call_fails_for_the_script_the_shell_and_the_trace_alike(tmp_path, monkeypatch):
    """The whole path with toolbase's own forwarder and client. The forwarder answers a failure with text; the
    script must not read that as a result."""
    pytest.importorskip("toolbase.serve.outcome")
    from unittest.mock import MagicMock

    from toolbase import client
    from toolbase._client import toolbase_client
    from toolbase.serve.orchestrator import Orchestrator, ToolkitDiscovery, ToolkitRuntime, ToolkitState
    from toolbase.serve.proxy_tool import make_proxy_tool
    from toolbase.trace import Trace, read_jsonl

    trace = Trace(tmp_path / "trace", agent="ag-1")
    orch = Orchestrator(toolkits_dir=tmp_path / "no-toolkits", trace=trace)
    upstream = MagicMock()
    upstream.call_tool.return_value = "plain words, a real result"
    for attr in ("_session", "_event_loop"):
        setattr(upstream, attr, None)                               # the plain call path
    orch._runtimes["demo"] = ToolkitRuntime(
        name="demo", path=tmp_path / "demo", upstream_tool_names=["Tool"], mcp_client=upstream,
        state=ToolkitState.READY,
        discovery=ToolkitDiscovery(name="demo", path=tmp_path / "demo", meta={"environment": "venv", "version": "1"}))
    schema = {"type": "object", "properties": {"name": {"type": "string"}, "api_key": {"type": "string"}}}
    proxy = make_proxy_tool("Tool", "demo__Tool", "Demo", schema, orch._make_forwarder("demo"))
    real = client_dir()
    rt, root, mount, env, where = _setup(tmp_path, monkeypatch, tools=[proxy])
    monkeypatch.setenv(CALL_FILE_ENV, env[CALL_FILE_ENV])
    monkeypatch.setattr(toolbase_client, "_resolved", {})

    def shell(payload):
        return subprocess.run([sys.executable, "-c", "from toolbase.cli import main; main()", "call", "demo__Tool",
                               json.dumps(payload)], capture_output=True, text=True, timeout=60,
                              env={**os.environ, CALL_FILE_ENV: env[CALL_FILE_ENV]})

    def last():
        return read_jsonl(trace.calls_path)[-1]

    try:
        good = client.call("demo__Tool", name="a tool's own argument")     # a real result, in plain text
        assert not good.failed and good.call_id == last()["id"] and last()["ok"] is True
        assert upstream.call_tool.call_args[0][1] == {"name": "a tool's own argument"}
        assert shell({"name": "x"}).returncode == 0

        done = shell({"api_key": "SECRET_MARKER"})                          # a value on the command line
        assert done.returncode == 0 and "SECRET_MARKER" not in json.dumps(last())
        assert last()["origin"]["kind"] == "script"

        orch._classify_call_failure = lambda rt_, exc: False                 # an error of the tool's, not a dead process
        upstream.call_tool.side_effect = ValueError("bad input")            # the toolkit raised
        with pytest.raises(client.ToolError, match="bad input"):
            client.call("demo__Tool")
        unchecked = client.call_tool("demo__Tool", {}, check=False)
        assert unchecked.failed and last()["ok"] is False and unchecked.call_id == last()["id"]
        assert shell({}).returncode == 1

        upstream.call_tool.side_effect = None
        for state in (ToolkitState.FAILED, ToolkitState.STARTING):          # never reached the toolkit
            orch._runtimes["demo"].state = state
            orch._schedule_restart = lambda rt_: None
            with pytest.raises(client.ToolError, match="Tool unavailable"):
                client.call("demo__Tool")
            assert client.call_tool("demo__Tool", {}, check=False).failed and last()["ok"] is False, state
            assert shell({}).returncode == 1, state
        orch._runtimes["demo"].state = ToolkitState.READY
        assert not client.call("demo__Tool").failed and shell({}).returncode == 0
    finally:
        mcp_http_for(rt).close()
        rt.shutdown()
        orch.shutdown()


def test_each_call_a_script_makes_is_shown_in_the_agents_chat(tmp_path, monkeypatch):
    """The conversation stays a full account: each call a script makes is one event holding the call, its
    result, the script and the script's process, when the call ends. A failed or refused one says so."""
    rt, root, mount, env, where = _setup(tmp_path, monkeypatch, max_calls=2)
    seen = []
    rt.script_calls.env_for(root, mount, emit=seen.append)           # the engine hands over its event stream
    try:
        meta = {"toolbase/origin": {"script": "/work/scripts/scan.py", "cwd": "/work", "pid": 3}}
        _rpc(where["url"], where["token"], "tools/call", {"name": "calc__add", "arguments": {"x": 1}, "_meta": meta})
        (event,) = seen
        assert {k: event[k] for k in ("kind", "name", "args", "script", "pid", "text", "failed")} == {
            "kind": "script_call", "name": "calc__add", "args": {"x": 1}, "script": "scan.py", "pid": 3,
            "text": "ran calc__add", "failed": False}
        assert event["id"]
        seen.clear()
        _rpc(where["url"], where["token"], "tools/call", {"name": "calc__absent", "arguments": {}})
        assert seen[0]["script"] == "a script" and "pid" not in seen[0] and seen[0]["failed"] and "unknown_tool" in seen[0]["text"]
        seen.clear()
        _rpc(where["url"], where["token"], "tools/call", {"name": "calc__add", "arguments": {}})   # past the allowance
        assert seen[0]["failed"] and "max_script_calls" in seen[0]["text"]
        # The id is the trace's when the result carries one, so the chat and the trace name the same call.
        seen.clear()
        caller = rt.script_calls.caller(where["token"])
        rt.script_calls.show(caller, "calc__add", {}, "fine\n[toolbase call c-abc123]", False, {})
        assert seen[0]["id"] == "c-abc123"
        seen.clear()
        rt.script_calls.show(caller, "calc__add", {}, "x" * 50_000, False, {})
        assert len(seen[0]["text"]) < 21_000 and "more characters" in seen[0]["text"]
        # No engine event is borrowed: a script's call never closes a reply or resets the agent's own calls.
        assert all(e["kind"] == "script_call" for e in seen)
    finally:
        mcp_http_for(rt).close()
        rt.shutdown()
