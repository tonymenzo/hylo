"""Shared pytest fixtures.

Concrete fixtures (ephemeral runtime, scripted agents, temp stores) are
added as the corresponding modules land.
"""

import os

# Never start a real ``claude`` CLI to read its model table in tests.
os.environ.setdefault("HYLO_MODEL_PROBE", "0")
# Nor is the Claude CLI connected in the background when an engine is built.
os.environ.setdefault("HYLO_WARM_CONNECT", "0")


import pytest


@pytest.fixture(autouse=True)
def _no_legacy_user_env(tmp_path_factory, monkeypatch):
    """Tests never read the machine's ~/.config/conjure/.env (the pre-0.3.0 name)."""
    from hylo import env as env_mod

    monkeypatch.setattr(env_mod, "LEGACY_USER_ENV_PATH", tmp_path_factory.mktemp("legacy") / "absent.env")


@pytest.fixture(autouse=True)
def _no_codex_list_from_another_test():
    """What one test's Codex said its models are is not the next test's list."""
    from hylo import models

    models.forget_codex_models()
