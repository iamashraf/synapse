"""Pure LiveKit grant and token builders for the supervisor monitor and the human agent. No I/O, no env reads."""
import re
from datetime import timedelta

from livekit import api

from synapse.ids import STAFF_ID

CALLER_PREFIX = "caller-"
MONITOR_PREFIX = "monitor-"
AGENT_PREFIX = "agent-human-"

MAX_TTL = 60
_ID = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def staff_id_of(identity: str) -> str:
    """The staff id behind an agent-human-<staff_id> identity."""
    return identity.removeprefix(AGENT_PREFIX)


def _check_id(value, what):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(f"bad {what}")
    return value


def _check_call(call_id):
    # "call-<id>-aside" is the whisper room: an id ending in -aside would name another call's aside room
    if _check_id(call_id, "call_id").endswith("-aside"):
        raise ValueError("bad call_id")
    return call_id


def _check_staff(staff_id):
    # the identity is visible to the caller in the room: only the staff id may be in it, never a login name
    if not isinstance(staff_id, str) or not STAFF_ID.fullmatch(staff_id):
        raise ValueError("bad staff_id")
    return staff_id


def _ttl(ttl):
    if ttl <= 0:
        raise ValueError("bad ttl")
    return timedelta(seconds=min(ttl, MAX_TTL))


def agent_grant(room):
    return _monitor(room, False, True)


def _monitor(room, hidden, publish):
    return api.VideoGrants(room_join=True, room=room, can_subscribe=True, can_publish=publish,
                           can_publish_sources=["microphone"] if publish else [], can_publish_data=False,
                           hidden=hidden, can_update_own_metadata=False)


def monitor_grants(mode, room, aside_room):
    """room name -> grant. One LiveKit token carries one room, so whisper needs two."""
    if mode == "listen":
        return {room: _monitor(room, True, False)}
    if mode == "whisper":
        return {room: _monitor(room, True, False), aside_room: _monitor(aside_room, False, True)}
    if mode == "barge":
        return {room: _monitor(room, False, True)}
    raise ValueError("bad mode")


def _jwt(key, secret, identity, grant, ttl):
    return (api.AccessToken(key, secret).with_identity(identity).with_ttl(_ttl(ttl))
            .with_grants(grant).to_jwt())


def monitor_tokens(api_key, api_secret, call_id, staff_id, n, mode, ttl=MAX_TTL):
    """room name -> JWT, identity monitor-<staff_id>-<n>."""
    _check_call(call_id)
    _check_staff(staff_id)
    if not isinstance(n, int) or isinstance(n, bool) or n < 0:
        raise ValueError("bad n")
    room = f"call-{call_id}"
    grants = monitor_grants(mode, room, f"{room}-aside")
    identity = f"{MONITOR_PREFIX}{staff_id}-{n}"
    return {r: _jwt(api_key, api_secret, identity, gr, ttl) for r, gr in grants.items()}


def agent_token(api_key, api_secret, call_id, staff_id, ttl=MAX_TTL):
    _check_call(call_id)
    _check_staff(staff_id)
    return _jwt(api_key, api_secret, f"{AGENT_PREFIX}{staff_id}", agent_grant(f"call-{call_id}"), ttl)


def agent_aside_token(api_key, api_secret, call_id, staff_id, ttl=MAX_TTL):
    """The human agent's ears for a whisper: subscribe-only in the aside room, so the agent can never publish into it."""
    _check_call(call_id)
    _check_staff(staff_id)
    return _jwt(api_key, api_secret, f"{AGENT_PREFIX}{staff_id}", _monitor(f"call-{call_id}-aside", False, False), ttl)
