"""The observer with no active prompt starts degraded: a loud log, no feed, no model call (it used to crash-loop)."""
import asyncio
import logging

import pytest

from synapse.control import __main__ as entry
from synapse.control.observers import OBSERVERS, observer_prompts


def test_the_committed_registry_has_an_active_prompt_for_every_observer():
    found, missing = observer_prompts()
    assert set(OBSERVERS) == {"sentiment", "guardrail", "quality", "supervisor", "reviewer"}
    assert set(found) == {"sentiment", "guardrail", "quality", "supervisor"}
    assert set(missing) == {"reviewer"}  # v001 is a candidate until a person gates and promotes it


def test_start_up_without_active_prompts_idles_loudly_and_touches_nothing(monkeypatch, caplog, tmp_path):
    token = tmp_path / "staff"
    token.write_text("t" * 40)
    token.chmod(0o600)
    monkeypatch.setenv("CALLSTATE_URL", "http://callstate:8800")
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(token))
    monkeypatch.setattr(entry, "REPEAT_S", 0.01)
    monkeypatch.setattr(entry.otel, "setup", lambda name: None)

    def no_active():
        raise ValueError("quality has no active version")
    monkeypatch.setattr(entry, "observer_prompts", no_active)
    for name in ("feed_client", "LedgerModel", "CallStateControl", "Engine"):
        monkeypatch.setattr(entry, name, lambda *a, **k: pytest.fail("degraded mode must not build this"))

    async def run():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(entry.main(), 0.1)  # it idles: it neither returns nor crashes
    with caplog.at_level(logging.ERROR, logger="synapse.observer"):
        asyncio.run(run())
    msgs = [r.getMessage() for r in caplog.records]
    assert len(msgs) >= 2 and all("DEGRADED" in m and "no verdicts" in m and "observer-prompts.md" in m for m in msgs)
    assert "no active version" in msgs[0] and set(OBSERVERS) >= {"sentiment"}
