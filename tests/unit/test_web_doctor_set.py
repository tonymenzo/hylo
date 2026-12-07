"""A setup row the hub can change: what a row may offer, what the hub
refuses, and that the operator's command gets the key and the value as
two plain arguments."""

from __future__ import annotations

import json
import logging
import sys
import time
from pathlib import Path

import pytest

from hylo.cli import main
from hylo.web.hub import DoctorSet, Hub, HubServer, parse_doctor_rows
from hylo.web.logins import EngineLogins
from tests.unit.test_web import _req

VALUE = "/opt/the tools/sol'ver\"; rm -rf ~ $(id) `id` | x > y & *"


@pytest.fixture
def env(tmp_path):
    """A hub whose doctor reads a settings file and offers three rows
    for editing, and whose doctor-set writes that file (and logs what
    it was called with)."""
    settings, log = tmp_path / "settings.json", tmp_path / "set.log"
    settings.write_text("{}")
    doctor = tmp_path / "doctor.py"
    doctor.write_text(
        "import json\n"
        f"s = json.load(open({str(settings)!r}))\n"
        "rows = [dict(name='python', ok=True, detail='found'),\n"
        "        dict(name='solver', ok=bool(s.get('solver_path')), detail='', edit=dict(key='solver_path', value=s.get('solver_path', ''), kind='path')),\n"
        "        dict(name='render', ok=False, required=False, edit=dict(key='render_path', value=s.get('render_path', ''), kind='path')),\n"
        "        dict(name='manual', ok=False, required=False, edit=dict(key='manual_url', value='x', kind='url'))]\n"
        "print(json.dumps(rows))\n"
    )
    setter = tmp_path / "set.py"
    setter.write_text(
        "import json, os, sys, time\n"
        f"open({str(log)!r}, 'a').write(json.dumps({{'argv': sys.argv[1:], 'stdin': sys.stdin.read(), 'cwd': os.getcwd()}}) + '\\n')\n"
        "key, value = sys.argv[-2], sys.argv[-1]\n"
        "if value == 'slow': time.sleep(30)\n"
        "if value == 'refuse': print(json.dumps(dict(ok=False, error='no such file:\\n  ' + 'x' * 900))); sys.exit(0)\n"
        "if value == 'crash': print('Traceback (most recent call last):'); sys.exit(3)\n"
        "if value == 'liar': print(json.dumps(dict(ok=True))); sys.exit(1)\n"
        "if value == 'mute': sys.exit(0)\n"
        f"p = {str(settings)!r}\n"
        "s = json.load(open(p))\n"
        "s[key] = value\n"
        "if not value: s.pop(key)\n"
        "json.dump(s, open(p, 'w')); print(json.dumps(dict(ok=True)))\n"
    )
    hub = Hub(store_dir=tmp_path / "store", work_dir=tmp_path / "work", logins=EngineLogins(path=str(tmp_path / "none")),
              doctor=[sys.executable, str(doctor)], doctor_set=[sys.executable, str(setter), "--fixed"])
    hub.doctor.result()
    web = HubServer(hub, port=0).start()
    yield {"web": web, "hub": hub, "settings": settings, "log": log, "tmp": tmp_path, "doctor": doctor}
    web.stop()
    hub.close()


def _calls(env):
    return [json.loads(line) for line in env["log"].read_text().splitlines()] if env["log"].exists() else []


def _rows(env):
    env["hub"].doctor.result()
    return {r["name"]: r for r in _req(env["web"], "GET", "/hub/api/doctor")[1]["rows"]}


# ---------- what a row may offer ----------


def test_a_row_may_offer_an_edit_and_anything_else_leaves_it_read_only():
    rows = parse_doctor_rows(json.dumps([
        {"name": "a", "ok": False, "edit": {"key": "solver_path", "value": "/x y", "kind": "path"}},
        {"name": "b", "ok": False, "edit": {"key": "p", "kind": "path"}},
        {"name": "c", "ok": False, "edit": {"key": "p2", "value": None, "kind": "path"}},
        {"name": "plain", "ok": True},
    ]))
    assert rows[0]["edit"] == {"key": "solver_path", "value": "/x y", "kind": "path"}
    assert rows[1]["edit"] == rows[2]["edit"] | {"key": "p"} == {"key": "p", "value": "", "kind": "path"}
    assert "edit" not in rows[3]
    for bad in ("path", 3, [], {}, {"key": "k"}, {"key": "k", "kind": "url"}, {"key": "k", "kind": "PATH"},
                {"key": "K", "kind": "path"}, {"key": "9k", "kind": "path"}, {"key": "a-b", "kind": "path"},
                {"key": "a b", "kind": "path"}, {"key": "../x", "kind": "path"}, {"key": "k" * 65, "kind": "path"},
                {"key": "", "kind": "path"}, {"key": 3, "kind": "path"}, {"key": "k\n", "kind": "path"},
                {"key": "k", "kind": "path", "value": 5}, {"key": "k", "kind": "path", "value": "a\nb"},
                {"key": "k", "kind": "path", "value": "x" * 4097}):
        [row] = parse_doctor_rows(json.dumps([{"name": "n", "ok": False, "detail": "d", "edit": bad}]))
        assert "edit" not in row and row == {"name": "n", "ok": False, "detail": "d", "required": True}, bad


def test_the_page_is_given_the_edits_only_when_the_hub_can_apply_them(env, tmp_path):
    out = _req(env["web"], "GET", "/hub/api/doctor")[1]
    rows = {r["name"]: r for r in out["rows"]}
    assert out["editable"] is True and rows["solver"]["edit"] == {"key": "solver_path", "value": "", "kind": "path"}
    assert "edit" not in rows["python"] and "edit" not in rows["manual"]         # an unknown kind is read-only
    hub = Hub(store_dir=tmp_path / "s2", work_dir=tmp_path / "w2", logins=EngineLogins(path=str(tmp_path / "none")),
              doctor=[sys.executable, str(env["doctor"])])
    web = HubServer(hub, port=0).start()
    try:
        hub.doctor.result()
        out = _req(web, "GET", "/hub/api/doctor")[1]
        assert out["editable"] is False and not any("edit" in r for r in out["rows"])
        status, err = _req(web, "POST", "/hub/api/doctor/set", body={"key": "solver_path", "value": "/x"})
        assert status == 400 and "--doctor-set" in err["error"]
    finally:
        web.stop()
        hub.close()
    assert _calls(env) == []


# ---------- applying one ----------


def test_the_command_gets_the_key_and_the_value_as_two_arguments_and_the_checks_run_again(env):
    runs = env["hub"].doctor.runs
    status, out = _req(env["web"], "POST", "/hub/api/doctor/set", body={"key": "solver_path", "value": VALUE})
    assert status == 200 and out["editable"] is True
    [call] = _calls(env)
    # no shell: spaces, quotes, ; $() backticks and globs arrive as they were typed, in one argument
    assert call["argv"] == ["--fixed", "solver_path", VALUE] and call["stdin"] == ""
    assert json.loads(env["settings"].read_text()) == {"solver_path": VALUE}
    assert env["hub"].doctor.runs == runs + 1
    rows = _rows(env)
    assert rows["solver"]["ok"] is True and rows["solver"]["edit"]["value"] == VALUE
    # an empty value clears
    assert _req(env["web"], "POST", "/hub/api/doctor/set", body={"key": "solver_path", "value": ""})[0] == 200
    assert _calls(env)[-1]["argv"] == ["--fixed", "solver_path", ""] and json.loads(env["settings"].read_text()) == {}
    assert _rows(env)["solver"]["ok"] is False


def test_a_refusal_is_one_bounded_line_and_nothing_is_checked_again(env):
    web, runs = env["web"], env["hub"].doctor.runs
    status, out = _req(web, "POST", "/hub/api/doctor/set", body={"key": "solver_path", "value": "refuse"})
    assert status == 400 and out["error"].startswith("no such file: xxx") and "\n" not in out["error"] and len(out["error"]) == 300
    status, out = _req(web, "POST", "/hub/api/doctor/set", body={"key": "solver_path", "value": "crash"})
    assert status == 400 and out["error"] == "not saved (exit status 3)" and "Traceback" not in out["error"]
    # a non-zero exit is a refusal whatever was printed; so is saying nothing
    assert _req(web, "POST", "/hub/api/doctor/set", body={"key": "solver_path", "value": "liar"})[1]["error"] == "not saved (exit status 1)"
    assert _req(web, "POST", "/hub/api/doctor/set", body={"key": "solver_path", "value": "mute"})[1]["error"] == "not saved"
    assert env["hub"].doctor.runs == runs and json.loads(env["settings"].read_text()) == {}


@pytest.mark.parametrize("body", [
    {"key": "python", "value": "/x"}, {"key": "manual_url", "value": "/x"}, {"key": "other_path", "value": "/x"},
    {"key": "PATH", "value": "/x"}, {"key": "../solver_path", "value": "/x"}, {"key": "solver_path ", "value": "/x"},
    {"key": "", "value": "/x"}, {"key": None, "value": "/x"}, {"key": ["solver_path"], "value": "/x"}, {"value": "/x"},
    {"key": "solver_path"}, {"key": "solver_path", "value": None}, {"key": "solver_path", "value": 5},
    {"key": "solver_path", "value": ["/x"]}, {"key": "solver_path", "value": "/a\n/b"}, {"key": "solver_path", "value": "/a\x00"},
    {"key": "solver_path", "value": "/a\x1b[0m"}, {"key": "solver_path", "value": "/a\x7f"}, {"key": "solver_path", "value": "x" * 4097},
])
def test_what_the_hub_refuses_never_reaches_the_command(env, body):
    status, out = _req(env["web"], "POST", "/hub/api/doctor/set", body=body)
    assert status == 400 and out["ok"] is False
    assert _calls(env) == [] and json.loads(env["settings"].read_text()) == {}


def test_a_value_of_the_longest_length_is_taken(env):
    assert _req(env["web"], "POST", "/hub/api/doctor/set", body={"key": "render_path", "value": "x" * 4096})[0] == 200
    assert len(_calls(env)[-1]["argv"][-1]) == 4096


def test_the_route_needs_the_token_the_host_and_a_post(env):
    web, body = env["web"], {"key": "solver_path", "value": "/x"}
    assert _req(web, "POST", "/hub/api/doctor/set", body=body, token=False)[0] == 401
    assert _req(web, "POST", "/hub/api/doctor/set", body=body, token="wrong")[0] == 401
    assert _req(web, "POST", "/hub/api/doctor/set", body=body, host="evil.example")[0] == 421
    assert _req(web, "GET", "/hub/api/doctor/set?key=solver_path&value=/x")[0] == 404
    assert _calls(env) == []


def test_only_a_key_the_last_result_offered_is_taken(env):
    """A row that stops offering its edit can no longer be changed."""
    env["doctor"].write_text("import json\nprint(json.dumps([dict(name='solver', ok=False)]))\n")
    env["hub"].doctor.result(refresh=True)
    status, out = _req(env["web"], "POST", "/hub/api/doctor/set", body={"key": "solver_path", "value": "/x"})
    assert status == 400 and out["error"] == "not a setting this page can change" and _calls(env) == []


def test_a_command_that_does_not_answer_is_given_up_on(tmp_path):
    script = tmp_path / "slow.py"
    script.write_text("import time\ntime.sleep(30)\n")
    t0 = time.monotonic()
    assert DoctorSet([sys.executable, str(script)], timeout_s=0.5).apply("k", "v") == "not saved: no answer within 0.5s"
    assert time.monotonic() - t0 < 5
    assert DoctorSet([str(tmp_path / "missing-program")]).apply("k", "v").startswith("not saved: the command could not be run")
    with pytest.raises(ValueError):
        DoctorSet([])


def test_the_value_is_not_logged(env, caplog):
    caplog.set_level(logging.INFO)
    secret = "/secret/place/7f3a9e01"
    assert _req(env["web"], "POST", "/hub/api/doctor/set", body={"key": "solver_path", "value": secret})[0] == 200
    assert _req(env["web"], "POST", "/hub/api/doctor/set", body={"key": "solver_path", "value": "refuse"})[0] == 400
    assert secret not in caplog.text and "refuse" not in caplog.text


# ---------- the option, the page ----------


def test_the_option_is_split_once_and_needs_the_hub_and_a_doctor(monkeypatch, tmp_path, capsys):
    seen = {}

    def fake_hub(**kw):
        seen.update(kw)
        return 0
    monkeypatch.setattr("hylo.web.launch.cmd_web_hub", fake_hub)
    assert main(["web", "--hub", "--store", str(tmp_path), "--doctor", "check --json", "--doctor-set", "apply 'two words' --x"]) == 0
    assert seen["doctor"] == "check --json" and seen["doctor_set"] == "apply 'two words' --x"
    with pytest.raises(SystemExit):
        main(["web", "--doctor-set", "apply", str(tmp_path / "c.yaml")])
    # --doctor-set without --doctor, and an empty one, stop the hub at start
    from hylo.web import launch
    monkeypatch.undo()
    assert launch.cmd_web_hub(store_dir=tmp_path, doctor_set="apply", open_browser=False) == 2
    assert launch.cmd_web_hub(store_dir=tmp_path, doctor="check", doctor_set="  ", open_browser=False) == 2
    said = capsys.readouterr().out
    assert "--doctor-set needs --doctor" in said and "--doctor-set: empty command" in said


def test_the_page_edits_a_row_in_its_own_place():
    static = Path(__file__).resolve().parents[2] / "src" / "hylo" / "web" / "static"
    js, css = (static / "hub.js").read_text(), (static / "hub.css").read_text()
    edits = js.split("const Edits = {", 1)[1].split("function paintDoctor", 1)[0]
    assert 'call("doctor/set", { method: "POST", body: { key, value } })' in edits
    assert 'placeholder: e.hint || e.kind' in edits and 'if (ev.key === "Enter")' in edits and 'ev.key === "Escape"' in edits
    assert "innerHTML" not in edits and "toast(" not in edits                 # a refusal is said in the row, as text
    assert 'text: "Save"' not in edits and 'text: "Clear"' not in edits and ".gone" not in css   # Enter or leaving the field saves
    assert 'input.addEventListener("change"' in edits and "text-overflow" not in css.split(".edit-note {", 1)[1].split("}", 1)[0]
    assert 'call("doctor/choose", { method: "POST", body: { key: e.key } })' in edits and ".checks.has-edit li {" in css


# ---------- Choose…: this machine's file dialog ----------

def test_an_edit_may_name_what_choose_opens():
    rows = parse_doctor_rows(json.dumps([
        {"name": "a", "ok": False, "edit": {"key": "a_path", "kind": "path", "pick": "folder"}},
        {"name": "b", "ok": False, "edit": {"key": "b_path", "kind": "path", "pick": "file"}},
        {"name": "c", "ok": False, "edit": {"key": "c_path", "kind": "path", "pick": "socket"}},
    ]))
    assert [r["edit"].get("pick") for r in rows] == ["folder", "file", None]


def test_the_dialog_is_offered_only_in_front_of_the_person(monkeypatch):
    from hylo.web import choose
    for name in ("SSH_CONNECTION", "SSH_TTY", "HYLO_FILE_DIALOG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(choose.sys, "platform", "darwin")
    monkeypatch.setattr(choose.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(choose.Path, "exists", lambda self: False)
    assert choose.available()
    monkeypatch.setenv("SSH_CONNECTION", "1.2.3.4 5 6.7.8.9 22")
    assert not choose.available()
    monkeypatch.delenv("SSH_CONNECTION")
    monkeypatch.setenv("HYLO_FILE_DIALOG", "off")
    assert not choose.available()
    monkeypatch.delenv("HYLO_FILE_DIALOG")
    monkeypatch.setattr(choose.sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert not choose.available()
    monkeypatch.setenv("DISPLAY", ":0")
    assert choose.available()


def test_the_dialog_commands_take_the_words_as_data(tmp_path):
    from hylo.web import choose
    mac = choose.argv("/usr/bin/osascript", "folder", 'Mad"Graph\\', '/a "b"')
    assert mac[:4] == ["/usr/bin/osascript", "-l", "JavaScript", "-e"] and mac[5:] == ["folder", 'Mad"Graph\\', '/a "b"']
    assert "Mad" not in mac[4] and "activateIgnoringOtherApps" in mac[4]      # the words are arguments, not script
    assert choose.argv("/usr/bin/zenity", "folder", "x", "/a")[-1] == "--directory"
    assert "--getopenfilename" in choose.argv("/usr/bin/kdialog", "file", "x", "/a")
    inner = tmp_path / "there"
    inner.mkdir()
    assert choose._start(str(inner / "gone" / "bin")) == str(inner)


def test_choose_answers_with_the_path_and_saves_nothing(env, monkeypatch):
    from hylo.web import choose
    doctor = env["doctor"]
    doctor.write_text(doctor.read_text().replace("kind='path')),\n        dict(name='render'", "kind='path', pick='folder')),\n        dict(name='render'"))
    env["hub"].doctor.start()
    env["hub"].doctor.result()
    seen = []
    monkeypatch.setattr(choose, "_tool", lambda: "/usr/bin/osascript")
    monkeypatch.setattr(choose.subprocess, "run", lambda argv, **kw: seen.append(argv) or type("R", (), {"returncode": 0, "stdout": b"/opt/solver/\n"})())
    assert _req(env["web"], "GET", "/hub/api/doctor")[1]["choose"] is True
    assert _req(env["web"], "POST", "/hub/api/doctor/choose", body={"key": "solver_path"}) == (200, {"path": "/opt/solver"})
    assert seen[0][5] == "folder" and _calls(env) == []
    # A row with no pick, or one not offered, is refused; a closed dialog is no path.
    assert _req(env["web"], "POST", "/hub/api/doctor/choose", body={"key": "render_path"})[0] == 400
    assert _req(env["web"], "POST", "/hub/api/doctor/choose", body={"key": "nope"})[0] == 400
    monkeypatch.setattr(choose.subprocess, "run", lambda argv, **kw: type("R", (), {"returncode": 1, "stdout": b""})())
    assert _req(env["web"], "POST", "/hub/api/doctor/choose", body={"key": "solver_path"}) == (200, {"path": None})
    monkeypatch.setattr(choose, "_tool", lambda: None)
    assert _req(env["web"], "GET", "/hub/api/doctor")[1]["choose"] is False
    assert _req(env["web"], "POST", "/hub/api/doctor/choose", body={"key": "solver_path"})[0] == 400


def test_an_edit_may_carry_a_hint_for_the_empty_field():
    rows = parse_doctor_rows(json.dumps([
        {"name": "a", "ok": False, "edit": {"key": "a_path", "kind": "path", "hint": " path/to/solver (has bin/solve) "}},
        {"name": "b", "ok": False, "edit": {"key": "b_path", "kind": "path", "hint": "x" * 121}},
        {"name": "c", "ok": False, "edit": {"key": "c_path", "kind": "path", "hint": "a\nb"}},
        {"name": "d", "ok": False, "edit": {"key": "d_path", "kind": "path", "hint": 3}},
    ]))
    assert [r["edit"].get("hint") for r in rows] == ["path/to/solver (has bin/solve)", None, None, None]


def test_a_rows_name_may_link_to_an_https_address_and_nothing_else():
    [row] = parse_doctor_rows(json.dumps([{"name": "Pythia 8", "ok": True, "url": "https://pythia.org/"}]))
    assert row["url"] == "https://pythia.org/"
    for bad in ["http://pythia.org/", "javascript:alert(1)", "https://pythia.org/ x", "https://", "file:///etc/passwd",
                "https://a.example/\"onmouseover=", 7, None, "https://user:pw@a.example/"]:
        [row] = parse_doctor_rows(json.dumps([{"name": "n", "ok": True, "url": bad}]))
        assert "url" not in row, bad
