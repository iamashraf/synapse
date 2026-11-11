"""Shared worker plumbing: call-state client, guarded tool results, session wiring."""
import json
import os

import httpx

from synapse.guard import quote_untrusted, screen

WITHHELD = "[content withheld: flagged as possible instructions]"


class CallStateClient:
    def __init__(self, call_id, worker_token, base_url=None, transport=None):
        self.call_id = call_id
        self._http = httpx.AsyncClient(
            base_url=base_url or os.environ.get("CALLSTATE_URL", "http://127.0.0.1:8800"),
            headers={"Authorization": f"Bearer {worker_token}"},
            transport=transport,
            timeout=5.0,
        )

    async def aclose(self):
        await self._http.aclose()

    async def _call(self, method, path, **kw):
        r = await self._http.request(method, f"/calls/{self.call_id}/{path}", **kw)
        r.raise_for_status()
        return r.json()

    async def _action(self, name, **body):
        r = await self._http.post(f"/calls/{self.call_id}/action/{name}", json=body)
        if r.status_code == 403:  # policy refusal: data for the model, not an error
            return {"refused": r.json().get("detail", "refused")}
        r.raise_for_status()
        return r.json()

    async def get_state(self):
        return await self._call("GET", "state")

    async def request_handoff(self, to):
        return await self._call("POST", "handoff", json={"to": to})

    async def handoff_status(self):
        return await self._call("GET", "handoff")

    async def mark_joined(self):
        return await self._call("POST", "joined")

    async def list_cards(self):
        return await self._action("list_cards", card_id="")

    async def freeze_card(self, card_id, confirmed):
        return await self._action("freeze_card", card_id=card_id, confirmed=confirmed)


def safe_tool_result(text: str, source: str = "tool_result") -> str:
    if screen(text).flagged:
        return WITHHELD
    return quote_untrusted(text, source)


def parse_metadata(ctx):
    try:
        meta = json.loads(ctx.job.metadata)
        return meta["call_id"], meta["worker_token"]
    except (ValueError, KeyError, TypeError) as e:
        raise ValueError("job metadata must be JSON with call_id and worker_token") from e


def prewarm(proc):
    from livekit.plugins import silero

    proc.userdata["vad"] = silero.VAD.load()


def build_session(ctx):
    import anthropic as anthropic_sdk
    from livekit.agents import AgentSession
    from livekit.plugins import anthropic, openai

    return AgentSession(
        vad=ctx.proc.userdata["vad"],
        stt=openai.STT(base_url=os.environ["STT_URL"], api_key="local",
                       model="mlx-community/whisper-large-v3-turbo-asr-fp16"),
        # the plugin insists on a key string even when given a client; the client's profile auth is what's used
        llm=anthropic.LLM(model="claude-haiku-5-5", max_tokens=1024,
                          client=anthropic_sdk.AsyncAnthropic(), api_key="unused-profile-auth"),
        # one voice for every worker so the caller hears no change at handoff
        tts=openai.TTS(base_url=os.environ["TTS_URL"], api_key="local", model="kokoro", voice="af_heart",
                       response_format="wav"),
    )
