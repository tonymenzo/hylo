"""Problem reports: the address a "Report a problem" link opens.

An extension can name where its problems are reported (``report`` in its
manifest, ``hylo.web.ext``): the page of a tracker that opens a new issue
and takes its ``title`` and ``body`` as query parameters. The hub builds
that address here, with a body the user fills in and reads on the
tracker's own page before submitting it. Nothing is sent from here:
the address is handed to the page, which opens it in a new tab.

The body is a short template (what happened, what was expected, the
steps), then, when the link sits beside an error, that error, then a
collapsed "Environment": versions, the browser, the hub's platform, and
the setup check's rows that are not in place. It never holds a session's
request, messages or files, and everything that comes from outside this
module (an error, a check's detail) goes through ``scrub`` first, which
takes out file paths, addresses, e-mail addresses, keys and tokens.

The whole address is kept under ``MAX_URL`` characters, since trackers
and browsers cut or refuse longer ones: the environment is shortened
first, then the error; the template is never cut.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Iterable
from urllib.parse import quote

MAX_URL = 6000
MAX_ERROR = 1500          # characters of an error kept, after scrubbing
MAX_DETAIL = 160          # of one setup row's detail
MAX_ROWS = 20             # setup rows listed
MAX_TITLE = 100

PATH = "<path>"
URL = "<url>"
EMAIL = "<email>"
SECRET = "<redacted>"
ID = "<id>"
IP = "<ip>"
USER = "<user>"
HOST = "<host>"

# ---------- scrub ----------

# What is not text: control characters other than the line break and the
# tab, and the characters that reorder text on screen.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f‎‏‪-‮⁦-⁩]")

_PEM = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.S)
_URL_RE = re.compile(r"\b([A-Za-z][A-Za-z0-9+.-]{1,15})://([^\s/?#<>\"'`]*)([^\s<>\"'`]*)")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
_AUTH_RE = re.compile(r"(?i)\b(bearer|basic)(\s+)[A-Za-z0-9._~+/=-]{8,}")
# A name that says it holds a secret, then = or :, then its value.
_ASSIGN_RE = re.compile(
    r"(?i)([A-Za-z0-9_.-]*(?:token|secret|passw(?:or)?d|pwd|api[_-]?key|apikey|access[_-]?key|private[_-]?key"
    r"|auth|credentials?|cookie|session[_-]?id|signature)[A-Za-z0-9_.-]*)"
    r"([\"']?[ \t]*[:=][ \t]*)(\"[^\"\n]*\"|'[^'\n]*'|[^\s,;&)\]}]+)"
)
# Keys and tokens by their published prefixes.
_PREFIXED = re.compile(
    r"\b(?:sk-(?:ant-|proj-|live-|test-)?[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|glpat-[A-Za-z0-9_-]{16,}|xox[abposr]-[A-Za-z0-9-]{10,}|A[KS]IA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}"
    r"|hf_[A-Za-z0-9]{20,}|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})"
)
# Paths. A home folder's name may hold spaces, so it is taken to the next
# separator; any other path ends at a space. A path stands after a
# space, a quote, a bracket, "=" or ":", not inside a word ("and/or").
_WIN_HOME = re.compile(r"(?i)\b[a-z]:[\\/](?:users|documents and settings)[\\/][^\\/\n]+[^\s\"'<>|]*")
_WIN_PATH = re.compile(r"\b[A-Za-z]:[\\/][^\s\"'<>|]*")
_UNC = re.compile(r"\\\\[A-Za-z0-9._$-]+\\[^\s\"'<>|]*")
_HOME = re.compile(r"(^|[^\w.~/\\-])((?:/var|/export)?/(?:Users|home)/[^/\n]+[^\s\"'<>]*)")
_TILDE = re.compile(r"(^|[^\w/\\~-])(~[A-Za-z0-9._-]*/[^\s\"'<>]*)")
# Two segments at least: "/login" (a command an error names) stays.
_POSIX = re.compile(r"(^|[^\w.~/\\-])(/[A-Za-z0-9._@%+~-][^\s\"'<>(){}\[\]|,;/]*(?:/[^\s\"'<>(){}\[\]|,;]+)+/?)")
_UUID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_IPV4 = re.compile(r"\b(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\b")
_RUN = re.compile(r"[A-Za-z0-9+/_=-]{20,}")
_HELD = re.compile(r"\x00(\d+)\x00")
_PATHLIKE = re.compile(r"^(?:/|[A-Za-z]:[\\/]|\\\\)")
_TRAILING = ".,:;!?)]}'\""


def _opaque(run: str) -> bool:
    """Whether a run of letters, digits and ``+/_=-`` looks like a key,
    a token or a digest rather than a word or a name: it holds a digit
    (or ``+``/``=``, which only encodings use) and letters, and has
    letters of both cases or one piece of 16 or more characters.
    A model's name ("model-4-5-20250929") is none of these."""
    letters = sum(ch.isalpha() for ch in run)
    if not letters or not any(ch.isdigit() or ch in "+=" for ch in run):
        return False
    mixed = any(ch.isupper() for ch in run) and any(ch.islower() for ch in run)
    longest = max(len(piece) for piece in re.split(r"[-_./+=]", run))
    return mixed or longest >= 16


def _public_host(host: str) -> bool:
    labels = host.lower().split(".")
    return (
        len(labels) >= 2 and all(re.fullmatch(r"(?!-)[a-z0-9-]{1,63}(?<!-)", label) for label in labels)
        and not labels[-1].isdigit() and labels[-1] not in ("localhost", "local", "internal", "lan", "home", "corp")
    )


def scrub(text: Any, *, secrets: Iterable[str] = (), words: Iterable[str] = (), limit: int | None = None) -> str:
    """``text`` with what could identify a person or open an account taken
    out. Each kind is replaced by a mark that says what was there:

    - an exact string given in ``secrets``: ``<redacted>``, or, when it is
      a folder (``/...``, ``C:\\...``), ``<path>`` with the rest of the
      path after it; one in ``words`` (a user or machine name), as a
      whole word: ``<user>``
    - a private key block, a key or token by its prefix (``sk-``, ``ghp_``,
      ``AKIA``, a JWT...), the value after ``Bearer``/``Basic``, and the
      value of anything named like a secret (``API_KEY=...``,
      ``"token": "..."``): ``<redacted>``
    - an address with a scheme: ``<url>``, except ``http(s)`` on a public
      host, which keeps the scheme and the host (``https://example.org/...``)
    - an e-mail address: ``<email>``
    - a file path of two segments or more, POSIX or Windows, a home folder
      (a name with spaces too), ``~/...``: ``<path>``
    - a UUID: ``<id>``; an IPv4 address other than loopback: ``<ip>``
    - any other run of 20 or more letters, digits and ``+/_=-`` that
      looks like a key or a digest (see ``_opaque``): ``<redacted>``

    Control characters (but the line break and the tab) and the
    characters that reorder text are dropped. ``limit`` keeps the head
    and the tail of a longer result."""
    text = "" if text is None else str(text)
    text = _CONTROL.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    held: list[str] = []

    def hold(mark: str) -> str:
        held.append(mark)
        return f"\x00{len(held) - 1}\x00"

    def path(prefix: str, found: str) -> str:
        tail = ""
        while found and found[-1] in _TRAILING:
            tail, found = found[-1] + tail, found[:-1]
        return prefix + hold(PATH) + tail

    for secret in sorted({s for s in secrets if isinstance(s, str) and len(s) >= 6}, key=len, reverse=True):
        if _PATHLIKE.match(secret):
            # A folder (the home folder, the store): it and whatever path goes on from it, as one.
            text = re.sub(re.escape(secret) + r"[^\s\"'<>]*", lambda m: path("", m.group(0)), text)
        else:
            text = text.replace(secret, hold(SECRET))
    text = _PEM.sub(lambda m: hold(SECRET), text)

    def url(m: re.Match[str]) -> str:
        scheme, whole, tail = m.group(1), m.group(2) + m.group(3), ""
        while whole and whole[-1] in _TRAILING:
            tail, whole = whole[-1] + tail, whole[:-1]
        authority, rest = re.match(r"([^/?#]*)(.*)", whole, re.S).groups()
        host = authority.rsplit(":", 1)[0] if authority.count(":") == 1 else authority
        if scheme.lower() in ("http", "https") and "@" not in authority and _public_host(host):
            return hold(f"{scheme.lower()}://{host.lower()}" + ("/..." if rest.strip("/") else "")) + tail
        return hold(URL) + tail

    text = _URL_RE.sub(url, text)
    text = _EMAIL_RE.sub(lambda m: hold(EMAIL), text)
    text = _AUTH_RE.sub(lambda m: m.group(1) + m.group(2) + hold(SECRET), text)

    def assign(m: re.Match[str]) -> str:
        value = m.group(3)
        if value.isdigit() or value.lower() in ("true", "false", "none", "null", "required", "missing", "set", "unset", "bearer", "basic"):
            return m.group(0)
        return m.group(1) + m.group(2) + hold(SECRET)

    text = _ASSIGN_RE.sub(assign, text)
    text = _PREFIXED.sub(lambda m: hold(SECRET), text)

    text = _WIN_HOME.sub(lambda m: path("", m.group(0)), text)
    text = _UNC.sub(lambda m: path("", m.group(0)), text)
    text = _WIN_PATH.sub(lambda m: path("", m.group(0)), text)
    text = _HOME.sub(lambda m: path(m.group(1), m.group(2)), text)
    text = _TILDE.sub(lambda m: path(m.group(1), m.group(2)), text)
    text = _POSIX.sub(lambda m: path(m.group(1), m.group(2)), text)

    for word in sorted({w for w in words if isinstance(w, str) and len(w) >= 3}, key=len, reverse=True):
        text = re.sub(rf"(?<![\w.-]){re.escape(word)}(?![\w-])", lambda m: hold(USER), text)
    text = _UUID.sub(lambda m: hold(ID), text)

    def ip(m: re.Match[str]) -> str:
        parts = [int(p) for p in m.groups()]
        if any(p > 255 for p in parts) or parts[0] == 127 or parts == [0, 0, 0, 0]:
            return m.group(0)
        return hold(IP)

    text = _IPV4.sub(ip, text)
    text = _RUN.sub(lambda m: hold(SECRET) if _opaque(m.group(0)) else m.group(0), text)
    text = _HELD.sub(lambda m: held[int(m.group(1))], text)
    if limit is not None and len(text) > limit:
        head = limit // 3
        text = text[:head].rstrip() + "\n...\n" + text[len(text) - (limit - head - 5):].lstrip()
    return text


# ---------- the address ----------


def issue_url(base: str, title: str, body: str) -> str:
    """``base`` with ``title`` and ``body`` as query parameters, every
    character outside the unreserved set percent-encoded."""
    return f"{base}?title={quote(title, safe='')}&body={quote(body, safe='')}"


TEMPLATE = (
    "<!-- Fill in the three sections below. Everything after them was added by {who}: "
    "it holds no file paths, keys or session content. Please read it before you submit. -->\n\n"
    "### What happened\n\n\n\n"
    "### What you expected\n\n\n\n"
    "### Steps to reproduce\n\n1. \n"
)


def code_span(text: str) -> str:
    """Text as one inline code span: a tracker's Markdown would read ``<path>`` outside
    code as markup and show nothing."""
    text = " ".join(text.replace("`", "'").split())
    return f"`{text}`" if text else ""


def _fence(text: str) -> str:
    fence = "```"
    while fence in text:
        fence += "`"
    return f"{fence}text\n{text}\n{fence}"


def build(
    base: str,
    *,
    who: str,
    title: str = "",
    error: str | None = None,
    environment: list[str] | None = None,
    rows: list[str] | None = None,
    limit: int = MAX_URL,
) -> str:
    """The address of a new issue. ``error`` (already scrubbed) is shown
    in a block of its own; ``environment`` are list items and ``rows`` the
    setup check's rows not in place, both already scrubbed and formatted.
    When the address would be longer than ``limit``: the setup rows go
    first, from the last, then the other environment lines, then the error
    is cut. The template is kept whole."""
    environment, rows = list(environment or []), list(rows or [])
    error = error or ""
    title = " ".join(title.split())[:MAX_TITLE]

    def body(env: list[str], rows: list[str], dropped: int, error: str) -> str:
        out = TEMPLATE.format(who=who)
        if error:
            out += "\n### Error\n\n" + _fence(error) + "\n"
        lines = list(env)
        if rows or dropped:
            lines += ["Setup check, not in place:"] + [f"  - {r}" for r in rows]
            if dropped:
                lines.append(f"  - and {dropped} more")
        if lines:
            out += "\n<details>\n<summary>Environment</summary>\n\n" + "\n".join(f"- {l}" if not l.startswith("  ") else l for l in lines) + "\n\n</details>\n"
        return out

    dropped = 0
    while True:
        url = issue_url(base, title, body(environment, rows, dropped, error))
        if len(url) <= limit:
            return url
        if rows:
            rows.pop()
            dropped += 1
        elif dropped:
            dropped = 0          # the "and N more" line goes too
        elif environment:
            environment.pop()
        elif error:
            # Cut the error to what fits, keeping its start.
            over = len(url) - limit
            keep = max(0, len(error) - over // 3 - 20)   # an encoded character is up to 9 long
            error = error[:keep].rstrip() + ("\n..." if keep else "")
            if not keep:
                error = ""
        elif title:
            title = ""
        else:
            return url


# ---------- what the browser says it is ----------

_CLIENT_WORD = re.compile(r"^[A-Za-z][A-Za-z0-9 .()_-]{0,31}\Z")


def client_word(value: Any) -> str | None:
    """A browser's or a system's name as the page reports it (``Firefox
    128``, ``macOS``), or ``None`` for anything else."""
    return value.strip() if isinstance(value, str) and _CLIENT_WORD.match(value.strip()) else None


def doctor_rows(rows: list[dict[str, Any]], clean: Callable[..., str]) -> list[str]:
    """The setup check's rows that are not in place, required ones first:
    each as its name, group, whether it is required, and its detail run
    through ``clean`` (``scrub`` with the hub's own secrets, taking
    ``limit``)."""
    out = []
    bad = [r for r in rows if not r.get("ok")]
    for row in sorted(bad, key=lambda r: not r.get("required", True))[:MAX_ROWS]:
        where = ", ".join(p for p in (str(row.get("group") or ""), "" if row.get("required", True) else "optional") if p)
        name = code_span(clean(str(row.get("name") or ""))[:80])
        detail = code_span(clean(str(row.get("detail") or ""), limit=MAX_DETAIL))
        out.append(f"{name}{f' ({where})' if where else ''}{': ' + detail if detail else ''}")
    if len(bad) > MAX_ROWS:
        out.append(f"and {len(bad) - MAX_ROWS} more")
    return out
