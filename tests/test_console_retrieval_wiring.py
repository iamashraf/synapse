"""KNOWLEDGE_SETTINGS reaches the real console entry: run_serve builds the app that answers /api/retrieval/settings."""
from dataclasses import replace

import pytest

from console_fixtures import ORIGIN, PW
from fastapi.testclient import TestClient
from seeded import studio_catalogue
from synapse.console import __main__ as cli
from synapse.knowledge.settings import load_settings

URL = "/api/retrieval/settings"
BODY = {"top_k": 5, "temperature": None, "top_p": None}


def served_app(monkeypatch, tmp_path, settings):
    got = []
    monkeypatch.setenv("CONSOLE_DATA_DIR", str(tmp_path / "d"))
    if settings is None:
        monkeypatch.delenv("KNOWLEDGE_SETTINGS", raising=False)
    else:
        monkeypatch.setenv("KNOWLEDGE_SETTINGS", str(settings))
    monkeypatch.setattr(cli.serving, "serve", lambda app, *a, **k: got.append(app))
    real = cli.retrieval_config
    monkeypatch.setattr(cli, "retrieval_config", lambda: replace(real(), catalogue=studio_catalogue))  # no studio service here
    cli.run_serve()
    return got[0]


def admin(app):
    app.state.ctx.users.add_user("alice", PW, "admin")
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert c.post("/api/login", json={"username": "alice", "password": PW}).status_code == 204
    return c, {"X-CSRF-Token": c.get("/api/me").json()["csrf"]}


def test_env_file_is_served_and_a_put_round_trips(monkeypatch, tmp_path):
    f = tmp_path / "knowledge_settings.json"
    c, h = admin(served_app(monkeypatch, tmp_path, f))
    assert c.get(URL).status_code == 200
    assert c.put(f"{URL}/general_help", json=BODY, headers=h).status_code == 200
    assert load_settings(f)["general_help"].top_k == 5
    assert c.get(URL).json()["items"][0]["settings"]["top_k"] == 5


def test_the_real_entry_reads_the_serving_model(monkeypatch, tmp_path):
    """deploy/providers.toml serves knowledge answers on Claude, which refuses temperature: not offered, not saved."""
    monkeypatch.delenv("SYNAPSE_MODEL_PROFILE", raising=False)
    monkeypatch.delenv("SYNAPSE_PROVIDERS_FILE", raising=False)
    c, h = admin(served_app(monkeypatch, tmp_path, tmp_path / "knowledge_settings.json"))
    assert c.get(URL).json()["sampling"] is False
    r = c.put(f"{URL}/general_help", json={**BODY, "temperature": 0.1}, headers=h)
    assert r.status_code == 422 and r.json()["error"]["code"] == "sampling_unsupported"


def test_unset_env_stays_503(monkeypatch, tmp_path):
    c, _ = admin(served_app(monkeypatch, tmp_path, None))
    assert c.get(URL).status_code == 503


def test_path_in_a_missing_folder_stops_startup(monkeypatch, tmp_path):
    with pytest.raises(SystemExit):
        served_app(monkeypatch, tmp_path, tmp_path / "nope" / "s.json")
