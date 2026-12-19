"""Constant lines (`lines.fixed_lines()`), synthesised once and replayed.

The cache sits inside the text-to-speech object, under the library's sentence splitting. A sentence is replayed only
when its exact text and the voice settings match a fixed sentence; any other text is synthesised live.

`warm` runs in the worker's main process and writes each sentence's audio to a directory; job processes load from it
on first use. With no directory, or the service down, every line is synthesised live."""
import functools
import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import time
import uuid
from pathlib import Path

import httpx

from synapse.providers.config import load_config
from synapse.tls.client import ClientTls, RotatingTransport
from synapse.tls.clients import _check, openai_client
from synapse.workers import lines

log = logging.getLogger(__name__)

VOICES = ("af_heart", "am_liam")  # the defaults of the providers file's [speech] section
VOICE = {"model": "kokoro", "voice": VOICES[0], "response_format": "wav"}
VOICE_SETTING = "SPEECH_VOICE"  # one of the configured voices forces that voice for every call; unset or empty: per call
SAMPLE_RATE, SPEED = 24000, 1.0
DIR_SETTING = "FIXED_AUDIO_DIR"
REVISION_SETTING = "TTS_MODEL_REV"  # bump when the Kokoro model, voices file or speed changes: the cache is per revision
WARM_TIMEOUT = 60.0
CLAIM_TTL = 90.0  # a claim older than this belongs to a dead worker
WARM_HEADERS = {"X-Synapse-Priority": "warm"}
WARM_ATTEMPTS = 6
WARM_BACKOFF = (2.0, 5.0, 10.0, 20.0, 30.0)

_memory: dict[str, bytes] = {}  # key -> the service's WAV answer; only ever holds keys of fixed sentences and of _pinned
_pinned: dict[str, tuple[str, str]] = {}  # key -> (voice, sentence): the transfer lines of this process's pinned teams (keep_transfer_lines)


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


FIRST_CHUNK_DEFAULT = 40


def first_chunk_chars() -> int:
    """SPEECH_FIRST_CHUNK_CHARS: a reply's first chunk to the voice is cut near this many characters (unset or empty:
    FIRST_CHUNK_DEFAULT; 0: off)."""
    raw = os.environ.get("SPEECH_FIRST_CHUNK_CHARS", "")
    if not raw:
        return FIRST_CHUNK_DEFAULT
    if not raw.isdecimal() or not (0 == int(raw) or 20 <= int(raw) <= 200):
        raise ValueError(f"SPEECH_FIRST_CHUNK_CHARS must be 0, or an integer from 20 to 200, not {raw!r}")
    return int(raw)


_CLAUSE = re.compile(r"[,;:]\s|\s[-\u2013\u2014]+\s")
_PLAIN_WORD = re.compile(r"[A-Za-z']+")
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


def clause_cut(text: str, least: int, most: int | None = None) -> int | None:
    """The end of the earliest clause boundary that leaves a head of `least` to `most` characters (no upper limit when None) and may be cut, or None."""
    lead = len(text) - len(text.lstrip())
    for m in _CLAUSE.finditer(text, lead + least, len(text) if most is None else lead + most + 1):
        k = m.start() + (1 if text[m.start()] in ",;:" else 0)
        if _may_cut(text[lead:k], text[k:]):
            return k
    return None


def first_cut(text: str, n: int) -> int | None:
    """Where to cut the first sentence of `text` so the voice starts on a short head, or None to leave it whole.
    The earliest clause boundary between n/2 and n characters wins (a later comma would make the voice wait for a long
    head); with none, the first word boundary at or after n,
    and when that one sits beside a figure, the nearest earlier one (down to n/2) that may be cut.
    The head is at least n/2 characters, so a short sentence is never touched."""
    lead = len(text) - len(text.lstrip())
    if k := clause_cut(text, n // 2, n):
        return k
    if m := re.search(r"\s+", text[lead + n:]):
        k = lead + n + m.start()
        if _may_cut(text[lead:k], text[k:]):
            return k
        for m in reversed(list(re.finditer(r"\s+", text[lead + n // 2:lead + n]))):  # the first one is refused: look back
            k = lead + n // 2 + m.start()
            if _may_cut(text[lead:k], text[k:]):
                return k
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
        """Sentences as the library splits them, except that the first one of each reply is cut once, early (`first_cut`).
        `tokenize` is unchanged; a first sentence that is, or may grow into, a fixed sentence is kept whole."""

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
                    f.startswith(whole) for f in (*fixed_keys().values(), *(s for _, s in _pinned.values()))) else first_cut(text[:end], self._first)
                if k is None or (ended and len(text[k:end].strip()) < c.min_sentence_len):
                    done = done or ended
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


@functools.cache
def _speech_for(profile: str | None, file: str | None):
    return load_config().speech


def speech():
    """The providers file's [speech] section. Read once per file in use: a change needs a worker restart, as every other setting."""
    return _speech_for(os.environ.get("SYNAPSE_MODEL_PROFILE"), os.environ.get("SYNAPSE_PROVIDERS_FILE"))


def voices() -> tuple[str, ...]:
    """The voices calls are spoken in: SPEECH_VOICE alone when set, else the providers file's speech voices. A bad value stops the worker at start."""
    configured = tuple(speech().voices)
    forced = os.environ.get(VOICE_SETTING, "")
    if forced and forced not in configured:
        raise ValueError(f"{VOICE_SETTING} must be empty or one of {', '.join(configured)}")
    return (forced,) if forced else configured


def call_voice(call_id: str) -> str:
    """The call's voice, from its id alone, so a replacement worker (after a crash, a redeploy or a person's hand-back)
    picks the same one. sha256, not hash(): Python salts hash() per process. No id (a test, a tool): the first voice."""
    vs = voices()
    return vs[hashlib.sha256(call_id.encode()).digest()[0] % len(vs)] if call_id else vs[0]


def key(text: str, *, model: str, voice: str, response_format: str, sample_rate: int, speed: float) -> str:
    return hashlib.sha256(json.dumps([text, model, voice, response_format, sample_rate, speed]).encode()).hexdigest()


def model() -> str:
    """The speech model name asked for: TTS_MODEL (the MLX server's repo id under STACK_TTS_MLX=1), else the providers file's speech model."""
    return os.environ.get("TTS_MODEL") or speech().model


def _fixed_key(text: str, voice: str = VOICE["voice"]) -> str:
    return key(text, **{**VOICE, "model": model(), "voice": voice}, sample_rate=SAMPLE_RATE, speed=SPEED)


def _fixed_items() -> dict[str, tuple[str, str]]:
    """key -> (voice, sentence): every fixed sentence in every voice in use."""
    found = sentences()
    return {_fixed_key(s, v): (v, s) for v in voices() for s in found}


@functools.cache
def fixed_keys() -> dict[str, str]:
    """key -> sentence, for every fixed sentence under the session's settings, in each voice in use. The cache never holds more."""
    return {k: s for k, (_, s) in _fixed_items().items()}


def directory() -> Path | None:
    d = os.environ.get(DIR_SETTING)
    if not d:
        return None
    rev = os.environ.get(REVISION_SETTING, "")
    return Path(d) / hashlib.sha256(rev.encode()).hexdigest()[:16] if rev else Path(d)


def lookup(k: str) -> bytes | None:
    """The cached audio for a key: from memory, else from the warm-up directory on first use. Keys that are not fixed
    sentences are never stored, so the cache is bounded by the fixed set."""
    if (body := _memory.get(k)) is not None:
        return body
    d = directory()
    if d is None or (k not in fixed_keys() and k not in _pinned):
        return None
    try:
        body = (d / f"{k}.wav").read_bytes()
    except OSError:
        return None
    if not body.startswith(b"RIFF"):  # never play a file the service did not write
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


def warm(base_url: str, api_key: str = "local", *, transport=None, items: dict[str, tuple[str, str]] | None = None) -> int:
    """Synthesise every fixed sentence not yet on disk and write it to the warm-up directory. Workers sharing the
    directory split the work: a sentence another worker is synthesising is waited for, not asked again. Returns how many
    this worker wrote. The first failure is logged once (its type only) and ends the run: the worker still starts and the lines
    are synthesised live. `items` (key -> (voice, sentence)) replaces the fixed set: a call's pinned transfer lines."""
    d = directory()
    if d is None:
        return 0
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    written = 0
    sni = os.environ.get("TTS_SERVER_NAME")  # the certificate's name when the URL names a relay, as the live client (cached_tts)
    secure = _check(base_url)  # outside the try: a refused hop must stop startup, not be logged and skipped
    try:
        if transport is None and secure:
            transport = RotatingTransport(ClientTls.from_env())
        with httpx.Client(base_url=base_url, headers={"Authorization": f"Bearer {api_key}", **WARM_HEADERS}, timeout=WARM_TIMEOUT,
                          transport=transport) as http:
            todo = _fixed_items() if items is None else dict(items)
            total = len(todo)
            while todo:
                progressed = False
                for k, (voice, text) in list(todo.items()):
                    if (d / f"{k}.wav").exists():
                        del todo[k]
                        progressed = True
                    elif token := _claim(d, k):
                        try:
                            if (d / f"{k}.wav").exists():
                                del todo[k]
                                progressed = True
                                continue
                            r = http.post("/audio/speech", json={"input": text, "speed": SPEED, **VOICE, "model": model(), "voice": voice},
                                          extensions={"sni_hostname": sni} if sni else None)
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
                    time.sleep(1.0)
    except Exception as e:
        log.warning("fixed lines: warm-up stopped after %d of %d (%s); the rest are synthesised live",
                    written, total if items is not None else len(fixed_keys()), type(e).__name__)
    return written


def keep_transfer_lines(voice: str, base_url: str, *, transport=None) -> threading.Thread | None:
    """At a call's start, in its job process: the transfer line of each team the call is pinned to (`lines.transfer_line`,
    the definition's data, so it is not in the fixed set) is replayed from the warm-up directory like a fixed sentence. One
    not on disk yet is synthesised now, off the loop, in the call's voice; a hand-off before it lands synthesises live.
    The new agent's answer waits for this line, so its synthesis (0.2 s at the median, 1 s at p90 under 10 calls) was the
    caller's wait. Returns the thread that synthesises, or None when nothing is missing."""
    from synapse.workers import pinned
    tokenizer = sentence_tokenizer()
    found = {_fixed_key(s.strip(), voice): (voice, s.strip()) for name in pinned.names()
             for s in tokenizer.tokenize(lines.transfer_line(name)) if s.strip()}
    _pinned.update({k: v for k, v in found.items() if k not in fixed_keys()})
    d = directory()
    missing = {k: v for k, v in found.items() if k in _pinned and not (d is not None and (d / f"{k}.wav").exists())}
    if d is None or not missing or not base_url:
        return None
    t = threading.Thread(target=warm, args=(base_url,), kwargs={"transport": transport, "items": missing}, daemon=True,
                         name="transfer-line-warm")
    t.start()
    return t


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
        os.environ[DIR_SETTING] = tempfile.mkdtemp(prefix="synapse-fixed-audio-")


def cached_tts(voice: str = VOICE["voice"], speed: float = SPEED, **kw):
    """The session's text-to-speech, in `voice`: the openai plugin's, replaying a fixed sentence's audio instead of asking the
    service again."""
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

    if kw.get("client") is None and kw.get("base_url"):
        kw["client"] = openai_client(kw["base_url"], os.environ.get("TTS_SERVER_NAME") or None)
    return CachedTTS(**{**VOICE, "model": model(), "voice": voice, "response_format": live_format}, sample_rate=SAMPLE_RATE, speed=speed, **kw)
