"""Every call's LiveKit room is created by call-state before the agent is dispatched, with a departure timeout as long as a
chat may last (Continue in chat: the caller leaves the voice room), and deleted when the call ends. A chat's room also gets
that empty timeout; a voice room keeps LiveKit's default (0)."""
import asyncio
import time
from types import SimpleNamespace

import pytest
from livekit import api

from synapse.callstate.app import CHAT_ROOM_TIMEOUT_S, LiveKitDispatcher
from test_callstate_chat_inbound import chat_call
from test_callstate_store import client, make_app


class RoomDispatcher:
    def __init__(self, fail=()):
        self.log, self.fail = [], set(fail)

    def dispatch(self, agent_name, room, metadata):
        self.log.append(("dispatch", room))

    def create_room(self, room, empty_timeout):
        self.log.append(("create", room, empty_timeout))
        if "create" in self.fail:
            raise RuntimeError("livekit down")

    def delete_room(self, room):
        self.log.append(("delete", room))
        if "delete" in self.fail:
            raise RuntimeError("livekit down")


def deleted(d, room, wait=2.0):
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if ("delete", room) in d.log:
            return True
        time.sleep(0.02)
    return False


def end(app, call):
    return client(app).post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"]})


def test_chat_room_is_created_with_the_chat_life_before_the_agent_and_deleted_at_the_end(tmp_path):
    d = RoomDispatcher()
    app = make_app(tmp_path, dispatcher=d)
    call = chat_call(app)
    room = f"call-{call['call_id']}"
    assert d.log == [("create", room, int(CHAT_ROOM_TIMEOUT_S)), ("dispatch", room)]  # before the dispatch: its implicit room has the 300 s default
    assert end(app, call).status_code == 200
    assert deleted(d, room)


def test_voice_room_is_created_with_the_server_empty_timeout_and_deleted_at_the_end(tmp_path):
    # the end deletes a voice room too (hang-up matrix): a caller whose agent is gone must not sit in a silent room
    d = RoomDispatcher()
    app = make_app(tmp_path, dispatcher=d)
    call = client(app).post("/calls").json()
    room = f"call-{call['call_id']}"
    assert d.log == [("create", room, 0), ("dispatch", room)]
    assert end(app, call).status_code == 200
    assert deleted(d, room)


@pytest.mark.parametrize("fail", ["create", "delete"])
def test_a_livekit_failure_never_breaks_the_chat_or_its_end(tmp_path, fail):
    d = RoomDispatcher(fail=[fail])
    app = make_app(tmp_path, dispatcher=d)
    call = chat_call(app)  # a failed create: the dispatch still makes the room (with the default timeout)
    assert ("dispatch", f"call-{call['call_id']}") in d.log and app.state.calls[call["call_id"]]["state"] != "ended"
    assert end(app, call).status_code == 200
    assert deleted(d, f"call-{call['call_id']}")


def test_livekit_dispatcher_sends_the_timeout_and_treats_a_gone_room_as_deleted(monkeypatch):
    sent = []

    class Rooms:
        async def create_room(self, req):
            sent.append(req)

        async def delete_room(self, req):
            sent.append(req)
            raise api.TwirpError("not_found", "room not found", status=404)
    lk = SimpleNamespace(room=Rooms())
    d = LiveKitDispatcher.__new__(LiveKitDispatcher)
    monkeypatch.setattr(d, "_run", lambda use: asyncio.run(use(lk)))
    d.create_room("call-x", 86400)
    d.delete_room("call-x")
    assert isinstance(sent[0], api.CreateRoomRequest) and (sent[0].name, sent[0].empty_timeout, sent[0].departure_timeout) == ("call-x", 86400, int(CHAT_ROOM_TIMEOUT_S))
    assert isinstance(sent[1], api.DeleteRoomRequest) and sent[1].room == "call-x"


def test_a_chat_plus_voice_call_room_is_deleted_at_the_end_too(tmp_path):
    """A voice leg on an ended call would talk to a worker call-state now refuses: the room goes with the call."""
    d = RoomDispatcher()
    app = make_app(tmp_path, dispatcher=d)
    call = chat_call(app)
    app.state.calls[call["call_id"]]["channel"] = "chat+voice"  # as the voice-leg route leaves it
    assert end(app, call).status_code == 200
    assert deleted(d, f"call-{call['call_id']}")


def test_every_real_dispatcher_has_the_room_methods():
    """call-state skips the room create and delete for a dispatcher without them (the in-process fakes): no dispatcher
    that reaches LiveKit may lack them, or chat rooms silently go back to LiveKit's 300 s default."""
    import ast
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "synapse"
    found = {}
    for f in root.rglob("*.py"):
        for node in ast.walk(ast.parse(f.read_text())):
            if isinstance(node, ast.ClassDef):
                methods = {n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
                # a dispatcher that reaches LiveKit (its class creates agent dispatches); in-process fakes (sim, redteam) have no rooms
                if "dispatch" in methods and "create_dispatch" in ast.unparse(node):
                    found[f"{f.relative_to(root)}:{node.name}"] = methods
    assert found, "no dispatcher found: the scan is broken"
    assert {k: sorted({"create_room", "delete_room"} - m) for k, m in found.items() if {"create_room", "delete_room"} - m} == {}
