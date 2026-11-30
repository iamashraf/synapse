"""The agent worker reads its LiveKit secret through secret_from_env in main(), never at import."""
import pytest

from synapse.workers import agent


def test_file_secret_reaches_the_server(tmp_path, monkeypatch):
    p = tmp_path / "s"
    p.write_text("f" * 32)
    p.chmod(0o600)
    seen = {}
    monkeypatch.setattr(agent.server, "update_options", lambda **kw: seen.update(kw))
    agent.use_livekit_credentials({"LIVEKIT_API_KEY": "APIid", "LIVEKIT_API_SECRET_FILE": str(p),
                                   "SYNAPSE_REQUIRE_SECRET_FILES": "1"})
    assert seen == {"api_key": "APIid", "api_secret": "f" * 32}


def test_plain_secret_refused_under_strict_and_missing_fails_closed(monkeypatch):
    monkeypatch.setattr(agent.server, "update_options", lambda **kw: None)
    with pytest.raises(ValueError, match="LIVEKIT_API_SECRET"):
        agent.use_livekit_credentials({"LIVEKIT_API_SECRET": "f" * 32, "SYNAPSE_REQUIRE_SECRET_FILES": "1"})
    with pytest.raises(ValueError, match="LIVEKIT_API_SECRET"):
        agent.use_livekit_credentials({"LIVEKIT_API_KEY": "APIid"})


@pytest.mark.slow  # imports the worker in a fresh interpreter
def test_import_does_not_read_the_secret():
    import os
    import subprocess
    import sys
    # the SDK writes LIVEKIT_API_SECRET into a running worker's env beside _FILE: an import in a job process must not refuse that
    env = {**os.environ, "LIVEKIT_API_SECRET": "f" * 32, "LIVEKIT_API_SECRET_FILE": "/nonexistent", "SYNAPSE_REQUIRE_SECRET_FILES": "1"}
    r = subprocess.run([sys.executable, "-c", "import synapse.workers.agent"], env=env, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr[-2000:]
