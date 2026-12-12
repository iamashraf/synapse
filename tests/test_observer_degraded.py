"""The observer with no active prompt starts degraded: a loud log, no feed, no model call."""
import asyncio
import logging

import pytest

from synapse.control import __main__ as entry
from synapse.control.observers import OBSERVERS, observer_prompts


def test_the_committed_registry_has_an_active_prompt_for_every_observer():
    found, missing = observer_prompts()
    assert set(OBSERVERS) == {"sentiment", "guardrail", "quality", "supervisor", "reviewer"}
    assert set(found) == set(OBSERVERS) and not missing


def test_a_missing_feed_idles_loudly_and_never_crash_loops(monkeypatch, caplog):
    monkeypatch.delenv("CALLSTATE_URL", raising=False)
    monkeypatch.setattr(entry, "REPEAT_S", 0.01)
    monkeypatch.setattr(entry.otel, "setup", lambda name: None)
    for name in ("feed_client", "ObserverModel", "CallStateControl", "Engine"):
        monkeypatch.setattr(entry, name, lambda *a, **k: pytest.fail("degraded mode must not build this"))

    async def run():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(entry.main(), 0.1)
    with caplog.at_level(logging.ERROR, logger="synapse.observer"):
        asyncio.run(run())
    msgs = [r.getMessage() for r in caplog.records]
    assert len(msgs) >= 2 and all("DEGRADED" in m and "KeyError" in m for m in msgs)


def test_without_prompts_or_a_model_each_observer_still_reads_the_feed_and_says_so(monkeypatch, caplog, tmp_path):
    """No active prompt for any observer and no model login: the service still starts, reads the feed and reports
    no_prompt per line, so Explain shows every observer as not running, never a crash loop."""
    token = tmp_path / "staff"
    token.write_text("t" * 40)
    token.chmod(0o600)
    monkeypatch.setenv("CALLSTATE_URL", "http://callstate:8800")
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(token))
    monkeypatch.setenv("SYNAPSE_MODEL_PROFILE", "local")
    monkeypatch.setattr(entry.otel, "setup", lambda name: None)
    monkeypatch.setattr(entry, "observer_prompts", lambda: ({}, {n: "ValueError" for n in OBSERVERS}))
    monkeypatch.setattr(entry, "build_model", lambda *a, **k: None)
    built = {}

    async def fake_poll(svc, http, stop):
        built["svc"] = svc
        svc.submit(__import__("synapse.control.engine", fromlist=["x"]).TurnJob("c" * 32, 1, "hi", "", "", [], "", False, {}))
        await asyncio.sleep(0.3)
        await svc.coverage.flush()
        stop.set()

    posted = []

    async def post_coverage(self, call_id, items):
        posted.extend((i["observer"], i["status"]) for i in items)
        return True
    monkeypatch.setattr(entry, "poll", fake_poll)
    monkeypatch.setattr(entry.CallStateControl, "post_coverage", post_coverage)
    with caplog.at_level(logging.ERROR, logger="synapse.observer"):
        asyncio.run(asyncio.wait_for(entry.main(), 3))
    assert sorted(posted) == [("guard", "no_prompt"), ("sentiment", "no_prompt")]
    assert sum("has no active prompt" in r.getMessage() for r in caplog.records) == len(OBSERVERS)


def test_a_bad_number_in_the_environment_keeps_the_default(monkeypatch):
    from synapse.control.engine import env_number
    monkeypatch.setenv("OBS_X", "2,5")
    assert env_number("OBS_X", 3.0) == 3.0
    monkeypatch.setenv("OBS_X", "7")
    assert env_number("OBS_X", 3.0) == 7.0 and env_number("OBS_X", 1, int) == 7
