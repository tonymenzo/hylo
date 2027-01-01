"""The harness (engine) and the models of a session started from the hub.

The new-session form offers, for a preset: which engine the root runs
on, which model, and what models its workers get. What it offers comes
from hylo's own knowledge and nowhere else:

- engines: the ones with a sign-in (``hylo.web.logins.ADAPTERS``) whose
  program is installed, plus the preset's own engine when it is another
  (``orchestral`` with provider keys, say);
- models: ``hylo.models`` (``ModelEntry``): the Claude aliases, Codex's
  own model list, and the API models of the preset's ``llms:``.

A request carries its choices as data: an engine id, model ids, a few
Codex settings. ``Harness.apply`` checks the engine against the table
it built for that preset and every model id against the catalogue it
built (a model of another engine is refused by name), then writes
``root.engine``, ``root.model``, the ``models`` block and the ``codex``
fields into the config. That happens before extension hooks run, so a
hook sees the engine already chosen in ``config["root"]["engine"]``.
Where hylo knows no models for an engine, a model is free text held to
a plain-name pattern.
"""

from __future__ import annotations

import fnmatch
import logging
import re
import threading
import time
from typing import Any, Callable, Mapping

from hylo.models import ModelEntry
from hylo.web.logins import ADAPTERS, EngineLogins

CACHE_S = 60.0
STATE_MAX_AGE_S = 30.0         # how old an engine's sign-in state may be for the form
DISCOVER_TIMEOUT_S = 3.0
MAX_ALLOW = 200
WEB_SEARCH = ("disabled", "cached", "live")
# Engines that have no sign-in of their own, by what they run on.
PLAIN_LABELS = {"orchestral": "API keys"}

_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,119}\Z")
_PATTERN = re.compile(r"^[A-Za-z0-9*][A-Za-z0-9._:/@*-]{0,119}\Z")
_EFFORT = re.compile(r"^[a-z]{2,16}\Z")
_TIER = re.compile(r"^[a-z][a-z0-9_-]{1,31}\Z")
CLAUDE_EFFORT = ("low", "medium", "high", "xhigh", "max")
# The sizes, in tokens, a compaction setting may take.
CLAUDE_COMPACT_WINDOW = (100_000, 10_000_000)
CODEX_COMPACT_LIMIT = (1000, 10_000_000)

log = logging.getLogger("hylo.web.hub")
SIGNED_IN = "signed-in"

ModelSource = Callable[[str, Mapping[str, Mapping[str, Any]]], list[ModelEntry]]


class HarnessError(ValueError):
    """An engine or model choice the hub refuses."""


def _whole(value: Any, what: str, bounds: tuple[int, int]) -> int:
    low, high = bounds
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise HarnessError(f"harness: {what} must be a whole number from {low} to {high}")
    return value


_PROBE = {"started": False, "done": False}
_PROBE_LOCK = threading.Lock()


def start_claude_probe() -> bool:
    """Ask the Claude CLI, once and off the request's thread, which models
    this account has and what each alias resolves to (one CLI start, no
    prompt, no tokens). True while the answer is still awaited. Off when
    ``HYLO_MODEL_PROBE=0``."""
    import os

    from hylo.engines import claude_agent as ca

    if ca._MODEL_MAP or os.environ.get("HYLO_MODEL_PROBE", "1") == "0":  # noqa: SLF001
        return False
    with _PROBE_LOCK:
        if _PROBE["started"]:
            return not _PROBE["done"]
        _PROBE["started"] = True

    def run() -> None:
        try:
            from hylo import models

            models._claude_entries()  # noqa: SLF001  (fills the table)
        except Exception:
            pass
        finally:
            _PROBE["done"] = True

    threading.Thread(target=run, name="hylo-model-probe", daemon=True).start()
    return True


# ``old``: the list on show was written by another version of Codex, and is being replaced.
_CODEX_ASK = {"running": False, "old": False}


def start_codex_ask() -> None:
    """Codex's model list, asked of its CLI in the background when it has
    written none yet (a new installation) or wrote it under another
    version (an upgrade), so the next listing has it. No request waits on
    it; ``HYLO_MODEL_PROBE=0`` turns it off."""
    import os

    from hylo import models

    if os.environ.get("HYLO_MODEL_PROBE", "1") == "0":
        return
    with _PROBE_LOCK:
        # (Not while it is being left alone after a failure: nothing would be on its way.)
        if _CODEX_ASK["running"] or not models.codex_ask_due():
            return
        _CODEX_ASK["running"] = True

    def run() -> None:
        try:
            if models.codex_list_outdated():
                _CODEX_ASK["old"] = True
                models._codex_ask_models()  # noqa: SLF001  (the CLI writes its cache)
        except Exception:
            pass
        finally:
            _CODEX_ASK["old"] = False
            _CODEX_ASK["running"] = False

    threading.Thread(target=run, name="hylo-codex-models", daemon=True).start()


def forget_models(engine: str) -> None:
    """An engine's sign-in changed: what was asked of its program before
    is no longer the answer, and a refusal from before must not delay the
    next one. Codex is asked again at once; Claude's table on the next
    listing."""
    from hylo import models

    if engine == "codex":
        models.forget_codex_models()
        start_codex_ask()
    elif engine == "claude_agent":
        with _PROBE_LOCK:
            if _PROBE["done"]:
                _PROBE["started"] = _PROBE["done"] = False


def hylo_models(engine: str, llms: Mapping[str, Mapping[str, Any]]) -> list[ModelEntry]:
    """The models hylo knows for ``engine``. No request waits on a
    program: the Claude aliases are listed at once and the account's own
    table (which models it has, what each alias resolves to) is fetched in
    the background and used once known; Codex's come from its own cached
    list, and API models from the preset's ``llms``."""
    from hylo import models

    if engine == "claude_agent":
        from hylo.engines import claude_agent as ca

        if ca._MODEL_MAP:  # noqa: SLF001  (already probed: no CLI start)
            return models._claude_entries()  # noqa: SLF001
        start_claude_probe()
        return [
            ModelEntry(
                id=f"claude/{alias}", engine="claude_agent", source="claude", model=alias,
                provider="claude subscription", access="subscription",
                description="(default) the CLI's default model" if alias == "default" else "",
            )
            for alias in models._CLAUDE_ALIASES  # noqa: SLF001
        ]
    if engine == "codex":
        found = models._codex_entries()  # noqa: SLF001
        if not found or models.codex_list_outdated(wait=False) is not False:
            start_codex_ask()
        return found
    if engine == "orchestral":
        hub = models.ModelHub(llm_configs=llms, claude=False, codex=False, discover_timeout_s=DISCOVER_TIMEOUT_S)
        return [e for e in hub.entries() if e.engine == "orchestral"]
    return []


def _row(entry: ModelEntry) -> dict[str, Any]:
    # Every engine's menu reads the same way: the model's own name. An alias
    # (Claude's "opus") is still what is sent, so the choice follows the account.
    label = entry.resolves_to or entry.model
    return {"id": entry.id, "model": entry.model, "label": label, "note": (entry.note or entry.description or "")[:200]}


class Harness:
    """Engines and models for the form, and the check of what it sends
    back. ``model_source`` defaults to hylo's own and exists so tests
    can supply a catalogue."""

    def __init__(
        self, logins: EngineLogins, *, model_source: ModelSource | None = None,
        policy: Mapping[str, Any] | None = None,
    ) -> None:
        # ``policy`` is an extension's ``harness`` block: ``offer`` (the
        # engines to show, in order; others are hidden) and ``default``
        # (an engine id, or "signed-in").
        self.policy = dict(policy) if policy else None
        self._noted: set[str] = set()
        self._logins = logins
        self._source = model_source or hylo_models
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, list[ModelEntry]]] = {}

    # ----- what there is -----

    def _models(self, engine: str, llms: Mapping[str, Any], *, discover: bool = True) -> list[ModelEntry]:
        """``discover`` false leaves a gateway's own model list unasked
        (``llms.<entry>.discover``): only the configured models are
        listed, and nothing is fetched."""
        if engine == "orchestral" and not discover:
            llms = {
                name: {k: v for k, v in cfg.items() if k != "discover"} if isinstance(cfg, dict) else cfg
                for name, cfg in llms.items()
            }
        key = engine if engine != "orchestral" else f"orchestral:{sorted((k, repr(v)) for k, v in llms.items())!r}"
        if engine == "claude_agent":
            from hylo.engines import claude_agent as ca

            key = f"claude_agent:{len(ca._MODEL_MAP)}"  # noqa: SLF001  (the aliases alone are not kept once the table is known)
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(key)
        if hit and now - hit[0] < CACHE_S:
            return hit[1]
        try:
            entries = [e for e in self._source(engine, llms) if e.engine == engine]
        except Exception:
            entries = []          # no catalogue: the form falls back to free text
        if engine == "codex" and entries and self._source is hylo_models:
            from hylo import models

            if models.codex_list_outdated(wait=False) is not False:
                return entries    # from before an upgrade, and being replaced: not kept
        if entries or engine not in ADAPTERS:
            # An engine's own list that is still on its way is not kept as "none".
            with self._lock:
                self._cache[key] = (now, entries)
        return entries

    def forget(self, engine: str) -> None:
        """Drop what is kept of ``engine``'s models (its sign-in changed)."""
        with self._lock:
            for key in [k for k in self._cache if k.split(":", 1)[0] == engine]:
                del self._cache[key]
        if self._source is hylo_models:
            forget_models(engine)

    def _engines(self, config: Mapping[str, Any]) -> tuple[list[dict[str, Any]], str]:
        """``(engine rows, the preset's engine)`` for a preset's config."""
        root = config.get("root") if isinstance(config.get("root"), dict) else {}
        preset = root.get("engine") if isinstance(root.get("engine"), str) and root.get("engine") else "auto"
        rows: list[dict[str, Any]] = []
        for name, adapter in ADAPTERS.items():
            # What was seen lately is good enough for the form, and it
            # is not made to wait for a status command each time it loads.
            state = self._logins.recent(name, max_age_s=STATE_MAX_AGE_S)
            if state["installed"]:
                access = self._logins.access(name, wait=False)
                rows.append({
                    "id": name, "label": adapter.label, "login": True, "signed_in": bool(state["signed_in"]),
                    # account | key | none | unknown, and the key's name (never its value)
                    "access": access["mode"], "key": access["key"],
                })
        extra = preset
        if preset == "auto" and not rows:
            from hylo.engines import resolve_engine_name

            extra = resolve_engine_name(preset)
        if extra != "auto" and extra not in {r["id"] for r in rows}:
            if extra in ADAPTERS:   # the preset names an engine whose program is missing: still its choice
                rows.append({"id": extra, "label": ADAPTERS[extra].label, "login": True, "signed_in": False})
            else:
                rows.append({"id": extra, "label": PLAIN_LABELS.get(extra, extra), "login": False, "signed_in": None})
        offer = (self.policy or {}).get("offer")
        if offer:
            # An extension's list: these, in this order, and no others.
            # hylo can always run on provider keys, so that one may be
            # offered whatever the preset says.
            have = {r["id"]: r for r in rows}
            have.setdefault("orchestral", {"id": "orchestral", "label": PLAIN_LABELS["orchestral"], "login": False, "signed_in": None})
            chosen = [have[e] for e in offer if e in have]
            for missing in (e for e in offer if e not in have):
                self._note(f"harness: {missing!r} is offered by an extension but is not an engine hylo can run here (is its program installed?); left out")
            if chosen:
                rows = chosen
            else:
                self._note("harness: none of the engines an extension offers can run here; offering the usual ones")
        return rows, preset

    def engine_of(self, model: str, config: Mapping[str, Any]) -> str | None:
        """The engine with a sign-in that a model's name stands for, when
        hylo lists it under one (None for any other model)."""
        llms = config.get("llms") if isinstance(config.get("llms"), dict) else {}
        for name in ADAPTERS:
            try:
                entries = self._models(name, llms)
            except Exception:
                continue
            if any(model in (e.id, e.model) and e.engine == name for e in entries):
                return name
        return None

    def _note(self, text: str) -> None:
        if text not in self._noted:
            self._noted.add(text)
            log.warning(text)

    def _default(self, rows: list[dict[str, Any]], preset: str) -> str | None:
        """The engine the form starts on, and the one a request that
        names none gets. Without a policy: the preset's when it is
        offered, else the first signed-in one."""
        ids = [r["id"] for r in rows]
        signed = next((r["id"] for r in rows if r["signed_in"]), ids[0] if ids else None)
        wanted = (self.policy or {}).get("default")
        if wanted is None:
            return preset if preset in ids else signed
        if wanted != SIGNED_IN:
            if wanted in ids:
                return wanted
            self._note(f"harness: the default {wanted!r} cannot run here; using the first signed-in engine")
        return signed

    def options(self, config: Mapping[str, Any], engine: Any = None) -> dict[str, Any]:
        """What ``GET /hub/api/models?preset=&engine=`` answers.
        ``engine`` is the one the form's Harness row is on (default: the
        one it starts on). A gateway is asked for its models only when
        that engine is the one that uses it; otherwise its row carries
        ``more: true`` and the page asks again when it is chosen."""
        llms = config.get("llms") if isinstance(config.get("llms"), dict) else {}
        rows, preset = self._engines(config)
        default = self._default(rows, preset)
        current = engine if isinstance(engine, str) and engine in {r["id"] for r in rows} else default
        gateways = any(isinstance(cfg, dict) and cfg.get("discover") for cfg in llms.values())
        for row in rows:
            ask = row["id"] == current
            entries = self._models(row["id"], llms, discover=ask)
            # The engine's default is the form's first choice ("Default"), not a model beside it.
            row["default_model"] = next((e.resolves_to for e in entries if e.model == "default" and e.resolves_to), None)
            if row["id"] == "codex":
                try:
                    from hylo.engines.codex import codex_default_model

                    row["default_model"] = codex_default_model() or None
                except Exception:
                    row["default_model"] = None
            row["models"] = [_row(e) for e in entries if not (row["id"] == "claude_agent" and e.model == "default")]
            # Its list is being asked of its program: the form says so and asks again.
            row["loading"] = (row["id"] == "codex" and _CODEX_ASK["running"] and (not entries or _CODEX_ASK["old"])) or (
                # Claude's aliases are known at once, the account's own table a few seconds
                # later: until then the list is not the one to choose from.
                row["id"] == "claude_agent" and self._source is hylo_models and bool(_PROBE["started"] and not _PROBE["done"])
            )
            row["more"] = row["id"] == "orchestral" and gateways and not ask
        root = config.get("root") if isinstance(config.get("root"), dict) else {}
        models = config.get("models") if isinstance(config.get("models"), dict) else {}
        codex = config.get("codex") if isinstance(config.get("codex"), dict) else {}
        claude = config.get("claude") if isinstance(config.get("claude"), dict) else {}
        text = lambda v: v if isinstance(v, str) else None  # noqa: E731
        whole = lambda v: v if isinstance(v, int) and not isinstance(v, bool) else None  # noqa: E731
        return {
            "ok": True,
            "engines": rows,
            "probing": bool(_PROBE["started"] and not _PROBE["done"]) or any(r.get("loading") for r in rows),
            "default": default,
            "preset": {
                "engine": preset,
                "model": text(root.get("model")),
                "workers_default": text(models.get("default")),
                "workers_allow": [a for a in models.get("allow") or [] if isinstance(a, str)][:MAX_ALLOW],
                "child_model": text(codex.get("child_model")),
                "reasoning_effort": text(codex.get("reasoning_effort")),
                "web_search": text(codex.get("web_search")),
                "auto_compact_token_limit": whole(codex.get("auto_compact_token_limit")),
                "service_tier": text(codex.get("service_tier")),
                "claude": {"effort": text(claude.get("effort")),
                           "auto_compact_window": whole(claude.get("auto_compact_window"))},
            },
            "web_search": list(WEB_SEARCH),
            "claude_effort": list(CLAUDE_EFFORT),
        }

    # ----- what the form sends back -----

    def apply(self, config: dict[str, Any], choice: Any) -> str | None:
        """Write an engine and model choice into a preset's config, in
        place. Returns the engine chosen (``None``: the preset's)."""
        if choice is None:
            if self.policy is None:
                return None
            choice = {}       # an extension's default applies to a request that names no engine too
        if not isinstance(choice, dict) or set(choice) - {"engine", "model", "workers", "codex", "claude"}:
            raise HarnessError("harness: expected engine, model, workers, codex and claude")
        root = config.get("root")
        if not isinstance(root, dict):
            raise HarnessError("harness: this preset has no root to configure")
        llms = config.get("llms") if isinstance(config.get("llms"), dict) else {}
        rows, preset = self._engines(config)
        known = {r["id"] for r in rows}
        engine = choice.get("engine")
        named = engine is not None
        if engine is None:
            # None named: an extension's default when it has a say, else the preset's own.
            engine = self._default(rows, preset) if self.policy is not None else (preset if preset in known else None)
            named = self.policy is not None and engine is not None
        elif not isinstance(engine, str) or engine not in known:
            raise HarnessError("harness: that engine is not one this preset can run on here")
        # A gateway is asked for its list only when the root runs on it
        # or a choice names one of its models.
        named_ids = [choice.get("model"), *((choice.get("workers") or {}).get("allow") or [] if isinstance(choice.get("workers"), dict) else []),
                     (choice.get("workers") or {}).get("default") if isinstance(choice.get("workers"), dict) else None]
        via_gateway = engine == "orchestral" or any(isinstance(m, str) and m.split("/", 1)[0] in llms for m in named_ids)
        catalogue = {name: self._models(name, llms, discover=via_gateway) for name in known}
        everything = {e.id: e for entries in catalogue.values() for e in entries}

        if named:
            if engine != preset:
                # The preset's model and LLM entry were for its own engine.
                root.pop("model", None)
            root["engine"] = engine

        model = choice.get("model")
        if model is not None:
            if engine is None:
                raise HarnessError("harness: choose an engine with the model")
            root["model"], llm = self._root_model(model, engine, catalogue.get(engine, []), everything)
            if llm:
                root["llm"] = llm

        workers = choice.get("workers")
        if workers is not None:
            if not isinstance(workers, dict) or set(workers) - {"default", "allow"}:
                raise HarnessError("harness: workers takes default and allow")
            block = config.get("models") if isinstance(config.get("models"), dict) else {}
            allow = workers.get("allow")
            if allow is not None:
                if not isinstance(allow, list) or not allow or len(allow) > MAX_ALLOW:
                    raise HarnessError("harness: workers.allow must be a list of models")
                block["allow"] = [self._known(a, everything, "workers.allow") for a in allow]
            default = workers.get("default")
            if default is not None:
                default = self._known(default, everything, "workers.default", patterns=False)
                allowed = block.get("allow") or ["*"]
                if not any(isinstance(p, str) and fnmatch.fnmatchcase(default, p) for p in allowed):
                    raise HarnessError("harness: the workers' default model is not among the models they may be given")
                block["default"] = default
            config["models"] = block

        codex = choice.get("codex")
        if codex is not None:
            if not isinstance(codex, dict) or set(codex) - {
                    "child_model", "reasoning_effort", "web_search", "auto_compact_token_limit", "service_tier"}:
                raise HarnessError(
                    "harness: codex takes child_model, reasoning_effort, web_search, auto_compact_token_limit and service_tier")
            block = config.get("codex") if isinstance(config.get("codex"), dict) else {}
            child = codex.get("child_model")
            if child is not None:
                block["child_model"], _ = self._root_model(child, "codex", catalogue.get("codex") or self._models("codex", llms), everything)
            effort = codex.get("reasoning_effort")
            if effort is not None:
                if not isinstance(effort, str) or not _EFFORT.match(effort):
                    raise HarnessError("harness: reasoning_effort is one lowercase word")
                block["reasoning_effort"] = effort
            search = codex.get("web_search")
            if search is not None:
                if search not in WEB_SEARCH:
                    raise HarnessError(f"harness: web_search is one of {', '.join(WEB_SEARCH)}")
                block["web_search"] = search
            limit = codex.get("auto_compact_token_limit")
            if limit is not None:
                block["auto_compact_token_limit"] = _whole(limit, "codex.auto_compact_token_limit", CODEX_COMPACT_LIMIT)
            tier = codex.get("service_tier")
            if tier is not None:
                if not isinstance(tier, str) or not _TIER.match(tier):
                    raise HarnessError("harness: service_tier is one lowercase word")
                block["service_tier"] = tier
            config["codex"] = block

        claude = choice.get("claude")
        if claude is not None:
            if not isinstance(claude, dict) or set(claude) - {"effort", "auto_compact_window"}:
                raise HarnessError("harness: claude takes effort and auto_compact_window")
            block = config.get("claude") if isinstance(config.get("claude"), dict) else {}
            effort = claude.get("effort")
            if effort is not None:
                if effort not in CLAUDE_EFFORT:
                    raise HarnessError(f"harness: claude.effort is one of {', '.join(CLAUDE_EFFORT)}")
                block["effort"] = effort
            window = claude.get("auto_compact_window")
            if window is not None:
                block["auto_compact_window"] = _whole(window, "claude.auto_compact_window", CLAUDE_COMPACT_WINDOW)
            config["claude"] = block
        return engine if named else None

    @staticmethod
    def _root_model(
        model: Any, engine: str, entries: list[ModelEntry], everything: dict[str, ModelEntry],
    ) -> tuple[str, str | None]:
        """``(what to write as the model, the llms entry if any)``."""
        if not isinstance(model, str) or not _MODEL.match(model):
            raise HarnessError("harness: that is not a model name")
        if not entries:
            return model, None                      # nothing known for this engine: free text
        entry = next((e for e in entries if e.id == model), None)
        if entry is None:
            other = everything.get(model)
            if other is not None:
                raise HarnessError(f"harness: {model} runs on {other.engine}, not {engine}")
            raise HarnessError(f"harness: {model} is not a model hylo knows for {engine}")
        if engine == "orchestral":
            return entry.id, entry.source
        return entry.model, None

    @staticmethod
    def _known(model: Any, everything: dict[str, ModelEntry], what: str, *, patterns: bool = True) -> str:
        if not isinstance(model, str):
            raise HarnessError(f"harness: {what} must name models")
        if everything:
            if model not in everything:
                raise HarnessError(f"harness: {what}: {model[:80]!r} is not a model hylo knows here")
            return model
        if not (_PATTERN if patterns else _MODEL).match(model):
            raise HarnessError(f"harness: {what}: that is not a model name")
        return model
