"""Signing in to an engine from the hub's setup page.

Some engines run on an account the engine's own CLI signs in to
(``claude`` for ``engine: claude_agent``, ``codex`` for
``engine: codex``). In a container there is no terminal to run that
login in and no browser for it to open, so the hub runs the CLI's own
login command, tells the page the link the CLI printed, and writes the
code the user pastes to the CLI's stdin.

What is fixed here, in code: each engine's status, login and logout
command lines, and the hosts its sign-in link may point to. Nothing a
request carries becomes part of a command line, an environment variable
or a path. A request names an engine and a method by id (looked up in
``ADAPTERS``) and supplies at most one thing, the one-time code or API
key, which is checked (printable ASCII, no whitespace, bounded) and
written once to the login process's stdin. It is not logged, not
returned, and not kept.

An API key is not a way to sign in to an account, so it is not among an
engine's sign-in methods, and no key is ever handed to an engine's own
command that stores one. hylo holds the key (the setup page's "API keys"
pane, ``hylo.web.keys``) and an engine falls back on it only when it is
not signed in to an account: ``access`` says which of the two a session
would run on. So that the account is seen, a status command is run
without the key in its environment (``Adapter.key_envs``): with one
there a CLI reports the key and hides the account.

What the page is told is extracted, never relayed: the CLI's output is
searched for a link and, where the flow has one, a code to type on the
provider's page. A sign-in that fails is likewise named from a short
list of reasons each engine is known to give (``Adapter.failures``):
the sentence and the next step shown are this file's, chosen by what
the output matched, and a failure that matches nothing is the one
generic sentence. The link must be ``https``, name a host on the
engine's list, and carry no credentials; otherwise the attempt fails
with a generic message. The raw output stays in memory until the
attempt ends and is never written anywhere.

The hub does not read or store a credential. The CLI stores the login
wherever it keeps it (a file under HOME, or the system keychain), with
the hub's privileges.

One attempt at a time per engine. An attempt's process runs in its own
process group, which is killed when it finishes, is cancelled, times
out, or the hub closes.
"""

from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import weakref
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from hylo.models import cli_version

ATTEMPT_TIMEOUT_S = 300.0      # a whole sign-in, start to finish
START_TIMEOUT_S = 30.0         # until the CLI has printed its link
STATUS_TIMEOUT_S = 20.0
STATUS_CACHE_S = 5.0
KILL_GRACE_S = 2.0
MAX_OUTPUT = 64 * 1024         # of the CLI's output kept while parsing
MAX_URL = 4096
MAX_CODE = 4096

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_URL = re.compile(r"https?://[^\s\"'<>\x1b]+", re.IGNORECASE)
# The one-time code or key: printable ASCII with no space or control.
_CODE = re.compile(r"^[\x21-\x7e]+\Z")

GENERIC_FAILURE = "The sign-in did not complete."
BAD_OUTPUT = "The engine's sign-in command did not give a usable sign-in link."


class LoginError(ValueError):
    """A request the sign-in refuses. Messages are fixed text: they
    never include anything the browser sent or the CLI printed."""

    def __init__(self, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Method:
    """One way to sign in: the arguments after the program name, and
    what the flow needs from the user."""

    id: str
    label: str
    args: tuple[str, ...]
    # The CLI prints a link to open.
    link: bool = True
    # The CLI prints a code to type on the provider's page.
    user_code: re.Pattern[str] | None = None
    # The CLI prints that code before the link, not after it.
    code_first: bool = False
    # The CLI waits for something on stdin, and what the page calls it.
    needs_code: bool = False
    code_label: str = "Code"


@dataclass(frozen=True)
class Failure:
    """A reason a sign-in is known to fail with: what in the CLI's output
    gives it away, the sentence shown for it, and what the user can do."""

    pattern: re.Pattern[str]
    message: str
    hint: str


@dataclass(frozen=True)
class Adapter:
    """An engine's CLI: fixed command lines and the link hosts allowed."""

    engine: str                      # hylo's engine name
    label: str
    program: str                     # found on PATH
    status_args: tuple[str, ...]
    logout_args: tuple[str, ...]
    hosts: frozenset[str]
    methods: tuple[Method, ...]            # ways to sign in to an account
    # The provider key hylo holds for this engine (a variable in its own
    # .env), used only when the engine is not signed in to an account.
    # ``key_envs``: every variable that would make the engine's status
    # command report a key and not the account; the status is read
    # without them, so it says what the account is.
    key_env: str = ""
    key_envs: tuple[str, ...] = ()
    failures: tuple[Failure, ...] = ()
    # ``engine``: an agent engine. ``hosting``: an account where code is kept,
    # which no session runs on; it is listed apart and is never an engine's choice.
    kind: str = "engine"

    def explain(self, output: str) -> tuple[str, str] | None:
        """``(sentence, next step)`` for a failed sign-in whose output
        matches a known reason; None for any other."""
        for failure in self.failures:
            if failure.pattern.search(output):
                return failure.message, failure.hint
        return None

    def method(self, method_id: Any) -> Method | None:
        return next((m for m in self.methods if m.id == method_id), None)

    def signed_in(self, code: int, stdout: str, stderr: str) -> tuple[bool, str]:
        """``(signed in, how)`` from a status run. ``how`` is one of a
        few fixed words, never the CLI's own text."""
        raise NotImplementedError


# ``how`` for an engine whose own sign-in is a key it stores itself, not an account.
KEY = "API key"


class _Claude(Adapter):
    def signed_in(self, code: int, stdout: str, stderr: str) -> tuple[bool, str]:
        try:
            data = json.loads(stdout)
        except ValueError:
            return False, ""
        if not isinstance(data, dict) or data.get("loggedIn") is not True:
            return False, ""
        how = {"claude.ai": "subscription", "console": "API billing", "api_key": KEY}.get(str(data.get("authMethod")), "")
        return True, how


class _Codex(Adapter):
    def signed_in(self, code: int, stdout: str, stderr: str) -> tuple[bool, str]:
        if code != 0:
            return False, ""
        text = (stdout + stderr).lower()
        if "not logged in" in text:
            return False, ""
        # A ChatGPT account is Codex's subscription sign-in; the word matches the other engine's.
        return True, "subscription" if "chatgpt" in text else KEY if "api key" in text else ""


class _ExitCode(Adapter):
    """A CLI whose status command exits with 0 when signed in."""

    def signed_in(self, code: int, stdout: str, stderr: str) -> tuple[bool, str]:
        return code == 0, ""


# Accounts where code is kept, signed in to with the host's own CLI. No
# session runs on one; what is signed in is whatever on this machine uses
# that CLI's login (a push the user asks for, an extension's own command).
# Each is tied to one host: the hostname is part of the fixed command line.
HOSTING: dict[str, Adapter] = {
    "github": _ExitCode(
        engine="github",
        label="GitHub",
        program="gh",
        status_args=("auth", "status", "--hostname", "github.com"),
        logout_args=("auth", "logout", "--hostname", "github.com"),
        hosts=frozenset({"github.com"}),
        methods=(
            Method(
                "device", "GitHub account",
                ("auth", "login", "--hostname", "github.com", "--git-protocol", "https", "--web", "--skip-ssh-key"),
                user_code=re.compile(r"(?<![A-Za-z0-9-])([A-Z0-9]{4}-[A-Z0-9]{4})(?![A-Za-z0-9-])"),
                code_first=True,
            ),
        ),
        # A token in the environment answers for the account in the status.
        key_envs=("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"),
        kind="hosting",
    ),
}


# Keyed by hylo's engine names (``root.engine`` in a config). The
# ``orchestral`` engine has no login: it reads provider API keys from
# hylo's own .env (``hylo config set``).
ADAPTERS: dict[str, Adapter] = {
    "claude_agent": _Claude(
        engine="claude_agent",
        label="Claude Code",
        program="claude",
        status_args=("auth", "status", "--json"),
        logout_args=("auth", "logout"),
        hosts=frozenset({"claude.ai", "platform.claude.com"}),
        methods=(
            Method("subscription", "Claude subscription", ("auth", "login", "--claudeai"), needs_code=True),
            # An account too: the Console's own sign-in page, billed by use. No key is typed.
            Method("console", "Anthropic Console account", ("auth", "login", "--console"), needs_code=True),
        ),
        key_env="ANTHROPIC_API_KEY",
        key_envs=("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"),
    ),
    "codex": _Codex(
        engine="codex",
        label="Codex",
        program="codex",
        status_args=("login", "status"),
        logout_args=("logout",),
        hosts=frozenset({"auth.openai.com"}),
        methods=(
            Method(
                "chatgpt", "ChatGPT account", ("login", "--device-auth"),
                user_code=re.compile(r"(?<![A-Za-z0-9-])([A-Z0-9]{4}-[A-Z0-9]{4,6})(?![A-Za-z0-9-])"),
            ),
        ),
        key_env="OPENAI_API_KEY",
        key_envs=("OPENAI_API_KEY", "CODEX_API_KEY"),
        failures=(
            Failure(
                re.compile(r"workspace admin to enable device code auth", re.IGNORECASE),
                "Please contact your workspace admin to enable device code authentication.",
                "Ask your ChatGPT workspace admin to enable device code authentication for Codex, or set an OpenAI API key below.",
            ),
        ),
    ),
}


def safe_link(text: str, hosts: frozenset[str]) -> str | None:
    """``text`` if it is an ``https`` link to one of ``hosts`` with no
    credentials in it and the default port; else ``None``."""
    if len(text) > MAX_URL or any(ord(c) < 0x21 or ord(c) > 0x7E for c in text):
        return None
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or parts.username is not None or parts.password is not None:
        return None
    if "@" in parts.netloc or port not in (None, 443):
        return None
    if (parts.hostname or "").lower() not in hosts:
        return None
    return text


def valid_code(code: Any) -> bool:
    return isinstance(code, str) and 0 < len(code) <= MAX_CODE and bool(_CODE.match(code))


TERMINAL = ("signed_in", "failed", "cancelled", "timed_out")


@dataclass
class _Attempt:
    adapter: Adapter
    method: Method
    proc: subprocess.Popen[bytes]
    deadline: float
    state: str = "starting"          # starting, waiting, verifying, then one of TERMINAL
    url: str | None = None
    user_code: str | None = None
    error: str | None = None
    hints: tuple[str, ...] = ()      # what the user can do about ``error``
    tail: bytearray = field(default_factory=bytearray)   # the end of the output, to name a failure by
    code_sent: bool = False
    output: bytearray = field(default_factory=bytearray)
    ready: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def public(self) -> dict[str, Any]:
        live = self.state in ("waiting", "verifying")
        return {
            "state": self.state,
            "method": self.method.id,
            # The link and the code to type are shown only while they
            # are of use.
            "url": self.url if live else None,
            "user_code": self.user_code if live else None,
            "needs_code": self.method.needs_code and self.state == "waiting" and not self.code_sent,
            "code_label": self.method.code_label,
            "error": self.error,
            "hints": list(self.hints),
            # Seconds until the attempt is given up on, while it waits.
            "expires_in": max(0, round(self.deadline - time.monotonic())) if live else None,
        }


_OPEN: "weakref.WeakSet[EngineLogins]" = weakref.WeakSet()


@atexit.register
def _close_all() -> None:
    for logins in list(_OPEN):
        logins.close()


class EngineLogins:
    """Engine sign-in state and attempts for one hub. ``path`` is where
    the CLIs are looked for (default: the process's PATH)."""

    def __init__(
        self,
        adapters: dict[str, Adapter] | None = None,
        *,
        path: str | None = None,
        attempt_timeout_s: float = ATTEMPT_TIMEOUT_S,
        start_timeout_s: float = START_TIMEOUT_S,
        hints: dict[str, list[str]] | None = None,
    ) -> None:
        # Engines, and the code-hosting accounts beside them (``Adapter.kind``).
        self._adapters = {**ADAPTERS, **HOSTING} if adapters is None else dict(adapters)
        # By engine: lines an extension adds under a failed sign-in.
        self.hints: dict[str, list[str]] = {k: list(v) for k, v in (hints or {}).items()}
        self._path = path
        self._attempt_timeout_s = attempt_timeout_s
        self._start_timeout_s = start_timeout_s
        self._lock = threading.Lock()
        self._attempts: dict[str, _Attempt] = {}
        self._status: dict[str, tuple[float, tuple[bool, str]]] = {}
        self._checking: set[str] = set()
        # Called with the engine's name after a sign-in or a sign-out.
        self.on_change: list[Any] = []
        self._closed = False
        _OPEN.add(self)

    # ----- reading -----

    def _program(self, adapter: Adapter) -> str | None:
        return shutil.which(adapter.program, path=self._path)

    def _adapter(self, engine: Any) -> Adapter:
        adapter = self._adapters.get(engine) if isinstance(engine, str) else None
        if adapter is None:
            raise LoginError("No such engine.")
        return adapter

    def _check(self, adapter: Adapter, program: str) -> tuple[bool, str]:
        """Run the engine's status command and record what it says."""
        try:
            # Without the key: with one in the environment a CLI reports the
            # key and hides the account, and the account is what is asked.
            env = {k: v for k, v in os.environ.items() if k not in adapter.key_envs}
            done = subprocess.run(
                [program, *adapter.status_args], stdin=subprocess.DEVNULL, capture_output=True,
                timeout=STATUS_TIMEOUT_S, env=env,
            )
            result = adapter.signed_in(
                done.returncode,
                done.stdout[:MAX_OUTPUT].decode("utf-8", "replace"),
                done.stderr[:MAX_OUTPUT].decode("utf-8", "replace"),
            )
        except (OSError, subprocess.SubprocessError):
            result = (False, "")
        cli_version(adapter.program, path=self._path)  # known by the time the state is
        with self._lock:
            self._status[adapter.engine] = (time.monotonic(), result)
        return result

    def _signed_in(self, adapter: Adapter, program: str, *, fresh: bool = False) -> tuple[bool, str]:
        """The state, waiting for the status command when it is not
        known or no longer fresh."""
        with self._lock:
            hit = self._status.get(adapter.engine)
        if hit and not fresh and time.monotonic() - hit[0] < STATUS_CACHE_S:
            return hit[1]
        return self._check(adapter, program)

    def _known(self, adapter: Adapter, program: str) -> tuple[bool, str] | None:
        """The state as last seen, without waiting; ``None`` when it has
        not been seen yet. A check is started in the background when
        there is none or it is no longer fresh, one at a time per engine."""
        with self._lock:
            hit = self._status.get(adapter.engine)
            fresh = hit is not None and time.monotonic() - hit[0] < STATUS_CACHE_S
            start = not fresh and adapter.engine not in self._checking and not self._closed
            if start:
                self._checking.add(adapter.engine)
        if start:
            def work() -> None:
                try:
                    self._check(adapter, program)
                finally:
                    with self._lock:
                        self._checking.discard(adapter.engine)
            threading.Thread(target=work, name=f"hylo-status-{adapter.engine}", daemon=True).start()
        return hit[1] if hit else None

    def recent(self, engine: Any, *, max_age_s: float) -> dict[str, Any]:
        """One engine's row for a caller that needs an answer: the state
        as last seen when that was within ``max_age_s`` (a fresher one is
        fetched in the background), else the status command is waited
        for. A sign-in or sign-out made through the hub forgets the old
        state, so the next answer is always the new one."""
        adapter = self._adapter(engine)
        with self._lock:
            hit = self._status.get(adapter.engine)
        if hit is not None and time.monotonic() - hit[0] <= max_age_s:
            return self.engine(engine, wait=False)
        return self.engine(engine, fresh=True)

    def warm(self) -> None:
        """Start a status check for every installed engine."""
        for adapter in self._adapters.values():
            program = self._program(adapter)
            if program is not None:
                self._known(adapter, program)

    def engine(self, engine: Any, *, fresh: bool = False, wait: bool = True) -> dict[str, Any]:
        """One engine's row. With ``wait`` false nothing is waited for:
        a state not seen yet is reported as ``checking``."""
        adapter = self._adapter(engine)
        program = self._program(adapter)
        row: dict[str, Any] = {
            "id": adapter.engine,
            "label": adapter.label,
            "kind": adapter.kind,
            "installed": program is not None,
            # What the program says its version is, once it has been asked.
            "version": None,
            "signed_in": False,
            "how": "",
            "checking": False,
            "methods": [{"id": m.id, "label": m.label} for m in adapter.methods],
            "attempt": None,
        }
        if program is None:
            return row
        row["version"] = cli_version(adapter.program, path=self._path, wait=wait)
        with self._lock:
            attempt = self._attempts.get(adapter.engine)
        if attempt is not None:
            row["attempt"] = attempt.public()
        if attempt is None or attempt.state in TERMINAL:
            if wait:
                row["signed_in"], row["how"] = self._signed_in(adapter, program, fresh=fresh)
            else:
                known = self._known(adapter, program)
                if known is None:
                    row["checking"] = True
                else:
                    row["signed_in"], row["how"] = known
        return row

    def any_installed(self) -> bool:
        return any(self._program(a) is not None for a in self._adapters.values())

    def listing(self, *, wait: bool = False) -> dict[str, Any]:
        """Every engine's row, at once: what is known now."""
        rows = [self.engine(name, wait=wait) for name in self._adapters]
        return {
            "ok": True,
            "engines": [r for r in rows if r["kind"] == "engine"],
            "hosting": [r for r in rows if r["kind"] == "hosting"],
            "any_installed": any(r["installed"] for r in rows),
        }

    # ----- an attempt -----

    def start(self, engine: Any, method_id: Any = None) -> dict[str, Any]:
        """Run the engine's login command and wait until it has given
        its link (or is ready for a key)."""
        adapter = self._adapter(engine)
        method = adapter.methods[0] if method_id is None else adapter.method(method_id)
        if method is None:
            raise LoginError("No such sign-in method.")
        program = self._program(adapter)
        if program is None:
            raise LoginError("This engine's command-line program is not installed.")
        with self._lock:
            if self._closed:
                raise LoginError("The hub is shutting down.", status=409)
            current = self._attempts.get(adapter.engine)
            if current is not None and current.state not in TERMINAL:
                raise LoginError("A sign-in for this engine is already under way.", status=409)
            try:
                proc = subprocess.Popen(
                    [program, *method.args],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    start_new_session=True,     # its own process group, to kill as one
                )
            except OSError as exc:
                raise LoginError("The engine's sign-in command could not be run.", status=500) from exc
            attempt = _Attempt(adapter, method, proc, time.monotonic() + self._attempt_timeout_s)
            self._attempts[adapter.engine] = attempt
        threading.Thread(target=self._read, args=(attempt,), name=f"hylo-login-{adapter.engine}", daemon=True).start()
        threading.Thread(target=self._watch, args=(attempt,), name=f"hylo-login-watch-{adapter.engine}", daemon=True).start()
        if not attempt.ready.wait(self._start_timeout_s):
            self._finish(attempt, "failed", BAD_OUTPUT)
        return self.engine(adapter.engine)

    def _read(self, attempt: _Attempt) -> None:
        """Collect the CLI's output and pick the link and code out of it."""
        stream = attempt.proc.stdout
        assert stream is not None
        if not attempt.method.link:
            self._ready(attempt)
        try:
            while True:
                chunk = os.read(stream.fileno(), 4096)
                if not chunk:
                    break
                with attempt.lock:
                    attempt.tail += chunk
                    del attempt.tail[:-MAX_OUTPUT]
                    if attempt.state != "starting":
                        continue        # keep draining so the CLI never blocks on a full pipe
                    attempt.output += chunk
                    del attempt.output[:-MAX_OUTPUT]
                    text = _ANSI.sub("", attempt.output.decode("utf-8", "replace"))
                self._parse(attempt, text)
        except OSError:
            pass
        code = attempt.proc.wait()
        if code == 0 and attempt.state != "starting":
            self._finish(attempt, "signed_in", None)
            return
        # A reason the engine is known to give is named, with what to do;
        # any other failure is the one generic sentence.
        with attempt.lock:
            said = _ANSI.sub("", attempt.tail.decode("utf-8", "replace"))
        known = attempt.adapter.explain(said) if code != 0 else None
        if known is not None:
            self._finish(attempt, "failed", known[0], hints=(known[1],))
        else:
            self._finish(attempt, "failed", BAD_OUTPUT if code == 0 else GENERIC_FAILURE)

    def _parse(self, attempt: _Attempt, text: str) -> None:
        method, adapter = attempt.method, attempt.adapter
        if not method.link:
            return
        found = _URL.search(text)
        if found is None or found.end() == len(text):
            return      # none yet, or its end may still be on the way
        link = safe_link(found.group(0), adapter.hosts)
        if link is None:
            self._finish(attempt, "failed", BAD_OUTPUT)
            return
        user_code = None
        if method.user_code is not None:
            match = method.user_code.search(text[:found.start()] if method.code_first else text[found.end():])
            if match is None:
                return      # the code comes after the link (or, for some, before it)
            user_code = match.group(1)
        with attempt.lock:
            if attempt.state != "starting":
                return
            attempt.url, attempt.user_code = link, user_code
            attempt.output.clear()
        self._ready(attempt)

    def _ready(self, attempt: _Attempt) -> None:
        with attempt.lock:
            if attempt.state == "starting":
                attempt.state = "waiting"
        attempt.ready.set()

    def _watch(self, attempt: _Attempt) -> None:
        while attempt.state not in TERMINAL:
            if time.monotonic() >= attempt.deadline:
                self._finish(attempt, "timed_out", "The sign-in took too long and was stopped.")
                return
            time.sleep(0.1)

    def _finish(self, attempt: _Attempt, state: str, error: str | None, *, hints: tuple[str, ...] = ()) -> None:
        """Move to a final state (once), forget what was read, and make
        sure nothing of the process is left."""
        with attempt.lock:
            if attempt.state in TERMINAL:
                return
            attempt.state, attempt.error = state, error
            if state in ("failed", "timed_out"):
                attempt.hints = (*hints, *self.hints.get(attempt.adapter.engine, ()))
            attempt.url = attempt.user_code = None
            attempt.output.clear()
            attempt.tail.clear()
        attempt.ready.set()
        _kill_group(attempt.proc)
        with self._lock:
            self._status.pop(attempt.adapter.engine, None)
        if state == "signed_in":
            self._changed(attempt.adapter.engine)

    def _changed(self, engine: str) -> None:
        for call in list(self.on_change):
            try:
                call(engine)
            except Exception:
                pass

    def submit(self, engine: Any, code: Any) -> dict[str, Any]:
        """Write the pasted code (or key) to the login's stdin, once."""
        adapter = self._adapter(engine)
        with self._lock:
            attempt = self._attempts.get(adapter.engine)
        if attempt is None or attempt.state != "waiting" or not attempt.method.needs_code:
            raise LoginError("No sign-in is waiting for a code.", status=409)
        if not valid_code(code):
            raise LoginError("That does not look like a code: it must be plain characters with no spaces.")
        with attempt.lock:
            if attempt.state != "waiting" or attempt.code_sent:
                raise LoginError("No sign-in is waiting for a code.", status=409)
            attempt.code_sent = True
            attempt.state = "verifying"
        try:
            stdin = attempt.proc.stdin
            assert stdin is not None
            stdin.write(code.encode("ascii") + b"\n")
            stdin.flush()
            stdin.close()
        except (OSError, ValueError):
            self._finish(attempt, "failed", GENERIC_FAILURE)
        return self.engine(adapter.engine)

    def cancel(self, engine: Any) -> dict[str, Any]:
        adapter = self._adapter(engine)
        with self._lock:
            attempt = self._attempts.get(adapter.engine)
        if attempt is not None:
            self._finish(attempt, "cancelled", None)
        return self.engine(adapter.engine)

    def logout(self, engine: Any) -> dict[str, Any]:
        adapter = self._adapter(engine)
        program = self._program(adapter)
        if program is None:
            raise LoginError("This engine's command-line program is not installed.")
        with self._lock:
            attempt = self._attempts.get(adapter.engine)
        if attempt is not None and attempt.state not in TERMINAL:
            raise LoginError("A sign-in for this engine is under way; cancel it first.", status=409)
        try:
            subprocess.run(
                [program, *adapter.logout_args], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=STATUS_TIMEOUT_S,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise LoginError("The engine's sign-out command could not be run.", status=500) from exc
        with self._lock:
            self._attempts.pop(adapter.engine, None)
            self._status.pop(adapter.engine, None)
        self._changed(adapter.engine)
        return self.engine(adapter.engine, fresh=True)

    # ----- what a session on this engine would run on -----

    def access(self, engine: Any, *, wait: bool = True) -> dict[str, Any]:
        """What a session on ``engine`` would be paid by:
        ``{"mode", "key", "label"}``. ``mode`` is ``account`` (signed in
        to one: a key is never used), ``key`` (not signed in to an
        account, or the state could not be read, and a key is set; ``key``
        names it), ``none`` (neither) or ``unknown`` (not installed, or
        not read yet and no key)."""
        adapter = self._adapter(engine)
        out: dict[str, Any] = {"mode": "unknown", "key": None, "label": adapter.label, "checking": False}
        try:
            row = self.engine(engine, wait=wait)
        except Exception:
            row = {"installed": True, "signed_in": False, "how": "", "checking": True}
        if not row.get("installed"):
            return out
        out["checking"] = bool(row.get("checking"))
        if row.get("signed_in") and row.get("how") != KEY:
            return {**out, "mode": "account"}
        if row.get("signed_in"):
            # A key the engine stores itself (given to its own command, outside hylo).
            return {**out, "mode": "key", "key": f"the key {adapter.label} stores itself"}
        held = next((name for name in adapter.key_envs if os.environ.get(name)), None)
        if held is not None:
            return {**out, "mode": "key", "key": held}
        if not row.get("checking") and row.get("attempt") is None:
            out["mode"] = "none"
        elif not row.get("checking") and row["attempt"].get("state") in TERMINAL:
            out["mode"] = "none"
        return out

    def close(self) -> None:
        """Stop every attempt (the hub is closing)."""
        with self._lock:
            self._closed = True
            attempts = list(self._attempts.values())
        for attempt in attempts:
            self._finish(attempt, "cancelled", None)


def _kill_group(proc: subprocess.Popen[bytes]) -> None:
    """End the login process and everything it started."""
    def signal_group(sig: int) -> bool:
        try:
            os.killpg(proc.pid, sig)     # the process leads its own group
            return True
        except (ProcessLookupError, PermissionError):
            return False

    for pipe in (proc.stdin,):
        try:
            if pipe is not None:
                pipe.close()
        except OSError:
            pass
    if not signal_group(signal.SIGTERM):
        return
    deadline = time.monotonic() + KILL_GRACE_S
    while time.monotonic() < deadline:
        if proc.poll() is not None and not signal_group(0):
            return
        time.sleep(0.05)
    signal_group(signal.SIGKILL)
    try:
        proc.wait(timeout=KILL_GRACE_S)
    except subprocess.TimeoutExpired:
        pass
