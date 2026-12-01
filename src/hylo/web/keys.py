"""The setup page's "API keys": which provider keys are set, where each
comes from and what uses it, and setting or removing one in hylo's own
user ``.env`` (the file ``hylo config set`` writes).

The value of a key never leaves this module: it is not returned, not
put in an error, not logged, and not kept anywhere but the file and
this process's environment (which a session started afterwards
inherits). The page learns only "set" or "not set".

Where a key comes from, in the order that decides (``hylo.env``):

  the process environment   what the hub was started with; it wins,
                            and cannot be changed from the page
  the project's .env        ``./.env`` where the hub was started; it
                            wins over hylo's own, so it is not changed
                            from the page either
  hylo's own .env           ``~/.config/hylo/.env``; set, replaced and
                            removed here

A change is for sessions started from then on: this process's
environment is updated with the file, and a session is a new process
that inherits it. Sessions already running keep what they started with.
"""

from __future__ import annotations

import os
import re
import threading
from typing import Any, Callable

from hylo import env as _env

NAME = re.compile(r"^[A-Z][A-Z0-9_]{1,63}\Z")
MAX_VALUE_CHARS = 4096
MAX_ROWS = 64

# The engines of the form's Harness row that read a provider's key.
PLAIN_ENGINE = "orchestral"
PROVIDER_LABELS = {"anthropic": "Anthropic", "openai": "OpenAI", "google": "Google", "groq": "Groq"}
SOURCES = {"process": "the hub's environment", "project": "the project's .env", "user": "hylo's own .env"}


class KeysError(ValueError):
    """A refused request. The message never holds a value."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def provider_keys() -> list[tuple[str, str, str]]:
    """``(variable, provider id, label)`` for each provider hylo knows
    that takes a key."""
    from hylo.llm import _PROVIDERS

    return [(spec["key_env"], pid, PROVIDER_LABELS.get(pid, pid)) for pid, spec in _PROVIDERS.items() if spec.get("key_env")]


def clean_extra(raw: Any, where: str, error: type[Exception]) -> dict[str, Any]:
    """A manifest's ``api_keys`` block: ``{"offer": [variables] | null,
    "extra": [{"env", "label", "purpose"}]}``. ``offer`` limits the pane
    to those variables, in that order (an empty list hides it);
    ``extra`` adds keys of the extension's own."""
    if not isinstance(raw, dict) or set(raw) - {"offer", "extra"}:
        raise error(f"{where} must be an object with offer and extra")
    offer = raw.get("offer")
    if offer is not None and (
        not isinstance(offer, list) or len(offer) > MAX_ROWS or len(set(map(str, offer))) != len(offer)
        or not all(isinstance(n, str) and NAME.match(n) for n in offer)
    ):
        raise error(f"{where}: offer must be a list of distinct variable names like PROVIDER_API_KEY")
    extra = raw.get("extra") or []
    if not isinstance(extra, list) or len(extra) > MAX_ROWS:
        raise error(f"{where}: extra must be a list")
    out, seen = [], set()
    for item in extra:
        if not isinstance(item, dict) or set(item) - {"env", "label", "purpose"}:
            raise error(f"{where}: each extra key is an object with env, label and purpose")
        name, label, purpose = item.get("env"), item.get("label"), item.get("purpose")
        if not isinstance(name, str) or not NAME.match(name) or name in seen:
            raise error(f"{where}: env must be a distinct variable name like PROVIDER_API_KEY")
        if not isinstance(label, str) or not label.strip() or len(label) > 60 or "\n" in label:
            raise error(f"{where}: {name} needs a label of one line")
        if purpose is not None and (not isinstance(purpose, str) or len(purpose) > 160 or "\n" in purpose):
            raise error(f"{where}: {name}'s purpose is one line")
        seen.add(name)
        out.append({"env": name, "label": label.strip(), "purpose": (purpose or "").strip()})
    return {"offer": list(offer) if offer is not None else None, "extra": out}


class Keys:
    """The rows of the pane and the two writes. ``preset_keys`` gives
    ``{variable: (label, [what names it])}`` from the presets' ``llms`` entries;
    ``subscription`` says whether an engine is signed in with a
    subscription, as far as is known without waiting."""

    def __init__(
        self,
        *,
        engines: list[str] | None = None,
        extra: list[dict[str, Any]] | None = None,
        offer: list[str] | None = None,
        preset_keys: Callable[[], dict[str, tuple[str, list[str]]]] | None = None,
        subscription: Callable[[str], bool | None] | None = None,
    ) -> None:
        self.engines = engines          # the harness policy's offer, or None for all
        self.extra = list(extra or [])
        self.offer = offer
        self._preset_keys = preset_keys or (lambda: {})
        self._subscription = subscription or (lambda _engine: None)
        self._lock = threading.Lock()

    # ----- what is listed -----

    def _known(self) -> list[dict[str, Any]]:
        rows: dict[str, dict[str, Any]] = {}
        plain = self.engines is None or PLAIN_ENGINE in self.engines
        claude = self.engines is None or "claude_agent" in self.engines
        for name, pid, label in provider_keys():
            uses, notes = [], []
            if plain:
                uses.append(f"the API keys harness, provider {pid}")
            if pid == "anthropic" and claude:
                uses.append("Claude Code, when it is not signed in with a subscription")
                if self._subscription("claude_agent"):
                    notes.append("Not used by Claude Code now: it is signed in with a subscription.")
            if pid == "openai" and (self.engines is None or "codex" in self.engines):
                notes.append("Never passed to Codex, which uses its own sign-in.")
            if uses or self.offer and name in self.offer:
                rows[name] = {"env": name, "label": label, "uses": uses, "notes": notes}
        try:
            named = self._preset_keys()
        except Exception:
            named = {}
        for name, (label, who) in sorted(named.items()):
            if not NAME.match(name):
                continue
            row = rows.setdefault(name, {"env": name, "label": str(label)[:40], "uses": [], "notes": []})
            row["uses"].extend(w for w in who[:4] if w not in row["uses"])
        for item in self.extra:
            row = rows.setdefault(item["env"], {"env": item["env"], "label": item["label"], "uses": [], "notes": []})
            row["label"] = item["label"]
            if item["purpose"]:
                row["uses"].insert(0, item["purpose"])
        if self.offer is not None:
            return [rows[n] for n in self.offer if n in rows]
        return list(rows.values())[:MAX_ROWS]

    @staticmethod
    def _source(name: str) -> str | None:
        """Where the value in force comes from, or None when unset."""
        if not os.environ.get(name):
            return None
        return _env.LOADED.get(name, "process")

    def listing(self) -> dict[str, Any]:
        try:
            stored = set(_env.list_user_env())
            writable = True
        except ImportError:
            stored, writable = set(), False
        rows = []
        for row in self._known():
            source = self._source(row["env"])
            rows.append({
                **row,
                "set": source is not None,
                "source": source,
                "source_text": SOURCES.get(source or "", ""),
                # Only hylo's own file is written; a value from elsewhere wins over it.
                "editable": writable and source in (None, "user"),
                "stored": row["env"] in stored,
            })
        path = str(_env.USER_ENV_PATH)
        home = os.path.expanduser("~")
        if path.startswith(home + os.sep):
            path = "~" + path[len(home):]
        return {"ok": True, "keys": rows, "writable": writable, "file": path,
                "effect": "Used by sessions started from now on."}

    # ----- the two writes -----

    def _editable(self, name: Any) -> str:
        if not isinstance(name, str) or not NAME.match(name) or name not in {r["env"] for r in self._known()}:
            raise KeysError("not one of the keys listed here")
        source = self._source(name)
        if source not in (None, "user"):
            raise KeysError(f"{name} comes from {SOURCES[source]}, which wins; change it there", 409)
        return name

    def set(self, name: Any, value: Any) -> dict[str, Any]:
        """Store ``value`` for ``name`` in hylo's own .env and put it in
        force for sessions started from now on."""
        with self._lock:
            name = self._editable(name)
            if not isinstance(value, str):
                raise KeysError("a key is text")
            value = value.strip()
            if not value:
                raise KeysError("the key is empty")
            if len(value) > MAX_VALUE_CHARS:
                raise KeysError(f"a key is at most {MAX_VALUE_CHARS} characters")
            if any(ch in value for ch in "\n\r\x00") or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
                raise KeysError("a key is one line, with no control characters")
            try:
                _env.set_user_env(name, value)
            except ImportError:
                raise KeysError("python-dotenv is not installed, so hylo's .env cannot be written", 501) from None
            except Exception:
                # Nothing of the failure is passed on: it may quote the line it was writing.
                raise KeysError("hylo's .env could not be written", 500) from None
            os.environ[name] = value
            _env.LOADED[name] = "user"
        return self.listing()

    def unset(self, name: Any) -> dict[str, Any]:
        """Remove ``name`` from hylo's own .env and from force."""
        with self._lock:
            name = self._editable(name)
            try:
                _env.unset_user_env(name)
            except ImportError:
                raise KeysError("python-dotenv is not installed, so hylo's .env cannot be written", 501) from None
            except Exception:
                raise KeysError("hylo's .env could not be written", 500) from None
            if _env.LOADED.get(name) == "user" or name not in _env.LOADED:
                os.environ.pop(name, None)
            _env.LOADED.pop(name, None)
        return self.listing()
