"""A session is not started on an engine that is installed but not signed in."""
import pytest

from hylo.web.hub import Hub, HubError


class _Logins:
    def __init__(self, rows):
        self.rows, self.hints = rows, {}

    def engine(self, engine, **_):
        if engine not in self.rows:
            raise ValueError("no such engine")
        return dict(self.rows[engine], label=engine.title())

    def close(self):
        pass


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    rows = {
        "claude_agent": {"installed": True, "signed_in": False},
        "codex": {"installed": True, "signed_in": True},
        "absent": {"installed": False, "signed_in": False},
    }
    h = Hub(store_dir=tmp_path / "store", work_dir=tmp_path / "work", logins=_Logins(rows))
    yield h
    h.close()


def test_an_engine_not_signed_in_is_refused_with_what_to_do(hub):
    with pytest.raises(HubError, match="Claude_Agent is not signed in. Sign in on the setup tab"):
        hub._require_signed_in("claude_agent")


def test_signed_in_unknown_and_uninstalled_engines_pass(hub):
    for engine in ("codex", "absent", "scripted", None):
        hub._require_signed_in(engine)


def test_claude_with_a_key_passes(hub, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    hub._require_signed_in("claude_agent")
