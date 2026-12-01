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
import re
import threading
import time
from typing import Any, Callable, Mapping

from hylo.models import ModelEntry
from hylo.web.logins import ADAPTERS, EngineLogins

CACHE_S = 60.0
DISCOVER_TIMEOUT_S = 3.0
MAX_ALLOW = 200
WEB_SEARCH = ("disabled", "cached", "live")
# Engines that have no sign-in of their own, by what they run on.
PLAIN_LABELS = {"orchestral": "API keys"}

_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,119}\Z")
_PATTERN = re.compile(r"^[A-Za-z0-9*][A-Za-z0-9._:/@*-]{0,119}\Z")
_EFFORT = re.compile(r"^[a-z]{2,16}\Z")

ModelSource = Callable[[str, Mapping[str, Mapping[str, Any]]], list[ModelEntry]]


class HarnessError(ValueError):
    """An engine or model choice the hub refuses."""


def hylo_models(engine: str, llms: Mapping[str, Mapping[str, Any]]) -> list[ModelEntry]:
    """The models hylo knows for ``engine``. Nothing is started to find
    them: the Claude aliases are listed without asking the CLI what each
    resolves to (unless this process already knows), Codex's come from
    its own cached list, and API models from the preset's ``llms``."""
    from hylo import models

    if engine == "claude_agent":
        from hylo.engines import claude_agent as ca

        if ca._MODEL_MAP:  # noqa: SLF001  (already probed: no CLI start)
            return models._claude_entries()  # noqa: SLF001
        return [
            ModelEntry(
                id=f"claude/{alias}", engine="claude_agent", source="claude", model=alias,
                provider="claude subscription", access="subscription",
                description="(default) the CLI's default model" if alias == "default" else "",
            )
            for alias in models._CLAUDE_ALIASES  # noqa: SLF001
        ]
    if engine == "codex":
        return models._codex_entries()  # noqa: SLF001
    if engine == "orchestral":
        hub = models.ModelHub(llm_configs=llms, claude=False, codex=False, discover_timeout_s=DISCOVER_TIMEOUT_S)
        return [e for e in hub.entries() if e.engine == "orchestral"]
    return []


def _row(entry: ModelEntry) -> dict[str, Any]:
    label = entry.model
    if entry.resolves_to and entry.resolves_to != entry.model:
        label = f"{entry.model} ({entry.resolves_to})"
    return {"id": entry.id, "model": entry.model, "label": label, "note": (entry.note or entry.description or "")[:200]}


class Harness:
    """Engines and models for the form, and the check of what it sends
    back. ``model_source`` defaults to hylo's own and exists so tests
    can supply a catalogue."""

    def __init__(self, logins: EngineLogins, *, model_source: ModelSource | None = None) -> None:
        self._logins = logins
        self._source = model_source or hylo_models
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, list[ModelEntry]]] = {}

    # ----- what there is -----

    def _models(self, engine: str, llms: Mapping[str, Any]) -> list[ModelEntry]:
        key = engine if engine != "orchestral" else f"orchestral:{sorted((k, repr(v)) for k, v in llms.items())!r}"
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(key)
        if hit and now - hit[0] < CACHE_S:
            return hit[1]
        try:
            entries = [e for e in self._source(engine, llms) if e.engine == engine]
        except Exception:
            entries = []          # no catalogue: the form falls back to free text
        with self._lock:
            self._cache[key] = (now, entries)
        return entries

    def _engines(self, config: Mapping[str, Any]) -> tuple[list[dict[str, Any]], str]:
        """``(engine rows, the preset's engine)`` for a preset's config."""
        root = config.get("root") if isinstance(config.get("root"), dict) else {}
        preset = root.get("engine") if isinstance(root.get("engine"), str) and root.get("engine") else "auto"
        rows: list[dict[str, Any]] = []
        for name, adapter in ADAPTERS.items():
            state = self._logins.engine(name)
            if state["installed"]:
                rows.append({"id": name, "label": adapter.label, "login": True, "signed_in": bool(state["signed_in"])})
        extra = preset
        if preset == "auto" and not rows:
            from hylo.engines import resolve_engine_name

            extra = resolve_engine_name(preset)
        if extra != "auto" and extra not in {r["id"] for r in rows}:
            if extra in ADAPTERS:   # the preset names an engine whose program is missing: still its choice
                rows.append({"id": extra, "label": ADAPTERS[extra].label, "login": True, "signed_in": False})
            else:
                rows.append({"id": extra, "label": PLAIN_LABELS.get(extra, extra), "login": False, "signed_in": None})
        return rows, preset

    def options(self, config: Mapping[str, Any]) -> dict[str, Any]:
        """What ``GET /hub/api/models?preset=`` answers."""
        llms = config.get("llms") if isinstance(config.get("llms"), dict) else {}
        rows, preset = self._engines(config)
        for row in rows:
            row["models"] = [_row(e) for e in self._models(row["id"], llms)]
        ids = [r["id"] for r in rows]
        default = preset if preset in ids else next((r["id"] for r in rows if r["signed_in"]), ids[0] if ids else None)
        root = config.get("root") if isinstance(config.get("root"), dict) else {}
        models = config.get("models") if isinstance(config.get("models"), dict) else {}
        codex = config.get("codex") if isinstance(config.get("codex"), dict) else {}
        text = lambda v: v if isinstance(v, str) else None  # noqa: E731
        return {
            "ok": True,
            "engines": rows,
            "default": default,
            "preset": {
                "engine": preset,
                "model": text(root.get("model")),
                "workers_default": text(models.get("default")),
                "workers_allow": [a for a in models.get("allow") or [] if isinstance(a, str)][:MAX_ALLOW],
                "child_model": text(codex.get("child_model")),
                "reasoning_effort": text(codex.get("reasoning_effort")),
                "web_search": text(codex.get("web_search")),
            },
            "web_search": list(WEB_SEARCH),
        }

    # ----- what the form sends back -----

    def apply(self, config: dict[str, Any], choice: Any) -> str | None:
        """Write an engine and model choice into a preset's config, in
        place. Returns the engine chosen (``None``: the preset's)."""
        if choice is None:
            return None
        if not isinstance(choice, dict) or set(choice) - {"engine", "model", "workers", "codex"}:
            raise HarnessError("harness: expected engine, model, workers and codex")
        root = config.get("root")
        if not isinstance(root, dict):
            raise HarnessError("harness: this preset has no root to configure")
        llms = config.get("llms") if isinstance(config.get("llms"), dict) else {}
        rows, preset = self._engines(config)
        known = {r["id"] for r in rows}
        engine = choice.get("engine")
        if engine is None:
            engine = preset if preset in known else None
        elif not isinstance(engine, str) or engine not in known:
            raise HarnessError("harness: that engine is not one this preset can run on here")
        catalogue = {name: self._models(name, llms) for name in known}
        everything = {e.id: e for entries in catalogue.values() for e in entries}

        if choice.get("engine") is not None:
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
            if not isinstance(codex, dict) or set(codex) - {"child_model", "reasoning_effort", "web_search"}:
                raise HarnessError("harness: codex takes child_model, reasoning_effort and web_search")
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
            config["codex"] = block
        return engine if choice.get("engine") is not None else None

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
