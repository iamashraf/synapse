"""Run the speech server (mlx_audio, Kokoro on Metal) over mutual TLS. Started by `.venv-stt` from the repo root:

    .venv-stt/bin/python -m synapse.tls.serve_tts --folder .pki/live/stt-server

It reuses the Whisper server's certificate (names egress and host.containers.internal): the CA issues no new names.
mlx_audio.server has routes Synapse never calls (transcription, model loading and deletion, voices). The policy denies them.
Its speech output is corrected here: see `speak_zeros` and `trim_silence`.
"""
import argparse
import re
from pathlib import Path

import numpy as np

from synapse.tls.asgi import Listener, PolicyMiddleware, serve
from synapse.tls.policies import TTS_HOST


def build_app(inner):
    """The mlx_audio app behind the TTS_HOST route policy: only speech and the model list are reachable, by the listed identities."""
    return PolicyMiddleware(inner, TTS_HOST)


# Not part of a decimal, time, amount, slash date or word ("$0.50", "09:00", "05th").
_LEADING_ZERO = re.compile(r"(?<![\w.,:/$£€])0\d+(?!\w|[.,:/]\d)")


def speak_zeros(text: str) -> str:
    """Space out a digit string with a leading zero: misaki reads "010" as the number ten."""
    # the space after a hyphen keeps "ID-0042" from being read as the one word "id"
    return _LEADING_ZERO.sub(lambda m: (" " if m.string[:m.start()].endswith("-") else "") + " ".join(m[0]), text)


def trim_silence(audio, sample_rate: int):
    """Cut the silence Kokoro puts around a synthesis, which the client's sentence chunks would otherwise add up mid-sentence."""
    a = np.asarray(audio)
    loud = np.flatnonzero(np.abs(a) > 0.01 * np.abs(a).max(initial=0))
    if not loud.size:
        return a
    # the margins keep soft onsets and decays; together they are the pause between two chunks
    return a[max(loud[0] - int(0.05 * sample_rate), 0):loud[-1] + 1 + int(0.2 * sample_rate)]


def patch_speech(adapter: type) -> None:
    """Apply both corrections to mlx_audio's TTS adapter. A streamed request keeps its audio: its chunks are cut mid-speech."""
    run, emit = adapter.run_serial, adapter._emit_audio

    def run_serial(self, request):
        request.payload.request.input = speak_zeros(request.payload.request.input)
        run(self, request)

    def _emit_audio(self, request, speech_request, audio, sample_rate):
        emit(self, request, speech_request, audio if speech_request.stream else trim_silence(audio, sample_rate), sample_rate)

    adapter.run_serial, adapter._emit_audio = run_serial, _emit_audio


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m synapse.tls.serve_tts")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8713)
    p.add_argument("--folder", type=Path, required=True)
    a = p.parse_args(argv)
    from mlx_audio.server import app  # imported late: only .venv-stt has it
    from mlx_audio.server import TTSExecutionAdapter
    patch_speech(TTSExecutionAdapter)
    # complete=False: the table lists the routes Synapse uses, not every route mlx_audio defines
    serve(build_app(app), [Listener("tts", a.host, a.port, a.folder, True)], TTS_HOST, complete=False)


if __name__ == "__main__":
    main()
