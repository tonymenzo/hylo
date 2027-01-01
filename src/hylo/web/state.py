"""What the web UI reads and writes — one surface over a live runtime
or a replayed journal.

``SessionView.live`` wraps the daemon's ``Runtime`` and its
``ControlServer``; reads and writes go through the same handlers the
tmux UI reaches over the control socket, called in-process.
``SessionView.replay`` rebuilds a finished (or running) session from
its journal, optionally as it stood at a given instant, and is
read-only. Both resolve each agent's event log the same way, so every
view below works identically on either.
"""

from __future__ import annotations

import functools
import json
import os
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hylo.address import SYSTEM, USER, Address
from hylo.control import ControlServer
from hylo.persistence import JOURNAL_FILENAME
from hylo.runtime import Runtime, _engine_cost
from hylo.web import attach as _attach
from hylo.web import files

# Initial chat backlog per agent; older history pages in on demand.
EVENTS_WINDOW_BYTES = 512 * 1024
# A replay's player reads ahead in pages of at most this much.
EVENTS_PAGE_LIMIT = 4 * 1024 * 1024
# Quiet stretches at least this long are what "skip idle" jumps over.
IDLE_GAP_S = 2.0
_SENTINELS = {USER.id, SYSTEM.id}


class ReadOnly(Exception):
    """A write was attempted on a replayed session."""


class _LogRef:
    """Stands in for ``record.event_log`` on replayed agents so the
    control handlers (which only read ``.path``) work unchanged."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def emit(self, _event: dict[str, Any]) -> None:  # replay is read-only
        pass


@dataclass
class _ParsedLog:
    identity: tuple[int, int]
    mtime_ns: int
    size: int
    offset: int
    rows: list[dict[str, Any]]


class SessionView:
    def __init__(
        self,
        *,
        runtime: Runtime,
        control: ControlServer,
        session_dir: Path | None,
        name: str,
        live: bool,
        until: float | None = None,
    ) -> None:
        self.runtime = runtime
        self.control = control
        self.session_dir = session_dir
        self.name = name
        self.live = live
        self.until = until
        self._parse_cache: dict[str, _ParsedLog] = {}
        self._uploads: set[str] = set()   # attachments taken in and not yet sent
        self._config: dict[str, Any] = {}  # a replay's recorded config (manifest)
        self._cache_lock = threading.Lock()

    # ----- construction -----

    @classmethod
    def live_session(
        cls, runtime: Runtime, control: ControlServer, *, name: str
    ) -> "SessionView":
        return cls(
            runtime=runtime,
            control=control,
            session_dir=runtime.session_dir,
            name=name,
            live=True,
        )

    @classmethod
    def replay_session(
        cls, session_dir: Path, *, until: float | None = None
    ) -> "SessionView":
        session_dir = Path(session_dir)
        if not (session_dir / JOURNAL_FILENAME).exists():
            raise FileNotFoundError(f"no journal in {session_dir}")
        rt = Runtime.replay(session_dir, until=until)
        agents_dir = session_dir / "agents"
        config = _manifest_config(session_dir)
        for addr, rec in rt._records.items():  # noqa: SLF001
            if addr.id in _SENTINELS:
                continue
            rec.event_log = _LogRef(agents_dir / f"{addr.id}.jsonl")
            # Where the sandbox was when the run recorded it: its tool
            # calls name paths under it, wherever the copy is now.
            rec.recorded_sandbox_dir = rec.spec.sandbox_dir
            # Files view: an export carries sandboxes beside the journal;
            # a session in a store finds them in <store>/sandboxes.
            for cand in (session_dir / "sandboxes" / addr.id, session_dir.parent.parent / "sandboxes" / addr.id):
                if cand.is_dir():
                    rec.spec = rec.spec.model_copy(update={"sandbox_dir": str(cand)})
                    break
            else:
                moved = _moved_sandbox(rec.spec.sandbox_dir, session_dir, config)
                if moved is not None:
                    rec.spec = rec.spec.model_copy(update={"sandbox_dir": str(moved)})
            # Replay reconstructs structure, not liveness: an agent the
            # journal never terminated was alive (idle, as far as the
            # record shows) at this instant.
            if rec.status != "terminated":
                rec.status = "idle"
        view = cls(
            runtime=rt,
            control=ControlServer(runtime=rt, socket_path=session_dir / ".unused.sock"),
            session_dir=session_dir,
            name=session_dir.name,
            live=False,
            until=until,
        )
        view._config = config
        return view

    # ----- helpers -----

    def _records(self) -> dict[Address, Any]:
        with self.runtime._lock:  # noqa: SLF001
            return {
                a: r
                for a, r in self.runtime._records.items()  # noqa: SLF001
                if a.id not in _SENTINELS
            }

    def _addr(self, addr_id: str | None) -> Address | None:
        if not addr_id:
            return None
        addr = self.runtime.address_by_id(addr_id)
        return None if addr is None or addr.id in _SENTINELS else addr

    def log_path(self, rec: Any) -> Path | None:
        log = getattr(rec, "event_log", None)
        path = getattr(log, "path", None) if log is not None else None
        if path is not None:
            return Path(path)
        if self.session_dir is not None:
            return self.session_dir / "agents" / f"{rec.addr.id}.jsonl"
        return None

    def _status(self, rec: Any) -> str:
        """``rec.status``, except that a replay at an instant shows an
        agent mid-turn then as running (the journal records structure,
        and the event log says when each turn ran)."""
        if self.live or self.until is None or rec.status == "terminated":
            return rec.status
        return "running" if rec.addr.id in self._busy_at_until() else rec.status

    def _busy_at_until(self) -> set[str]:
        busy = getattr(self, "_busy_cache", None)
        if busy is None:
            busy = set()
            for addr, rec in self._records().items():
                evs = [e for e in self._parsed_log(self.log_path(rec)) if (e.get("ts") or 0) <= (self.until or 0)]
                turns, _tools, _errors = _turns_and_tools(evs)
                if turns and turns[-1]["end"] is None:
                    busy.add(addr.id)
            self._busy_cache = busy
        return busy

    def _sandbox_paths(self, rec: Any) -> list[str]:
        # A replay's paths are fixed, and resolving ones recorded on
        # another machine is slow (every component is a failed lookup).
        return _sandbox_paths(rec, self.runtime, realpath=os.path.realpath if self.live else _cached_realpath)

    def _require_live(self) -> None:
        if not self.live:
            raise ReadOnly("this is a replayed session; it is read-only")

    # ----- reads -----

    def meta(self) -> dict[str, Any]:
        first, last = self._journal_bounds()
        return {
            "session": self.name,
            "live": self.live,
            "until": self.until,
            "started": first,
            "last_event": last,
            "now": time.time(),
            "auto_mode": bool(getattr(self.runtime, "auto_mode", False)),
            "toolbase": getattr(self.runtime, "toolbase", None) is not None,
            "session_dir": str(self.session_dir) if self.session_dir else None,
            **self.title(),
        }

    def title(self) -> dict[str, Any]:
        """``{"title", "title_source"}``: the session's display title
        (``hylo.titles``), None when it has none."""
        from hylo import titles

        now = titles.read(self.session_dir) if self.session_dir is not None else None
        return {"title": now["title"] if now else None, "title_source": now["source"] if now else None}

    def set_title(self, title: Any) -> dict[str, Any]:
        """The user's own title for this session (empty: none). It is
        never replaced by an automatic one."""
        from hylo import titles

        self._require_live()
        if self.session_dir is None:
            raise ValueError("this session has no on-disk record")
        if not isinstance(title, str) or len(title) > 400:
            raise ValueError("a title is a short line of text")
        titles.write(self.session_dir, title, "user")
        return {"ok": True, **self.title()}

    def _first_request(self, addr_id: str, body: Any) -> None:
        """A message from the user to the root: when it is the session's
        first, the session takes its title from it (``hylo.titles``).
        Never waits and never fails the send."""
        try:
            from hylo import titles

            if self.session_dir is None or not isinstance(body, str) or titles.settled(self.session_dir):
                return
            addr = self._addr(addr_id)
            rec = self.runtime.record_for(addr) if addr is not None else None
            if rec is None or rec.parent is not None:
                return
            titles.on_first_request(self.session_dir, body, rec.spec.engine)
        except Exception:
            pass

    def trace(self, *, files_too: bool = True, rev: str | None = None) -> bytes:
        """The trace view's data (web/trace.py), as JSON bytes. The file
        list is of the sandbox most agents worked in, as hylo resolves it
        (so a record's stays inside the record)."""
        from collections import Counter

        from hylo.web import trace

        if self.session_dir is None:
            raise ValueError("this session has no on-disk record")
        boxes = Counter()
        for rec in self._records().values():   # in spawn order: a tie goes to the first
            box = files.sandbox_dir(rec, self.runtime)
            if box is not None:
                boxes[box] += 1
        sandbox = boxes.most_common(1)[0][0] if boxes else None
        # The calls toolbase captured (those inside background jobs are
        # only there). Its place is read from the session's own files,
        # so a record confined to its folder uses only the one it carries.
        from hylo.trace import captured_dir, record_capture

        if getattr(self, "_confined", False):
            captured = record_capture(self.session_dir)   # only what the record holds
        else:
            captured = captured_dir(self.session_dir, list(boxes))
        return trace.build(
            self.session_dir, sandbox=sandbox, live=self.live, files=files_too, rev=rev, trace_dir=captured
        )

    def run_record(self) -> dict[str, Any]:
        """The run's provenance and totals: the session manifest (frozen
        config, versions; an export's ``export`` block) and the summary
        computed from the journal and event logs."""
        if self.session_dir is None:
            return {"ok": False, "error": "this session has no on-disk record"}
        from hylo.provenance import read_manifest, summarize

        if self.live:
            journal = getattr(self.runtime, "_journal", None)
            if journal is not None:
                journal.flush()   # a live run's latest spawns and sends
        summary = summarize(self.session_dir)
        # Tokens and cost as the agent tree counts them (input and output,
        # and how many have no known price), so the two never disagree;
        # the logs' ``tokens_out`` stays as the output share.
        records = self._records()
        totals = summary.setdefault("totals", {})
        totals["tokens"] = totals["unpriced_tokens"] = 0
        for a in summary.get("agents", []):
            addr = self._addr(a.get("id"))
            if addr is None or addr not in records:
                continue
            u = self._usage(records[addr])
            a["tokens"], a["unpriced_tokens"] = u["tokens"], u["unpriced_tokens"]
            if u["cost"]:
                a["cost_usd"] = u["cost"]
            totals["tokens"] += u["tokens"]
            totals["unpriced_tokens"] += u["unpriced_tokens"]
        totals["cost_usd"] = round(sum(float(a.get("cost_usd") or 0) for a in summary.get("agents", [])), 6)
        return {"ok": True, "manifest": read_manifest(self.session_dir), "summary": summary}

    def export_archive(self) -> tuple[str, bytes]:
        """``(filename, .tar.gz bytes)`` of this session's export (paths
        scrubbed, sandboxes included, large files listed not copied)."""
        import shutil
        import tempfile

        from hylo.export import export_session

        if self.session_dir is None:
            raise ValueError("this session has no on-disk record")
        store = getattr(self.runtime, "store_dir", None)
        tmp = Path(tempfile.mkdtemp(prefix="hylo-export-"))
        try:
            name = f"{self.session_dir.name}-export"
            rep = export_session(
                self.session_dir, tmp / name,
                store_dir=Path(store) if store else None, archive=True,
            )
            data = Path(rep["archive"]).read_bytes()
            return f"{name}.tar.gz", data
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def nested(self, folder: str | None) -> list[tuple[str, "SessionView"]]:
        """The sessions this one's agents started and kept under
        ``folder`` of the root agent's workspace (web/nested.py), each
        with its label: read-only replays. None without a folder, and
        none that began after the instant a replay is at."""
        from hylo.web import nested

        root = self.runtime.root_addr
        if not folder or root is None:
            return []
        try:
            found = nested.find(self._workspace(root.id), folder)
        except ValueError:      # no workspace yet, or a folder outside it
            return []
        out = []
        for label, session_dir in found:
            try:
                inner = nested.view(session_dir)
            except Exception:   # half written, or not a session after all
                continue
            first = inner.runtime.root_addr
            started = inner._records()[first].spawned_at if first in inner._records() else None  # noqa: SLF001
            if self.until is None or started is None or started <= self.until:
                out.append((label, inner))
        return out

    def owner(self, addr_id: str | None, folder: str | None) -> "SessionView":
        """The view that holds the agent ``addr_id``: this one, or the
        nested session it belongs to."""
        if not folder or not addr_id or self._addr(addr_id) is not None:
            return self
        return next((inner for _, inner in self.nested(folder) if inner._addr(addr_id) is not None), self)  # noqa: SLF001

    def _nested_trees(self, folder: str | None, parent: dict[str, Any]) -> list[dict[str, Any]]:
        """The trees of the nested sessions, as children of ``parent``:
        each root named for where its session is kept, every node marked
        ``nested`` (read-only) and a level deeper."""
        out = []
        for label, inner in self.nested(folder):
            tree = inner._tree(set())  # noqa: SLF001
            if tree is None:
                continue

            def mark(node: dict[str, Any], depth: int) -> None:
                node["nested"], node["depth"] = True, depth
                for child in node["children"]:
                    mark(child, depth + 1)

            mark(tree, parent["depth"] + 1)
            tree["label"], tree["parent"] = label, parent["addr"]
            out.append(tree)
        return out

    def snapshot(self, nested: str | None = None) -> dict[str, Any]:
        """Everything the always-visible panes need, in one call: the
        agent tree, cost, the cross-agent activity feed, and pending
        permission requests. With ``nested``, the tree has the sessions
        kept in that folder under its root."""
        perms = self.control._permissions(None).get("pending", [])  # noqa: SLF001
        activity = self.control._activity(120).get("activity", [])  # noqa: SLF001
        tool_events = self.control._log_events(20).get("events", [])  # noqa: SLF001
        if self.until is not None:
            activity = [a for a in activity if (a.get("ts") or 0) <= self.until]
            tool_events = [e for e in tool_events if e["ts"] <= self.until]
        cost = self.control._cost()  # noqa: SLF001
        usages = {a: self._usage(r) for a, r in self._records().items()}
        tree = self._tree({p["addr"] for p in perms}, usages)
        if tree is not None:
            tree["children"].extend(self._nested_trees(nested, tree))
        return {
            "ok": True,
            "ts": time.time(),
            **self.title(),
            "tree": tree,
            "cost": {
                "total": round(sum(u["cost"] for u in usages.values()), 6),
                "subscription": cost.get("has_subscription_agent", False),
                "tokens": sum(u["tokens"] for u in usages.values()),
                "unpriced_tokens": sum(u["unpriced_tokens"] for u in usages.values()),
            },
            "activity": activity,
            "tool_events": tool_events,
            "permissions": perms,
            "auto_mode": bool(getattr(self.runtime, "auto_mode", False)),
        }

    def _usage(self, rec: Any) -> dict[str, Any]:
        """``{"cost", "tokens", "unpriced_tokens"}`` for one agent: from
        its engine when live; in a replay, from what the journal recorded
        (``agent_meta``) and, for journals from before hylo 0.2.7,
        the token counts in its event log."""
        engine = self.runtime._engine_for(rec)  # noqa: SLF001
        if engine is not None:
            u = _engine_usage(engine) or {}
            return {"cost": _engine_cost(engine), "tokens": u.get("tokens", 0),
                    "unpriced_tokens": u.get("unpriced_tokens", 0)}
        meta = getattr(rec, "meta", None) or {}
        tokens = meta.get("tokens")
        if not isinstance(tokens, int):
            evs = self._parsed_log(self.log_path(rec))
            if self.until is not None:
                evs = [e for e in evs if (e.get("ts") or 0) <= self.until]
            tokens = _log_tokens(evs)
        unpriced = meta.get("unpriced_tokens")
        if not isinstance(unpriced, int):
            unpriced = tokens if _unpriced_model(rec, meta, self._config) else 0
        return {"cost": float(meta.get("cost_usd") or 0.0), "tokens": tokens, "unpriced_tokens": unpriced}

    def _tree(self, awaiting: set[str], usages: dict[Address, dict[str, Any]] | None = None) -> dict[str, Any] | None:
        root = self.runtime.root_addr
        records = self._records()
        if root is None or root not in records:
            return None
        if usages is None:
            usages = {a: self._usage(r) for a, r in records.items()}
        costs = {a: u["cost"] for a, u in usages.items()}

        def walk(addr: Address) -> tuple[dict[str, Any], float]:
            rec = records[addr]
            kids = []
            subtree = costs.get(addr, 0.0)
            for child in sorted(rec.children, key=lambda c: (records[c].spawned_at if c in records else 0, c.id)):
                if child not in records:
                    continue
                node, sub = walk(child)
                kids.append(node)
                subtree += sub
            spec = rec.spec
            engine = self.runtime._engine_for(rec)  # noqa: SLF001
            model, model_source = model_info(engine, spec)
            meta = getattr(rec, "meta", None) or {}
            if engine is None and meta.get("model"):
                # Replay / export: what the journal recorded it ran on.
                model, model_source = meta["model"], meta.get("model_source", "observed")
            node = {
                "addr": addr.id,
                "label": addr.label or addr.id,
                "responsibility": spec.responsibility,
                "status": self._status(rec),
                "awaiting_permission": addr.id in awaiting,
                "depth": rec.depth,
                "parent": rec.parent.id if rec.parent else None,
                "engine": (meta.get("engine") if engine is None and meta.get("engine") else _engine_kind(engine, spec)),
                "model": model,
                "model_source": model_source,
                "internal": bool(spec.internal),
                "oneshot": bool(spec.oneshot),
                "budget": spec.budget,
                "cost": costs.get(addr, 0.0),
                "subtree_cost": subtree,
                # Tokens, and how many of them have no known price (a
                # gateway model without a list or configured price).
                "tokens": usages[addr]["tokens"],
                "unpriced_tokens": usages[addr]["unpriced_tokens"],
                "compactions": int(meta.get("compactions") or 0),
                "toolkits": toolkit_items(getattr(spec, "toolkits", None)),
                # Where its files are (and were, in a replay): the UI shows
                # paths in messages relative to these.
                "sandbox_paths": self._sandbox_paths(rec),
                "inbox_size": len(rec.inbox),
                "spawned_at": rec.spawned_at,
                "children": kids,
            }
            return node, subtree

        return walk(root)[0]

    def agent(self, addr_id: str) -> dict[str, Any]:
        addr = self._addr(addr_id)
        if addr is None:
            return {"ok": False, "error": f"unknown agent: {addr_id}"}
        rec = self.runtime.record_for(addr)
        spec = rec.spec
        engine = self.runtime._engine_for(rec)  # noqa: SLF001
        model, model_source = model_info(engine, spec)
        meta = getattr(rec, "meta", None) or {}
        if engine is None and meta.get("model"):
            model, model_source = meta["model"], meta.get("model_source", "observed")
        caps = [
            {"addr": a.id, "label": a.label or a.id}
            for a in rec.capabilities.snapshot()
            if a != addr
        ]
        out: dict[str, Any] = {
            "ok": True,
            "addr": addr.id,
            "label": addr.label or addr.id,
            "status": self._status(rec),
            "depth": rec.depth,
            "parent": _ref(rec.parent),
            "children": [_ref(c) for c in sorted(rec.children, key=lambda c: c.id)],
            "capabilities": caps,
            "responsibility": spec.responsibility,
            "role_prompt": spec.role_prompt,
            "engine": meta.get("engine") if engine is None and meta.get("engine") else _engine_kind(engine, spec),
            "model": model,
            "model_source": model_source,
            "system_prompt": meta.get("system_prompt") or getattr(engine, "system_prompt_text", None),
            "tools": list(spec.tools or []),
            "permissions": dict(spec.permissions or {}),
            "budget": spec.budget,
            "oneshot": spec.oneshot,
            "lazy": spec.lazy,
            "sandbox_dir": spec.sandbox_dir,
            # Every absolute path this agent's sandbox has gone by (here,
            # and where the run recorded it), so the chat can show paths
            # in tool calls relative to it.
            "sandbox_paths": self._sandbox_paths(rec),
            # Per tool: argument order, required, defaults (call previews).
            "tool_schemas": _tool_schemas(engine, rec),
            "toolkits": {
                k: v.model_dump(exclude_none=True)
                for k, v in (getattr(spec, "toolkits", None) or {}).items()
            },
            "toolbase_loadout": getattr(spec, "toolbase_loadout", None),
            "spawned_at": rec.spawned_at,
            "inbox": [
                _envelope_row(e)
                for e in rec.inbox.read_recent(max_n=200)
                if self.until is None or e.ts <= self.until
            ],
        }
        hub = getattr(self.runtime, "toolbase", None)
        if hub is not None and rec.parent is None:
            # The root's grantable set — the boundary on every toolkit
            # in the tree.
            try:
                out["may_grant"] = toolkit_items(hub.root_authority())
            except Exception:
                out["may_grant"] = []
            out["authority_mode"] = getattr(hub, "authority_mode", None)
        if self.live:
            ctx = self.control._context_usage_for(addr.id)  # noqa: SLF001
            if ctx is not None:
                out["context"] = ctx
        return out

    def events(
        self,
        addr_id: str,
        *,
        since: int | None = None,
        before: int | None = None,
        window: int = EVENTS_WINDOW_BYTES,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """Byte-offset tail of one agent's event log.

        ``since`` returns everything appended after that offset (the
        live poll), or at most about ``limit`` bytes of it (a replay's
        player reading ahead). ``before`` returns up to ``window`` bytes
        ending there (paging back through history). Neither returns the
        last ``window`` bytes. Offsets always land on line boundaries;
        at an instant, ``offset`` is just past the last event by then.
        """
        addr = self._addr(addr_id)
        if addr is None:
            return {"ok": False, "error": f"unknown agent: {addr_id}"}
        path = self.log_path(self.runtime.record_for(addr))
        if path is None or not path.exists():
            return {"ok": True, "events": [], "start": 0, "offset": 0, "size": 0}
        size = path.stat().st_size
        if since is not None:
            start = min(max(0, since), size)
            end = size if limit is None else min(size, start + max(1, min(limit, EVENTS_PAGE_LIMIT)))
        else:
            end = size if before is None else min(max(0, before), size)
            start = max(0, end - window)
        with path.open("rb") as fh:
            if start > 0 and since is None:
                # Align to the next full line.
                fh.seek(start - 1)
                if fh.read(1) != b"\n":
                    fh.readline()
                start = fh.tell()
            fh.seek(start)
            data = fh.read(max(0, end - start))
            if since is not None and end < size and not data.endswith(b"\n"):
                data += fh.readline()  # finish the line the page cut
        cut = data.rfind(b"\n") + 1  # only complete lines
        if self.until is None:
            events, used = _parse_lines(data[:cut]), cut
        else:
            events, used = _lines_until(data[:cut], self.until)
        return {
            "ok": True,
            "events": events,
            "start": start,
            "offset": start + used,
            "size": size,
        }

    def inbox(
        self, addr_id: str, *, after: float | None = None, until: float | None = None, limit: int = 2000,
    ) -> dict[str, Any]:
        """Messages to one agent with ``after < ts <= until`` (``until``
        defaults to the view's instant), oldest first, at most ``limit``
        of the earliest; ``more`` says whether some were left out."""
        addr = self._addr(addr_id)
        if addr is None:
            return {"ok": False, "error": f"unknown agent: {addr_id}"}
        hi = self.until if until is None else (until if self.until is None else min(until, self.until))
        rows = [
            e for e in self.runtime.record_for(addr).inbox.read_recent(max_n=100_000)
            if (after is None or e.ts > after) and (hi is None or e.ts <= hi)
        ]
        return {"ok": True, "inbox": [_envelope_row(e) for e in rows[:limit]], "more": len(rows) > limit}

    def replay_index(self, min_gap: float = IDLE_GAP_S) -> dict[str, Any]:
        """When anything happened, as the stretches with nothing: every
        gap of at least ``min_gap`` seconds between consecutive events
        (the journal, every agent's log, every message). A player skips
        these when asked to skip idle time."""
        stamps: list[float] = [
            e["ts"] for e in self._journal_entries() if isinstance(e.get("ts"), (int, float))
        ]
        for rec in self._records().values():
            stamps += [e["ts"] for e in self._parsed_log(self.log_path(rec)) if isinstance(e.get("ts"), (int, float))]
            stamps += [e.ts for e in rec.inbox.read_recent(max_n=100_000)]
        if self.until is not None:
            stamps = [t for t in stamps if t <= self.until]
        stamps.sort()
        gaps = [[a, b] for a, b in zip(stamps, stamps[1:]) if b - a >= min_gap]
        return {
            "ok": True,
            "start": stamps[0] if stamps else None,
            "end": stamps[-1] if stamps else None,
            "gaps": gaps,
        }

    def graph(self) -> dict[str, Any]:
        """Nodes plus three edge kinds: ``spawn`` (parent → child),
        ``message`` (sender → recipient, counted, with the last time),
        and ``capability`` (an address held beyond the defaults — the
        introductions that let siblings talk)."""
        records = self._records()
        nodes = []
        spawn, caps = [], []
        for addr, rec in records.items():
            nodes.append(
                {
                    "addr": addr.id,
                    "label": addr.label or addr.id,
                    "responsibility": rec.spec.responsibility,
                    "status": self._status(rec),
                    "depth": rec.depth,
                    "parent": rec.parent.id if rec.parent else None,
                    "internal": bool(rec.spec.internal),
                }
            )
            if rec.parent is not None and rec.parent in records:
                spawn.append({"from": rec.parent.id, "to": addr.id})
            default = {addr, USER, SYSTEM, *rec.children}
            if rec.parent is not None:
                default.add(rec.parent)
            for held in rec.capabilities.snapshot():
                if held not in default and held in records:
                    caps.append({"from": addr.id, "to": held.id})
        counts: dict[tuple[str, str], dict[str, Any]] = {}
        for addr, rec in records.items():
            for env in rec.inbox.read_recent(max_n=10_000):
                if self.until is not None and env.ts > self.until:
                    continue
                key = (env.from_.id, addr.id)
                row = counts.setdefault(key, {"from": key[0], "to": key[1], "count": 0, "last_ts": 0.0})
                row["count"] += 1
                row["last_ts"] = max(row["last_ts"], env.ts)
        return {
            "ok": True,
            "nodes": nodes,
            "spawn": spawn,
            "capability": caps,
            "message": sorted(counts.values(), key=lambda r: r["last_ts"]),
        }

    def timeline(self) -> dict[str, Any]:
        """Per-agent lanes: lifetime (spawn → terminate), turns
        (``turn_start`` → ``turn_end`` from the driver, falling back to
        the claude engine's ``thinking_*``), tool calls and failures,
        and messages received."""
        terminated = self._terminate_times()
        records = self._records()
        lanes = []
        t_min, t_max = None, None
        for addr, rec in sorted(records.items(), key=lambda kv: kv[1].spawned_at):
            evs = self._parsed_log(self.log_path(rec))
            if self.until is not None:
                evs = [e for e in evs if (e.get("ts") or 0) <= self.until]
            turns, tools, errors = _turns_and_tools(evs)
            msgs = [
                {"ts": e.ts, "from": e.from_.id, "from_label": e.from_.label or e.from_.id}
                for e in rec.inbox.read_recent(max_n=10_000)
                if self.until is None or e.ts <= self.until
            ]
            end = terminated.get(addr.id)
            lanes.append(
                {
                    "addr": addr.id,
                    "label": addr.label or addr.id,
                    "responsibility": rec.spec.responsibility,
                    "status": self._status(rec),
                    "depth": rec.depth,
                    "parent": rec.parent.id if rec.parent else None,
                    "internal": bool(rec.spec.internal),
                    "start": rec.spawned_at,
                    "end": end,
                    "turns": turns,
                    "tools": tools,
                    "errors": errors,
                    "messages": msgs,
                }
            )
            for t in [rec.spawned_at, end] + [x["ts"] for x in tools + msgs]:
                if isinstance(t, (int, float)):
                    t_min = t if t_min is None else min(t_min, t)
                    t_max = t if t_max is None else max(t_max, t)
            for turn in turns:
                t_max = max(t_max or 0, turn["end"] or turn["start"])
        now = self.until if self.until is not None else (time.time() if self.live else t_max)
        return {"ok": True, "lanes": lanes, "t_min": t_min, "t_max": t_max, "now": now}

    def bench(self, route: str, q: dict[str, str]) -> dict[str, Any] | str | None:
        """toolbench's dashboard over ``q["dir"]``, a folder of the root
        agent's workspace (web/bench.py)."""
        from hylo.web import bench

        root = self.runtime.root_addr
        if root is None:
            raise ValueError("this session has no root agent")
        return bench.answer(self._workspace(root.id), route, q)

    # ----- files view (read-only; see web/files.py) -----

    def files_workspaces(self) -> dict[str, Any]:
        return {"ok": True, "workspaces": files.workspaces(self._records(), self.runtime)}

    def _workspace(self, addr_id: str) -> Path:
        addr = self._addr(addr_id)
        if addr is None:
            raise files.FileAccessError(f"unknown agent {addr_id!r}")
        root = files.sandbox_dir(self.runtime.record_for(addr), self.runtime)
        if root is None:
            raise files.FileAccessError("this agent has no workspace")
        if not root.is_dir():
            raise files.FileAccessError(
                "this workspace has not been created yet" if self.live
                else "this workspace is not in this copy of the run"
            )
        return root

    def files_list(self, addr_id: str, path: str | None, *, hidden: bool = False) -> dict[str, Any]:
        return files.listing(self._workspace(addr_id), path, hidden=hidden)

    def files_read(self, addr_id: str, path: str | None) -> dict[str, Any]:
        return files.read(self._workspace(addr_id), path)

    def files_find(self, addr_id: str, query: str, *, hidden: bool = False) -> dict[str, Any]:
        return files.find(self._workspace(addr_id), query, hidden=hidden)

    def files_recent(self, addr_id: str, *, hidden: bool = False) -> dict[str, Any]:
        return files.recent(self._workspace(addr_id), hidden=hidden)

    def files_raw(self, addr_id: str, path: str | None) -> tuple[bytes, str]:
        return files.raw(self._workspace(addr_id), path)

    def files_raw_file(self, addr_id: str, path: str | None) -> tuple[Path, int, str]:
        return files.raw_file(self._workspace(addr_id), path)

    # ----- writes (live only) -----

    def _sandbox_for_writing(self, addr_id: str) -> Path:
        addr = self._addr(addr_id)
        if addr is None:
            raise _attach.AttachError(f"unknown agent {addr_id!r}")
        rec = self.runtime.record_for(addr)
        if rec.status == "terminated":
            raise _attach.AttachError("this agent has ended")
        root = files.sandbox_dir(rec, self.runtime)
        if root is None:
            raise _attach.AttachError("this agent has no workspace")
        return root

    def attach(self, addr_id: str, name: Any, stream: Any, length: int, *, limit: int) -> dict[str, Any]:
        """Write an uploaded file into the agent's ``inbox/``."""
        self._require_live()
        box = self._sandbox_for_writing(addr_id)
        out = _attach.store(box, name, stream, length, limit=limit)
        with self._cache_lock:
            self._uploads.add(str(box.resolve() / out["path"]))
        return out

    def _forget_uploads(self, box: Path, items: list[tuple[str, int]], *, remove: bool) -> list[str]:
        """Uploads that are now part of a message (kept), or whose
        message was not sent (``remove``: deleted). Only files this
        process took in and has not yet sent are ever deleted."""
        gone = []
        for rel, _size in items:
            path = box.resolve() / rel
            with self._cache_lock:
                pending = str(path) in self._uploads
                self._uploads.discard(str(path))
            if remove and pending:
                try:
                    path.unlink()
                    gone.append(rel)
                except OSError:
                    pass
        return gone

    def discard_attachments(self, addr_id: str, attachments: Any) -> dict[str, Any]:
        """Remove uploads whose message did not go out."""
        self._require_live()
        if not isinstance(attachments, list):
            raise _attach.AttachError("attachments must be a list")
        addr = self._addr(addr_id)
        root = files.sandbox_dir(self.runtime.record_for(addr), self.runtime) if addr is not None else None
        if root is None:
            raise _attach.AttachError(f"unknown agent {addr_id!r}")
        items = _attach.check(root, attachments, limit=1 << 62) if attachments else []
        return {"ok": True, "removed": self._forget_uploads(root, items, remove=True)}

    def send(
        self, addr_id: str, body: Any, attachments: Any = None, *,
        attachments_limit: int = _attach.MAX_MESSAGE_BYTES,
    ) -> dict[str, Any]:
        self._require_live()
        if not attachments:
            if attachments is not None and not isinstance(attachments, list):
                raise _attach.AttachError("attachments must be a list")
            out = self.control._send(addr_id, body)  # noqa: SLF001
            if isinstance(out, dict) and out.get("ok") is not False:
                self._first_request(addr_id, body)
            return out
        addr = self._addr(addr_id)
        root = files.sandbox_dir(self.runtime.record_for(addr), self.runtime) if addr is not None else None
        if root is None:
            raise _attach.AttachError(f"unknown agent {addr_id!r}")
        items = _attach.check(root, attachments, limit=attachments_limit)
        # From here on, a message that does not go out takes the files
        # it uploaded with it: nothing is left in the inbox unannounced.
        try:
            if self.runtime.record_for(addr).status == "terminated":
                raise _attach.AttachError("this agent has ended")
            out = self.control._send(addr_id, _attach.with_attachments(body, items))  # noqa: SLF001
            if isinstance(out, dict) and out.get("ok") is not False:
                self._first_request(addr_id, body)
        except Exception:
            self._forget_uploads(root, items, remove=True)
            raise
        self._forget_uploads(root, items, remove=not out.get("ok"))
        return out

    def terminate(self, addr_id: str, cascade: bool = True) -> dict[str, Any]:
        self._require_live()
        return self.control._terminate(addr_id, cascade)  # noqa: SLF001

    def resolve_permission(
        self, req_id: str, decision: str, scope: str | None
    ) -> dict[str, Any]:
        self._require_live()
        return self.control._resolve_permission(req_id, decision, scope=scope)  # noqa: SLF001

    def set_auto_mode(self, on: bool) -> dict[str, Any]:
        self._require_live()
        self.runtime.auto_mode = bool(on)
        return {"ok": True, "on": self.runtime.auto_mode}

    # ----- internals -----

    def _journal_path(self) -> Path | None:
        if self.session_dir is None:
            return None
        return self.session_dir / JOURNAL_FILENAME

    def _journal_entries(self) -> list[dict[str, Any]]:
        path = self._journal_path()
        if path is None:
            return []
        if self.live:
            journal = getattr(self.runtime, "_journal", None)
            if journal is not None:
                journal.flush()
        return self._parsed_log(path)

    def _journal_bounds(self) -> tuple[float | None, float | None]:
        entries = self._journal_entries()
        stamps = [e["ts"] for e in entries if isinstance(e.get("ts"), (int, float))]
        if not stamps:
            return None, None
        return min(stamps), max(stamps)

    def _terminate_times(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for e in self._journal_entries():
            ts = e.get("ts")
            if self.until is not None and isinstance(ts, (int, float)) and ts > self.until:
                continue
            if e.get("kind") == "revive":          # a continued session's root, alive again
                out.pop((e.get("payload") or {}).get("addr"), None)
            if e.get("kind") != "terminate":
                continue
            addr = (e.get("payload") or {}).get("addr") or {}
            if isinstance(addr, dict) and addr.get("id") and isinstance(ts, (int, float)):
                out.setdefault(addr["id"], float(ts))
        return out

    def _parsed_log(self, path: Path | None) -> list[dict[str, Any]]:
        """Parse appended complete lines only; reset on replacement/truncation.

        Cache updates are serialized so concurrent HTTP readers cannot regress
        the offset. An incomplete final line is retried on the next append.
        Returned lists remain stable when a later request updates the cache.
        """
        if path is None:
            return []
        key = str(path)
        with self._cache_lock:
            try:
                st = os.stat(path)
                identity = (st.st_dev, st.st_ino)
                hit = self._parse_cache.get(key)
                if hit and (hit.identity, hit.mtime_ns, hit.size) == (
                    identity, st.st_mtime_ns, st.st_size
                ):
                    return hit.rows
                with path.open("rb") as fh:
                    st = os.fstat(fh.fileno())
                    identity = (st.st_dev, st.st_ino)
                    append = hit is not None and hit.identity == identity and st.st_size > hit.size
                    offset = hit.offset if append else 0
                    fh.seek(offset)
                    data = fh.read(max(0, st.st_size - offset))
            except OSError:
                self._parse_cache.pop(key, None)
                return []
            cut = data.rfind(b"\n") + 1
            added = _parse_lines(data[:cut])
            rows = hit.rows + added if append else added
            self._parse_cache[key] = _ParsedLog(
                identity, st.st_mtime_ns, st.st_size, offset + cut, rows,
            )
            return rows


class ReplayCache:
    """Replayed views keyed by instant, so scrubbing back and forth
    doesn't re-read the journal for positions already visited."""

    def __init__(self, session_dir: Path, *, size: int = 8) -> None:
        self.session_dir = Path(session_dir)
        self._size = size
        self._views: OrderedDict[float | None, SessionView] = OrderedDict()
        self._lock = threading.Lock()
        self._build = threading.Lock()
        # Every instant reads the same files: parse each once.
        self._parse_cache: dict[str, _ParsedLog] = {}
        self._parse_lock = threading.Lock()

    def at(self, until: float | None) -> SessionView:
        # Exact instant: rounding could land just before an event the
        # caller is pointing at (the root's own spawn, at worst).
        key = None if until is None else float(until)
        with self._lock:
            view = self._views.get(key)
            if view is not None:
                self._views.move_to_end(key)
                return view
        # One build at a time: a player's requests for a new instant
        # arrive together, and should share one view.
        with self._build:
            with self._lock:
                view = self._views.get(key)
                if view is not None:
                    return view
            view = SessionView.replay_session(self.session_dir, until=key)
            view._parse_cache, view._cache_lock = self._parse_cache, self._parse_lock  # noqa: SLF001
            with self._lock:
                self._views[key] = view
                while len(self._views) > self._size:
                    self._views.popitem(last=False)
        return view


# ---------- pure helpers ----------


def toolkit_items(toolkits: Any) -> list[str]:
    """Render a toolset back into ``tb activate`` grammar for display."""
    out: list[str] = []
    for kit, grant in sorted((toolkits or {}).items()):
        bundles = getattr(grant, "bundles", None)
        tools = getattr(grant, "tools", None)
        if bundles is None and tools is None:
            out.append(kit)
            continue
        out.extend(f"{kit}/{b}" for b in bundles or [])
        out.extend(f"{kit}__{t}" for t in tools or [])
    return out


def _ref(addr: Address | None) -> dict[str, str] | None:
    if addr is None:
        return None
    return {"addr": addr.id, "label": addr.label or addr.id}


def model_info(engine: Any, spec: Any) -> tuple[str | None, str]:
    """Which model an agent runs on, and how sure we are.

    Engines that know better say so via ``model_info()`` (claude_agent
    also reports ``resolved``: an alias looked up in the CLI's model
    table, exact before the first reply). Otherwise: ``observed`` — the
    engine has seen the model answer (orchestral calls the model it was
    built with). ``configured`` — an alias or id from the spec, not yet
    confirmed by a reply. ``default`` — nothing pinned; a claude_agent
    root runs on the ``claude`` CLI's default, which is only known
    after its first reply.
    """
    info = getattr(engine, "model_info", None)
    if callable(info):
        try:
            return info()
        except Exception:
            pass
    observed = getattr(engine, "_observed_model", None)
    if isinstance(observed, str) and observed:
        return observed, "observed"
    name = _model_name(engine)
    if name:
        is_claude = hasattr(engine, "_observed_model")
        return name, "configured" if is_claude else "observed"
    if getattr(spec, "model", None):
        return spec.model, "configured"
    return None, "default"


def _engine_kind(engine: Any, spec: Any) -> str:
    """The engine actually running (``auto`` resolved)."""
    if engine is None:
        return spec.engine
    name = type(engine).__name__
    return {
        "ClaudeAgentEngine": "claude_agent",
        "CodexEngine": "codex",
        "OrchestralEngine": "orchestral",
        "ScriptedEngine": "scripted",
    }.get(name, spec.engine)


def _model_name(engine: Any) -> str | None:
    fn = getattr(engine, "model_name", None)
    if not callable(fn):
        return None
    try:
        return fn()
    except Exception:
        return None


def _envelope_row(e: Any) -> dict[str, Any]:
    return {
        "seq": e.seq,
        "ts": e.ts,
        "from": e.from_.id,
        "from_label": e.from_.label or e.from_.id,
        "kind": (e.headers or {}).get("kind", "msg"),
        "body": e.body,
    }


def _lines_until(data: bytes, until: float) -> tuple[list[dict[str, Any]], int]:
    """The events in ``data`` up to the first stamped after ``until``,
    and how many bytes they span (logs are written in time order)."""
    out: list[dict[str, Any]] = []
    pos = used = 0
    for raw in data.splitlines(keepends=True):
        pos += len(raw)
        line = raw.strip()
        if not line:
            used = pos
            continue
        try:
            ev = json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError):
            used = pos
            continue
        if not isinstance(ev, dict):
            used = pos
            continue
        ts = ev.get("ts")
        if isinstance(ts, (int, float)) and ts > until:
            break
        out.append(ev)
        used = pos
    return out, used


@functools.lru_cache(maxsize=4096)
def _cached_realpath(path: str) -> str:
    return os.path.realpath(path)


def _parse_lines(data: bytes) -> list[dict[str, Any]]:
    out = []
    for raw in data.splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            ev = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if isinstance(ev, dict):
            out.append(ev)
    return out


def _turns_and_tools(
    events: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    has_driver_turns = any(e.get("kind") == "turn_start" for e in events)
    start_kind, end_kind = (
        ("turn_start", "turn_end") if has_driver_turns else ("thinking_start", "thinking_end")
    )
    turns: list[dict[str, Any]] = []
    tools: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    open_turn: dict[str, Any] | None = None
    pending: list[dict[str, Any]] = []  # tool calls awaiting results, FIFO
    for e in events:
        kind = e.get("kind")
        ts = e.get("ts")
        if not isinstance(ts, (int, float)):
            continue
        if kind == start_kind:
            if open_turn is not None:
                open_turn["end"] = ts
            open_turn = {"start": ts, "end": None, "errored": False}
            turns.append(open_turn)
        elif kind == end_kind:
            if open_turn is not None:
                open_turn["end"] = ts
                open_turn["errored"] = bool(e.get("errored"))
                open_turn = None
        elif kind in ("stream_end", "response"):
            for tc in e.get("tool_calls") or []:
                call = {"ts": ts, "name": tc.get("name") or "?", "failed": False, "done": None}
                tools.append(call)
                pending.append(call)
        elif kind == "tool":
            if pending:
                call = pending.pop(0)
                call["done"] = ts
                call["failed"] = bool(e.get("failed"))
        elif kind == "error":
            errors.append({"ts": ts, "text": (e.get("text") or "")[:300]})
    return turns, tools, errors


def _log_tokens(events: list[dict[str, Any]]) -> int:
    """Tokens from an event log's ``usage`` events. Each is cumulative
    within its turn, so a turn counts its largest."""
    total = turn_in = turn_out = 0
    for e in events:
        kind = e.get("kind")
        if kind in ("turn_start", "thinking_start"):
            total += turn_in + turn_out
            turn_in = turn_out = 0
        elif kind == "usage":
            turn_in = max(turn_in, int(e.get("tokens_in") or 0))
            turn_out = max(turn_out, int(e.get("tokens_out") or 0))
    return total + turn_in + turn_out


def _manifest_config(session_dir: Path) -> dict[str, Any]:
    try:
        from hylo.provenance import read_manifest

        config = (read_manifest(session_dir) or {}).get("config")
    except Exception:
        return {}
    return config if isinstance(config, dict) else {}


def _unpriced_model(rec: Any, meta: dict[str, Any], config: dict[str, Any]) -> bool:
    """Whether a replayed orchestral agent's model had no price under the
    recorded config: a gateway (``openai_compatible``) model with neither
    a configured nor a list price. Other agents were priced by their
    provider or engine."""
    if (meta.get("engine") or rec.spec.engine) not in (None, "orchestral"):
        return False
    entry = (config.get("llms") or {}).get(rec.spec.llm)
    if not isinstance(entry, dict) or str(entry.get("provider", "")).lower() != "openai_compatible":
        return False
    from hylo.pricing import PriceBook

    model = meta.get("model") or rec.spec.model or entry.get("model")
    try:
        return PriceBook(entry.get("pricing")).price(model) is None
    except Exception:
        return False


def _tool_schemas(engine: Any, rec: Any) -> dict[str, Any]:
    """The agent's tool schemas: from its engine when live, else as its
    journal recorded them."""
    fn = getattr(engine, "tool_schemas", None)
    if callable(fn):
        try:
            return fn() or {}
        except Exception:
            pass
    meta = getattr(rec, "meta", None) or {}
    schemas = meta.get("tool_schemas")
    return schemas if isinstance(schemas, dict) else {}


def _sandbox_paths(rec: Any, runtime: Any, *, realpath: Any = os.path.realpath) -> list[str]:
    paths: list[str] = []
    candidates = [getattr(rec, "recorded_sandbox_dir", None), rec.spec.sandbox_dir]
    try:
        candidates.append(str(runtime.sandbox_of(rec.addr) or ""))
    except Exception:
        pass
    for p in candidates:
        if not p:
            continue
        p = str(p).rstrip("/")
        for form in (p, realpath(p) if os.path.isabs(p) else p):
            if form and form != "/" and form not in paths:
                paths.append(form)
    return paths


def _moved_sandbox(recorded: str | None, session_dir: Path, config: dict[str, Any]) -> Path | None:
    """Where a sandbox recorded on another machine is in this copy of the
    run. A session in a store (``<store>/sessions/<id>``) whose agent
    worked in ``<recorded store>/../workspace`` finds it at
    ``<this store>/../workspace``. Only paths inside the run directory
    (the store's parent) are mapped, and only when they exist here."""
    if not recorded or session_dir.parent.name != "sessions" or _is_dir(Path(recorded)):
        return None
    recorded_store = (config.get("runtime") or {}).get("store_dir")
    if not recorded_store:
        return None
    rel = os.path.relpath(recorded, Path(recorded_store).parent)
    if rel == os.pardir or rel.startswith(os.pardir + os.sep) or os.path.isabs(rel):
        return None
    local = session_dir.parent.parent.parent / rel
    return local if _is_dir(local) else None


def _is_dir(path: Path) -> bool:
    # macOS answers /home/... (an automount point) with EOPNOTSUPP,
    # which Path.is_dir raises rather than reporting False.
    try:
        return path.is_dir()
    except OSError:
        return False


def _engine_usage(engine: Any) -> dict[str, int] | None:
    """``{"tokens", "unpriced_tokens"}`` from engines that count them."""
    fn = getattr(engine, "usage", None)
    if not callable(fn):
        return None
    try:
        u = fn()
    except Exception:
        return None
    return {
        "tokens": int(u.get("tokens_in", 0)) + int(u.get("tokens_out", 0)),
        "unpriced_tokens": int(u.get("unpriced_tokens", 0)),
    }
