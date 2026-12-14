"""The request body a provider receives for a chat context: what a test must assert on, not the context it was built from."""
import asyncio

from livekit.agents import llm
from livekit.agents.types import APIConnectOptions

from synapse.providers.factory import make_livekit_llm
from test_provider_first_token import reg


def sent_body(fake, tmp_path, ctx, tools=(), role=None, kind="anthropic-key") -> dict:
    """Run ctx through the voice role's model against the fake endpoint and return the last body it received."""
    model = make_livekit_llm("voice", registry=reg(fake, tmp_path, {"caching": "history"} if role is None else role, kind=kind))

    async def go():
        async with model.chat(chat_ctx=ctx, tools=list(tools),
                              conn_options=APIConnectOptions(max_retry=0, retry_interval=0.1, timeout=5.0)) as s:
            async for _ in s:
                pass
    asyncio.run(go())
    return fake.bodies[-1]
