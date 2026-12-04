"""Constant lines, synthesised once and replayed: the greeting, the transfer lines, the outcome lines and the rest of
`lines.fixed_lines()` cost Kokoro 0.3 to 1.0 s each time they are spoken, and the words never change.

The cache sits inside the text-to-speech object, under the library's own sentence splitting, so it serves every route a
fixed line takes (`session.say`, a filler, a line the model's reply starts with) and the text kept in the history and the
transcript is exactly the text spoken. A sentence is replayed only when its exact text and the voice settings match one
of the fixed sentences; any other text, such as the read-back of a card, is synthesised live as before.

Warm-up runs once in the worker's main process (`warm`), which writes each sentence's audio to a private directory;
the job processes, one per call, load from it on first use. So no call ever waits behind warm-up requests on the
text-to-speech service's one-at-a-time lock. With no directory, or the service down, every line is synthesised live."""
import functools
import hashlib
import json
import logging
import os
import re
import tempfile
import time
import uuid
from pathlib import Path

import httpx

from synapse.specialists import FRONT_DOOR
from synapse.tls.client import ClientTls, RotatingTransport
from synapse.tls.clients import _check, openai_client
from synapse.workers import lines

log = logging.getLogger(__name__)

# One voice per call, for every agent, so the caller hears no change at a handoff: the session's text-to-speech is built
# from this with the call's voice (call_voice), and the cache keys on both.
# female (the default) and an American male, both in voices-v1.0.bin. Not am_michael or am_adam: the synthetic demo and
# e2e callers speak in those (C2001's voiceprint is enrolled from am_michael), and the agent must not sound like the caller.
VOICES = ("af_heart", "am_fenrir")
VOICE = {"model": "kokoro", "voice": VOICES[0], "response_format": "wav"}
VOICE_SETTING = "SPEECH_VOICE"  # one of VOICES speaks every call in that voice (demo recording); unset or empty: per call
SAMPLE_RATE, SPEED = 24000, 1.0  # the openai plugin's defaults, named so a key cannot drift from what is requested
DIR_SETTING = "FIXED_AUDIO_DIR"
REVISION_SETTING = "TTS_MODEL_REV"  # bump it when the Kokoro model, voices file or speed changes: the cache is kept per revision
WARM_TIMEOUT = 60.0  # seconds for one warm-up request: the service serves live requests first, so it may wait
CLAIM_TTL = 90.0  # a claim older than this is a worker that died (a live one's request has timed out by then)
WARM_HEADERS = {"X-Synapse-Priority": "warm"}  # the service lets a live request go before this one
WARM_ATTEMPTS = 6  # a service not ready at start (it loads its model) is asked again, with the waits below
WARM_BACKOFF = (2.0, 5.0, 10.0, 20.0, 30.0)  # seconds before attempts 2 to 6: about a minute in all

_memory: dict[str, bytes] = {}  # key -> the service's WAV answer; only ever holds keys of fixed sentences


def stream_settings() -> tuple[bool, int | None]:
    """(SPEECH_STREAM_TTS on, SPEECH_MIN_SENTENCE_LEN or None). Both default off; a bad value stops the worker at start."""
    flag = os.environ.get("SPEECH_STREAM_TTS", "")
    if flag not in ("", "0", "1"):
        raise ValueError(f"SPEECH_STREAM_TTS must be 0 or 1, not {flag!r}")
    raw = os.environ.get("SPEECH_MIN_SENTENCE_LEN", "")
    if not raw:
        return flag == "1", None
    if not raw.isdecimal() or int(raw) < 1:
        raise ValueError(f"SPEECH_MIN_SENTENCE_LEN must be an integer of 1 or more, not {raw!r}")
    return flag == "1", int(raw)


FIRST_CHUNK_DEFAULT = 60  # Kokoro time grows with length: a 39-char head is about a third of a 136-char sentence


def first_chunk_chars() -> int:
    """SPEECH_FIRST_CHUNK_CHARS: a reply's first chunk to the voice is cut near this many characters (unset or empty:
    FIRST_CHUNK_DEFAULT; 0: off)."""
    raw = os.environ.get("SPEECH_FIRST_CHUNK_CHARS", "")
    if not raw:
        return FIRST_CHUNK_DEFAULT
    if not raw.isdecimal() or not (0 == int(raw) or 20 <= int(raw) <= 200):
        raise ValueError(f"SPEECH_FIRST_CHUNK_CHARS must be 0, or an integer from 20 to 200, not {raw!r}")
    return int(raw)


_CLAUSE = re.compile(r"[,;:]\s|\s[-\u2013\u2014]+\s")  # a comma, semicolon or colon then a space; or a spaced dash
_PLAIN_WORD = re.compile(r"[A-Za-z']+")
# spoken numbers: code read-backs say card digits and amounts as words ("ending one one one one")
_NUMBER_WORDS = frozenset(
    "zero oh one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
    "eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand million".split())


def _may_cut(head: str, rest: str) -> bool:
    """Never cut inside a bracket, a number (in figures or in words), an abbreviation (it carries a dot) or a masked
    value: both words next to the cut must be plain letters, or the head must end in clause punctuation. The word after
    the cut must be complete (streamed text may stop mid-word), so it is judged whole."""
    if not head.split() or not rest.split():
        return False
    if len(rest.split()) < 2 and not rest[-1].isspace() and rest[-1] not in ".!?":
        return False
    if any(head.count(a) != head.count(b) for a, b in ("()", "[]", "{}")) or "*" in head[-12:] + rest[:12]:
        return False
    if {head.split()[-1].strip(",;:").lower(), rest.split()[0].strip(",;:.!?").lower()} & _NUMBER_WORDS:
        return False
    return bool(_PLAIN_WORD.fullmatch(head.split()[-1].rstrip(",;:\u2013\u2014-") or "-")) and \
        bool(_PLAIN_WORD.fullmatch(rest.split()[0].rstrip(",;:.!?")))


def first_cut(text: str, n: int) -> int | None:
    """Where to cut the first sentence of `text` so the voice starts on a short head, or None to leave it whole.
    The earliest clause boundary at or after n/2 characters wins; with none, the first word boundary at or after n.
    The head is at least n/2 characters, so a short sentence is never touched."""
    lead = len(text) - len(text.lstrip())
    for m in _CLAUSE.finditer(text, lead + n // 2):
        k = m.start() + (1 if text[m.start()] in ",;:" else 0)
        if _may_cut(text[lead:k], text[k:]):
            return k
    for m in re.finditer(r"\s+", text[lead + n:]):
        k = lead + n + m.start()
        if _may_cut(text[lead:k], text[k:]):
            return k
        return None  # shortcut: one word-boundary try; a non-plain word there leaves the sentence whole
    return None


def sentence_tokenizer():
    """The one splitter: the session's explicit adapter and the fixed-line keys must agree on where sentences end."""
    from livekit.agents import tokenize

    n = stream_settings()[1]
    args = {"retain_format": True, **({"min_sentence_len": n} if n else {})}
    if first := first_chunk_chars():
        return _first_chunk_class()(first, **args)
    return tokenize.blingfire.SentenceTokenizer(**args)


@functools.cache
def _first_chunk_class():
    from livekit.agents import tokenize
    from livekit.agents.tokenize import token_stream
    from livekit.agents.tokenize.blingfire import _split_sentences

    class FirstChunkTokenizer(tokenize.blingfire.SentenceTokenizer):
        """Sentences as the library splits them, except that the first one of each reply is cut once, early (`first_cut`),
        so Kokoro synthesises a short head while the rest is still being written or synthesised. `tokenize` is not
        changed, so the fixed-line keys are not either; a first sentence that is, or may still grow into, a fixed
        sentence is kept whole so its cached audio is still used."""

        def __init__(self, first: int, **kw) -> None:
            super().__init__(**kw)
            self._first = first

        def stream(self, *, language=None):
            c, done = self._config, False

            def split(text: str, **_):
                nonlocal done
                found = _split_sentences(text, c.min_sentence_len, retain_format=c.retain_format)
                if done or not text.strip():
                    return found
                end = found[0][2] if len(found) > 1 else len(text)  # a sentence only counts as ended with text after it
                whole = text[:end].strip()
                ended = len(found) > 1
                k = None if (ended and len(whole) <= self._first // 2) or any(
                    f.startswith(whole) for f in fixed_keys().values()) else first_cut(text[:end], self._first)
                if k is None or (ended and len(text[k:end].strip()) < c.min_sentence_len):
                    done = done or ended  # the first sentence is going out whole
                    return found
                done = True
                return [(text[:k], 0, k), (text[k:end], k, end), *found[1:]]

            return token_stream.BufferedSentenceStream(
                tokenizer=split, max_token_len=c.max_token_len, min_token_len=c.min_token_len or c.min_sentence_len,
                min_ctx_len=c.stream_context_len, xml_aware=c.xml_aware)

    return FirstChunkTokenizer


def sentences() -> tuple[str, ...]:
    """The text the text-to-speech service is asked for when a fixed line is spoken: the library splits a reply
    into sentences with this tokenizer and sends each one stripped."""
    tokenizer = sentence_tokenizer()
    found = (s.strip() for line in lines.fixed_lines() for s in tokenizer.tokenize(line))
    return tuple(dict.fromkeys(s for s in found if s))


def voices() -> tuple[str, ...]:
    """The voices calls are spoken in: SPEECH_VOICE alone when set, else all of VOICES. A bad value stops the worker at start."""
    forced = os.environ.get(VOICE_SETTING, "")
    if forced and forced not in VOICES:
        raise ValueError(f"{VOICE_SETTING} must be empty or one of {', '.join(VOICES)}")
    return (forced,) if forced else VOICES


def call_voice(call_id: str) -> str:
    """The call's voice, from its id alone, so a replacement worker (after a crash, a redeploy or a person's hand-back)
    picks the same one. sha256, not hash(): Python salts hash() per process. No id (a test, a tool): the first voice."""
    vs = voices()
    return vs[hashlib.sha256(call_id.encode()).digest()[0] % len(vs)] if call_id else vs[0]


def key(text: str, *, model: str, voice: str, response_format: str, sample_rate: int, speed: float) -> str:
    return hashlib.sha256(json.dumps([text, model, voice, response_format, sample_rate, speed]).encode()).hexdigest()


def _fixed_key(text: str, voice: str = VOICE["voice"]) -> str:
    return key(text, **{**VOICE, "voice": voice}, sample_rate=SAMPLE_RATE, speed=SPEED)


def _fixed_items() -> dict[str, tuple[str, str]]:
    """key -> (voice, sentence): every fixed sentence in every voice in use."""
    found = sentences()  # once: the tokenizer is not free
    return {_fixed_key(s, v): (v, s) for v in voices() for s in found}


@functools.cache  # built once: every cache miss asks it, and the text-to-speech tokenizer is not free
def fixed_keys() -> dict[str, str]:
    """key -> sentence, for every fixed sentence under the session's settings, in each voice in use. The cache never holds more."""
    return {k: s for k, (_, s) in _fixed_items().items()}


def directory() -> Path | None:
    d = os.environ.get(DIR_SETTING)
    if not d:
        return None
    rev = os.environ.get(REVISION_SETTING, "")
    return Path(d) / hashlib.sha256(rev.encode()).hexdigest()[:16] if rev else Path(d)  # a new revision starts empty


def lookup(k: str) -> bytes | None:
    """The cached audio for a key: from memory, else from the warm-up directory on first use. Keys that are not fixed
    sentences are never stored, so the cache is bounded by the fixed set."""
    if (body := _memory.get(k)) is not None:
        return body
    d = directory()
    if d is None or k not in fixed_keys():
        return None
    try:
        body = (d / f"{k}.wav").read_bytes()
    except OSError:
        return None
    if not body.startswith(b"RIFF"):  # a file the service did not write: never played
        return None
    _memory[k] = body
    return body


def _claim(d: Path, k: str) -> str | None:
    """Take the right to synthesise one sentence: an exclusive create, so of two workers sharing the directory only one wins.
    A claim older than CLAIM_TTL is taken over. Returns the claim's token (kept in the file, so only its owner removes it)."""
    path = d / f"{k}.claim"
    for _ in range(2):
        try:
            token = uuid.uuid4().hex
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(token)
            return token
        except FileExistsError:
            try:
                if time.time() - path.stat().st_mtime < CLAIM_TTL:
                    return None
                path.unlink()
            except FileNotFoundError:
                pass
    return None


def _release(d: Path, k: str, token: str) -> None:
    """Remove the claim only if it is still ours: a slow owner whose claim was taken over must not delete the new owner's."""
    path = d / f"{k}.claim"
    try:
        if path.read_text() == token:
            path.unlink()
    except OSError:
        pass


def warm(base_url: str, api_key: str = "local", *, transport=None) -> int:
    """Synthesise every fixed sentence not yet on disk and write it to the warm-up directory. Workers sharing the
    directory split the work: a sentence another worker is synthesising is waited for, not asked again. Returns how many
    this worker wrote. The first failure is logged once (its type only) and ends the run: the worker still starts and the lines
    are synthesised live."""
    d = directory()
    if d is None:
        return 0
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    written = 0
    secure = _check(base_url)  # outside the try: a refused hop must stop startup, not be logged and skipped
    try:
        if transport is None and secure:
            transport = RotatingTransport(ClientTls.from_env())
        with httpx.Client(base_url=base_url, headers={"Authorization": f"Bearer {api_key}", **WARM_HEADERS}, timeout=WARM_TIMEOUT,
                          transport=transport) as http:
            todo = _fixed_items()
            while todo:
                progressed = False
                for k, (voice, text) in list(todo.items()):
                    if (d / f"{k}.wav").exists():
                        del todo[k]
                        progressed = True
                    elif token := _claim(d, k):
                        try:
                            if (d / f"{k}.wav").exists():  # finished by its claimant between our check and our claim
                                del todo[k]
                                progressed = True
                                continue
                            r = http.post("/audio/speech", json={"input": text, "speed": SPEED, **VOICE, "voice": voice})
                            r.raise_for_status()
                            if not r.content.startswith(b"RIFF"):
                                raise ValueError("the service did not answer with a WAV")
                            tmp = d / f"{k}.part"
                            tmp.write_bytes(r.content)
                            os.replace(tmp, d / f"{k}.wav")  # a job process never sees half a file
                        finally:
                            _release(d, k, token)
                        del todo[k]
                        written += 1
                        progressed = True
                if todo and not progressed:
                    time.sleep(1.0)  # the rest are with another worker
    except Exception as e:
        log.warning("fixed lines: warm-up stopped after %d of %d (%s); the rest are synthesised live",
                    written, len(fixed_keys()), type(e).__name__)
    return written


def warm_retrying(base_url: str, *, sleep=time.sleep, **kw) -> int:
    """`warm`, asked again with a growing wait while sentences are still missing, at most WARM_ATTEMPTS times. Runs in the
    worker's background thread, a daemon: it never blocks start, the health check or shutdown. Returns how many were
    written in all."""
    written = 0
    for attempt in range(WARM_ATTEMPTS):
        if attempt:
            sleep(WARM_BACKOFF[attempt - 1])
        written += warm(base_url, **kw) or 0
        d = directory()
        if d is None or all((d / f"{k}.wav").exists() for k in fixed_keys()):
            break
    return written


def choose_directory() -> None:
    """In the worker's main process: the directory FIXED_AUDIO_DIR names (a volume the agent replicas share, so each
    sentence is synthesised once), else a private one for this container. Job processes inherit it."""
    if DIR_SETTING not in os.environ:
        os.environ[DIR_SETTING] = tempfile.mkdtemp(prefix="synapse-fixed-audio-")  # mode 0700


def cached_tts(voice: str = VOICE["voice"], **kw):
    """The session's text-to-speech, in `voice`: the openai plugin's, replaying a fixed sentence's audio instead of asking the
    service again. Imported here, not at module level, as the plugin registers itself on import."""
    from livekit.agents import tts
    from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS
    from livekit.plugins import openai

    class Replay(tts.ChunkedStream):
        def __init__(self, *, body: bytes, **kw):
            super().__init__(**kw)
            self._body = body

        async def _run(self, output_emitter: tts.AudioEmitter) -> None:
            output_emitter.initialize(request_id="fixed-line", sample_rate=self._tts.sample_rate, num_channels=1,
                                      mime_type="audio/wav")
            output_emitter.push(self._body)
            output_emitter.flush()

    live_format = "pcm" if stream_settings()[0] else VOICE["response_format"]  # cache keys stay on the WAV format

    class CachedTTS(openai.TTS):
        def synthesize(self, text, *, conn_options=DEFAULT_API_CONNECT_OPTIONS):
            o = self._opts
            body = lookup(key(text, model=o.model, voice=o.voice, response_format=VOICE["response_format"],
                              sample_rate=self.sample_rate, speed=o.speed))
            if body is None:
                return super().synthesize(text, conn_options=conn_options)
            return Replay(body=body, tts=self, input_text=text, conn_options=conn_options)

    if kw.get("client") is None and kw.get("base_url"):  # https: a per-session mutual-TLS client; http: the plugin's own
        kw["client"] = openai_client(kw["base_url"], FRONT_DOOR)
    return CachedTTS(**{**VOICE, "voice": voice, "response_format": live_format}, sample_rate=SAMPLE_RATE, speed=SPEED, **kw)
