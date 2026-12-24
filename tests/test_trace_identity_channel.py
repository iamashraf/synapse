"""Call-state hands the worker process the verified caller identity for trace export only, on a response header of the worker's
own call-state requests: never in the record, the prompt or the chat context the worker reads. Every string is synthetic."""
import asyncio
import base64
import json

import httpx
from test_trace_identity import CID, clean, export, in_call  # noqa: F401 (clean is an autouse fixture)

from synapse import tracing
from synapse.tracing import IDENTITY_HEADER, WITHHELD, identity_header, note_call_identity
from synapse.workers.common import CallStateClient

RECORD = {"intent": "", "facts": {}, "done": [], "pending": [], "tier": "strong_verified", "active": "lost_card", "hops": 0, "summary": "",
          "recall": [], "dob_locked": False, "chat_consumed": 0, "directive_after": 0, "transcript_next_seq": 0}


def client(header: str | None) -> CallStateClient:
    def answer(request):
        return httpx.Response(200, json=RECORD, headers={IDENTITY_HEADER: header} if header is not None else {})
    return CallStateClient(CID, "tok", agent="a", base_url="http://cs", transport=httpx.MockTransport(answer))


def read(header):
    c = client(header)
    try:
        return asyncio.run(c.get_record())
    finally:
        pass


def test_call_state_sends_the_verified_identity_on_the_record_response_only_as_a_header(tmp_path):
    from test_callstate_policy import FakeDispatcher, make_chain, mk, page, verify, worker
    from synapse.callstate.app import create_app
    c = page(create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "audit.jsonl"), audit_chain=make_chain(tmp_path)))
    call = mk(c)
    assert verify(c, call).status_code == 200
    got = c.get(f"/calls/{call['call_id']}/record", headers=worker(call))
    assert got.status_code == 200 and "Marta" not in got.text and "900101" not in got.text  # the body the worker reads: no identity
    items = json.loads(base64.b64decode(got.headers[IDENTITY_HEADER]))["items"]
    assert ["name", "Marta Lindqvist"] in items


def test_the_record_body_is_byte_identical_with_and_without_the_side_channel(tmp_path, monkeypatch):
    from test_callstate_policy import FakeDispatcher, make_chain, mk, page, verify, worker
    from synapse.callstate import app as cs
    c = page(cs.create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "audit.jsonl"), audit_chain=make_chain(tmp_path)))
    call = mk(c)
    verify(c, call)
    url = f"/calls/{call['call_id']}/record"
    with_channel = c.get(url, headers=worker(call))
    monkeypatch.setattr(cs, "identity_header", lambda _cid: None)
    without = c.get(url, headers=worker(call))
    assert IDENTITY_HEADER in with_channel.headers and IDENTITY_HEADER not in without.headers
    assert with_channel.content == without.content


def test_the_worker_reads_the_same_record_and_only_its_export_map_learns():
    note_call_identity("ff" * 16, [("name", "Other Person")])  # another call: not this one's
    header = base64.b64encode(json.dumps({"items": [["name", "Marta Lindqvist"]], "broken": False}).encode()).decode()
    plain, fed = read(None), read(header)
    assert json.dumps(plain, sort_keys=True).encode() == json.dumps(fed, sort_keys=True).encode()  # what the prompt and context are built from
    assert in_call("Marta here") == "[name] here"


def test_a_worker_with_no_entry_falls_back_to_cues_and_tool_names():
    read(None)
    assert CID not in tracing._CALL_IDENT
    assert in_call("my name is Daniel Osei") == "my name is [name]"


def test_a_garbled_header_never_fails_the_read_and_fails_closed():
    assert read("not base64 ***") == RECORD
    (span,) = export(("x", {"lk.pii.user_input": "hello"}, [], None))
    assert span.attributes["lk.pii.user_input"] == WITHHELD


def test_a_broken_call_state_entry_reaches_the_worker_as_broken():
    header = base64.b64encode(json.dumps({"items": [["name", "Marta Lindqvist"]], "broken": True}).encode()).decode()
    read(header)
    assert tracing._CALL_IDENT[CID].broken


def test_call_state_never_fails_the_record_when_the_header_cannot_be_built():
    class Bad:
        broken = False

        @property
        def items(self):
            raise RuntimeError("boom")
    tracing._CALL_IDENT[CID] = Bad()
    assert identity_header(CID) is None


def test_the_entry_is_cleared_after_the_call_ends_and_later_content_is_withheld(monkeypatch):
    monkeypatch.setattr(tracing, "END_GRACE_S", 0.0)
    note_call_identity(CID, [("name", "Marta Lindqvist")])
    tracing.forget_call_identity(CID)
    (span,) = export(("x", {"lk.pii.user_input": "Marta here"}, [], None))
    assert CID not in tracing._CALL_IDENT and span.attributes["lk.pii.user_input"] == WITHHELD


def test_spans_inside_the_grace_after_the_end_are_still_masked():
    note_call_identity(CID, [("name", "Marta Lindqvist")])
    tracing.forget_call_identity(CID)
    assert in_call("Marta here") == "[name] here"


def test_call_state_forgets_at_the_end_and_the_worker_at_job_finish():
    import inspect
    from synapse.callstate import app as cs
    from synapse.workers import agent
    assert "forget_call_identity(" in inspect.getsource(cs.create_app)
    assert "forget_call_identity" in inspect.getsource(agent)
