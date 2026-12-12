import jwt
import pytest
from livekit import api

from synapse import livekit_grants as g

KEY, SECRET = "fake-key", "f" * 32


def claims(token):
    return jwt.decode(token, SECRET, algorithms=["HS256"], options={"verify_aud": False})


def video(token):
    return claims(token)["video"]


def test_prefix_constants():
    assert (g.CALLER_PREFIX, g.MONITOR_PREFIX, g.AGENT_PREFIX) == ("caller-", "monitor-", "agent-human-")


def test_agent_grant_fields():
    v = g.agent_grant("r")
    assert (v.room_join, v.room, v.can_subscribe, v.can_publish) == (True, "r", True, True)
    assert list(v.can_publish_sources) == ["microphone"]
    assert not v.can_publish_data and not v.hidden and not v.can_update_own_metadata


MATRIX = [
    ("listen", {"call-c1": (True, False)}),
    ("whisper", {"call-c1": (True, False), "call-c1-aside": (False, True)}),
    ("barge", {"call-c1": (False, True)}),
]


@pytest.mark.parametrize("mode,expect", MATRIX)
def test_grant_matrix(mode, expect):
    toks = g.monitor_tokens(KEY, SECRET, "c1", "sup-0001", 1, mode)
    assert set(toks) == set(expect)
    for room, (hidden, pub) in expect.items():
        c = claims(toks[room])
        v = c["video"]
        assert c["sub"] == "monitor-sup-0001-1" and c["iss"] == KEY
        assert v["room"] == room and v["roomJoin"] is True and v["canSubscribe"] is True
        assert bool(v.get("hidden")) is hidden and bool(v.get("canPublish")) is pub
        assert v.get("canPublishSources", []) == (["microphone"] if pub else [])
        assert not v.get("canPublishData") and not v.get("canUpdateOwnMetadata")
        assert c["exp"] - c["nbf"] <= 60


@pytest.mark.parametrize("mode", ["listen", "whisper", "barge"])
def test_no_admin_or_data_rights(mode):
    for t in g.monitor_tokens(KEY, SECRET, "c1", "sup-0001", 0, mode).values():
        v = video(t)
        for k in ("canPublishData", "roomAdmin", "roomCreate", "roomList", "roomRecord"):
            assert not v.get(k)
        assert not claims(t)["sub"].startswith("caller-")


def test_whisper_never_publishes_in_call_room():
    toks = g.monitor_tokens(KEY, SECRET, "c1", "sup-0001", 0, "whisper")
    assert not video(toks["call-c1"]).get("canPublish")


def test_agent_token():
    c = claims(g.agent_token(KEY, SECRET, "c1", "agent-0001"))
    assert c["sub"] == "agent-human-agent-0001" and c["video"]["room"] == "call-c1"
    assert c["video"]["canPublish"] and c["exp"] - c["nbf"] <= 60


def test_ttl_clamped():
    t = g.agent_token(KEY, SECRET, "c1", "agent-0001", ttl=9999)
    c = claims(t)
    assert c["exp"] - c["nbf"] == 60
    with pytest.raises(ValueError):
        g.agent_token(KEY, SECRET, "c1", "agent-0001", ttl=0)


@pytest.mark.parametrize("bad", ["", "a" * 65, "a b", "a/b", "é", "caller-x", "alice", "ann.k", "seed", "improvement-loop", "Agent-0001",
                                 "agent-1", "agent-0001-x", "agent-human-agent-0001", None, 7])
def test_bad_staff_id(bad):
    with pytest.raises(ValueError):
        g.agent_token(KEY, SECRET, "c1", bad)
    with pytest.raises(ValueError):
        g.monitor_tokens(KEY, SECRET, "c1", bad, 0, "listen")


@pytest.mark.parametrize("bad", ["", "a" * 65, "a b", "c:1", "abc-aside"])
def test_bad_call_id(bad):
    with pytest.raises(ValueError):
        g.agent_token(KEY, SECRET, bad, "agent-0001")
    with pytest.raises(ValueError):
        g.monitor_tokens(KEY, SECRET, bad, "sup-0001", 0, "listen")


def test_bad_mode_and_n():
    with pytest.raises(ValueError):
        g.monitor_grants("shout", "r", "r-aside")
    with pytest.raises(ValueError):
        g.monitor_tokens(KEY, SECRET, "c1", "sup-0001", 0, "shout")
    with pytest.raises(ValueError):
        g.monitor_tokens(KEY, SECRET, "c1", "sup-0001", -1, "listen")


def test_grants_are_videogrants():
    assert all(isinstance(v, api.VideoGrants) for v in g.monitor_grants("whisper", "r", "a").values())


def test_the_identity_in_the_room_carries_the_staff_id_and_the_worker_reads_it_back():
    c = claims(g.agent_token(KEY, SECRET, "c1", "agent-0003"))
    assert c["sub"] == "agent-human-agent-0003" and g.staff_id_of(c["sub"]) == "agent-0003"
