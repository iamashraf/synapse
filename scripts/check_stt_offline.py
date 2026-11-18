"""Prove the speech server loads a local model folder with no network and no cache. Run by the speech venv's python:

    .venv-stt/bin/python scripts/check_stt_offline.py --model-dir <folder> --clip <wav>

Starts mlx_audio.server with the Hugging Face hub offline, an empty HF_HOME and a dead proxy. A transcription with the
folder as the model must succeed; one with a hub model name must fail without any download. Exit 0 pass, 1 fail, 2 setup.
"""
import argparse
import importlib.util
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

LIMIT = 240  # seconds for the whole run
DEAD_PROXY = "http://127.0.0.1:9"
NOT_A_MODEL = "mlx-community/not-a-real-model"
DOWNLOAD = re.compile(r"downloading[^\n]*100%|download complete|downloaded", re.I)


def parse_args(argv):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--model-dir", required=True, help="absolute path of the local model folder")
    p.add_argument("--clip", required=True, help="a short wav with speech")
    return p.parse_args(argv)


def downloaded(log: str) -> bool:
    return bool(DOWNLOAD.search(log))


def transcribe(port: int, clip: Path, model: str, timeout: float) -> tuple[int, str]:
    b = uuid.uuid4().hex
    fields = {"model": model, "response_format": "json"}
    body = b"".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items())
    body += (f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="clip.wav"\r\nContent-Type: audio/wav\r\n\r\n'.encode()
             + clip.read_bytes() + f"\r\n--{b}--\r\n".encode())
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/audio/transcriptions", body,
                                 {"Content-Type": f"multipart/form-data; boundary={b}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")


def wait_listening(port: int, proc: subprocess.Popen, deadline: float) -> bool:
    while time.monotonic() < deadline and proc.poll() is None:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return True
        except OSError:
            time.sleep(0.5)
    return False


def main(argv) -> int:
    args = parse_args(argv)
    model_dir, clip = Path(args.model_dir), Path(args.clip)
    if not model_dir.is_absolute() or not model_dir.is_dir():
        print(f"setup: the model folder must be an existing absolute path: {args.model_dir}")
        return 2
    if not clip.is_file():
        print(f"setup: the clip does not exist: {args.clip}")
        return 2
    if importlib.util.find_spec("mlx_audio") is None:
        print("setup: mlx_audio is not installed in this python; run this with the speech venv's python")
        return 2
    start = time.monotonic()
    deadline = start + LIMIT
    with tempfile.TemporaryDirectory() as tmp:
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        env = {**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HOME": str(Path(tmp) / "hf"),
               "HTTP_PROXY": DEAD_PROXY, "HTTPS_PROXY": DEAD_PROXY, "ALL_PROXY": DEAD_PROXY,
               "http_proxy": DEAD_PROXY, "https_proxy": DEAD_PROXY, "all_proxy": DEAD_PROXY, "NO_PROXY": ""}
        (Path(tmp) / "hf").mkdir()
        logs = Path(tmp) / "logs"; logs.mkdir()
        out = open(Path(tmp) / "server.out", "wb")
        proc = subprocess.Popen([sys.executable, "-m", "mlx_audio.server", "--host", "127.0.0.1", "--port", str(port),
                                 "--log-dir", str(logs)], env=env, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            if not wait_listening(port, proc, deadline):
                print("FAIL: the server did not start")
                return 1
            status, text = transcribe(port, clip, str(model_dir), max(1, deadline - time.monotonic()))
            ok = status == 200 and bool(json.loads(text).get("text", "").strip())
            print(f"{'PASS' if ok else 'FAIL'}: local folder transcribed offline (HTTP {status})")
            status2, _ = transcribe(port, clip, NOT_A_MODEL, max(1, deadline - time.monotonic()))
            print(f"{'PASS' if status2 != 200 else 'FAIL'}: a hub model name is refused (HTTP {status2})")
            log = "".join(p.read_text(errors="replace") for p in logs.rglob("*") if p.is_file())
            log += Path(tmp, "server.out").read_text(errors="replace")
            clean = not downloaded(log)
            print(f"{'PASS' if clean else 'FAIL'}: the server log shows no download")
            return 0 if ok and status2 != 200 and clean else 1
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
            out.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
