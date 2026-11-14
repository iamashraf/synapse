"""A provider's HTTP error body can carry the caller's speech. It must reach no log line, no exception text our code
raises and no span of the model call, whatever the framework does with the error on its way."""
import asyncio
import json
import logging
import re

import anthropic
import pytest
from fake_openai_server import FakeOpenAI, Status
from livekit.agents import APIError
from livekit.agents.types import APIConnectOptions
from test_provider_livekit import compat, ctx, drain, providers

from synapse.providers.factory import make_async_sdk, make_livekit_llm
from synapse.providers.logfilter import ErrorBodyFilter, install

SENTINEL = "SENTINEL-BODY"  # what FakeOpenAI puts in every error body it sends
RETRIES = APIConnectOptions(max_retry=2, retry_interval=0.05, timeout=5.0)


@pytest.fixture(autouse=True)
def filter_installed():
    install()
    yield
    logging.getLogger("livekit.agents").filters[:] = [f for f in logging.getLogger("livekit.agents").filters
                                                      if not isinstance(f, ErrorBodyFilter)]


def everything(exc: BaseException) -> str:
    """The text of an exception, its chain, and the repr."""
    out = []
    while exc is not None:
        out += [str(exc), repr(exc), getattr(exc, "body", None) and json.dumps(exc.body, default=str) or ""]
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)  # what a traceback prints
    return "\n".join(out)


def hidden_text(exc: BaseException) -> str:
    """Everything the exception can show: the printed traceback, and __cause__ and __context__ walked even when
    `from None` hides them from the printout."""
    import traceback
    out, todo, seen = [], [exc], set()
    while todo:
        e = todo.pop()
        if e is None or id(e) in seen:
            continue
        seen.add(id(e))
        out += [repr(e), str(e), *traceback.format_exception(e)]
        todo += [e.__cause__, e.__context__]
    return "\n".join(out)


def spans_text(exporter) -> str:
    out = []
    for s in exporter.get_finished_spans():
        out.append(json.dumps(dict(s.attributes), default=str))
        for ev in s.events:
            out.append(ev.name + json.dumps(dict(ev.attributes or {}), default=str))
    return "\n".join(out)


def test_a_retried_provider_error_logs_class_and_status_only(caplog):
    caplog.set_level(logging.DEBUG)

    async def go(srv):
        with pytest.raises(APIError):
            await drain(make_livekit_llm("voice", registry=providers({"o": compat(srv.base_url)})).chat(
                chat_ctx=ctx(), conn_options=RETRIES))
    with FakeOpenAI([Status(500)] * 3) as srv:
        asyncio.run(go(srv))
    lines = [r.getMessage() for r in caplog.records if r.name == "livekit.agents"
             and r.getMessage().startswith("failed to generate LLM completion")]
    assert len(lines) == 2 and all(re.fullmatch(
        r"failed to generate LLM completion: APIStatusError status 500, retrying in [0-9.]+s", x) for x in lines)
    assert all(r.exc_info is None and r.args is None for r in caplog.records if r.name == "livekit.agents" and "retrying" in r.msg)


def test_the_body_is_in_no_log_no_exception_and_no_span(caplog, mem, livekit_tracer):
    from livekit.agents.telemetry import tracer as lk_tracer
    provider, exporter = mem
    lk_tracer.set_provider(provider)
    caplog.set_level(logging.DEBUG)  # every logger, every level
    seen = []

    async def go(a, b):
        reg = providers({"a": compat(a.base_url), "b": compat(b.base_url)},
                        roles={"voice": {"provider": "a", "fallback": ["b"]}})
        for model in (make_livekit_llm("voice", registry=reg), make_livekit_llm("voice", registry=providers({"o": compat(a.base_url)}))):
            try:
                await drain(model.chat(chat_ctx=ctx(), conn_options=RETRIES))
            except Exception as e:
                seen.append(everything(e))
        for status in (500, 400):  # our own adapter, a 5xx and a 4xx
            a.script[:] = [Status(status)]
            sdk = make_async_sdk("voice", registry=providers({"o": compat(a.base_url)}))
            try:
                await sdk.create(max_tokens=8, messages=[{"role": "user", "content": "hi"}])
            except Exception as e:
                seen.append(everything(e))
            await sdk.close()
    with FakeOpenAI([Status(500)] * 9) as a, FakeOpenAI([Status(500)] * 6) as b:
        asyncio.run(go(a, b))
    assert len(seen) == 4 and all(seen), [x[:80] for x in seen]
    assert SENTINEL not in caplog.text
    assert not [r for r in caplog.records if SENTINEL in r.getMessage() or SENTINEL in str(r.args)]
    assert SENTINEL not in "\n".join(seen), "an exception string"
    assert SENTINEL not in spans_text(exporter), "a span attribute or a recorded exception event"
    assert exporter.get_finished_spans(), "the model call spans were recorded, so the check above looked at something"


def test_other_livekit_log_lines_are_untouched(caplog):
    caplog.set_level(logging.DEBUG)
    logging.getLogger("livekit.agents").warning("a %s line", "plain")
    assert "a plain line" in caplog.text


def test_install_is_idempotent():
    install()
    install()
    assert sum(isinstance(f, ErrorBodyFilter) for f in logging.getLogger("livekit.agents").filters) == 1


def test_check_providers_installs_it():
    from synapse.workers import providers_wiring as pw
    logging.getLogger("livekit.agents").filters[:] = []
    pw.check_providers(providers({"c": {"kind": "anthropic-login", "model": "claude-haiku-5-5"}}))
    assert any(isinstance(f, ErrorBodyFilter) for f in logging.getLogger("livekit.agents").filters)


PLANTED = ("my card is 4111 1111 1111 1111 PLANTED-SPEECH", "4111 1111 1111 1111", "PLANTED-SPEECH")


class FakeAnthropic400:
    """Anthropic-shaped: every POST answers 400 with an error body that echoes planted caller text and a fake card number."""

    def __enter__(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        body = json.dumps({"type": "error", "error": {"type": "invalid_request_error", "message": PLANTED[0]}}).encode()

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("content-length", 0)))
                self.send_response(400)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base_url = f"http://127.0.0.1:{self.srv.server_port}"
        return self

    def __exit__(self, *exc):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.mark.parametrize("kind", ["anthropic-key", "anthropic-login"])
def test_anthropic_error_body_is_in_no_log_no_exception_and_no_span(kind, tmp_path, monkeypatch, caplog, mem, livekit_tracer):
    from livekit.agents.telemetry import tracer as lk_tracer

    from synapse.providers.factory import make_sdk
    provider, exporter = mem
    lk_tracer.set_provider(provider)
    caplog.set_level(logging.DEBUG)
    key = tmp_path / "k"
    key.write_text("sk-fake")
    key.chmod(0o600)
    seen, errors = [], []
    with FakeAnthropic400() as srv:
        entry = {"kind": kind, "model": "claude-haiku-5-5"}
        if kind == "anthropic-key":
            entry |= {"secret_file": str(key), "base_url": srv.base_url}
        else:  # the login reads its profile; only the host (and a credential the SDK needs to send) is pointed at the fake
            redirect_anthropic(monkeypatch, srv.base_url)
        reg = providers({"a": entry})

        async def go():
            try:
                await drain(make_livekit_llm("voice", registry=reg).chat(chat_ctx=ctx(), conn_options=RETRIES))
            except Exception as e:
                seen.append(everything(e)), errors.append(e)
            sdk = make_async_sdk("voice", registry=reg)
            try:
                await sdk.create(max_tokens=8, messages=[{"role": "user", "content": "hi"}])
            except Exception as e:
                seen.append(everything(e)), errors.append(e)
            await sdk.close()
        asyncio.run(go())
        try:
            make_sdk("voice", registry=reg).create(max_tokens=8, messages=[{"role": "user", "content": "hi"}])
        except Exception as e:
            seen.append(everything(e)), errors.append(e)
    assert len(seen) == 3 and all(seen), [x[:80] for x in seen]
    assert any("400" in x for x in seen), "the status code is kept"
    text = "\n".join([*seen, caplog.text, spans_text(exporter), *(r.getMessage() for r in caplog.records)])
    for planted in PLANTED:
        assert planted not in text and planted.replace(" ", "") not in text
    assert exporter.get_finished_spans(), "the model call spans were recorded, so the check above looked at something"


class FakeSSEError:
    """Answers 200 with a streaming reply whose only event is an error that echoes planted caller text. No response hook
    sees a status to blank: the SDK builds its exception from the event."""

    def __init__(self, shape: str):
        self.shape = shape

    def __enter__(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        err = {"message": PLANTED[0], "type": "overloaded_error"}
        body = ("event: error\ndata: " + json.dumps({"type": "error", "error": err}) + "\n\n" if self.shape == "anthropic"
                else "data: " + json.dumps({"error": err}) + "\n\n").encode()

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("content-length", 0)))
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base_url = f"http://127.0.0.1:{self.srv.server_port}"
        return self

    def __exit__(self, *exc):
        self.srv.shutdown()
        self.srv.server_close()


def redirect_anthropic(monkeypatch, base_url):
    """Point the SDK's client at a loopback server without the environment variable the start-up check refuses."""
    for name in ("AsyncAnthropic", "Anthropic"):
        real = getattr(anthropic, name)
        monkeypatch.setattr(anthropic, name, lambda real=real, **kw: real(**{**kw, "base_url": base_url, "api_key": "sk-fake"}))


@pytest.mark.parametrize("kind", ["openai-compatible", "anthropic-key", "anthropic-login"])
def test_an_error_event_inside_a_200_stream_is_in_no_log_no_exception_and_no_span(kind, tmp_path, monkeypatch, caplog, mem, livekit_tracer):
    from livekit.agents.telemetry import tracer as lk_tracer
    provider, exporter = mem
    lk_tracer.set_provider(provider)
    caplog.set_level(logging.DEBUG)
    key = tmp_path / "k"
    key.write_text("sk-fake")
    key.chmod(0o600)
    seen, hidden = [], []
    with FakeSSEError("openai" if kind == "openai-compatible" else "anthropic") as srv:
        if kind == "openai-compatible":
            entry = compat(srv.base_url)
        elif kind == "anthropic-key":
            entry = {"kind": kind, "model": "claude-haiku-5-5", "secret_file": str(key), "base_url": srv.base_url}
        else:
            entry = {"kind": kind, "model": "claude-haiku-5-5"}
            redirect_anthropic(monkeypatch, srv.base_url)
        reg = providers({"a": entry})

        async def go():
            try:
                await drain(make_livekit_llm("voice", registry=reg).chat(chat_ctx=ctx(), conn_options=RETRIES))
            except Exception as e:
                seen.append(everything(e))
                hidden.append(hidden_text(e))
            sdk = make_async_sdk("voice", registry=reg)
            try:
                await sdk.create(max_tokens=8, messages=[{"role": "user", "content": "hi"}])
            except Exception as e:
                seen.append(everything(e))
                hidden.append(hidden_text(e))
            await sdk.close()
        asyncio.run(go())
    assert hidden, "the stream raised, so the chain walk below looked at something"
    for planted in PLANTED:  # not in __cause__, not in the hidden __context__, not in the printed traceback
        assert planted not in "\n".join(hidden) and planted.replace(" ", "") not in "\n".join(hidden)
    assert seen and "provider error: " in seen[0], seen  # the neutral anthropic create reads no stream: it may not raise at all
    text = "\n".join([*seen, caplog.text, spans_text(exporter), *(r.getMessage() for r in caplog.records)])
    for planted in PLANTED:
        assert planted not in text and planted.replace(" ", "") not in text
    assert exporter.get_finished_spans()


def test_the_log_filter_cuts_a_caused_by_line_with_no_exc_info(caplog):
    caplog.set_level(logging.DEBUG)
    logging.getLogger("livekit.agents").warning(
        "failed to generate LLM completion: Connection error. (caused by APIError: %s), retrying in 0.1s", PLANTED[0])
    line = caplog.records[-1].getMessage()
    assert line == "failed to generate LLM completion: Connection error. (caused by APIError), retrying in 0.1s"


def test_the_log_filter_sees_the_exception_being_handled_even_when_the_record_has_no_exc_info(caplog):
    caplog.set_level(logging.DEBUG)
    try:
        raise APIError("x", body={"error": PLANTED[0]})
    except APIError:
        logging.getLogger("livekit.agents").warning("failed: %s", "opaque")
    assert "opaque" not in caplog.records[-1].getMessage() and PLANTED[2] not in caplog.text


class PlantedStatus:
    """Every request, GET or POST, is answered with `status` and a body that echoes the planted caller text."""

    def __init__(self, status=400):
        self.status = status

    def __enter__(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        body, status = json.dumps({"error": {"message": PLANTED[0], "type": "x"}}).encode(), self.status

        class H(BaseHTTPRequestHandler):
            def answer(self):
                self.rfile.read(int(self.headers.get("content-length", 0)))
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            do_GET = do_POST = answer

            def log_message(self, *a):
                pass
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base_url = f"http://127.0.0.1:{self.srv.server_port}/v1"
        return self

    def __exit__(self, *exc):
        self.srv.shutdown()
        self.srv.server_close()


def test_the_call_start_ping_logs_the_exception_type_and_never_the_reply(caplog):
    from synapse.workers import providers_wiring as pw
    caplog.set_level(logging.DEBUG)
    with PlantedStatus(400) as srv:
        assert asyncio.run(pw.reachable(providers({"o": compat(srv.base_url)}))) is False
    (line,) = [r.getMessage() for r in caplog.records if "call-start check" in r.getMessage()]
    assert line == "call-start check of entry o failed: ModelRejected"  # not "... failed: status 400", which is the exception's text
    assert not any(p in caplog.text for p in PLANTED)


@pytest.mark.parametrize("status", [400, 500])
def test_list_models_raises_our_error_without_the_reply(status):
    async def go(srv):
        sdk = make_async_sdk("voice", registry=providers({"o": compat(srv.base_url)}))
        try:
            with pytest.raises(Exception) as e:
                await sdk.list_models()
        finally:
            await sdk.close()
        return e.value
    with PlantedStatus(status) as srv:
        err = asyncio.run(go(srv))
    assert type(err).__module__ == "synapse.providers.errors", type(err)
    assert not any(p in everything(err) for p in PLANTED)
