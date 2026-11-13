"""Run the Whisper server (mlx_audio) over mutual TLS. Started by `.venv-stt` from the repo root:

    .venv-stt/bin/python -m synapse.tls.serve_stt --folder .pki/live/stt-server

mlx_audio.server has routes Synapse never calls (model loading and deletion, speech synthesis). The policy denies them.
"""
import argparse
from pathlib import Path

from synapse.tls.asgi import Listener, PolicyMiddleware, serve
from synapse.tls.policies import STT


def build_app(inner):
    """The mlx_audio app behind the STT route policy: only the routes in the table are reachable, and only by the listed identities."""
    return PolicyMiddleware(inner, STT)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m synapse.tls.serve_stt")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8711)
    p.add_argument("--folder", type=Path, required=True)
    a = p.parse_args(argv)
    from mlx_audio.server import app  # imported late: only .venv-stt has it
    # complete=False: the table lists the routes Synapse uses, not every route mlx_audio defines
    serve(build_app(app), [Listener("stt", a.host, a.port, a.folder, True)], STT, complete=False)


if __name__ == "__main__":
    main()
