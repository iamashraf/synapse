import json, re

import pytest
from console_fixtures import CALL, calls_env

HARD = ["my pin is 4 8 2 1", "pin 4-8-2-1", "pin four eight two one", "card 4929 3847 5566 7788", "card 4929.3847.5566.7788",
        "last four 7788", "my code is 4821", "pin 4​8​2​1", "Bearer tAb3x9Zq7LmN2vK8", "X-Keypad-Token=3f9a1c7e5b2d4a60",
        "tok_live_9f8e7d6c5b4a3210", "cust_48213", "4–8–2–1"]
LEAK = re.compile(r"4 8 2 1|4-8-2-1|four eight|3847|5566|7788|4821|4–|tAb3x|3f9a1c7e|9f8e7d6c|tok_live|48213|cust_|​")


def test_probe(tmp_path):
    out = {}
    for i, form in enumerate(HARD):
        env = calls_env(tmp_path / f"p{i}")
        env.cs.scenario(CALL)
        c = env.cs.calls[CALL]
        c.update(agent=form, step=form, tier=form, ended_reason=form, started_at=form, step_entered_at=form)
        for t in c.get("transcript", []):
            t.update(text=form, at=form)
        for p in c.get("path", []):
            p.update(at=form, event=form, step=form)
        c["transcript"].append({"who": "caller", "text": form, "at": form})
        texts = [env.sup.get("/api/calls?state=all").text, env.sup.get(f"/api/calls/{CALL}").text]
        bad = [t[:0] + m.group(0) for t in texts for m in [LEAK.search(t)] if m]
        if bad:
            out[form] = bad
    print(json.dumps(out, indent=1, ensure_ascii=True))
    assert not out


@pytest.mark.slow  # a call-state app and event stream per planted form
def test_probe_sse(tmp_path):
    """The same forms in a transcript event, in agent/step fields and in `at`, through the real stream."""
    import asyncio
    from test_console_events import parse, sse
    out = {}
    for i, form in enumerate(HARD):
        env = calls_env(tmp_path / f"s{i}")
        asyncio.run(env.app.state.hub.poll_once())
        env.cs.scenario(CALL)
        c = env.cs.calls[CALL]
        c.update(agent=form, step=form, tier=form, started_at=form, step_entered_at=form)
        env.cs.say(CALL, "caller", form)
        for e in env.cs.events_log:
            e["at"] = form
            e["data"] = {k: (form if isinstance(v, str) and k != "who" else v) for k, v in e["data"].items()}
        asyncio.run(env.app.state.hub.poll_once())
        text = sse(env, env.sup, "/api/events?last_event_id=0").text
        m = LEAK.search(text)
        if m:
            out[form] = m.group(0)
    print(json.dumps(out, indent=1, ensure_ascii=True))
    assert not out
