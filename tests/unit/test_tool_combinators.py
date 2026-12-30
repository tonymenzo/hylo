"""Smoke tests for hylo.tools.combinators — LLM-callable wrappers.

Heavy combinator behavior is covered in ``test_combinators.py``; here
we just verify the tools construct correctly and delegate.
"""

from __future__ import annotations

from hylo.record import AgentSpec
from hylo.runtime import Runtime
from hylo.scripted import BehaviorRegistry
from hylo.tools.combinators import (
    AgentCriticTool,
    AgentEnsembleTool,
    AgentFilterTool,
    AgentFixedPointTool,
    AgentFoldTool,
    AgentMapTool,
    AgentRaceTool,
    COMBINATOR_TOOL_CLASSES,
    build_combinator_tools,
)
from hylo.tools.primitives import send_impl


def _reply_with(transform):
    def behavior(engine, prompt, envelopes):
        for env in envelopes:
            send_impl(
                token=engine.token,
                to=env.body["reply_to"],
                body=transform(env.body),
            )
        return "ok"
    return behavior


def _runtime_with(role: str, behavior):
    reg = BehaviorRegistry()
    reg.register("root", lambda *_args, **_kw: "idle")
    reg.register(role, behavior)
    return Runtime(engine_factory=reg.factory())


def _runtime_with_roles(roles: dict[str, callable]) -> Runtime:
    reg = BehaviorRegistry()
    reg.register("root", lambda *_args, **_kw: "idle")
    for role, behavior in roles.items():
        reg.register(role, behavior)
    return Runtime(engine_factory=reg.factory())


def test_build_combinator_tools_returns_one_per_class():
    rt = Runtime()
    addr = rt.root(AgentSpec(role_prompt="root"))
    token = rt.record_for(addr).token
    tools = build_combinator_tools(token)
    assert len(tools) == len(COMBINATOR_TOOL_CLASSES)
    rt.shutdown()


def test_map_tool_squares_items():
    rt = _runtime_with("sq", _reply_with(lambda b: b["item"] ** 2))
    addr = rt.root(AgentSpec(role_prompt="root"))
    token = rt.record_for(addr).token
    tool = AgentMapTool(runtime_token=token)
    out = tool._run.__func__(  # bypass execute's reset to set fields explicitly
        _ToolStub(token, spec={"role_prompt": "sq"}, items=[1, 2, 3, 4], timeout_s=5.0)
    ) if False else None
    # The simpler way: just set fields and call _run().
    tool.spec = {"role_prompt": "sq"}
    tool.items = [1, 2, 3, 4]
    tool.max_concurrency = 2
    tool.timeout_s = 5.0
    result = tool._run()
    assert result["ok"] is True
    assert result["result"] == [1, 4, 9, 16]
    rt.shutdown()


def test_fold_tool_sums_items():
    def adder(engine, prompt, envelopes):
        for env in envelopes:
            send_impl(
                token=engine.token,
                to=env.body["reply_to"],
                body=env.body["acc"] + env.body["item"],
            )
        return "ok"
    rt = _runtime_with("add", adder)
    addr = rt.root(AgentSpec(role_prompt="root"))
    token = rt.record_for(addr).token
    tool = AgentFoldTool(runtime_token=token)
    tool.spec = {"role_prompt": "add"}
    tool.items = [1, 2, 3, 4, 5]
    tool.init = 0
    tool.timeout_s = 5.0
    result = tool._run()
    assert result["ok"] is True
    assert result["result"] == 15
    rt.shutdown()


def test_filter_tool_keeps_even():
    rt = _runtime_with("even", _reply_with(lambda b: b["item"] % 2 == 0))
    addr = rt.root(AgentSpec(role_prompt="root"))
    token = rt.record_for(addr).token
    tool = AgentFilterTool(runtime_token=token)
    tool.spec = {"role_prompt": "even"}
    tool.items = [1, 2, 3, 4, 5, 6]
    tool.timeout_s = 5.0
    result = tool._run()
    assert result["ok"] is True
    assert result["result"] == [2, 4, 6]
    rt.shutdown()


def test_fixed_point_tool_converges():
    rt = _runtime_with("half", _reply_with(lambda b: b["value"] // 2))
    addr = rt.root(AgentSpec(role_prompt="root"))
    token = rt.record_for(addr).token
    tool = AgentFixedPointTool(runtime_token=token)
    tool.spec = {"role_prompt": "half"}
    tool.seed = 8
    tool.max_iters = 10
    tool.timeout_s = 5.0
    result = tool._run()
    assert result["ok"] is True
    assert result["result"] == 0
    assert result["converged"] is True
    rt.shutdown()


def test_tool_with_unknown_token_returns_no_runtime():
    tool = AgentMapTool(runtime_token="fake")
    tool.spec = {"role_prompt": "x"}
    tool.items = [1]
    tool.timeout_s = 1.0
    result = tool._run()
    assert result == {"ok": False, "code": "no_runtime", "error": "tool is not bound to a runtime"}


def test_race_tool_returns_first_reply():
    import time as _time

    def fast(engine, prompt, envelopes):
        for env in envelopes:
            send_impl(token=engine.token, to=env.body["reply_to"], body="fast")
        return "ok"

    def slow(engine, prompt, envelopes):
        for env in envelopes:
            _time.sleep(0.8)
            send_impl(token=engine.token, to=env.body["reply_to"], body="slow")
        return "ok"

    rt = _runtime_with_roles({"fast": fast, "slow": slow})
    addr = rt.root(AgentSpec(role_prompt="root"))
    token = rt.record_for(addr).token
    tool = AgentRaceTool(runtime_token=token)
    tool.specs = [{"role_prompt": "slow"}, {"role_prompt": "fast"}]
    tool.body = {"task": "anything"}
    tool.timeout_s = 3.0
    result = tool._run()
    assert result["ok"] is True
    assert result["winner_idx"] == 1
    assert result["result"] == "fast"
    rt.shutdown()


def test_ensemble_tool_aggregates_replies():
    def constant(v):
        def b(engine, prompt, envelopes):
            for env in envelopes:
                send_impl(token=engine.token, to=env.body["reply_to"], body=v)
            return "ok"
        return b

    def summer(engine, prompt, envelopes):
        for env in envelopes:
            send_impl(
                token=engine.token,
                to=env.body["reply_to"],
                body=sum(env.body["item"]),
            )
        return "ok"

    rt = _runtime_with_roles({
        "one": constant(1),
        "two": constant(2),
        "three": constant(3),
        "sum": summer,
    })
    addr = rt.root(AgentSpec(role_prompt="root"))
    token = rt.record_for(addr).token
    tool = AgentEnsembleTool(runtime_token=token)
    tool.specs = [
        {"role_prompt": "one"},
        {"role_prompt": "two"},
        {"role_prompt": "three"},
    ]
    tool.body = {}
    tool.aggregator_spec = {"role_prompt": "sum"}
    tool.timeout_s = 5.0
    result = tool._run()
    assert result["ok"] is True
    assert result["result"] == 6
    rt.shutdown()


def test_critic_tool_converges_when_critic_approves():
    def echo(engine, prompt, envelopes):
        for env in envelopes:
            send_impl(
                token=engine.token,
                to=env.body["reply_to"],
                body=env.body["item"],
            )
        return "ok"

    def approve(engine, prompt, envelopes):
        for env in envelopes:
            send_impl(
                token=engine.token,
                to=env.body["reply_to"],
                body={"ok": True, "notes": "good"},
            )
        return "ok"

    rt = _runtime_with_roles({"gen": echo, "crit": approve})
    addr = rt.root(AgentSpec(role_prompt="root"))
    token = rt.record_for(addr).token
    tool = AgentCriticTool(runtime_token=token)
    tool.generator_spec = {"role_prompt": "gen"}
    tool.critic_spec = {"role_prompt": "crit"}
    tool.body = "draft"
    tool.max_iters = 3
    tool.timeout_s = 5.0
    result = tool._run()
    assert result["ok"] is True
    assert result["result"] == "draft"
    assert result["converged"] is True
    assert result["iters"] == 1
    rt.shutdown()


def test_race_tool_requires_specs():
    tool = AgentRaceTool(runtime_token="x")
    tool.specs = []
    tool.body = "anything"
    tool.timeout_s = 1.0
    # The arguments are checked before anything is spawned.
    result = tool._run()
    assert result["ok"] is False
    assert result["code"] == "bad_args"


def test_a_spec_template_carries_what_spawn_takes():
    from hylo.tools.combinators import _build_factory, _build_spec

    template = {"role_prompt": "w", "label": "probe", "model": "claude/sonnet", "engine": "claude_agent",
                "budget": 1.5, "sandbox_dir": "work", "permissions": {"Bash": "deny"}, "tools": ["filesystem"]}
    for spec in (_build_spec(template, "1"), _build_factory(template)("item")):
        assert spec.label == "probe-1" and spec.role_prompt.startswith("w")
        assert (spec.model, spec.engine, spec.budget, spec.sandbox_dir) == ("claude/sonnet", "claude_agent", 1.5, "work")
        assert spec.permissions == {"Bash": "deny"} and spec.tools == ["filesystem"]
    # A worker cannot be granted more while its caller waits, and is told so.
    assert "say which in your reply" in _build_spec(template).role_prompt


def test_a_refused_spawn_is_a_result_not_an_exception():
    reg = BehaviorRegistry()
    reg.register("root", lambda *_a, **_k: "idle")
    rt = Runtime(engine_factory=reg.factory(), max_depth=0)
    token = rt.record_for(rt.root(AgentSpec(role_prompt="root"))).token
    tool = AgentMapTool(runtime_token=token)
    tool.spec, tool.items, tool.timeout_s = {"role_prompt": "w"}, [1], 2.0
    assert tool._run()["code"] == "depth_exceeded"
    rt.shutdown()
    rt = _runtime_with("w", _reply_with(lambda b: b))
    critic = AgentCriticTool(runtime_token=rt.record_for(rt.root(AgentSpec(role_prompt="root"))).token)
    critic.generator_spec = critic.critic_spec = {"role_prompt": "w"}
    critic.body, critic.max_iters, critic.timeout_s = "x", -1, 2.0
    assert critic._run()["code"] == "invalid_argument"
    rt.shutdown()


def test_with_combinators_off_a_call_is_refused_and_none_is_served():
    from hylo.mcp_in_process import orchestration_targets
    from hylo.prompts import build_system_prompt

    rt = _runtime_with("sq", _reply_with(lambda b: b["item"]))
    root = rt.root(AgentSpec(role_prompt="root"))
    record = rt.record_for(root)
    assert "AgentMap(" in build_system_prompt(record, rt, "orchestral")
    assert "AgentMap" in dict(orchestration_targets(True))
    rt.combinators = False
    tool = AgentMapTool(runtime_token=record.token)
    tool.spec, tool.items, tool.timeout_s = {"role_prompt": "sq"}, [1], 2.0
    result = tool._run()
    assert result["ok"] is False and result["code"] == "combinators_off"
    assert not [r for r in rt._records.values() if r.parent is not None]   # nothing was spawned
    names = dict(orchestration_targets(False))
    assert "Call" in names and "Spawn" in names and not [n for n in names if n.startswith("Agent")]
    for engine in ("orchestral", "claude_agent", "codex"):
        assert "AgentMap" not in build_system_prompt(record, rt, engine)
    rt.shutdown()


def test_the_prompt_names_combinators_only_to_an_agent_served_them():
    from hylo.prompts import build_system_prompt

    rt = _runtime_with("sq", _reply_with(lambda b: b["item"]))
    record = rt.record_for(rt.root(AgentSpec(role_prompt="root", tools=["primitive", "filesystem"])))
    assert "AgentMap" not in build_system_prompt(record, rt, "orchestral")
    # The other engines serve every agent the same tools.
    assert "AgentCritic(" in build_system_prompt(record, rt, "claude_agent")
    rt.shutdown()


def test_the_critic_sees_the_task_and_its_notes_come_back():
    seen = []

    def critic(body):
        seen.append(body.get("task"))
        return {"ok": len(seen) > 1, "notes": f"round {len(seen)}"}

    rt = _runtime_with_roles({"gen": _reply_with(lambda b: f"draft {len(b['feedback'])}"), "crit": _reply_with(critic)})
    token = rt.record_for(rt.root(AgentSpec(role_prompt="root"))).token
    tool = AgentCriticTool(runtime_token=token)
    tool.generator_spec, tool.critic_spec = {"role_prompt": "gen"}, {"role_prompt": "crit"}
    tool.body, tool.max_iters, tool.timeout_s = "the task", 3, 5.0
    result = tool._run()
    assert result["ok"] and result["converged"] and result["iters"] == 2 and result["result"] == "draft 1"
    assert result["critiques"] == ["round 1", "round 2"] and seen == ["the task", "the task"]
    rt.shutdown()


def test_a_critic_that_times_out_leaves_no_worker_running():
    rt = _runtime_with_roles({"gen": lambda *_a, **_k: "silent"})
    token = rt.record_for(rt.root(AgentSpec(role_prompt="root"))).token
    tool = AgentCriticTool(runtime_token=token)
    tool.generator_spec, tool.critic_spec = {"role_prompt": "gen"}, {"role_prompt": "gen"}
    tool.body, tool.max_iters, tool.timeout_s = "x", 2, 0.5
    result = tool._run()
    assert result["code"] == "timeout" and result["stage"] == "critic"
    assert [r.status for r in rt._records.values() if r.parent is not None] == ["terminated", "terminated"]
    rt.shutdown()


def test_the_hub_takes_the_combinators_switch():
    import pytest

    from hylo.config import RuntimeConfig
    from hylo.web.hub import HubError, apply_advanced

    assert RuntimeConfig().combinators is True
    config = {"runtime": {}, "root": {}}
    apply_advanced(config, {"combinators": False})
    assert config["runtime"]["combinators"] is False
    with pytest.raises(HubError):
        apply_advanced({"runtime": {}, "root": {}}, {"combinators": "off"})


class _ToolStub:
    def __init__(self, token, **kw):
        self.runtime_token = token
        for k, v in kw.items():
            setattr(self, k, v)


# ----- pipeline, verify, divide, and a kept generator -----

from hylo.tools.combinators import AgentDivideTool, AgentPipelineTool, AgentVerifyTool  # noqa: E402


def _tool(cls, rt, **fields):
    tool = cls(runtime_token=rt.record_for(rt.root(AgentSpec(role_prompt="root"))).token)
    for key, value in fields.items():
        setattr(tool, key, value)
    return tool


def _no_workers_left(rt):
    return all(r.status == "terminated" for r in rt._records.values() if r.parent is not None)


def test_pipeline_feeds_each_stage_the_one_before():
    seen = []

    def stage(fn):
        def run(body):
            seen.append((body["stage"], body["task"]))
            return fn(body["item"])
        return _reply_with(run)

    rt = _runtime_with_roles({"double": stage(lambda x: x * 2), "inc": stage(lambda x: x + 1)})
    tool = _tool(AgentPipelineTool, rt, specs=[{"role_prompt": "double"}, {"role_prompt": "inc"}],
                 body=3, timeout_s=5.0, trace=True)
    result = tool._run()
    assert result == {"ok": True, "result": 7, "trace": [3, 6, 7]}
    assert seen == [(0, 3), (1, 3)] and _no_workers_left(rt)
    tool.trace = False
    assert tool._run() == {"ok": True, "result": 7}
    tool.specs = []
    assert tool._run()["code"] == "bad_args"
    rt.shutdown()


def test_verify_returns_the_judges_verdict_and_every_answer():
    def judge(body):
        a, b = body["item"]
        return {"agree": a == b, "notes": f"{a} against {b} for {body['task']}"}

    rt = _runtime_with_roles({"four": _reply_with(lambda b: 4), "also": _reply_with(lambda b: 4),
                              "five": _reply_with(lambda b: 5), "judge": _reply_with(judge)})
    tool = _tool(AgentVerifyTool, rt, specs=[{"role_prompt": "four"}, {"role_prompt": "also"}],
                 body="2+2", judge_spec={"role_prompt": "judge"}, timeout_s=5.0)
    result = tool._run()
    assert (result["ok"], result["agree"], result["notes"], result["answers"]) == (True, True, "4 against 4 for 2+2", [4, 4])
    tool.specs = [{"role_prompt": "four"}, {"role_prompt": "five"}]
    result = tool._run()
    assert result["ok"] and result["agree"] is False and result["answers"] == [4, 5]
    assert _no_workers_left(rt)
    # One answer is no check.
    tool.specs = [{"role_prompt": "four"}]
    assert tool._run()["code"] == "bad_args"
    rt.shutdown()


def test_a_judge_may_answer_in_words():
    from hylo.combinators import _parse_verdict

    words = ("agree", "consistent", "yes")
    assert _parse_verdict("Agree: both give 4", "agree", words) == (True, "Agree: both give 4")
    assert _parse_verdict('{"agree": false, "notes": "off by 2"}', "agree", words) == (False, "off by 2")
    assert _parse_verdict("they differ", "agree", words)[0] is False


def test_divide_splits_works_and_combines():
    def combine(body):
        assert body["parts"] == [1, 2, 3] and body["task"] == "squares"
        return sum(body["item"])

    rt = _runtime_with_roles({"split": _reply_with(lambda b: list(range(1, 4))), "sq": _reply_with(lambda b: b["item"] ** 2),
                              "sum": _reply_with(combine), "many": _reply_with(lambda b: list(range(b["max_parts"] + 1))),
                              "text": _reply_with(lambda b: "no list")})
    tool = _tool(AgentDivideTool, rt, splitter_spec={"role_prompt": "split"}, spec={"role_prompt": "sq"},
                 combiner_spec={"role_prompt": "sum"}, body="squares", timeout_s=5.0)
    result = tool._run()
    assert (result["ok"], result["result"], result["parts"], result["results"]) == (True, 14, [1, 2, 3], [1, 4, 9])
    # A splitter that overruns or returns no list is refused before any worker starts.
    for role in ("many", "text"):
        tool.splitter_spec = {"role_prompt": role}
        tool.max_parts = 4
        result = tool._run()
        assert result["ok"] is False and result["code"] == "invalid_argument", role
    assert _no_workers_left(rt)
    rt.shutdown()


def test_a_kept_generator_serves_every_round():
    generators = set()

    def gen(engine, prompt, envelopes):
        generators.add(engine.token)
        for env in envelopes:
            send_impl(token=engine.token, to=env.body["reply_to"], body=f"draft {len(env.body['feedback'])}")
        return "ok"

    rounds = []

    def crit(body):
        rounds.append(body["item"])
        return {"ok": len(rounds) == 3, "notes": f"round {len(rounds)}"}

    for keep, expected in ((True, 1), (False, 3)):
        generators.clear(), rounds.clear()
        rt = _runtime_with_roles({"gen": gen, "crit": _reply_with(crit)})
        tool = _tool(AgentCriticTool, rt, generator_spec={"role_prompt": "gen"}, critic_spec={"role_prompt": "crit"},
                     body="task", max_iters=5, timeout_s=5.0, keep_generator=keep)
        result = tool._run()
        assert result["ok"] and result["converged"] and result["iters"] == 3 and result["result"] == "draft 2"
        assert rounds == ["draft 0", "draft 1", "draft 2"] and len(generators) == expected
        assert _no_workers_left(rt)
        rt.shutdown()


def test_every_combinator_is_served_on_every_surface():
    from hylo.control import _build_tool_registry
    from hylo.mcp_in_process import orchestration_targets

    classes = set(COMBINATOR_TOOL_CLASSES)
    assert {AgentPipelineTool, AgentVerifyTool, AgentDivideTool} <= classes
    assert classes <= {cls for _, cls in orchestration_targets(True)}
    assert classes <= set(_build_tool_registry().values())
