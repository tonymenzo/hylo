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
        assert "script_call_limit" in refused[0]["content"][0]["text"] and "max_script_calls" in refused[0]["content"][0]["text"]
        rt.script_calls.forget(root.token)                                 # the agent ended
        gone = _rpc(where["url"], where["token"], "tools/call", {"name": "calc__slow", "arguments": {}})
        assert gone["isError"] and "unauthorized" in gone["content"][0]["text"]
    finally:
        mcp_http_for(rt).close()
        rt.shutdown()


def test_what_a_script_says_of_itself_is_kept_short_and_its_kind_is_fixed():
    said = {"toolbase/origin": {"kind": "agent", "script": "/w/scan.py", "argv": ["a"] * 50, "pid": 7, "cwd": "/w", "x": {}}}
    assert origin_of(said) == {"kind": "script", "script": "/w/scan.py", "cwd": "/w", "argv": ["a"] * 20, "pid": 7}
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
