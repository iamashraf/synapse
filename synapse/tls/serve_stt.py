"""Run the Whisper server (mlx_audio) over mutual TLS. Started by `.venv-stt` from the repo root:

    .venv-stt/bin/python -m synapse.tls.serve_stt --folder .pki/live/stt-server

mlx_audio.server has routes Synapse never calls (model loading and deletion, speech synthesis). The policy denies them.
"""
import argparse
import functools
import inspect
import os
from pathlib import Path

from synapse.tls.asgi import Listener, PolicyMiddleware, serve
from synapse.tls.policies import STT


def build_app(inner):
    """The mlx_audio app behind the STT route policy: only the routes in the table are reachable, and only by the listed identities."""
    return PolicyMiddleware(inner, STT)


def map_prompt_to_initial_prompt(model_cls) -> None:
    """STT_PROMPT_SHIM=1. mlx_audio's route reads the form field "prompt" but passes the model only the arguments its generate() names,
    and Whisper names initial_prompt, so the prompt is dropped. This wraps generate() to accept "prompt" and hand it on as initial_prompt.
    It works on the class in this process: nothing in .venv-stt changes, and a middleware cannot do it (the route filters after the form)."""
    original = model_cls.generate
    sig = inspect.signature(original)
    if "prompt" in sig.parameters:
        return

    @functools.wraps(original)
    def generate(self, *args, prompt=None, **kwargs):
        if prompt and kwargs.get("initial_prompt") is None:
            kwargs["initial_prompt"] = prompt
        return original(self, *args, **kwargs)

    params = [p for p in sig.parameters.values() if p.kind is not p.VAR_KEYWORD]
    tail = [p for p in sig.parameters.values() if p.kind is p.VAR_KEYWORD]
    generate.__signature__ = sig.replace(parameters=[*params, inspect.Parameter("prompt", inspect.Parameter.KEYWORD_ONLY, default=None), *tail])
    model_cls.generate = generate


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m synapse.tls.serve_stt")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8711)
    p.add_argument("--folder", type=Path, required=True)
    a = p.parse_args(argv)
    from mlx_audio.server import app
    if os.environ.get("STT_PROMPT_SHIM") == "1":
        from mlx_audio.stt.models.whisper.whisper import Model
        map_prompt_to_initial_prompt(Model)
    serve(build_app(app), [Listener("stt", a.host, a.port, a.folder, True)], STT, complete=False)


if __name__ == "__main__":
    main()
