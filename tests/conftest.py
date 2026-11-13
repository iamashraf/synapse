import pytest


@pytest.fixture(autouse=True)
def livekit_credentials(monkeypatch):
    monkeypatch.setenv("LIVEKIT_API_KEY", "test-key")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "t" * 32)
