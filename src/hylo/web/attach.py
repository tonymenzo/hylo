"""Files a user attaches to a message in the web UI.

An attachment is written into the agent's sandbox, in ``inbox/``, and
the message the agent receives names it by path, so the agent reads it
with its own tools. Nothing is executed, unpacked or rendered here: the
bytes go to disk as they came.

The name the browser gives is only a suggestion. ``safe_name`` reduces
it to a plain file name (no separators, no leading dot, no control
characters, bounded length), a name already taken gets a number, and
the file is created with ``O_EXCL`` and ``O_NOFOLLOW`` inside an inbox
directory that, once resolved, must still be inside the sandbox.
"""

from __future__ import annotations

import os
import re
import secrets
import unicodedata
from pathlib import Path
from typing import Any, BinaryIO

INBOX = "inbox"
MAX_FILE_BYTES = 50 * 1024 * 1024        # one attachment
MAX_MESSAGE_BYTES = 200 * 1024 * 1024    # all attachments of one message
MAX_PER_MESSAGE = 20
MAX_NAME = 120
CHUNK = 256 * 1024
# The line that opens the list of attachments at the end of a message.
# The chat reads it back (in a replay too) to show them as files.
HEADER = "Attached files, in your working directory:"
_LINE = re.compile(r"^- (inbox/[^/\n]+) \((\d+) bytes\)\Z")


class AttachError(ValueError):
    """An attachment the server refuses. ``status`` is the HTTP status."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def safe_name(name: Any) -> str:
    """A plain file name made from what the browser sent: the last path
    component, letters, digits and ``._-()+`` kept, anything else an
    underscore, no leading dots, at most ``MAX_NAME`` characters with
    the extension kept."""
    if not isinstance(name, str):
        name = ""
    name = unicodedata.normalize("NFC", name).replace("\\", "/").split("/")[-1]
    kept = "".join(c if (c.isalnum() or c in "._-()+") else "_" for c in name)
    kept = re.sub(r"_+", "_", kept).lstrip("._- ").rstrip("._ ")
    if not kept:
        return "file"
    stem, dot, ext = kept.rpartition(".")
    if dot and stem and 0 < len(ext) <= 12:
        return stem[: MAX_NAME - len(ext) - 1] + "." + ext
    return kept[:MAX_NAME]


def inbox_dir(sandbox: Path, *, create: bool = False) -> Path:
    """``<sandbox>/inbox``, refused when it is (or resolves to)
    anything but a directory inside the sandbox."""
    base = sandbox.resolve()
    inbox = base / INBOX
    if create:
        base.mkdir(parents=True, exist_ok=True)
        try:
            inbox.mkdir(exist_ok=True)
        except OSError as exc:
            raise AttachError("the inbox folder cannot be created") from exc
    if inbox.is_symlink() or not inbox.is_dir() or inbox.resolve() != inbox or base not in inbox.resolve().parents:
        raise AttachError("the inbox is not a folder inside this agent's workspace")
    return inbox


def store(sandbox: Path, name: Any, stream: BinaryIO, length: int, *, limit: int = MAX_FILE_BYTES) -> dict[str, Any]:
    """Write ``length`` bytes of ``stream`` to a new file in the inbox,
    a chunk at a time. Returns ``{path, name, size}`` with ``path``
    relative to the sandbox."""
    if length < 0:
        raise AttachError("bad Content-Length")
    if length > limit:
        raise AttachError(f"larger than {limit // (1024 * 1024)} MB", 413)
    inbox = inbox_dir(sandbox, create=True)
    wanted = safe_name(name)
    part = inbox / f".upload-{secrets.token_hex(8)}.part"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(part, flags, 0o644)
    except OSError as exc:
        raise AttachError("the file could not be written") from exc
    try:
        left = length
        with os.fdopen(fd, "wb") as out:
            while left > 0:
                chunk = stream.read(min(CHUNK, left))
                if not chunk:
                    raise AttachError("the upload ended early")
                out.write(chunk)
                left -= len(chunk)
        final = _claim(inbox, wanted)
        os.replace(part, final)
    except BaseException:
        try:
            part.unlink()
        except OSError:
            pass
        raise
    return {"ok": True, "path": f"{INBOX}/{final.name}", "name": final.name, "size": length}


def _claim(inbox: Path, name: str) -> Path:
    """Reserve ``name`` in the inbox, or ``name-2``, ``name-3``, ... when
    it is taken (an empty file, created exclusively)."""
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem:
        stem, ext = name, ""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    for n in range(1, 1000):
        candidate = name if n == 1 else f"{stem}-{n}" + (f".{ext}" if ext else "")
        try:
            os.close(os.open(inbox / candidate, flags, 0o644))
            return inbox / candidate
        except FileExistsError:
            continue
        except OSError as exc:
            raise AttachError("the file could not be written") from exc
    raise AttachError("too many files with that name")


def check(sandbox: Path, paths: Any, *, limit: int = MAX_MESSAGE_BYTES) -> list[tuple[str, int]]:
    """The attachments a message names, as ``(path, size)``: each must
    be ``inbox/<plain name>`` and a file in this sandbox's inbox."""
    if paths is None:
        return []
    if not isinstance(paths, list) or len(paths) > MAX_PER_MESSAGE:
        raise AttachError(f"attachments must be a list of at most {MAX_PER_MESSAGE} paths")
    if not paths:
        return []
    inbox = inbox_dir(sandbox)
    out: list[tuple[str, int]] = []
    total = 0
    for rel in paths:
        name = rel[len(INBOX) + 1:] if isinstance(rel, str) and rel.startswith(INBOX + "/") else None
        if not name or name != safe_name(name) or name in {p.split("/", 1)[1] for p, _ in out}:
            raise AttachError("an attachment is not a file in the inbox")
        path = inbox / name
        try:
            if path.is_symlink() or not path.is_file() or path.resolve().parent != inbox:
                raise AttachError("an attachment is not a file in the inbox")
            size = path.stat().st_size
        except OSError as exc:
            raise AttachError("an attachment is not a file in the inbox") from exc
        total += size
        if total > limit:
            raise AttachError(f"the attachments together are larger than {limit // (1024 * 1024)} MB", 413)
        out.append((f"{INBOX}/{name}", size))
    return out


def with_attachments(body: Any, items: list[tuple[str, int]]) -> Any:
    """The message an agent receives: the text, then the attachments
    by path."""
    if not items:
        return body
    if not isinstance(body, str):
        raise AttachError("a message with attachments must be text")
    lines = "\n".join(f"- {path} ({size} bytes)" for path, size in items)
    return f"{body.rstrip()}\n\n{HEADER}\n{lines}" if body.strip() else f"{HEADER}\n{lines}"


def split_attachments(text: str) -> tuple[str, list[dict[str, Any]]]:
    """``(text, [{path, size}])``: the reverse of ``with_attachments``."""
    head, sep, tail = text.rpartition(HEADER + "\n")
    if not sep or (head and not head.endswith("\n")):
        return text, []
    found = [_LINE.match(line) for line in tail.split("\n")]
    if not tail or not all(found):
        return text, []
    return head.rstrip(), [{"path": m.group(1), "size": int(m.group(2))} for m in found if m]


__all__ = [
    "AttachError", "HEADER", "INBOX", "MAX_FILE_BYTES", "MAX_MESSAGE_BYTES",
    "check", "inbox_dir", "safe_name", "split_attachments", "store", "with_attachments",
]
