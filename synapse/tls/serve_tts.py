"""Run the speech server (mlx_audio, Kokoro on Metal) over mutual TLS. Started by `.venv-stt` from the repo root:

    .venv-stt/bin/python -m synapse.tls.serve_tts --folder .pki/live/stt-server

It reuses the Whisper server's certificate (names egress and host.containers.internal): the CA issues no new names.
mlx_audio.server has routes Synapse never calls (transcription, model loading and deletion, voices). The policy denies them.
"""
import argparse
from pathlib import Path

from synapse.tls.asgi import Listener, PolicyMiddleware, serve
from synapse.tls.policies import TTS_HOST


def build_app(inner):
    """The mlx_audio app behind the TTS_HOST route policy: only speech and the model list are reachable, by the listed identities."""
    return PolicyMiddleware(inner, TTS_HOST)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m synapse.tls.serve_tts")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8713)
    p.add_argument("--folder", type=Path, required=True)
    a = p.parse_args(argv)
    from mlx_audio.server import app  # imported late: only .venv-stt has it
    # complete=False: the table lists the routes Synapse uses, not every route mlx_audio defines
    serve(build_app(app), [Listener("tts", a.host, a.port, a.folder, True)], TTS_HOST, complete=False)


if __name__ == "__main__":
    main()
