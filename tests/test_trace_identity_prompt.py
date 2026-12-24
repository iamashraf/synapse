"""The export-identity side channel never reaches what the model sees: with the real worker session (the agent's instructions,
the chat context the session builds from call-state's record) and a scripted model, the prompt and chat context bytes are the
same with the header on and with it off, and so is the record the worker's client hands over. Every string is synthetic."""
import json

from fake_llm import say
from session_harness import LostCard, harness
from test_trace_identity import clean  # noqa: F401 (clean is an autouse fixture)

from synapse import tracing
from synapse.callstate import app as callstate_app

SAID = "where is my new card"


def _plain(node):
    """The context as the model gets it, less what differs between any two runs: item ids, times and playback timings."""
    if isinstance(node, dict):
        return {k: _plain(v) for k, v in node.items() if k not in ("id", "created_at", "metrics")}
    if isinstance(node, list):
        return [_plain(v) for v in node]
    return node


def run(tmp_path):
    h = harness(tmp_path, start=LostCard, active="lost_card", verified=True, responses=[say(SAID, "It is on its way.")])
    h.run(SAID)
    record = h.runner.run(h._real_client.get_record())
    prompts = [json.dumps(_plain(r.to_dict(exclude_timestamp=True)), sort_keys=True).encode() for r in h.fake.requests]
    return h.call_id, prompts, json.dumps(record, sort_keys=True).encode()


def test_the_prompt_context_and_record_are_byte_identical_with_and_without_the_header(tmp_path, monkeypatch):
    call_id, with_header, record_with = run(tmp_path / "on")
    known = tracing._CALL_IDENT.get(call_id)
    assert known is not None and ("name", "Marta Lindqvist") in known.items  # the header reached the export map
    assert with_header and not any(b"Lindqvist" in p for p in with_header)
    monkeypatch.setattr(callstate_app, "identity_header", lambda _cid: None)  # no header on any response
    monkeypatch.setenv(tracing.IDENTITY_FLAG, "0")
    tracing._CALL_IDENT.clear()
    _, without, record_without = run(tmp_path / "off")
    assert with_header == without
    assert record_with == record_without
