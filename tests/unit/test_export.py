"""Provenance, summaries, export, and viewing an export read-only.

A two-agent session runs on fake engines that write real event logs
(replies, tool calls, a failed tool, usage) and a sandbox file; the
driver journals each agent's provenance. Then: summary totals, a
scrubbed export, an archive, and a replay of the archive with model and
files intact.
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

import pytest

from hylo.event_log import EventLog
from hylo.export import export_session, open_export
from hylo.provenance import read_manifest, summarize, write_manifest
from hylo.record import AgentSpec
from hylo.runtime import Runtime
from hylo.tools.primitives import send_impl, spawn_impl


class FakeEngine:
    system_prompt_text = "You are a careful physicist."

    def __init__(self, record, runtime):
        self.r, self.rt = record, runtime

    def model_info(self):
        return ("gpt-test-1" if self.r.parent else "claude-test-9"), "observed"

    def cost(self):
        return 0.25

    def step(self, prompt):
        log = self.r.event_log
        log.emit({"kind": "usage", "tokens_out": 40})
        log.emit({"kind": "usage", "tokens_out": 100})  # cumulative within the turn
        log.emit({"kind": "chunk", "text": f"working in {self.rt.store_dir}"})
        log.emit({"kind": "stream_end", "tool_calls": [{"name": "Read", "args": {}}, {"name": "Bash", "args": {}}]})
        log.emit({"kind": "tool", "text": "ok", "failed": False})
        log.emit({"kind": "tool", "text": "boom", "failed": True})
        sandbox = Path(self.rt.store_dir) / "sandboxes" / self.r.addr.id
        sandbox.mkdir(parents=True, exist_ok=True)
        (sandbox / "result.txt").write_text(f"answer from {self.r.addr.label}\n")
        (sandbox / "big.bin").write_bytes(b"x" * 3 * 1024 * 1024)
        if self.r.parent is not None:
            send_impl(token=self.r.token, to=self.r.parent.id, body="done")
        return "ok"


def _session(tmp_path: Path):
    store = tmp_path / "store"
    rt = Runtime(store_dir=store, session_id="s1", engine_factory=FakeEngine)
    agents = rt.session_dir / "agents"

    def listener(rec):
        rec.event_log = EventLog(agents / f"{rec.addr.id}.jsonl")

    rt._spawn_listener = listener
    root = rt.root(AgentSpec(role_prompt="lead", label="root"))
    write_manifest(rt.session_dir, name="s1", config={"root": {"role_prompt": "lead"}}, runtime=rt)
    root_rec = rt.record_for(root)
    spawn_impl(token=root_rec.token, role_prompt="compute", label="worker", initial_message="go")
    deadline = time.time() + 10
    while time.time() < deadline:
        s = summarize(rt.session_dir)
        if s["totals"]["turns"] >= 2:
            break
        time.sleep(0.05)
    time.sleep(0.2)
    return rt, store


def test_provenance_and_summary(tmp_path):
    rt, store = _session(tmp_path)
    try:
        m = read_manifest(rt.session_dir)
        assert m["schema_version"] and m["session"] == "s1" and m["environment"]["python"]
        s = summarize(rt.session_dir)
        by = {a["label"]: a for a in s["agents"]}
        w = by["worker"]
        assert (w["model"], w["model_source"]) == ("gpt-test-1", "observed")
        assert by["root"]["model"] == "claude-test-9"
        assert w["system_prompt"] == "You are a careful physicist."
        assert (w["turns"], w["tool_calls"], w["tool_errors"], w["tokens_out"]) == (1, 2, 1, 100)
        assert w["cost_usd"] == 0.25 and w["messages_sent"] == 1
        assert s["totals"]["turns"] >= 2 and s["messages"] >= 2
    finally:
        rt.shutdown()


def test_export_is_scrubbed_complete_and_viewable(tmp_path):
    rt, store = _session(tmp_path)
    try:
        out = tmp_path / "export"
        rep = export_session(rt.session_dir, out, store_dir=store, max_file_mb=1, archive=True)
    finally:
        rt.shutdown()
    for name in ("manifest.json", "summary.json", "agents.jsonl", "journal.jsonl", "README.md"):
        assert (out / name).is_file(), name
    rows = [json.loads(line) for line in (out / "agents.jsonl").read_text().splitlines()]
    assert {r["label"] for r in rows} == {"root", "worker"}
    assert all(r["schema_version"] for r in rows)
    # Scrubbed: no absolute store path anywhere in the record files.
    for f in out.rglob("*.json*"):
        assert str(store.resolve()) not in f.read_text(), f
    assert "${STORE}" in "".join(f.read_text() for f in (out / "agents").glob("*.jsonl"))
    # Sandboxes: work copied, big file listed not copied.
    worker = next(r for r in rows if r["label"] == "worker")
    assert (out / "sandboxes" / worker["agent"] / "result.txt").read_text() == "answer from worker\n"
    assert not (out / "sandboxes" / worker["agent"] / "big.bin").exists()
    manifest = json.loads((out / "manifest.json").read_text())
    assert any(o["path"] == "big.bin" for o in manifest["export"]["contents"]["omitted_files"])
    assert rep["archive"] and Path(rep["archive"]).is_file()

    # View the archive, read-only, as `hylo web --replay x.tar.gz` does.
    from hylo.web.state import SessionView

    sdir = open_export(Path(rep["archive"]), tmp_path / "unpacked")
    view = SessionView.replay_session(sdir)
    assert view.live is False
    tree = view.snapshot()["tree"]
    child = tree["children"][0]
    assert child["model"] == "gpt-test-1"
    assert view.agent(child["addr"])["system_prompt"] == "You are a careful physicist."
    files = view.files_list(child["addr"], None)
    assert files["ok"] and any(e["name"] == "result.txt" for e in files.get("entries", []))
    record = view.run_record()
    assert record["manifest"]["export"]["scrubbed"] is True
    assert record["summary"]["agent_count"] == 2


def test_export_refuses_to_overwrite_and_never_ships_codex_homes(tmp_path):
    rt, store = _session(tmp_path)
    try:
        (store / "codex_homes" / "ag-x").mkdir(parents=True)
        (store / "codex_homes" / "ag-x" / "auth.json").write_text("secret")
        out = tmp_path / "e"
        export_session(rt.session_dir, out, store_dir=store)
        assert "secret" not in "".join(p.read_text(errors="ignore") for p in out.rglob("*") if p.is_file())
        try:
            export_session(rt.session_dir, out, store_dir=store)
            raise AssertionError("expected FileExistsError")
        except FileExistsError:
            pass
    finally:
        rt.shutdown()


def test_export_includes_a_working_directory_outside_the_store(tmp_path):
    """A root given its own ``sandbox_dir`` (a project's workspace, say)
    works outside the store. Its files are part of the record; a child that
    shares the directory is not copied a second time; and a directory that
    holds the store itself is never taken."""
    store = tmp_path / "project" / ".hylo" / "store"
    workspace = tmp_path / "project" / "workspace"
    workspace.mkdir(parents=True)
    rt = Runtime(store_dir=store, session_id="s2", engine_factory=FakeEngine)   # never stepped
    logs = rt.session_dir / "agents"

    def listener(rec):
        rec.event_log = EventLog(logs / f"{rec.addr.id}.jsonl")
        rec.event_log.emit({"kind": "chunk", "text": "hello"})

    rt._spawn_listener = listener
    try:
        root = rt.root(AgentSpec(role_prompt="lead", label="root", sandbox_dir=str(workspace)))
        write_manifest(rt.session_dir, name="s2", config={"root": {"role_prompt": "lead"}}, runtime=rt)
        spawn_impl(token=rt.record_for(root).token, role_prompt="compute", label="worker")
        deadline = time.time() + 10
        while time.time() < deadline and len(summarize(rt.session_dir)["agents"]) < 2:
            time.sleep(0.05)
        (workspace / "LOG.md").write_text("the work\n")
        (workspace / "scripts").mkdir()
        (workspace / "scripts" / "check.py").write_text("print(1)\n")
        (workspace / ".claude").mkdir()
        (workspace / ".claude" / "settings.json").write_text("{}")
        out = tmp_path / "export"
        rep = export_session(rt.session_dir, out, store_dir=store)
        agents = summarize(rt.session_dir)["agents"]
        ids = {("worker" if a.get("parent") else "root"): a["id"] for a in agents}
        assert len(agents) == 2, agents
        copy = out / "sandboxes" / ids["root"]
        assert (copy / "LOG.md").read_text() == "the work\n"
        assert (copy / "scripts" / "check.py").is_file()
        assert not (copy / ".claude").exists()                  # harness plumbing stays out
        assert not (out / "sandboxes" / ids["worker"]).exists()   # shared, copied once
        contents = json.loads((out / "manifest.json").read_text())["export"]["contents"]
        assert contents["shared_sandboxes"] == {ids["worker"]: ids["root"]}
        assert rep["sandbox_files"] == 2

        # A recorded directory that contains the store is refused.
        from hylo.export import _sandbox_of
        agent = {"id": "nobody"}
        assert _sandbox_of(agent, rt.session_dir, store, str(tmp_path / "project"), out) is None
        assert _sandbox_of(agent, rt.session_dir, store, "/", out) is None
        assert _sandbox_of(agent, rt.session_dir, store, str(Path.home()), out) is None
        assert _sandbox_of(agent, rt.session_dir, store, "relative/dir", out) is None
    finally:
        rt.shutdown()


def test_a_moved_session_is_exported_from_where_its_files_are_now(tmp_path):
    """An archived run: the session folder, the workspace and the trace
    toolbase captured, all moved since. ``sandbox`` and ``trace_dir`` say
    where they are; the record has the files and carries the capture."""
    store = tmp_path / "project" / ".hylo" / "store"
    workspace = tmp_path / "project" / "workspace"
    workspace.mkdir(parents=True)
    rt = Runtime(store_dir=store, session_id="s3", engine_factory=FakeEngine)   # never stepped
    logs = rt.session_dir / "agents"

    def listener(rec):
        rec.event_log = EventLog(logs / f"{rec.addr.id}.jsonl")
        rec.event_log.emit({"kind": "chunk", "text": "hello"})

    rt._spawn_listener = listener
    try:
        rt.root(AgentSpec(role_prompt="lead", label="root", sandbox_dir=str(workspace)))
        write_manifest(rt.session_dir, name="s3", config={"root": {"role_prompt": "lead"}}, runtime=rt)
        (workspace / "LOG.md").write_text("the work\n")
        rt._journal.flush()
        archive = tmp_path / "archive"
        shutil.copytree(rt.session_dir, archive / "session" / "s3", ignore=shutil.ignore_patterns("*.sock"))
        shutil.move(str(workspace), archive / "files")
        (archive / "captured").mkdir()
        (archive / "captured" / "calls.jsonl").write_text(json.dumps({"cwd": str(Path.home() / "x")}) + "\n")
        (archive / "captured" / "notes.txt").write_text("not part of a capture\n")
        sdir = archive / "session" / "s3"

        plain = export_session(sdir, tmp_path / "plain")
        assert plain["sandbox_files"] == 0                       # the recorded folder is gone
        assert not (tmp_path / "plain" / "capture").exists()
        assert json.loads((tmp_path / "plain" / "manifest.json").read_text())["export"]["contents"]["capture"] is False

        out = tmp_path / "rec"
        rep = export_session(sdir, out, sandbox=archive / "files", trace_dir=archive / "captured")
        assert rep["sandbox_files"] == 1
        root_id = summarize(sdir)["agents"][0]["id"]
        assert (out / "sandboxes" / root_id / "LOG.md").read_text() == "the work\n"
        assert sorted(p.name for p in (out / "capture").iterdir()) == ["calls.jsonl"]
        assert str(Path.home()) not in (out / "capture" / "calls.jsonl").read_text()   # scrubbed like the rest
        assert json.loads((out / "manifest.json").read_text())["export"]["contents"]["capture"] is True

        from hylo.trace import captured_dir, record_capture
        assert record_capture(out) == out / "capture" and captured_dir(out) == out / "capture"
        assert record_capture(tmp_path / "plain") is None

        with pytest.raises(FileNotFoundError):
            export_session(sdir, tmp_path / "bad1", sandbox=tmp_path / "nowhere")
        with pytest.raises(FileNotFoundError):
            export_session(sdir, tmp_path / "bad2", trace_dir=archive / "files")
    finally:
        rt.shutdown()


def test_the_home_path_written_with_dashes_is_scrubbed(tmp_path):
    from hylo.export import _scrubber

    home = str(Path.home())
    dashed = home.replace("/", "-")
    clean = _scrubber(tmp_path / "s", tmp_path / "store")
    assert clean(f"/tmp/run/{dashed}-code-project/out.json") == "/tmp/run/-HOME-code-project/out.json"
    assert clean(f"{home}/x and {dashed}") == "${HOME}/x and -HOME"
    assert clean(f"{dashed}ish") == f"{dashed}ish"           # a longer name is another name


def test_compactions_are_counted_in_the_summary_and_the_readme(tmp_path):
    from hylo.events import make_compaction_event
    from hylo.export import _compactions
    from hylo.provenance import _agent_stats

    log = EventLog(tmp_path / "a.jsonl")
    log.emit({"kind": "turn_start"})
    log.emit(make_compaction_event(trigger="auto", tokens_before=249058, tokens_after=21732,
                                   summary="  The width was 83.96 MeV.  ", duration_ms=74304))
    log.emit(make_compaction_event(tokens_before=244906, summary="", summary_withheld=True, kept=2, at=1798612665.58,
                                   trigger="sometimes", tokens_after=-1))
    log.emit({"kind": "turn_end"})
    events = [json.loads(line) for line in (tmp_path / "a.jsonl").read_text().splitlines()]
    first, second = [e for e in events if e["kind"] == "compaction"]
    assert first["summary"] == "The width was 83.96 MeV." and "summary_withheld" not in first
    assert second["summary_withheld"] is True and not {"summary", "trigger", "tokens_after"} & set(second)
    stats = _agent_stats(tmp_path / "a.jsonl")
    assert stats["compactions"] == 2
    assert stats["compaction_log"][0] == {"at": first["ts"], "trigger": "auto", "tokens_before": 249058, "tokens_after": 21732}
    assert stats["compaction_log"][1] == {"at": 1798612665.58, "tokens_before": 244906}
    assert _compactions({"agents": [{"label": "root", "compactions": 2}, {"label": "worker", "compactions": 0},
                                    {"id": "ag-1", "compactions": 1}]}) == "3 (root 2, ag-1 1)"
    assert _compactions({"agents": [{"label": "root"}]}) == "none"


def test_a_session_without_compactions_says_none(tmp_path):
    rt, store = _session(tmp_path)
    try:
        s = summarize(rt.session_dir)
        assert s["totals"]["compactions"] == 0 and all(a["compactions"] == 0 for a in s["agents"])
        export_session(rt.session_dir, tmp_path / "out", store_dir=store)
        assert "- context compactions: none" in next((tmp_path / "out").rglob("README.md")).read_text()
    finally:
        rt.shutdown()
