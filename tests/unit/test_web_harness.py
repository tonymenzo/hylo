"""The hub form's engine and model controls, and its Advanced limits:
what is offered, and how what comes back is checked before it reaches a
config. Fake engine programs and a fake model catalogue; no network, no
real CLI, no model call."""

from __future__ import annotations

from pathlib import Path

import pytest

from hylo.models import ModelEntry
from hylo.web.ext import load_extension
from hylo.web.harness import Harness, HarnessError, hylo_models
from hylo.web.hub import ADVANCED_LIMITS, Hub, HubError, HubServer, apply_advanced
from hylo.web.logins import EngineLogins
from tests.unit.test_web import _req
from tests.unit.test_web_hub import FakeSessions, _make_ext
from tests.unit.test_web_logins import FAKE_CLAUDE, FAKE_CODEX, _install

PRESET = """\
# title: {title}
llms:
  default:
    provider: anthropic
    model: api-model-small
  strong:
    provider: anthropic
    model: api-model-large
root:
  role_prompt: idle
  engine: {engine}
{extra}"""


def _entry(id_, engine, **kw):
    source, model = id_.split("/", 1)
    return ModelEntry(id=id_, engine=engine, source=source, model=model, provider="test", access="subscription", **kw)


def catalogue(engine, llms):
    """Stands in for hylo's model knowledge."""
    if engine == "claude_agent":
        return [
            _entry("claude/default", "claude_agent", description="(default) the CLI's default model"),
            _entry("claude/opus", "claude_agent", resolves_to="claude-opus-test"),
            _entry("claude/haiku", "claude_agent", note="cheap; routine work"),
        ]
    if engine == "codex":
        return [_entry("codex/gx-main", "codex", description="(default) main"), _entry("codex/gx-mini", "codex")]
    if engine == "orchestral":
        return [_entry(f"{name}/{cfg['model']}", "orchestral") for name, cfg in llms.items() if cfg.get("model")]
    return []


class Env:
    def __init__(self, tmp: Path, *, engines=("claude", "codex"), source=catalogue, extensions=()) -> None:
        self.tmp = tmp
        (tmp / "state").mkdir()
        (tmp / "bin").mkdir()
        for name in engines:
            _install(tmp / "bin", name, FAKE_CLAUDE if name == "claude" else FAKE_CODEX)
        self.presets = tmp / "presets"
        self.presets.mkdir()
        for name, engine, extra in [
            ("claude", "claude_agent", "  model: sonnet\n"), ("codex", "codex", ""), ("auto", "auto", ""),
            ("api", "orchestral", ""), ("custom", "scripted-none", ""),
        ]:
            (self.presets / f"{name}.yaml").write_text(PRESET.format(title=name, engine=engine, extra=extra))
        self.backend = FakeSessions()
        logins = EngineLogins(path=str(tmp / "bin"))
        self.hub = Hub(
            store_dir=tmp / "store", presets_dir=self.presets, sessions=self.backend, work_dir=tmp / "work",
            logins=logins, harness=Harness(logins, model_source=source), extensions=list(extensions),
        )
        # These tests are about the form, not the sign-in gate (it has its own test below).
        self.gate, self.hub._check_access = self.hub._check_access, lambda config, api_key_ok: None
        self.web = HubServer(self.hub, port=0).start()

    def sign_in(self, program):
        (self.tmp / "state" / f"{program}.in").write_text("claude.ai" if program == "claude" else "Logged in using ChatGPT")
        self.hub.logins._status.clear()

    def start(self, preset, **body):
        status, out = _req(self.web, "POST", "/hub/api/sessions", body={"preset": f"{preset}.yaml", **body})
        return status, (self.backend.configs[out["name"]] if status == 200 else out)

    def close(self):
        self.web.stop()
        self.backend.close()
        self.hub.close()


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.close()


# ---------- the route ----------


def test_models_route_needs_the_token_the_host_and_a_real_preset(env):
    route = "/hub/api/models?preset=claude.yaml"
    assert _req(env.web, "GET", route, token=False)[0] == 401
    assert _req(env.web, "GET", route, token="wrong")[0] == 401
    assert _req(env.web, "GET", route, host="evil.example")[0] == 421
    assert _req(env.web, "POST", route, body={})[0] == 404          # read-only: there is nothing to post
    assert _req(env.web, "GET", route)[0] == 200
    for preset in ["missing.yaml", "../claude.yaml", "/etc/passwd", "", "sub/claude.yaml", "claude"]:
        assert _req(env.web, "GET", f"/hub/api/models?preset={preset}")[0] == 400, preset
    assert _req(env.web, "GET", "/hub/api/models")[0] == 400


def test_engines_and_models_offered_for_a_preset(env):
    out = _req(env.web, "GET", "/hub/api/models?preset=claude.yaml")[1]
    assert [(e["id"], e["label"], e["login"], e["signed_in"]) for e in out["engines"]] == [
        ("claude_agent", "Claude Code", True, False), ("codex", "Codex", True, False),
    ]
    assert out["default"] == "claude_agent" and out["preset"]["engine"] == "claude_agent" and out["preset"]["model"] == "sonnet"
    claude = out["engines"][0]["models"]
    assert claude == [
        {"id": "claude/opus", "model": "opus", "label": "claude-opus-test", "note": ""},   # "default" is the form's first choice
        {"id": "claude/haiku", "model": "haiku", "label": "haiku", "note": "cheap; routine work"},
    ]
    assert [m["id"] for m in out["engines"][1]["models"]] == ["codex/gx-main", "codex/gx-mini"]
    assert out["web_search"] == ["disabled", "cached", "live"]


def test_the_presets_own_engine_is_offered_when_it_is_another(env):
    out = _req(env.web, "GET", "/hub/api/models?preset=api.yaml")[1]
    assert [e["id"] for e in out["engines"]] == ["claude_agent", "codex", "orchestral"] and out["default"] == "orchestral"
    api = out["engines"][2]
    assert api["label"] == "API keys" and api["login"] is False and api["signed_in"] is None
    assert [m["id"] for m in api["models"]] == ["default/api-model-small", "strong/api-model-large"]
    out = _req(env.web, "GET", "/hub/api/models?preset=custom.yaml")[1]
    assert out["engines"][2] == {"id": "scripted-none", "label": "scripted-none", "login": False, "signed_in": None, "models": [], "more": False, "loading": False, "default_model": None}
    assert out["default"] == "scripted-none"


def test_a_preset_that_leaves_the_engine_open_defaults_to_a_signed_in_one(env):
    out = _req(env.web, "GET", "/hub/api/models?preset=auto.yaml")[1]
    assert [e["id"] for e in out["engines"]] == ["claude_agent", "codex"] and out["default"] == "claude_agent"   # none signed in: the first
    env.sign_in("codex")
    out = _req(env.web, "GET", "/hub/api/models?preset=auto.yaml")[1]
    assert out["default"] == "codex" and [e["signed_in"] for e in out["engines"]] == [False, True]
    env.sign_in("claude")
    assert _req(env.web, "GET", "/hub/api/models?preset=auto.yaml")[1]["default"] == "claude_agent"


def test_only_installed_engines_are_offered(tmp_path):
    env = Env(tmp_path, engines=("codex",))
    try:
        out = _req(env.web, "GET", "/hub/api/models?preset=auto.yaml")[1]
        assert [e["id"] for e in out["engines"]] == ["codex"]
        # A preset that names the missing one keeps it as its own choice.
        out = _req(env.web, "GET", "/hub/api/models?preset=claude.yaml")[1]
        assert [e["id"] for e in out["engines"]] == ["codex", "claude_agent"] and out["default"] == "claude_agent"
        assert env.start("auto", harness={"engine": "claude_agent"})[0] == 400
    finally:
        env.close()


def test_without_a_catalogue_the_model_is_free_text(tmp_path):
    def broken(engine, llms):
        raise RuntimeError("no list today")

    env = Env(tmp_path, source=broken)
    try:
        out = _req(env.web, "GET", "/hub/api/models?preset=claude.yaml")[1]
        assert all(e["models"] == [] for e in out["engines"])
        status, cfg = env.start("claude", harness={"engine": "claude_agent", "model": "some-model-1"})
        assert status == 200 and cfg["root"]["model"] == "some-model-1"
        for bad in ["a b", "../x", "x\n", "", "$(id)", "x" * 200]:
            assert env.start("claude", harness={"engine": "claude_agent", "model": bad})[0] == 400, bad
        status, cfg = env.start("claude", harness={"workers": {"allow": ["claude/*", "codex/gx-mini"], "default": "claude/haiku"}})
        assert status == 200 and cfg["models"]["allow"] == ["claude/*", "codex/gx-mini"] and cfg["models"]["default"] == "claude/haiku"
        assert env.start("claude", harness={"workers": {"allow": ["bad pattern"]}})[0] == 400
    finally:
        env.close()


def test_hylos_own_listing_starts_nothing(monkeypatch, tmp_path):
    from hylo.engines import claude_agent as ca

    monkeypatch.setattr(ca, "_MODEL_MAP", {})
    monkeypatch.setattr(ca, "_probe_models", lambda *a, **kw: pytest.fail("the hub must not start the CLI to list models"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv("HYLO_MODEL_PROBE", "0")                           # and nothing in the background either
    assert [e.id for e in hylo_models("claude_agent", {})] == ["claude/default", "claude/opus", "claude/fable", "claude/sonnet", "claude/haiku"]
    assert hylo_models("codex", {}) == []                                 # no cached list: free text
    (tmp_path / "models_cache.json").write_text('{"models": [{"slug": "gx-main", "priority": 1}, {"slug": "hidden", "visibility": "hide"}]}')
    assert [e.id for e in hylo_models("codex", {})] == ["codex/gx-main"]
    api = hylo_models("orchestral", {"default": {"provider": "anthropic", "model": "api-model-small"}})
    assert [e.id for e in api] == ["default/api-model-small"]
    assert hylo_models("something-else", {}) == []


# ---------- what the form sends back ----------


def test_engine_and_model_reach_the_config(env):
    status, cfg = env.start("claude", harness={"engine": "claude_agent", "model": "claude/opus"})
    assert status == 200 and cfg["root"]["engine"] == "claude_agent" and cfg["root"]["model"] == "opus"
    # Another engine: the preset's model was for its own and is dropped.
    status, cfg = env.start("claude", harness={"engine": "codex"})
    assert status == 200 and cfg["root"]["engine"] == "codex" and cfg["root"]["model"] is None
    status, cfg = env.start("claude", harness={"engine": "codex", "model": "codex/gx-mini"})
    assert cfg["root"]["engine"] == "codex" and cfg["root"]["model"] == "gx-mini"
    # The same engine, no model named: the preset's stays.
    status, cfg = env.start("claude", harness={"engine": "claude_agent"})
    assert cfg["root"]["model"] == "sonnet"
    # An API model names its llms entry too.
    status, cfg = env.start("api", harness={"engine": "orchestral", "model": "strong/api-model-large"})
    assert status == 200 and cfg["root"]["model"] == "strong/api-model-large" and cfg["root"]["llm"] == "strong"
    # Nothing said: the preset as written.
    for nothing in (None, {}):
        status, cfg = env.start("claude", harness=nothing)
        assert status == 200 and cfg["root"]["engine"] == "claude_agent" and cfg["root"]["model"] == "sonnet"


def test_an_unknown_engine_or_model_is_refused(env):
    bad = [
        {"engine": "nope"}, {"engine": "orchestral"},              # not offered for this preset
        {"engine": "../codex"}, {"engine": ""}, {"engine": 7}, {"engine": ["codex"]}, {"engine": "codex; id"},
        {"engine": "claude_agent", "model": "claude/nope"},        # not in the catalogue
        {"engine": "claude_agent", "model": "opus"},               # an id is asked for, not an alias
        {"engine": "claude_agent", "model": "codex/gx-main"},      # another engine's
        {"engine": "codex", "model": "claude/opus"},
        {"engine": "codex", "model": "default/api-model-small"},
        {"engine": "claude_agent", "model": "claude/opus\n"}, {"engine": "claude_agent", "model": 7},
        {"engine": "claude_agent", "model": "/etc/passwd"}, {"engine": "claude_agent", "model": ["claude/opus"]},
        {"engine": "claude_agent", "program": "/bin/sh"}, {"engine": "claude_agent", "argv": ["x"]},
        {"bin": "/bin/sh"}, "claude_agent", ["claude_agent"],
    ]
    for harness in bad:
        status, out = env.start("claude", harness=harness)
        assert status == 400 and out["error"].startswith("harness:"), harness
    status, out = env.start("claude", harness={"engine": "claude_agent", "model": "codex/gx-main"})
    assert "runs on codex, not claude_agent" in out["error"]
    assert env.backend.live == {}


def test_worker_models(env):
    workers = {"default": "claude/haiku", "allow": ["claude/haiku", "claude/opus", "codex/gx-mini"]}
    status, cfg = env.start("claude", harness={"engine": "claude_agent", "workers": workers})
    assert status == 200 and cfg["models"]["default"] == "claude/haiku" and cfg["models"]["allow"] == workers["allow"]
    status, cfg = env.start("claude", harness={"workers": {"default": "codex/gx-main"}})        # any, by default
    assert status == 200 and cfg["models"]["default"] == "codex/gx-main" and cfg["models"]["allow"] == ["*"]
    (env.presets / "narrow.yaml").write_text(PRESET.format(title="n", engine="claude_agent", extra="models:\n  allow: [claude/haiku]\n"))
    assert env.start("narrow", harness={"workers": {"default": "claude/haiku"}})[0] == 200
    bad = [
        {"default": "claude/opus", "allow": ["claude/haiku"]},      # the default must be allowed
        {"default": "claude/nope"}, {"allow": ["claude/nope"]}, {"allow": ["claude/*"]},     # ids, when hylo has a catalogue
        {"allow": []}, {"allow": "claude/haiku"}, {"allow": [7]}, {"allow": ["claude/haiku"] * 201},
        {"default": 7}, {"default": "../x"}, {"notes": {"x": "y"}}, {"by_depth": {}}, ["claude/haiku"],
    ]
    for workers in bad:
        status, out = env.start("claude", harness={"workers": workers})
        assert status == 400 and out["error"].startswith("harness:"), workers
    status, out = env.start("narrow", harness={"workers": {"default": "claude/opus"}})          # against the preset's own list
    assert status == 400 and "not among" in out["error"]


def test_codex_settings(env):
    status, cfg = env.start("codex", harness={"engine": "codex", "codex": {"child_model": "codex/gx-mini", "reasoning_effort": "high", "web_search": "disabled"}})
    assert status == 200
    assert (cfg["codex"]["child_model"], cfg["codex"]["reasoning_effort"], cfg["codex"]["web_search"]) == ("gx-mini", "high", "disabled")
    assert cfg["codex"]["sandbox"] == "workspace-write" and cfg["codex"]["bin"] is None and cfg["codex"]["permissions"] is None
    bad = [
        {"child_model": "claude/opus"}, {"child_model": "codex/nope"}, {"child_model": "gx-mini"}, {"child_model": 7},
        {"reasoning_effort": "HIGH"}, {"reasoning_effort": "very high"}, {"reasoning_effort": "x"}, {"reasoning_effort": 3},
        {"web_search": "everything"}, {"web_search": True},
        {"sandbox": "danger-full-access"}, {"permissions": {"/": "write"}}, {"bin": "/tmp/codex"}, "high",
    ]
    for codex in bad:
        status, out = env.start("codex", harness={"codex": codex})
        assert status == 400 and out["error"].startswith("harness:"), codex


def test_a_hook_sees_the_engine_already_chosen(tmp_path):
    hook = (
        "def build_config(config, fields, context):\n"
        "    config['root']['label'] = f\"{config['root']['engine']}|{context['engine']}|{config['root'].get('model')}|{fields['flavour']}\"\n"
        "    return config\n"
    )
    manifest = {"id": "seen", "hook": "hook.py", "fields": [{"name": "flavour", "type": "select", "options": ["a", "b"], "default": "a"}]}
    ext = load_extension(_make_ext(tmp_path / "ext", manifest, hook=hook))
    (tmp_path / "e").mkdir()
    env = Env(tmp_path / "e", extensions=[ext])
    try:
        status, cfg = env.start("claude", harness={"engine": "codex", "model": "codex/gx-mini"}, fields={"seen": {"flavour": "b"}})
        assert status == 200 and cfg["root"]["label"] == "codex|codex|gx-mini|b"
        status, cfg = env.start("claude")                                   # nothing chosen: the preset's, and fields as before
        assert cfg["root"]["label"] == "claude_agent|claude_agent|sonnet|a"
    finally:
        env.close()


def test_harness_apply_directly(env):
    harness = env.hub.harness
    config = {"root": {"role_prompt": "r", "engine": "claude_agent", "model": "sonnet"}}
    assert harness.apply(config, None) is None and config["root"]["model"] == "sonnet"
    assert harness.apply(config, {"engine": "codex"}) == "codex" and "model" not in config["root"]
    with pytest.raises(HarnessError):
        harness.apply({"llms": {}}, {"engine": "codex"})                    # no root to configure
    with pytest.raises(HarnessError):
        harness.apply({"root": {"engine": "auto"}}, {"model": "claude/opus"})   # a model needs its engine


# ---------- Advanced: hylo's own limits ----------


def test_advanced_limits_are_range_checked(env):
    good = {"max_workers": 4, "max_depth": 2, "max_tool_iterations": 80, "wall_clock_s": 3600, "max_wait_s": 0,
            "tool_output_max_chars": 20000, "auto_approve": False}
    status, cfg = env.start("claude", advanced=good)
    assert status == 200
    assert {k: cfg["runtime"][k] for k in good} == {**good, "wall_clock_s": 3600.0, "max_wait_s": 0.0}
    for key, (low, high) in ADVANCED_LIMITS.items():
        for value in (low - 1, high + 1, 1.5, "3", True, [low], None if False else {"v": low}):
            status, out = env.start("claude", advanced={key: value})
            assert status == 400 and out["error"].startswith("advanced:"), (key, value)
        assert env.start("claude", advanced={key: low})[0] == 200 and env.start("claude", advanced={key: high})[0] == 200
    # An empty field is the preset's value: nothing is written.
    status, cfg = env.start("claude", advanced={"max_workers": None})
    assert status == 200 and cfg["runtime"]["max_workers"] == 32


def test_advanced_takes_nothing_path_like_or_command_like(env):
    config = {"root": {"role_prompt": "r"}}
    for key in [
        "store_dir", "sandbox_dir", "deadline", "project_root", "config", "bin", "permissions", "sandbox", "role_prompt",
        "tools", "llm", "llms", "trace_dir", "loadout", "authority", "engine", "command", "env", "budget",
    ]:
        with pytest.raises(HubError, match="advanced: unknown setting"):
            apply_advanced(config, {key: "x"})
        assert env.start("claude", advanced={key: "/tmp/x"})[0] == 400, key
    assert config == {"root": {"role_prompt": "r"}}
    for bad in ["max_workers=3", ["max_workers"], 3]:
        with pytest.raises(HubError):
            apply_advanced(config, bad)


def test_compaction_and_tier_settings_of_codex(env):
    status, cfg = env.start("codex", harness={"engine": "codex", "codex": {"auto_compact_token_limit": 180000, "service_tier": "fast"}})
    assert status == 200
    assert (cfg["codex"]["auto_compact_token_limit"], cfg["codex"]["service_tier"]) == (180000, "fast")
    for codex in [{"auto_compact_token_limit": 10}, {"auto_compact_token_limit": "180000"}, {"auto_compact_token_limit": True},
                  {"auto_compact_token_limit": 1.5}, {"service_tier": "Fast"}, {"service_tier": "a b"}, {"service_tier": 1}]:
        status, out = env.start("codex", harness={"codex": codex})
        assert status == 400 and out["error"].startswith("harness:"), codex


def test_claude_settings(env):
    status, cfg = env.start("claude", harness={"claude": {"effort": "high", "auto_compact_window": 200000}})
    assert status == 200
    assert cfg["claude"] == {"effort": "high", "auto_compact_window": 200000}
    status, cfg = env.start("claude")
    assert status == 200 and cfg["claude"] == {"effort": None, "auto_compact_window": None}
    for claude in [{"effort": "ultra"}, {"effort": 3}, {"auto_compact_window": 50000}, {"auto_compact_window": "200k"},
                   {"auto_compact_window": True}, {"max_turns": 5}, {"permission_mode": "bypassPermissions"}, "high"]:
        status, out = env.start("claude", harness={"claude": claude})
        assert status == 400 and out["error"].startswith("harness:"), claude
    out = _req(env.web, "GET", "/hub/api/models?preset=claude.yaml")[1]
    assert out["claude_effort"] == ["low", "medium", "high", "xhigh", "max"]
    assert out["preset"]["claude"] == {"effort": None, "auto_compact_window": None}


def test_preset_values_are_reported_for_placeholders(env):
    (env.presets / "tuned.yaml").write_text(PRESET.format(title="t", engine="codex", extra=(
        "runtime:\n  max_workers: 6\n  wall_clock_s: 7200\n  max_wait_s: 600\n  tool_output_max_chars: 9000\n"
        "models:\n  default: codex/gx-mini\n  allow: [codex/gx-mini, codex/gx-main]\n"
        "codex:\n  child_model: gx-mini\n  reasoning_effort: low\n  web_search: cached\n")))
    details = next(p["details"] for p in _req(env.web, "GET", "/hub/api/presets")[1]["presets"] if p["id"] == "tuned.yaml")
    assert (details["max_workers"], details["wall_clock_s"], details["max_wait_s"], details["tool_output_max_chars"]) == (6, 7200, 600, 9000)
    preset = _req(env.web, "GET", "/hub/api/models?preset=tuned.yaml")[1]["preset"]
    assert preset == {
        "engine": "codex", "model": None, "workers_default": "codex/gx-mini", "workers_allow": ["codex/gx-mini", "codex/gx-main"],
        "child_model": "gx-mini", "reasoning_effort": "low", "web_search": "cached",
        "auto_compact_token_limit": None, "service_tier": None, "claude": {"effort": None, "auto_compact_window": None},
    }


# ---------- an extension says which harnesses to offer ----------


def _policy_env(tmp_path, policy, **kw):
    ext = load_extension(_make_ext(tmp_path / "ext", {"id": "brand", "harness": policy}))
    (tmp_path / "e").mkdir()
    return Env(tmp_path / "e", extensions=[ext], **kw)


def test_harness_block_manifest_validation(tmp_path):
    from hylo.web.ext import ExtensionError

    def load(i, harness):
        return load_extension(_make_ext(tmp_path / f"h{i}", {"id": "brand", "harness": harness}))

    assert load(0, {"offer": ["claude_agent", "codex"], "default": "signed-in"}).harness == {"offer": ["claude_agent", "codex"], "default": "signed-in"}
    assert load(1, {"default": "codex"}).harness == {"offer": None, "default": "codex"}
    assert load(2, {"offer": ["orchestral", "not-installed-here"]}).harness == {"offer": ["orchestral", "not-installed-here"], "default": None}
    assert load_extension(_make_ext(tmp_path / "h3", {"id": "plain"})).harness is None
    bad = [
        {}, [], "codex", {"offer": []}, {"offer": "codex"}, {"offer": ["codex", "codex"]}, {"offer": ["Codex"]}, {"offer": ["../codex"]},
        {"offer": ["codex; id"]}, {"offer": [7]}, {"offer": ["a"] * 17}, {"offer": ["codex"], "default": "claude_agent"},     # not among those offered
        {"default": "Signed In"}, {"default": 7}, {"default": ""}, {"default": "/bin/sh"},
        {"offer": ["codex"], "program": "/bin/sh"}, {"offer": ["codex"], "labels": {"codex": "X"}},
    ]
    for i, harness in enumerate(bad, start=10):
        with pytest.raises(ExtensionError):
            load(i, harness)


def test_an_extension_orders_and_limits_the_engines_offered(tmp_path):
    env = _policy_env(tmp_path, {"offer": ["codex", "orchestral", "claude_agent"]})
    try:
        out = _req(env.web, "GET", "/hub/api/models?preset=claude.yaml")[1]
        assert [e["id"] for e in out["engines"]] == ["codex", "orchestral", "claude_agent"]      # its order; API keys though the preset is Claude
        assert out["default"] == "claude_agent"                                                # no default given: the preset's, as before
        assert env.start("claude", harness={"engine": "orchestral", "model": "default/api-model-small"})[0] == 200
    finally:
        env.close()


def test_engines_not_offered_are_hidden_and_refused(tmp_path):
    env = _policy_env(tmp_path, {"offer": ["claude_agent", "codex"], "default": "signed-in"})
    try:
        out = _req(env.web, "GET", "/hub/api/models?preset=api.yaml")[1]
        assert [e["id"] for e in out["engines"]] == ["claude_agent", "codex"]      # the preset's own orchestral is not shown
        status, err = env.start("api", harness={"engine": "orchestral"})
        assert status == 400 and err["error"].startswith("harness:")
    finally:
        env.close()


def test_default_signed_in_picks_the_first_offered_engine_that_is(tmp_path):
    """The case it is for: presets say orchestral, and the form should
    start on an engine the user is signed in to."""
    env = _policy_env(tmp_path, {"offer": ["claude_agent", "codex", "orchestral"], "default": "signed-in"})
    try:
        default = lambda: _req(env.web, "GET", "/hub/api/models?preset=api.yaml")[1]["default"]  # noqa: E731
        assert default() == "claude_agent"                 # nobody signed in: the first offered
        env.sign_in("codex")
        assert default() == "codex"
        env.sign_in("claude")
        assert default() == "claude_agent"
        # The server applies the same rule to a request that names no engine.
        for harness in (None, {}, {"workers": {"default": "claude/haiku"}}):
            status, cfg = env.start("api", harness=harness)
            assert status == 200 and cfg["root"]["engine"] == "claude_agent", harness
        # The preset's model was for its own engine and does not follow.
        status, cfg = env.start("claude", harness=None)
        assert cfg["root"]["engine"] == "claude_agent" and cfg["root"]["model"] == "sonnet"      # same engine: kept
        (env.tmp / "state" / "claude.in").unlink()
        env.hub.logins._status.clear()
        status, cfg = env.start("claude", harness=None)
        assert cfg["root"]["engine"] == "codex" and cfg["root"]["model"] is None
        # A named engine still wins over the default.
        assert env.start("api", harness={"engine": "orchestral"})[1]["root"]["engine"] == "orchestral"
    finally:
        env.close()


def test_a_named_default_and_ids_hylo_cannot_run_here(tmp_path, caplog):
    import logging

    caplog.set_level(logging.WARNING, logger="hylo.web.hub")
    env = _policy_env(tmp_path, {"offer": ["warp-drive", "codex", "claude_agent"], "default": "codex"}, engines=("claude",))
    try:
        out = _req(env.web, "GET", "/hub/api/models?preset=api.yaml")[1]
        # Codex's program is not installed and "warp-drive" is nothing hylo knows: both left out, with a note.
        assert [e["id"] for e in out["engines"]] == ["claude_agent"]
        assert out["default"] == "claude_agent"             # the named default cannot run: first signed-in, else first
        notes = [r.getMessage() for r in caplog.records]
        assert any("'warp-drive'" in n and "left out" in n for n in notes) and any("'codex'" in n for n in notes)
        assert any("default 'codex' cannot run here" in n for n in notes)
        before = len(caplog.records)
        _req(env.web, "GET", "/hub/api/models?preset=api.yaml")
        assert len(caplog.records) == before                # said once, not on every form load
        assert env.start("api", harness=None)[1]["root"]["engine"] == "claude_agent"
    finally:
        env.close()


def test_only_one_extension_decides_the_harnesses(tmp_path):
    from hylo.web.ext import ExtensionError

    a = load_extension(_make_ext(tmp_path / "a", {"id": "a", "harness": {"default": "signed-in"}}))
    b = load_extension(_make_ext(tmp_path / "b", {"id": "b", "harness": {"default": "codex"}}))
    with pytest.raises(ExtensionError, match="only one"):
        Hub(store_dir=tmp_path, sessions=FakeSessions(), work_dir=tmp_path / "w", extensions=[a, b],
            logins=EngineLogins(path=str(tmp_path / "none")))


def test_a_hooks_own_setting_wins_over_the_forms(tmp_path):
    """The form's Advanced sets Codex's web search; an extension's hook
    may set it too (for every engine it knows). The hook runs last."""
    hook = (
        "def build_config(config, fields, context):\n"
        "    config.setdefault('codex', {})['web_search'] = 'live'\n"
        "    config['codex'].setdefault('reasoning_effort', 'low')\n"
        "    return config\n"
    )
    ext = load_extension(_make_ext(tmp_path / "ext", {"id": "ws", "hook": "hook.py"}, hook=hook))
    (tmp_path / "e").mkdir()
    env = Env(tmp_path / "e", extensions=[ext])
    try:
        status, cfg = env.start("codex", harness={"engine": "codex", "codex": {"web_search": "disabled", "reasoning_effort": "high"}})
        assert status == 200 and cfg["codex"]["web_search"] == "live"            # the hook's
        assert cfg["codex"]["reasoning_effort"] == "high"                        # the form's, where the hook leaves it
        status, cfg = env.start("codex")                                         # the hook alone
        assert status == 200 and cfg["codex"]["web_search"] == "live" and cfg["codex"]["reasoning_effort"] == "low"
        status, cfg = env.start("claude", harness={"engine": "claude_agent"})    # another engine: still a valid config
        assert status == 200 and cfg["codex"]["web_search"] == "live"
    finally:
        env.close()


# ---------- a gateway is asked only when its engine is the one chosen ----------


def test_a_gateways_model_list_is_fetched_only_for_its_engine(tmp_path):
    asked = []

    def source(engine, llms):
        if engine == "orchestral":
            discovering = any(cfg.get("discover") for cfg in llms.values())
            asked.append(discovering)
            found = [_entry("gw/found-by-discovery", "orchestral")] if discovering else []
            return [_entry(f"{n}/{c['model']}", "orchestral") for n, c in llms.items() if c.get("model")] + found
        return catalogue(engine, llms)

    logins = EngineLogins(path=str(tmp_path / "none"))
    harness = Harness(logins, model_source=source, policy={"offer": ["orchestral", "scripted-none"], "default": "scripted-none"})
    config = {
        "llms": {"gw": {"provider": "openai_compatible", "base_url": "http://gateway.invalid/v1", "model": "gw-main", "discover": True}},
        "root": {"role_prompt": "r", "engine": "scripted-none"},
    }
    out = harness.options(config)                                    # the form loads on another engine
    api = next(e for e in out["engines"] if e["id"] == "orchestral")
    assert asked == [False] and api["more"] is True and [m["id"] for m in api["models"]] == ["gw/gw-main"]
    out = harness.options(config, "orchestral")                      # the Harness row is switched to it
    api = next(e for e in out["engines"] if e["id"] == "orchestral")
    assert asked == [False, True] and api["more"] is False and [m["id"] for m in api["models"]] == ["gw/gw-main", "gw/found-by-discovery"]
    assert harness.options(config, "../nope")["default"] == "scripted-none"          # an unknown engine is just the default
    # Applying: asked when the root runs on it, or a choice names one of its models; not otherwise.
    del asked[:]
    harness._cache.clear()
    harness.apply({**config, "root": dict(config["root"])}, {"engine": "scripted-none"})
    assert asked == [False]
    harness._cache.clear()
    cfg = {**config, "root": dict(config["root"])}
    harness.apply(cfg, {"engine": "orchestral", "model": "gw/found-by-discovery"})
    assert asked[-1] is True and cfg["root"]["model"] == "gw/found-by-discovery" and cfg["root"]["llm"] == "gw"
    harness._cache.clear()
    cfg = {**config, "root": dict(config["root"])}
    harness.apply(cfg, {"engine": "scripted-none", "workers": {"allow": ["gw/found-by-discovery"]}})
    assert asked[-1] is True and cfg["models"]["allow"] == ["gw/found-by-discovery"]


def test_a_session_is_not_started_on_an_engine_that_is_not_signed_in(env):
    env.hub._check_access = env.gate
    status, out = env.start("codex")
    assert status == 400 and "Codex is not signed in. Sign in on the setup tab" in out["error"] and not env.backend.configs
    env.sign_in("codex")
    assert env.start("codex")[0] == 200
    status, out = env.start("claude")
    assert status == 400 and "Claude Code is not signed in" in out["error"]
    assert env.start("custom")[0] == 200            # an engine with no sign-in is not held back
