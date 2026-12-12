"""The studio's two server-sent event feeds: a builder chat session and a version's gate. Events carry ids and state only."""
import asyncio
import json
from datetime import timedelta

import pytest

from synapse.studio.api import feeds
from synapse.studio.api.feeds import Slots
from test_studio_assistant_routes import ALICE, BASE, BOB, NOW, Env as ChatEnv


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = ChatEnv(tmp_path, monkeypatch)
    monkeypatch.setattr(feeds, "TICK_S", 0.01)
    monkeypatch.setattr(feeds, "MAX_S", 0.2)
    monkeypatch.setattr(feeds, "SLOTS", Slots(per_user=2, total=3))
    yield e
    e.close()


def frames(text):
    """[(id, event, data)] for each event block; comments are returned as ('', ':', text)."""
    out = []
    for block in text.split("\n\n"):
        if not block:
            continue
        fid, ev, data = "", "", ""
        for line in block.split("\n"):
            if line.startswith(":"):
                ev, data = ":", line
            elif line.startswith("id: "):
                fid = line[4:]
            elif line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("data: "):
                data = line[6:]
        out.append((fid, ev, data))
    return out


def events(env, sid, who=ALICE, peer="staff-gateway", **h):
    head = {"x-peer": peer, **({"x-test-staff": who} if who else {}), **h}
    return env.http.request("GET", f"{BASE}/sessions/{sid}/events", headers=head)


def say(env, sid, role, payload):
    return env.assistant.add_message(sid, role, payload)


def test_a_chat_feed_opens_with_the_state_and_ends_at_its_lifetime_with_bye(env):
    sid = env.session()
    r = events(env, sid)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream") and r.headers["cache-control"] == "no-store"
    f = frames(r.text)
    assert f[0][1:] == ("state", json.dumps({"status": "open", "pending": False}))
    assert f[-1][1] == "bye"


def test_a_feed_with_no_last_event_id_replays_no_messages(env):
    sid = env.session()
    say(env, sid, "admin", {"text": "hi"})
    assert [e for _, e, _ in frames(events(env, sid).text)] == ["state", "bye"]


def test_last_event_id_replays_the_messages_after_it_in_order(env):
    sid = env.session()
    a = say(env, sid, "admin", {"text": "one"})
    b = say(env, sid, "assistant", {"say": "two"})
    c = say(env, sid, "tool", {"tool": "t"})
    f = frames(events(env, sid, **{"Last-Event-ID": str(a)}).text)
    got = [(i, e, json.loads(d)) for i, e, d in f if e == "message"]
    assert got == [(str(b), "message", {"id": b, "role": "assistant"}), (str(c), "message", {"id": c, "role": "tool"})]
    assert [e for _, e, _ in f][:3] == ["message", "message", "state"]


def test_a_message_carries_no_text_only_id_and_role(env):
    sid = env.session()
    a = say(env, sid, "admin", {"text": "SECRET-WORDS"})
    text = events(env, sid, **{"Last-Event-ID": str(a - 1)}).text
    assert "SECRET-WORDS" not in text and '"id"' in text


@pytest.mark.parametrize("bad", ["x", "-1", "9" * 40, ""])
def test_a_bad_last_event_id_is_ignored_not_an_error(env, bad):
    sid = env.session()
    assert events(env, sid, **{"Last-Event-ID": bad}).status_code == 200


def test_another_admins_session_is_404_and_a_missing_one_too(env):
    sid = env.session()
    assert events(env, sid, BOB).status_code == 404
    assert events(env, "snope").status_code == 404


def test_no_staff_or_a_peer_that_is_not_the_gateway_is_refused(env):
    sid = env.session()
    assert events(env, sid, who=None).status_code == 401
    assert events(env, sid, peer="studio-assistant").status_code in (401, 403)


def test_a_role_the_policy_does_not_allow_is_403(env):
    sid = env.session()
    assert events(env, sid, f"adm-0102;agent;{NOW}").status_code in (403, 404)


def test_the_per_user_cap_is_429_and_a_closed_stream_frees_its_slot(env):
    sid = env.session()
    held = [feeds.SLOTS.take("adm-0101"), feeds.SLOTS.take("adm-0101")]
    assert events(env, sid).status_code == 429
    assert events(env, sid, BOB).status_code == 404  # the cap is per user
    held.pop()()
    assert events(env, sid).status_code == 200
    assert feeds.SLOTS.count("adm-0101") == 1  # the finished stream released its own
    held.pop()()
    assert feeds.SLOTS.count("adm-0101") == 0


def test_the_per_process_cap_is_429(env):
    sid = env.session()
    held = [feeds.SLOTS.take(u) for u in ("u1", "u2", "u3")]
    assert events(env, sid).status_code == 429
    for h in held:
        h()
    assert events(env, sid).status_code == 200


def test_a_release_is_idempotent(env):
    release = feeds.SLOTS.take("adm-0101")
    release()
    release()
    assert feeds.SLOTS.count("adm-0101") == 0 and feeds.SLOTS.total == 0


def gen_of(env, sid, cursor=None):
    """The chat generator itself, so a test can change the store between two events."""
    svc = env.svc
    release = feeds.SLOTS.take("adm-0101")
    return feeds.chat_events(svc, sid, "adm-0101", cursor, release)


def run(coro):
    return asyncio.run(coro)


def test_live_ordering_a_new_message_then_the_state_it_changes(env, monkeypatch):
    monkeypatch.setattr(feeds, "MAX_S", 5.0)
    sid = env.session()

    async def go():
        g = gen_of(env, sid)
        first = await anext(g)
        mid = say(env, sid, "admin", {"text": "q"})  # a pending turn
        msg = await anext(g)
        state = await anext(g)
        reply = say(env, sid, "assistant", {"say": "a"})
        msg2 = await anext(g)
        state2 = await anext(g)
        await g.aclose()
        return first, msg, state, msg2, state2, mid, reply

    first, msg, state, msg2, state2, mid, reply = run(go())
    assert "event: state" in first
    assert msg.startswith(f"id: {mid}\nevent: message") and state.startswith("event: state") and '"pending": true' in state
    assert msg2.startswith(f"id: {reply}\nevent: message") and '"pending": false' in state2
    assert feeds.SLOTS.total == 0  # closing the generator releases the slot


def test_a_closed_session_ends_the_feed_with_the_state_then_end(env, monkeypatch):
    monkeypatch.setattr(feeds, "MAX_S", 5.0)
    sid = env.session()

    async def go():
        g = gen_of(env, sid)
        out = [await anext(g)]
        env.assistant.close(sid)
        async for x in g:
            out.append(x)
        return out

    out = run(go())
    assert '"status": "closed"' in out[1] and out[-1].startswith("event: end")
    assert feeds.SLOTS.total == 0


def test_an_admin_who_is_no_longer_staff_gets_revoked_and_the_feed_ends(env, monkeypatch):
    monkeypatch.setattr(feeds, "MAX_S", 5.0)
    sid = env.session()

    async def go():
        g = gen_of(env, sid)
        out = [await anext(g)]
        env.assistant_roles.pop("adm-0101")
        async for x in g:
            out.append(x)
        return out

    assert run(go())[-1].startswith("event: revoked")


def test_a_probe_writes_nothing_and_an_idle_session_still_reads_as_expired(env, monkeypatch):
    sid = env.session()
    writes = []
    db = env.store._db
    monkeypatch.setattr(env.assistant, "_expire_idle", lambda: writes.append("expire"))
    assert env.assistant.peek(sid).status == "open" and env.assistant.peek("snope") is None
    env.clock.t += timedelta(days=2)
    assert env.assistant.peek(sid).status == "expired"
    assert writes == [] and db.execute("SELECT status FROM assistant_sessions WHERE id=?", (sid,)).fetchone()[0] == "open"


def test_a_feed_lives_shorter_than_the_role_it_asserted_at_open():
    from synapse.studio.api import staff
    assert feeds.MAX_S < staff.ROLE_TTL  # the role check inside a feed reads an assertion that is at most one feed old


def test_an_idle_feed_sends_heartbeat_comments(env, monkeypatch):
    monkeypatch.setattr(feeds, "PING_S", 0.02)
    monkeypatch.setattr(feeds, "MAX_S", 0.3)
    sid = env.session()
    assert any(e == ":" for _, e, _ in frames(events(env, sid).text))


def test_a_cancelled_feed_releases_its_slot(env, monkeypatch):
    monkeypatch.setattr(feeds, "MAX_S", 60.0)
    sid = env.session()

    async def go():
        g = gen_of(env, sid)
        task = asyncio.create_task(_drain(g))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    async def _drain(g):
        async for _ in g:
            pass

    run(go())
    assert feeds.SLOTS.total == 0


# --- the gate feed -------------------------------------------------------------------------------------------------

from test_studio_api_lifecycle import B, Env as LcEnv  # noqa: E402


@pytest.fixture
def lc(tmp_path, monkeypatch):
    from synapse.studio.api import staff
    monkeypatch.setattr(staff, "TEST_ENABLED", True)
    monkeypatch.setattr(feeds, "TICK_S", 0.01)
    monkeypatch.setattr(feeds, "MAX_S", 0.2)
    monkeypatch.setattr(feeds, "SLOTS", Slots(per_user=2, total=3))
    e = LcEnv(tmp_path)
    assert e.draft().status_code == 201
    assert e.publish().status_code in (200, 201)
    yield e
    e.store.close()


def put(lc, status, report=None, sha="a" * 64):
    v = lc.store.get_version("guardrail", "g_one", "v001")
    lc.store.put_gate("guardrail", "g_one", "v001", status=status, version_sha=v.sha256, report_sha=sha, report=report or {},
                      catalogue_sha256=None, floor_sha256=None, packs_sha256=None)


def gate_events(lc, v="v001", **kw):
    return lc.call("GET", f"{B}/guardrail/g_one/versions/{v}/gate/events", **kw)


def test_the_gate_feed_opens_with_the_current_state_as_one_event(lc):
    put(lc, "running")
    r = gate_events(lc)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    f = frames(r.text)
    assert f[0][1] == "gate.started" and json.loads(f[0][2]) == {"version": "v001", "status": "running"}
    assert f[-1][1] == "bye"


def test_a_settled_gate_opens_with_settled(lc):
    put(lc, "passed", {"scenarios": [{"id": "SECRET-SCENARIO"}]})
    r = gate_events(lc)
    assert frames(r.text)[0][1] == "gate.settled" and "SECRET-SCENARIO" not in r.text


def test_a_version_that_does_not_exist_is_404_and_so_is_a_bad_kind(lc):
    assert gate_events(lc, "v009").status_code == 404
    assert lc.call("GET", f"{B}/nokind/g_one/versions/v001/gate/events").status_code == 404


def test_no_staff_is_401_on_the_gate_feed(lc):
    assert gate_events(lc, user=None).status_code == 401


def test_the_gate_cap_is_429(lc):
    held = [feeds.SLOTS.take("adm-0102"), feeds.SLOTS.take("adm-0102")]
    assert gate_events(lc).status_code == 429
    for h in held:
        h()


def test_gate_events_are_started_progress_settled_in_order_and_hold_no_report(lc, monkeypatch):
    monkeypatch.setattr(feeds, "MAX_S", 5.0)

    async def go():
        release = feeds.SLOTS.take("adm-0102")
        g = feeds.gate_events(lc.store, "guardrail", "g_one", "v001", release)
        task = asyncio.ensure_future(anext(g))
        await asyncio.sleep(0.03)
        assert not task.done()  # no gate yet: nothing to say
        put(lc, "queued")
        a = await task
        put(lc, "running", sha="b" * 64)
        b = await anext(g)
        await asyncio.sleep(0.03)
        put(lc, "running", {"scenarios": [{"id": "SECRET"}]}, sha="c" * 64)
        c = await anext(g)
        put(lc, "passed", sha="d" * 64)
        d = await anext(g)
        await g.aclose()
        return a, b, c, d

    a, b, c, d = run(go())
    assert [x.split("\n")[0] for x in (a, b, c, d)] == ["event: gate.started", "event: gate.progress", "event: gate.progress", "event: gate.settled"]
    assert all('"version": "v001"' in x and "SECRET" not in x for x in (a, b, c, d))
    assert feeds.SLOTS.total == 0
