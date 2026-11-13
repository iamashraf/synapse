"""A provider's HTTP error body can carry the caller's speech. It must reach no log line, no exception text our code
raises and no span of the model call, whatever the framework does with the error on its way."""
import asyncio
import json
import logging
import re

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
