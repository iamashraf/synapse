"""stack.sh ensure_env: adds only the missing Langfuse keys, keeps old lines and mode 600, never prints a value, stops on an empty one."""
import os
import re
import stat
import subprocess
from pathlib import Path

STACK = Path(__file__).resolve().parents[1] / "scripts" / "stack.sh"


def stub_podman(tmp_path, volumes: str) -> str:
    # a fake podman on PATH: `volume ls` prints the given names; ensure_env asks nothing else
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    (d / "podman").write_text(f"#!/bin/sh\nprintf '%s' '{volumes}'\n")
    (d / "podman").chmod(0o755)
    return f"{d}:{os.environ['PATH']}"


def run(tmp_path, volumes=""):
    # the functions only, taken from stack.sh between LF_KEYS and langfuse_port_ok (sourcing the whole script would run a command)
    text = STACK.read_text()
    keys = next(line for line in text.splitlines() if line.startswith("LF_KEYS="))
    body = text[text.index("make_env() {"):text.index("# Langfuse's page answers")]
    script = f'ENV_FILE="{tmp_path}/.env"\n{keys}\n{body}\nensure_env\n'
    return subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=30, env={**os.environ, "PATH": stub_podman(tmp_path, volumes)})


def test_a_piece_1_env_gains_every_langfuse_key_and_keeps_its_lines(tmp_path):
    env = tmp_path / ".env"
    env.write_text("LIVEKIT_API_KEY=APIabc\nLIVEKIT_API_SECRET=" + "s" * 64 + "\n")
    env.chmod(0o644)
    r = run(tmp_path)
    assert r.returncode == 0, r.stderr
    lines = env.read_text().splitlines()
    assert lines[:2] == ["LIVEKIT_API_KEY=APIabc", "LIVEKIT_API_SECRET=" + "s" * 64]
    got = dict(line.split("=", 1) for line in lines)
    assert len([k for k in got if k.startswith("LANGFUSE_")]) == 12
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


VOLS = "synapse_langfuse_postgres_data\\nsynapse_langfuse_minio_data\\n"


def full_env(tmp_path, drop):
    assert run(tmp_path).returncode == 0
    env = tmp_path / ".env"
    env.write_text("".join(line + "\n" for line in env.read_text().splitlines() if not line.startswith(drop)))
    return env


def test_a_missing_salt_is_not_regenerated_when_langfuse_volumes_exist(tmp_path):
    env = full_env(tmp_path, "LANGFUSE_SALT=")
    before = env.read_text()
    r = run(tmp_path, VOLS)
    assert r.returncode != 0 and "LANGFUSE_SALT" in r.stderr and "unreadable" in r.stderr and "original value" in r.stderr
    assert env.read_text() == before  # nothing written
    assert run(tmp_path).returncode == 0 and "LANGFUSE_SALT=" in env.read_text()  # no volumes: generated


def test_an_empty_encryption_key_with_volumes_is_refused_not_told_to_delete(tmp_path):
    env = full_env(tmp_path, "LANGFUSE_ENCRYPTION_KEY=")
    env.write_text(env.read_text() + "LANGFUSE_ENCRYPTION_KEY=\n")
    r = run(tmp_path, VOLS)
    assert r.returncode != 0 and "delete the line" not in r.stderr and "unreadable" in r.stderr
    assert "delete the line" in run(tmp_path).stderr  # no volumes: the old advice is right


def test_the_redis_and_session_values_are_still_generated_with_volumes(tmp_path):
    env = full_env(tmp_path, "LANGFUSE_REDIS_AUTH=")
    r = run(tmp_path, VOLS)
    assert r.returncode == 0 and "LANGFUSE_REDIS_AUTH=" in env.read_text()


def test_an_existing_env_with_volumes_and_no_viewer_key_gets_one_appended_and_nothing_else_changes(tmp_path):
    env = full_env(tmp_path, "LANGFUSE_VIEWER_PASSWORD=")  # mutant: VIEWER not regenerable -> refused; or .env overwritten
    before = env.read_text()
    r = run(tmp_path, VOLS)
    assert r.returncode == 0, r.stderr
    after = env.read_text()
    assert after.startswith(before) and after[len(before):].startswith("LANGFUSE_VIEWER_PASSWORD=") and len(after[len(before):].strip()) > 30
    assert "LANGFUSE_VIEWER_PASSWORD=" not in r.stdout.replace("LANGFUSE_VIEWER_PASSWORD", "", 1)


def test_a_missing_livekit_key_is_told_to_be_set_by_hand(tmp_path):
    (tmp_path / ".env").write_text("LIVEKIT_API_KEY=APIabc\n")
    r = run(tmp_path)
    assert r.returncode != 0 and "LIVEKIT_API_SECRET" in r.stderr and "by hand" in r.stderr and "delete the line" not in r.stderr


def test_the_mode_is_tightened_before_a_secret_is_appended():
    body = STACK.read_text()
    body = body[body.index("ensure_env() {"):body.index("placeholders_for_missing() {")]
    assert body.index('chmod 600 "$ENV_FILE"') < body.index("printf '%s' \"$new\"")


# --- Task 4 fix round, item 4: down, reset and logs parse the compose file on a .env from before the Langfuse keys

def compose_parse(tmp_path, with_placeholders):
    text = STACK.read_text()
    fn = lambda name: text[text.index(name + "() {"):text.index("\n}\n", text.index(name + "() {")) + 3]
    keys = next(line for line in text.splitlines() if line.startswith("LF_KEYS="))
    script = f'ROOT="{STACK.parents[1]}"\nENV_FILE="{tmp_path}/.env"\n{keys}\n{fn("compose")}\n{fn("placeholders_for_missing")}\n'
    script += "placeholders_for_missing\n" if with_placeholders else ""
    return subprocess.run(["sh", "-c", script + "compose config -q"], capture_output=True, text=True, timeout=60, cwd=tmp_path)


def test_compose_parses_on_a_piece_1_env_only_with_the_placeholders(tmp_path):
    import shutil
    import pytest
    if not shutil.which("podman"):
        pytest.skip("no podman")
    env = tmp_path / ".env"
    env.write_text("LIVEKIT_API_KEY=APIabc\nLIVEKIT_API_SECRET=" + "s" * 64 + "\n")
    before = env.read_text()
    assert compose_parse(tmp_path, False).returncode != 0  # the ${VAR:?} guard fires without them
    r = compose_parse(tmp_path, True)
    assert r.returncode == 0, r.stderr
    assert env.read_text() == before  # nothing generated or written


def test_down_reset_and_logs_use_the_placeholders_and_up_does_not():
    disp = STACK.read_text().split('case "$cmd" in')[1]
    for c in ("down", "reset", "logs"):
        assert re.search(rf"{c}\) (confirm_destroy {c}; )?placeholders_for_missing;", disp)
    assert 'up) up "$@" ;;' in disp  # up passes its flag on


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
    from synapse.workers.agent import STT_MODEL_DEFAULT
    assert path == "/v1/audio/transcriptions" and ctype.startswith("multipart/form-data")
    assert b"RIFF" in body and b'name="model"' in body and STT_MODEL_DEFAULT.encode() in body  # the warm-up asks for the worker's default model
    assert f'STT_MODEL="${{STT_MODEL:-{STT_MODEL_DEFAULT}}}"' in STACK.read_text()  # and that is stack.sh's own default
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
    assert up.index("until stt_healthy") < up.index("\n  warm_stt\n") < up.index("compose up -d $up_flags --wait")


def run_token(tmp_path):
    text = STACK.read_text()
    body = text[text.index("ensure_test_token() {"):text.index("# down, reset and logs only read")]
    return subprocess.run(["sh", "-c", f'ENV_FILE="{tmp_path}/.env"\n{body}\nensure_test_token\n'], capture_output=True, text=True, timeout=30)


def test_up_test_generates_the_reset_token_once_and_never_prints_it(tmp_path):
    env = tmp_path / ".env"
    env.write_text("LIVEKIT_API_KEY=APIabc")  # no trailing newline
    env.chmod(0o644)
    r = run_token(tmp_path)
    assert r.returncode == 0, r.stderr
    lines = env.read_text().splitlines()
    assert lines[0] == "LIVEKIT_API_KEY=APIabc" and lines[1].startswith("TEST_RESET_TOKEN=") and len(lines[1]) == len("TEST_RESET_TOKEN=") + 48
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    assert lines[1].split("=", 1)[1] not in r.stdout + r.stderr
    before = env.read_text()
    assert run_token(tmp_path).returncode == 0 and env.read_text() == before  # present: left alone
    env.write_text("TEST_RESET_TOKEN=\n")
    r = run_token(tmp_path)
    assert r.returncode != 0 and "TEST_RESET_TOKEN is empty" in r.stderr


def test_the_posture_flag_comes_from_the_command_line_not_from_env():
    text = STACK.read_text()
    assert 'export SYNAPSE_TEST_POSTURE=1 ;;' in text and 'export SYNAPSE_TEST_POSTURE= TEST_RESET_TOKEN= ;;' in text  # plain up sets it empty over any .env value
    assert "SYNAPSE_TEST_POSTURE" not in text[text.index("make_env() {"):text.index("ensure_test_token() {")]


def test_ensure_audit_key_makes_one_owner_only_key_once_and_prints_no_bytes(tmp_path):
    from synapse.audit.keys import KeyRing
    text = STACK.read_text()
    body = text[text.index("ensure_audit_key() {"):text.index("# down, reset and logs only")]
    script = f'ROOT="{STACK.parents[1]}"\nAUDIT_KEYS="{tmp_path}/.secrets/audit/callstate"\n{body}\nensure_audit_key\n'
    run_ = lambda: subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=30, env={**os.environ, "PATH": f"{STACK.parents[1]}/.venv/bin:{os.environ['PATH']}"})
    r = run_()
    d = tmp_path / ".secrets" / "audit" / "callstate"
    assert r.returncode == 0, r.stderr
    k = d / "k0001.key"
    first = k.read_bytes()
    assert stat.S_IMODE(d.stat().st_mode) == 0o700 and stat.S_IMODE(k.stat().st_mode) == 0o600
    assert KeyRing(d).kids() == ["k0001"]
    assert first.hex() not in r.stdout + r.stderr
    assert run_().returncode == 0 and k.read_bytes() == first and [p.name for p in d.iterdir()] == ["k0001.key"]


def test_a_plain_up_empties_the_reset_token_so_the_product_posture_holds_no_test_secret():
    text = STACK.read_text()
    case = text[text.index('case "${1:-}" in'):text.index("report >/dev/null; then")]
    # `up --test` keeps the token from .env; a plain `up` exports it empty over the .env value, so compose passes an empty string
    assert 'export SYNAPSE_TEST_POSTURE=1 ;;' in case
    assert '"") export SYNAPSE_TEST_POSTURE= TEST_RESET_TOKEN= ;;' in case
