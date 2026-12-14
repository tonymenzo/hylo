"""Continuing a stopped session: ``Runtime.resume``, ``Driver.resumed``
and the engines' ``resume_state`` / ``restore``."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from hylo.driver import RESUMED_NEW_NOTE, RESUMED_NOTE, Driver
from hylo.errors import HyloError
from hylo.persistence import Journal
from hylo.record import AgentSpec
from hylo.runtime import Runtime
from hylo.scripted import BehaviorRegistry


def _wait(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def _registry(seen: list):
    reg = BehaviorRegistry()

    def note(engine, prompt, envelopes):
        seen.append((engine.record.addr.label, prompt, [e.body for e in envelopes]))
        return "ok"

    for role in ("root", "kept", "ended"):
        reg.register(role, note)
    return reg


def _stopped_session(tmp_path: Path):
    """A session with a root and two children, one of them terminated,
    that took a message each and was then stopped."""
    seen: list = []
    rt = Runtime(store_dir=tmp_path, session_id="hylo-one", engine_factory=_registry(seen).factory())
    root = rt.root(AgentSpec(role_prompt="root", label="root"))
    kept = rt._spawn(parent=root, spec=AgentSpec(role_prompt="kept", label="kept"))
    ended = rt._spawn(parent=root, spec=AgentSpec(role_prompt="ended", label="ended"))
    rt.send_external(to=root, body="first")
    rt.send_external(to=kept, body="for kept")
    assert _wait(lambda: len(seen) == 2)
    rt.terminate(ended, requested_by="test")
    assert _wait(lambda: len(seen) == 3)                     # the root is told its child ended
    rt.shutdown()
    return root, kept, ended


def _texts(rt: Runtime, addr) -> list:
    return [e.body for e in rt.read_inbox(addr) if isinstance(e.body, str)]


def _continued(tmp_path: Path, seen: list) -> Runtime:
    return Runtime(store_dir=tmp_path, session_id="hylo-one", engine_factory=_registry(seen).factory())


def test_agents_come_back_as_they_were(tmp_path):
    root, kept, ended = _stopped_session(tmp_path)
    seen: list = []
    rt = _continued(tmp_path, seen)
    assert rt.resume() == root == rt.root_addr
    assert rt.record_for(root).status == "idle" and rt.record_for(kept).status == "idle"
    assert rt.record_for(ended).status == "terminated" and rt.record_for(ended).driver is None
    assert rt.record_for(kept).depth == 1 and rt.record_for(kept).parent == root
    assert kept in rt.record_for(root).capabilities          # the root can still write to its child
    assert _texts(rt, root) == ["first"]
    # What was delivered before the stop is not delivered again.
    time.sleep(0.2)
    assert seen == []
    rt.shutdown()


def test_the_next_message_is_the_only_one_delivered_and_says_what_happened(tmp_path):
    root, kept, _ended = _stopped_session(tmp_path)
    seen: list = []
    rt = _continued(tmp_path, seen)
    rt.resume()
    rt.send_external(to=root, body="second")
    assert _wait(lambda: len(seen) == 1)
    label, prompt, bodies = seen[0]
    assert label == "root" and bodies == ["second"]
    assert prompt.startswith(RESUMED_NEW_NOTE)               # the scripted engine keeps no conversation
    assert [e.seq for e in rt.read_inbox(root)] == [1, 2, 3]
    rt.send_external(to=root, body="third")
    assert _wait(lambda: len(seen) == 2)
    assert not seen[1][1].startswith("[This session")        # said once
    rt.shutdown()


def test_the_journal_is_added_to_and_still_replays(tmp_path):
    root, kept, ended = _stopped_session(tmp_path)
    rt = _continued(tmp_path, [])
    rt.resume()
    rt.send_external(to=root, body="second")
    sdir = rt.session_dir
    rt.shutdown()
    kinds = [e["kind"] for e in Journal.read_all(sdir)]
    assert kinds.count("spawn") == 3 and kinds.count("resume") == 1 and kinds.count("terminate") == 1
    replayed = Runtime.replay(sdir)
    assert _texts(replayed, root) == ["first", "second"]
    assert replayed.record_for(ended).status == "terminated" and replayed.record_for(kept).status != "terminated"
    # And it can be continued again.
    again = _continued(tmp_path, [])
    assert again.resume() == root
    again.shutdown()


def test_refused_without_a_journal(tmp_path):
    rt = Runtime(store_dir=tmp_path, session_id="hylo-none")
    with pytest.raises(HyloError, match="no journal"):
        rt.resume()
    rt.shutdown()
    with pytest.raises(HyloError, match="no store"):
        Runtime().resume()



def test_a_session_whose_root_had_ended_comes_back_with_its_root(tmp_path):
    first = Runtime(store_dir=tmp_path, session_id="hylo-two", engine_factory=_registry([]).factory())
    root = first.root(AgentSpec(role_prompt="root", label="root"))
    child = first._spawn(parent=root, spec=AgentSpec(role_prompt="kept", label="kept"))
    first.terminate(root, requested_by="test")
    sdir = first.session_dir
    first.shutdown()
    assert Runtime.replay(sdir).record_for(root).status == "terminated"

    seen: list = []
    rt = Runtime(store_dir=tmp_path, session_id="hylo-two", engine_factory=_registry(seen).factory())
    assert rt.resume() == root
    assert rt.record_for(root).status == "idle" and rt.record_for(child).status == "terminated"
    rt.send_external(to=root, body="again")
    assert _wait(lambda: len(seen) == 1) and seen[0][2] == ["again"]
    rt.shutdown()
    # The record shows it alive from then on.
    assert "revive" in [e["kind"] for e in Journal.read_all(sdir)]
    assert Runtime.replay(sdir).record_for(root).status != "terminated"


def test_what_arrived_after_the_last_turn_began_is_delivered_and_a_cut_off_turn_is_said(tmp_path):
    root, kept, _ended = _stopped_session(tmp_path)
    # While the root's last turn ran, a message came that the turn was never given.
    first = _continued(tmp_path, [])
    first.resume()
    cut = time.time()
    time.sleep(0.01)
    first.send_external(to=first.root_addr, body="late")     # journaled; the session stops before a turn takes it
    first._records[root].driver.stop()
    first.shutdown()

    seen: list = []
    rt = _continued(tmp_path, seen)
    # The root's last turn began at ``cut`` and never ended; the child's had ended.
    rt.resume(last_turn=lambda record: (cut, False) if record.addr == root else (cut, True))
    assert _wait(lambda: len(seen) >= 1)
    label, prompt, bodies = seen[0]
    assert label == "root" and "late" in bodies and "first" not in bodies
    assert prompt.startswith(RESUMED_NEW_NOTE)
    assert _wait(lambda: any(isinstance(b, dict) and b.get("kind") == "resumed" for _l, _p, bs in seen for b in bs))
    assert all(label == "root" for label, _p, _b in seen)     # the child, whose turn had ended, is not started
    rt.shutdown()


def test_an_agent_whose_last_turn_ended_is_not_started(tmp_path):
    root, kept, _ended = _stopped_session(tmp_path)
    seen: list = []
    rt = _continued(tmp_path, seen)
    # Its turn began before its messages arrived and ended: it read them itself, during the turn.
    rt.resume(last_turn=lambda record: (0.0, True))
    time.sleep(0.2)
    assert seen == [] and rt.record_for(root).driver._cursor == rt.record_for(root).inbox.latest_seq()
    rt.shutdown()


def test_introductions_and_session_permissions_are_kept(tmp_path):
    first = Runtime(store_dir=tmp_path, session_id="hylo-three")
    root = first.root(AgentSpec(role_prompt="root", label="root"))
    a = first._spawn(parent=root, spec=AgentSpec(role_prompt="a", label="a"))
    b = first._spawn(parent=root, spec=AgentSpec(role_prompt="b", label="b"))
    assert b not in first.record_for(a).capabilities
    first.introduce(a, b)
    req = first.submit_permission_request(addr=a, tool_name="Bash", args={})
    first.resolve_permission(req.req_id, "allow", scope="session")
    sdir = first.session_dir
    first.shutdown()

    assert b in Runtime.replay(sdir).record_for(a).capabilities
    rt = Runtime(store_dir=tmp_path, session_id="hylo-three")
    rt.resume()
    assert b in rt.record_for(a).capabilities and a not in rt.record_for(b).capabilities
    assert rt.session_allow_contains(a, "Bash") and not rt.session_allow_contains(b, "Bash")
    rt.shutdown()


def test_a_continuation_that_fails_leaves_the_record_as_it_was(tmp_path):
    root, _kept, _ended = _stopped_session(tmp_path)
    sdir = tmp_path / "sessions" / "hylo-one"
    before = [e["kind"] for e in Journal.read_all(sdir)]

    def broken(record, runtime):
        raise RuntimeError("no engine here")

    rt = Runtime(store_dir=tmp_path, session_id="hylo-one", engine_factory=broken)
    with pytest.raises(RuntimeError, match="no engine here"):
        rt.resume()
    rt.shutdown()
    assert [e["kind"] for e in Journal.read_all(sdir)] == before
    again = _continued(tmp_path, [])
    assert again.resume() == root
    again.shutdown()


class _Engine:
    def __init__(self, keeps: bool) -> None:
        self.keeps, self.given = keeps, None

    def restore(self, state, meta):
        self.given = (state, meta)
        return self.keeps

    def resume_state(self):
        return {"thread": "t-2"}

    def cost(self):
        return 0.5

    def usage(self):
        return {"tokens_in": 10, "tokens_out": 5, "unpriced_tokens": 0, "token_usage": {"input": 10, "output": 5}}


def _driver(tmp_path, engine):
    from hylo.agent import Agent

    rt = Runtime(store_dir=tmp_path)
    record = rt.record_for(rt.root(AgentSpec(role_prompt="r", label="root")))
    rt.send_external(to=record.addr, body="old")
    record.meta.update({"resume": {"thread": "t-1"}, "cost_usd": 2.0, "tokens": 100,
                        "token_usage": {"input": 80, "output": 20}})
    return rt, record, Driver(agent=Agent(record=record, engine=engine), runtime=rt)


def test_an_engine_that_restores_goes_on_from_its_own_totals(tmp_path):
    engine = _Engine(keeps=True)
    rt, record, driver = _driver(tmp_path, engine)
    driver.resumed()
    assert engine.given[0] == {"thread": "t-1"} and engine.given[1]["tokens"] == 100
    assert driver._cursor == 1 and driver._resume_note == RESUMED_NOTE
    driver.note_meta()
    assert record.meta["cost_usd"] == 0.5 and record.meta["tokens"] == 15   # the engine's own count
    assert record.meta["resume"] == {"thread": "t-2"}
    rt.shutdown()


def test_an_engine_that_starts_over_keeps_the_totals_so_far(tmp_path):
    engine = _Engine(keeps=False)
    rt, record, driver = _driver(tmp_path, engine)
    driver.resumed()
    assert driver._resume_note == RESUMED_NEW_NOTE
    driver.note_meta()
    assert record.meta["cost_usd"] == 2.5 and record.meta["tokens"] == 115
    assert record.meta["token_usage"] == {"input": 90, "output": 25}
    rt.shutdown()


def test_codex_picks_its_thread_up(tmp_path):
    from hylo.engines.codex import CodexEngine

    rt = Runtime(store_dir=tmp_path / "store")
    record = rt.record_for(rt.root(AgentSpec(role_prompt="r", label="root")))
    (tmp_path / "sb").mkdir()

    def engine():
        return CodexEngine(record=record, runtime=rt, sandbox_dir=tmp_path / "sb", codex_home=tmp_path / "home",
                           codex_bin="codex")

    old, new = "01a26410-d5d7-74d2-9e9b-8f4533b204d4", "01a265eb-3452-7712-b87b-32b68feb5741"
    e = engine()
    assert e.resume_state() is None
    assert e.restore({"thread": old}, {}) is False            # nothing of that thread on disk
    assert e.restore(None, {}) is False and e.thread_id is None
    day = tmp_path / "home" / "sessions" / "2026" / "12" / "11"
    day.mkdir(parents=True)
    (day / f"rollout-2026-12-11T07-45-55-{old}.jsonl").write_text("{}\n")
    time.sleep(0.02)
    (day / f"rollout-2026-12-11T16-24-03-{new}.jsonl").write_text("{}\n")

    e = engine()
    assert e.restore({"thread": old}, {"token_usage": {"input": 7, "output": 3}, "system_prompt": "be terse"}) is True
    assert e.thread_id == old and e.resume_state() == {"thread": old}
    assert e.system_prompt_text == "be terse" and e._token_usage["input"] == 7
    assert e._command("go")[:4] == ["codex", "exec", "resume", old]
    # A session recorded before the thread was journaled: the latest in the agent's home.
    e = engine()
    assert e.restore(None, {}) is True and e.thread_id == new
    # Not a thread id: never passed to the command line.
    e = engine()
    assert e.restore({"thread": "--help"}, {}) is True and e.thread_id == new
    rt.shutdown()


def test_the_web_command_continues_only_a_stored_session_that_is_not_running(tmp_path, monkeypatch):
    import os

    from hylo.daemon import pid_path_for
    from hylo.web import launch
    from hylo.web.launch import url_path_for

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    store = tmp_path / "store"
    config = tmp_path / "c.yaml"
    config.write_text(f"llms:\n  default:\n    provider: anthropic\nruntime:\n  store_dir: {store}\nroot:\n  role_prompt: idle\n  engine: scripted-none\n")
    served: list = []
    monkeypatch.setattr(launch, "_serve_live", lambda cfg, name, **kw: served.append((name, kw.get("resume"))) or 0)

    assert launch.cmd_web(config, name="hylo-gone", resume=True, open_browser=False) == 2     # nothing stored
    assert launch.cmd_web(config, name=None, resume=True, open_browser=False) == 2
    first = Runtime(store_dir=store, session_id="hylo-kept")
    first.root(AgentSpec(role_prompt="idle", label="root"))
    first.shutdown()
    # Left by a session that did not stop cleanly: a PID that is no process, and its address.
    pid, url = pid_path_for("hylo-kept"), url_path_for("hylo-kept")
    pid.parent.mkdir(parents=True)
    pid.write_text("999999")
    url.write_text("http://127.0.0.1:1/?token=x")
    assert launch.cmd_web(config, name="hylo-kept", resume=True, open_browser=False) == 0
    assert served == [("hylo-kept", True)] and not pid.exists() and not url.exists()
    # Running: refused, and its files are left alone.
    pid.write_text(str(os.getpid()))
    assert launch.cmd_web(config, name="hylo-kept", resume=True, open_browser=False) == 2
    assert pid.exists() and len(served) == 1
