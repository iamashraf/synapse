"""python -m synapse.control: the observer service. CALLSTATE_URL, STAFF_TOKEN_FILE (read-only feed), CONTROL_TOKEN_FILE."""
import asyncio
import logging
import os

from opentelemetry import trace

from synapse.control.client import CallStateControl
from synapse.control.engine import Engine
from synapse.control.observers import observer_prompts
from synapse.control.service import LedgerModel, NoTextSink, ObserverService, SignalOnly, feed_client, poll
from synapse.providers.secrets import read_secret_file
from synapse.tls.clients import async_transport
from synapse.usage import UsageLedger


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    url = os.environ["CALLSTATE_URL"]
    staff = read_secret_file(os.environ["STAFF_TOKEN_FILE"], entry="STAFF_TOKEN_FILE").reveal()
    ctl = read_secret_file(os.environ["CONTROL_TOKEN_FILE"], entry="CONTROL_TOKEN_FILE").reveal()
    prompts = observer_prompts()
    model = LedgerModel(prompts=prompts, ledger=UsageLedger())
    engine = Engine(model, SignalOnly(CallStateControl(url, ctl, async_transport(url))), NoTextSink(), trace.get_tracer("synapse.observer"), prompts, guard=False)
    svc, stop = ObserverService(engine), asyncio.Event()
    async with feed_client(url, staff) as http:
        await asyncio.gather(poll(svc, http, stop), svc.run(stop))


if __name__ == "__main__":
    asyncio.run(main())
