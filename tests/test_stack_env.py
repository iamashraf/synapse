"""stack.sh ensure_env: adds only the missing Langfuse keys, keeps old lines and mode 600, never prints a value, stops on an empty one."""
import os
import stat
import subprocess
from pathlib import Path

STACK = Path(__file__).resolve().parents[1] / "scripts" / "stack.sh"


def run(tmp_path):
    # the functions only, taken from stack.sh between LF_KEYS and langfuse_port_ok (sourcing the whole script would run a command)
    text = STACK.read_text()
    keys = next(line for line in text.splitlines() if line.startswith("LF_KEYS="))
    body = text[text.index("make_env() {"):text.index("# Langfuse's page answers")]
    script = f'ENV_FILE="{tmp_path}/.env"\n{keys}\n{body}\nensure_env\n'
    return subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=30)


def test_a_piece_1_env_gains_every_langfuse_key_and_keeps_its_lines(tmp_path):
    env = tmp_path / ".env"
    env.write_text("LIVEKIT_API_KEY=APIabc\nLIVEKIT_API_SECRET=" + "s" * 64 + "\n")
    env.chmod(0o644)
    r = run(tmp_path)
    assert r.returncode == 0, r.stderr
    lines = env.read_text().splitlines()
    assert lines[:2] == ["LIVEKIT_API_KEY=APIabc", "LIVEKIT_API_SECRET=" + "s" * 64]
    got = dict(line.split("=", 1) for line in lines)
    assert len([k for k in got if k.startswith("LANGFUSE_")]) == 11
    assert got["LANGFUSE_PUBLIC_KEY"].startswith("pk-lf-") and len(got["LANGFUSE_PUBLIC_KEY"]) == 6 + 32
    assert got["LANGFUSE_SECRET_KEY"].startswith("sk-lf-") and len(got["LANGFUSE_ENCRYPTION_KEY"]) == 64
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    assert not [v for v in got.values() if v and v in r.stdout + r.stderr]  # names only, never a value
    before = env.read_text()
    assert run(tmp_path).returncode == 0 and env.read_text() == before  # a second run adds nothing


def test_an_empty_value_stops_and_names_the_variable_only(tmp_path):
    assert run(tmp_path).returncode == 0  # creates .env with every key
    env = tmp_path / ".env"
    env.write_text(env.read_text().replace(next(line for line in env.read_text().splitlines() if line.startswith("LANGFUSE_REDIS_AUTH=")), "LANGFUSE_REDIS_AUTH="))
    r = run(tmp_path)
    assert r.returncode != 0 and "LANGFUSE_REDIS_AUTH is missing or empty" in r.stderr


# --- Task 7a item 5: Whisper is warmed after it reports healthy

def warm_script(tmp_path, base: str) -> str:
    text = STACK.read_text()
    body = text[text.index("STT_BASE="):text.index("warm_stt() {")]
    fn = text[text.index("warm_stt() {"):text.index("\n}\n", text.index("warm_stt() {")) + 3]
    root = STACK.parents[1]
    return f'ROOT="{root}"\nOUT="{tmp_path}"\nSTT_BASE="{base}"\n{body.split(chr(10), 1)[1]}\n{fn}\nwarm_stt\n'


def test_the_warm_up_posts_one_wav_to_the_transcription_route_with_the_workers_model(tmp_path):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    seen = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.path, self.rfile.read(int(self.headers["Content-Length"])), self.headers["Content-Type"]))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "13")
            self.end_headers()
            self.wfile.write(b'{"text": ""}  ')

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        r = subprocess.run(["sh", "-c", warm_script(tmp_path, f"http://127.0.0.1:{srv.server_port}/v1")], capture_output=True, text=True, timeout=30)
    finally:
        srv.shutdown()
    assert r.returncode == 0 and "warmed Whisper" in r.stdout, r.stderr
    (path, body, ctype), = seen
    agent_src = (STACK.parents[1] / "synapse" / "workers" / "agent.py").read_text()
    assert path == "/v1/audio/transcriptions" and ctype.startswith("multipart/form-data")
    assert b"RIFF" in body and b'name="model"' in body and b"mlx-community/whisper-large-v3-turbo-asr-fp16" in body
    assert 'model="mlx-community/whisper-large-v3-turbo-asr-fp16"' in agent_src  # the same model the worker asks for
    assert not (tmp_path / "warm-stt.wav").exists()  # the clip is removed


def test_a_failed_warm_up_is_reported_and_does_not_fail_the_start(tmp_path):
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # nothing listens here
    r = subprocess.run(["sh", "-c", warm_script(tmp_path, f"http://127.0.0.1:{port}/v1")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "could not warm Whisper" in r.stderr and "warmed Whisper" not in r.stdout


def test_up_warms_whisper_after_it_is_healthy_and_before_compose_starts():
    up = STACK.read_text()
    up = up[up.index("\nup() {"):up.index("\nready() {")]
    assert up.index("until stt_healthy") < up.index("\n  warm_stt\n") < up.index("compose up -d --wait")
