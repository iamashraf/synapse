"""The worker relays 'the staff audio track was published' to call-state (voice-live-relay-r): the route, its policy row and the worker's trigger."""
import asyncio
from types import SimpleNamespace

import pytest
from livekit import rtc

from synapse.pki.spec import AGENTS
from synapse.policy.model import Resource, Subject
from synapse.policy.rules import RULES
from synapse.tls.policies import CALLSTATE
from synapse.workers.human import relay_staff_media, staff_audio_identity
from tests.test_staff_escalation import CALL, STAFF, World, err


@pytest.fixture
def w(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def worker(w, cid):
    return {"Authorization": f"Bearer {w.app.state.calls[cid]['worker_token']}"}


def post(w, cid, headers, identity="agent-human-ann", event="track_published"):
    return w.c.post(f"/calls/{cid}/escalation/media", json={"identity": identity, "event": event}, headers=headers)


def connecting(w, user="ann"):
    cid = w.c.post("/calls").json()["call_id"]
    w.ready(user)
    eng = w.app.state.escalation
    eng.trigger(cid, "front_door", "caller_request", "asked_for_person")
    eng.tick()
    eid = eng.store.open_escalation_of(cid).eid
    assert w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h(user)).status_code == 200
    return cid, eid


def state(w, eid):
    return w.app.state.escalation.store.get(eid).state


def test_owner_track_published_goes_live_and_is_idempotent(w):
    cid, eid = connecting(w)
    assert post(w, cid, worker(w, cid)).json() == {"state": "live"} and state(w, eid) == "live"
    assert post(w, cid, worker(w, cid)).json() == {"state": "live"}  # a repeated event changes nothing


def test_repeat_does_not_add_directives(w):
    cid, eid = connecting(w)
    post(w, cid, worker(w, cid))
    n = len(w.app.state.escalation.directives(cid, 0))
    post(w, cid, worker(w, cid))
    assert len(w.app.state.escalation.directives(cid, 0)) == n


@pytest.mark.parametrize("identity", ["ann", "agent-human-bob", "caller-" + CALL, "someone", "agent-human-", "agent-human-ann\n"])
def test_non_staff_identity_cannot_trigger(w, identity):
    cid, eid = connecting(w)
    assert post(w, cid, worker(w, cid), identity=identity).status_code in (400, 409, 422)
    assert state(w, eid) == "connecting"


def test_worker_of_another_call_cannot_mark_this_one_live(w):
    cid, eid = connecting(w)
    other = w.c.post("/calls").json()["call_id"]
    assert post(w, cid, worker(w, other)).status_code == 403
    assert post(w, other, worker(w, other)).status_code in (409,)  # its own call has no escalation
    assert state(w, eid) == "connecting"


def test_no_escalation_or_not_connecting_is_a_conflict(w):
    cid = w.c.post("/calls").json()["call_id"]
    err(post(w, cid, worker(w, cid)), 409, "conflict")


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer nope"}, {"X-Staff-Token": STAFF}])
def test_console_caller_and_anonymous_are_refused(w, headers):
    cid, eid = connecting(w)
    assert post(w, cid, headers).status_code == 403
    assert state(w, eid) == "connecting"


def test_caller_keypad_token_is_refused(w):
    cid, eid = connecting(w)
    h = {"Authorization": f"Bearer {w.app.state.calls[cid]['keypad_token']}"}
    assert post(w, cid, h).status_code == 403 and state(w, eid) == "connecting"


def test_participant_left_starts_media_loss_only_for_the_owner(w):
    cid, eid = connecting(w)
    post(w, cid, worker(w, cid))
    assert post(w, cid, worker(w, cid), identity="agent-human-bob", event="participant_left").status_code == 409
    assert post(w, cid, worker(w, cid), event="participant_left").status_code == 200
    assert w.app.state.escalation.store.get(eid).media_lost_since is not None


def test_tls_and_policy_row_allow_only_the_agent_identity():
    assert CALLSTATE["POST /calls/{call_id}/escalation/media"] == AGENTS
    rows = [r for r in RULES if "escalation.media" in r.actions]
    assert len(rows) == 1 and rows[0].identities == AGENTS and "bound_to_call" in rows[0].conditions


# the worker side: which participants count, and what it posts
def pub(kind):
    return SimpleNamespace(kind=kind)


def part(identity, *kinds):
    return SimpleNamespace(identity=identity, track_publications={str(i): pub(k) for i, k in enumerate(kinds)})


A, V = rtc.TrackKind.KIND_AUDIO, rtc.TrackKind.KIND_VIDEO


def test_only_a_staff_identity_with_an_audio_track_counts():
    assert staff_audio_identity(part("agent-human-ann", A)) == "agent-human-ann"
    assert staff_audio_identity(part("agent-human-ann", V)) is None
    assert staff_audio_identity(part("agent-human-ann")) is None
    assert staff_audio_identity(part("caller-" + CALL, A)) is None
    assert staff_audio_identity(part("agent-ai", A)) is None


class Client:
    def __init__(self, fail=0):
        self.sent, self.fail = [], fail

    async def staff_media(self, identity, event):
        self.sent.append((identity, event))
        if len(self.sent) <= self.fail:
            raise RuntimeError("down")


def test_relay_posts_once_per_event_and_retries_a_failure():
    c = Client(fail=1)
    asyncio.run(relay_staff_media(c, "agent-human-ann", "track_published", pause=0))
    assert c.sent == [("agent-human-ann", "track_published")] * 2
    c = Client()
    asyncio.run(relay_staff_media(c, "agent-human-ann", "track_published", pause=0))
    assert len(c.sent) == 1


def test_staff_reconnect_within_grace_cancels_the_handback(w):
    cid, eid = connecting(w)
    post(w, cid, worker(w, cid))
    post(w, cid, worker(w, cid), event="participant_left")
    assert w.app.state.escalation.store.get(eid).media_lost_since is not None
    post(w, cid, worker(w, cid))  # the staff track is back
    assert w.app.state.escalation.store.get(eid).media_lost_since is None
    w.t += 60
    w.app.state.escalation.tick()
    assert state(w, eid) == "live"


def test_repeat_writes_no_second_live_row(w):
    cid, eid = connecting(w)
    post(w, cid, worker(w, cid))
    post(w, cid, worker(w, cid))
    assert [r["reason"] for r in w.rows() if r["action"] == "escalation.media"] == ["escalation live", "ok"]


@pytest.mark.parametrize("end", ["hand_back", "end_call"])
def test_the_owner_leaving_after_the_escalation_closed_is_a_quiet_no_op(w, end):
    """Live calls 242782da and da7f55f2: the person handed back or ended the call, then left the room; the worker's relay of that
    leave was refused (409) and wrote an error row on every normal hand-back and end. Someone else's leave is still refused."""
    cid, eid = connecting(w)
    post(w, cid, worker(w, cid))
    assert w.c.post(f"/staff/escalations/{eid}/{end}", headers=w.h("ann")).status_code == 200
    assert post(w, cid, worker(w, cid), identity="agent-human-bob", event="participant_left").status_code == 409
    r = post(w, cid, worker(w, cid), event="participant_left")
    assert r.status_code == 200 and r.json() == {"state": None}
    assert [x["reason"] for x in w.rows() if x["action"] == "escalation.media"][-1] == "ok"
    assert post(w, cid, worker(w, cid)).status_code == 409  # a track after the end moves nothing either
