"""STT prompt: the pure builder, the env switch, what each request carries, and the Whisper-side mapping (fakes only)."""
import asyncio
import inspect
import logging

import httpx
from livekit.agents.types import NOT_GIVEN

from synapse.console.__main__ import transcribe_config
from synapse.console.transcribe_api import TranscribeConfig, _whisper
from synapse.knowledge import stt_prompt as sp
from synapse.tls.serve_stt import map_prompt_to_initial_prompt
from synapse.workers import agent
from tests.test_console_transcribe import wav


def test_titles_dedupe_keep_order_and_stay_whole_words():
    assert sp.prompt_from_titles(["Premier", " Cash  ISA ", "premier", "", "Everyday", "Cash ISA"]) == "Premier, Cash ISA, Everyday"
    assert sp.prompt_from_titles([]) == ""


def test_the_prompt_never_passes_the_budget_or_cuts_a_word():
    titles = [f"Product{i} Saver" for i in range(500)]
    out = sp.prompt_from_titles(titles)
    assert 0 < len(out) <= sp.PROMPT_MAX_CHARS
    assert all(w in {"Saver"} or w.startswith("Product") for w in out.replace(",", "").split())
    assert sp.clip("word " * 400).endswith("word") and len(sp.clip("a" * 900)) == 0  # one word over the limit: nothing, not half a word


def test_unset_means_empty_and_explicit_beats_corpus():
    assert sp.stt_prompt({}) == "" and sp.stt_prompt({"STT_PROMPT_FROM_CORPUS": "0"}) == ""
    assert sp.stt_prompt({"STT_PROMPT": "  Premier  ", "STT_PROMPT_FROM_CORPUS": "1"}) == "Premier"


def test_corpus_prompt_names_the_products_and_the_alias_targets():
    out = sp.stt_prompt({"STT_PROMPT_FROM_CORPUS": "1"})
    assert "Cash ISA" in out and "Premier" in out and "premiere" not in out.lower()


def test_an_unreadable_corpus_gives_empty_and_one_warning(monkeypatch, caplog):
    from synapse.knowledge import answers
    monkeypatch.setattr(answers, "ALIASES_PATH", answers.ALIASES_PATH.with_name("missing.json"))
    with caplog.at_level(logging.WARNING, logger="synapse.stt"):
        assert sp.stt_prompt({"STT_PROMPT_FROM_CORPUS": "1"}) == ""
    assert [r.levelno for r in caplog.records] == [logging.WARNING]


def test_the_agent_stt_has_no_prompt_unless_set(monkeypatch):
    monkeypatch.setenv("STT_URL", "http://127.0.0.1:1/v1")
    for name in ("STT_PROMPT", "STT_PROMPT_FROM_CORPUS"):
        monkeypatch.delenv(name, raising=False)
    assert asyncio.run(_make())._opts.prompt is NOT_GIVEN
    monkeypatch.setenv("STT_PROMPT", "Premier, Cash ISA")
    assert asyncio.run(_make())._opts.prompt == "Premier, Cash ISA"
    monkeypatch.delenv("STT_PROMPT")
    monkeypatch.setenv("STT_PROMPT_FROM_CORPUS", "1")
    assert "Cash ISA" in asyncio.run(_make())._opts.prompt


async def _make():
    return agent.speech_to_text()


def _sent(cfg: TranscribeConfig) -> bytes:
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.content)
        return httpx.Response(200, json={"text": "ok"})

    async def run():
        async with httpx.AsyncClient(base_url="http://stt:8711/v1", transport=httpx.MockTransport(handler)) as c:
            await _whisper(TranscribeConfig(c, prompt=cfg.prompt), wav())

    asyncio.run(run())
    return seen[0]


def test_the_console_request_has_a_prompt_field_only_when_set():
    assert b'name="prompt"' not in _sent(TranscribeConfig())
    body = _sent(TranscribeConfig(prompt="Premier"))
    assert b'name="prompt"' in body and b"Premier" in body


def test_console_config_reads_the_env():
    env = {"CONSOLE_STT_URL": "http://stt:8711/v1"}
    assert transcribe_config(env).prompt == ""
    assert transcribe_config({**env, "STT_PROMPT": "Premier"}).prompt == "Premier"


class FakeWhisper:
    """mlx_audio's Whisper: generate names initial_prompt and takes the rest in **decode_options."""
    def generate(self, audio, *, language=None, initial_prompt=None, **decode_options):
        return {"audio": audio, "initial_prompt": initial_prompt, "rest": decode_options}


def route(model, **form):
    """What mlx_audio's STT route does: keep only the arguments generate() names (or takes by signature)."""
    names = inspect.signature(model.generate).parameters
    return model.generate("a.wav", **{k: v for k, v in form.items() if k in names})


def test_without_the_shim_the_route_drops_prompt():
    assert route(FakeWhisper(), prompt="Premier")["initial_prompt"] is None


def test_the_shim_maps_prompt_to_initial_prompt_and_leaves_the_rest():
    map_prompt_to_initial_prompt(FakeWhisper)
    m = FakeWhisper()
    assert route(m, prompt="Premier", language="en")["initial_prompt"] == "Premier"
    assert route(m, language="en")["initial_prompt"] is None
    assert route(m, prompt="Premier", initial_prompt="own")["initial_prompt"] == "own"
    assert "prompt" not in route(m, prompt="Premier")["rest"]
    map_prompt_to_initial_prompt(FakeWhisper)  # twice is harmless
    assert route(m, prompt="x")["initial_prompt"] == "x"
