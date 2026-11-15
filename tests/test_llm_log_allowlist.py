"""The provider-error log line carries only an allow-list: status, error.type (a fixed list, else 'other'), the
request-id header (only if it is req_ + 8..64 letters or digits) and the model. Never the error text. Real loopback
HTTP through the factory's clients, so the allow-list is read where the body is blanked."""
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from test_model_failure import ScriptedLLM, ScriptedStream, scripted  # noqa: F401  (reused helpers)
from test_provider_first_token import MSG, SETTINGS, chat, reg  # noqa: F401  (reused helpers)

from synapse.providers.factory import make_async_sdk, make_livekit_llm
from synapse.workers import base

SECRETS = ["1234", "4111111111111111", "sk-ant-api03-SECRETKEY", "4111 1111 1111 1111"]
TEXT = "pin 1234 card 4111111111111111 key sk-ant-api03-SECRETKEY spaced 4111 1111 1111 1111"


class Err:
    """Loopback that answers every POST with the given status, error type, header value and message."""

    def __init__(self, etype="invalid_request_error", rid="req_011CabcDEF1234567890", message=TEXT, status=400):
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["content-length"]))
                out = json.dumps({"type": "error", "error": {"type": etype, "message": message}}).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                if outer.rid is not None:
                    self.send_header("request-id", outer.rid)
                self.send_header("content-length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def log_message(self, *a):
                pass
        self.rid = rid
        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def facts_of(tmp_path, **kw):
    srv = Err(**kw)
    try:
        with pytest.raises(Exception) as e:
            chat(make_livekit_llm("voice", registry=reg(srv, tmp_path, SETTINGS)))
    finally:
        srv.close()
    return e.value


def test_well_formed_status_type_request_id_and_model_are_kept(tmp_path):
    e = facts_of(tmp_path)
    assert e.status_code == 400
    assert e.facts == {"type": "invalid_request_error", "req_id": "req_011CabcDEF1234567890", "model": "claude-haiku-5-5"}


def test_the_async_sdk_error_carries_the_same_allow_list(tmp_path):
    srv = Err()
    try:
        with pytest.raises(Exception) as e:
            import asyncio
            asyncio.run(make_async_sdk("voice", registry=reg(srv, tmp_path, SETTINGS)).create(max_tokens=5, messages=MSG))
    finally:
        srv.close()
    assert e.value.response.extensions["synapse_facts"]["type"] == "invalid_request_error"


@pytest.mark.parametrize("rid", ["req_ x1234567", "req_abc", "req_" + "a" * 65, "req_x1234567 FAKE LOG LINE",
                                 "req_x1234567 FAKE", "REQ_abcdefgh", "abcdefgh", ""])
def test_a_malformed_request_id_is_dropped(tmp_path, rid):
    e = facts_of(tmp_path, rid=rid)
    assert "req_id" not in e.facts


@pytest.mark.parametrize("rid", ["req_x1234567\n", "req_x1234567\nFAKE LOG LINE", "req_x1234567\r\n"])
def test_a_request_id_with_a_newline_is_dropped(rid):  # a real HTTP parser strips most of these; the check does not rely on it
    import httpx2

    from synapse.providers.factory import _error_facts
    r = httpx2.Response(400, headers={"request-id": "x"}, content=b"{}", request=httpx2.Request("POST", "http://x", json={"model": "m"}))
    r.headers["request-id"] = rid
    assert "req_id" not in _error_facts(r)


@pytest.mark.parametrize("etype", ["rate_limit_error", "overloaded_error", "api_error"])
def test_listed_types_are_kept(tmp_path, etype):
    assert facts_of(tmp_path, etype=etype).facts["type"] == etype


@pytest.mark.parametrize("etype", ["pin_1234_error", "sk-ant-api03-SECRETKEY", "x\nFAKE LOG LINE", ""])
def test_an_unknown_error_type_becomes_other(tmp_path, etype):
    assert facts_of(tmp_path, etype=etype).facts["type"] == "other"


def _logged(caplog):
    """Everything a captured record could print: message, args, the formatted exception and the exception's own text."""
    out = []
    for r in caplog.records:
        out += [r.getMessage(), repr(r.args), r.exc_text or ""]
        if r.exc_info:
            ex = r.exc_info[1]
            while ex is not None:
                out += [repr(ex), str(ex), repr(getattr(ex, "args", ""))]
                ex = ex.__cause__ or ex.__context__
    return "\n".join(out)


def test_no_message_text_reaches_any_log_record(tmp_path, caplog):
    e = facts_of(tmp_path, rid="req_x1234567 FAKE LOG LINE")
    h = scripted(tmp_path, [e])
    with caplog.at_level(logging.DEBUG):
        h.run("hi")
    text = _logged(caplog)
    assert "failed before any token" in text and "status=400" in text
    for s in SECRETS + ["FAKE LOG LINE", "msg="]:
        assert s not in text
    assert "type=invalid_request_error" in text and "model=claude-haiku-5-5" in text


def test_the_log_line_has_status_type_request_id_and_model(tmp_path, caplog):
    h = scripted(tmp_path, [facts_of(tmp_path)])
    with caplog.at_level("WARNING", logger=base.log.name):
        h.run("hi")
    line = next(r.getMessage() for r in caplog.records if "failed before any token" in r.getMessage())
    assert "status=400 type=invalid_request_error req_id=req_011CabcDEF1234567890 model=claude-haiku-5-5" in line


def test_an_error_that_carries_a_raw_body_still_logs_no_text(tmp_path, caplog):
    from livekit.agents._exceptions import APIStatusError
    h = scripted(tmp_path, [APIStatusError("bad", status_code=400, body={"error": {"type": "invalid_request_error", "message": TEXT}})])
    with caplog.at_level(logging.DEBUG):
        h.run("hi")
    text = _logged(caplog)
    assert "status=400" in text and not any(s in text for s in SECRETS)
