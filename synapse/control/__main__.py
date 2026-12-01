"""python -m synapse.control: the observer service. CALLSTATE_URL, STAFF_TOKEN_FILE (read-only feed)."""
import asyncio
import logging
import os

from opentelemetry import trace

from synapse import otel
from synapse.control.client import CallStateControl
from synapse.control.engine import Engine
from synapse.control.observers import observer_prompts
from synapse.control.scores import LangfuseScoreSink, score_sink
from synapse.control.service import LedgerModel, ObserverService, SignalOnly, feed_client, poll
from synapse.providers.secrets import read_secret_file
from synapse.tls.clients import async_transport
from synapse.tracing import make_provider
from synapse.usage import UsageLedger


log = logging.getLogger("synapse.observer")
REPEAT_S = 300.0


async def idle_without_prompts(error: Exception) -> None:
    """Degraded mode: no active observer prompt, so no feed is read and no model is called. It says so every few minutes
    instead of crash-looping, and a person promotes the prompts (docs/observer-prompts.md)."""
    while True:
        log.error("observer DEGRADED, no verdicts and no model calls: %s. Promote the observer prompts, then restart: "
                  "docs/observer-prompts.md", error)
        await asyncio.sleep(REPEAT_S)


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    otel.setup("observer")
    provider = make_provider("observer")  # the observer.* spans: no global provider exists for them
    url = os.environ["CALLSTATE_URL"]
    staff = read_secret_file(os.environ["STAFF_TOKEN_FILE"], entry="STAFF_TOKEN_FILE").reveal()
    try:
        prompts = observer_prompts()
    except ValueError as e:  # no active version, or a stale one
        await idle_without_prompts(e)
        return
    model = LedgerModel(prompts=prompts, ledger=UsageLedger())
    sink, cs = score_sink(), CallStateControl(url, "", async_transport(url))
    tracer = provider.get_tracer("synapse.observer") if provider else trace.get_tracer("synapse.observer")
    engine = Engine(model, SignalOnly(cs), sink, tracer, prompts, guard=False)
    svc, stop = ObserverService(engine), asyncio.Event()
    try:
        async with feed_client(url, staff) as http:
            runs = [poll(svc, http, stop), svc.run(stop)]
            if isinstance(sink, LangfuseScoreSink):  # the drain that sends the scores
                runs.append(sink.run(stop))
            await asyncio.gather(*runs)
    finally:
        await cs.aclose()
        if isinstance(sink, LangfuseScoreSink):
            log.info("observer scores: sent=%d failed=%d dropped=%d", sink.sent, sink.failed, sink.dropped)
            await sink.aclose()


if __name__ == "__main__":
    asyncio.run(main())
