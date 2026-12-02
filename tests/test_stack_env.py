"""stack.sh ensure_env: adds only the missing Langfuse keys, keeps old lines and mode 600, never prints a value, stops on an empty one."""
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

STACK = Path(__file__).resolve().parents[1] / "scripts" / "stack.sh"


def repo_root(tmp_path):
    """The repo's files plus a .venv link: a git worktree has no .venv of its own, and the script runs $ROOT/.venv/bin/python."""
    root = tmp_path / "repo_root"
    root.mkdir()
    for e in STACK.parents[1].iterdir():
        if e.name != ".venv":
            (root / e.name).symlink_to(e)
    (root / ".venv").symlink_to(sys.prefix)
    return root


def stub_podman(tmp_path, volumes: str) -> str:
    # a fake podman on PATH: `volume ls` prints the given names; ensure_env asks nothing else
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    (d / "podman").write_text(f"#!/bin/sh\nprintf '%s' '{volumes}'\n")
    (d / "podman").chmod(0o755)
    return f"{d}:{os.environ['PATH']}"


def run(tmp_path, volumes="", fn="ensure_env"):
    # the functions only, taken from stack.sh between make_env and langfuse_port_ok (sourcing the whole script would run a command)
    text = STACK.read_text()
    keys = "\n".join(line for line in text.splitlines() if line.startswith(("LF_KEYS=", "SECRET_FILES=")))
    body = text[text.index("make_env() {"):text.index("# Langfuse's page answers")]
    script = f'ENV_FILE="{tmp_path}/.env"\nSECRETS_DIR="{tmp_path}/.secrets"\n{keys}\n{body}\n{fn}\n'
    return subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=30, env={**os.environ, "PATH": stub_podman(tmp_path, volumes)})


def sec(tmp_path, rel):
    return tmp_path / ".secrets" / rel


def test_a_piece_1_env_gains_the_langfuse_ids_and_every_secret_file_and_keeps_its_lines(tmp_path):
    env = tmp_path / ".env"
    env.write_text("LIVEKIT_API_KEY=APIabc\nLIVEKIT_API_SECRET=" + "s" * 64 + "\n")
    env.chmod(0o644)
    r = run(tmp_path)
    assert r.returncode == 0, r.stderr
    lines = env.read_text().splitlines()
    assert lines[:2] == ["LIVEKIT_API_KEY=APIabc", "LIVEKIT_API_SECRET=" + "s" * 64]  # the old line stays; its value migrates to the file
    got = dict(line.split("=", 1) for line in lines)
    assert sorted(k for k in got if k.startswith("LANGFUSE_")) == ["LANGFUSE_MINIO_USER", "LANGFUSE_PUBLIC_KEY"]  # ids only: no credential lands in .env
    assert got["LANGFUSE_PUBLIC_KEY"].startswith("pk-lf-") and len(got["LANGFUSE_PUBLIC_KEY"]) == 6 + 32
    assert sec(tmp_path, "livekit/api_secret").read_text() == "s" * 64
    assert sec(tmp_path, "livekit/keys").read_text() == "APIabc: " + "s" * 64
    sk = sec(tmp_path, "langfuse/secret_key").read_text()
    assert sk.startswith("sk-lf-") and len(sec(tmp_path, "langfuse/encryption_key").read_text()) == 64
    assert stat.S_IMODE(env.stat().st_mode) == 0o600 and stat.S_IMODE(sec(tmp_path, "langfuse/salt").stat().st_mode) == 0o600
    assert stat.S_IMODE(sec(tmp_path, "langfuse").stat().st_mode) == 0o700
    files = [p.read_text() for p in (tmp_path / ".secrets").rglob("*") if p.is_file()]
    assert len(files) == 14 and not [v for v in files if v in r.stdout + r.stderr]  # names only, never a value
    before = {p: p.read_bytes() for p in (tmp_path / ".secrets").rglob("*") if p.is_file()}
    env_before = env.read_text()
    assert run(tmp_path).returncode == 0 and env.read_text() == env_before  # a second run adds nothing
    assert {p: p.read_bytes() for p in before} == before  # a second run changes no file


def test_an_empty_secret_file_stops_and_names_the_path_only(tmp_path):
    assert run(tmp_path).returncode == 0  # creates .env and every file
    sec(tmp_path, "langfuse/redis_auth").write_text("")
    r = run(tmp_path)
    assert r.returncode != 0 and "langfuse/redis_auth is empty" in r.stderr


VOLS = "synapse_langfuse_postgres_data\\nsynapse_langfuse_minio_data\\n"


def full_env(tmp_path, drop):
    """A complete setup with one secret file removed (a path under .secrets/) or one .env line removed (NAME=)."""
    assert run(tmp_path).returncode == 0
    if drop.endswith("="):
        env = tmp_path / ".env"
        env.write_text("".join(line + "\n" for line in env.read_text().splitlines() if not line.startswith(drop)))
        return env
    sec(tmp_path, drop).unlink()
    return sec(tmp_path, drop)


def test_a_missing_salt_file_is_not_regenerated_when_langfuse_volumes_exist(tmp_path):
    f = full_env(tmp_path, "langfuse/salt")
    r = run(tmp_path, VOLS)
    assert r.returncode == 1 and "LANGFUSE_SALT" in r.stderr and "unreadable" in r.stderr and "original value" in r.stderr
    assert not f.exists()  # nothing written
    assert run(tmp_path).returncode == 0 and len(f.read_text()) == 64  # no volumes: generated


def test_a_missing_encryption_key_file_with_volumes_is_refused(tmp_path):
    f = full_env(tmp_path, "langfuse/encryption_key")
    r = run(tmp_path, VOLS)
    assert r.returncode != 0 and "unreadable" in r.stderr and not f.exists()


def test_a_missing_langfuse_public_key_line_is_refused_with_volumes(tmp_path):
    env = full_env(tmp_path, "LANGFUSE_PUBLIC_KEY=")
    before = env.read_text()
    r = run(tmp_path, VOLS)
    assert r.returncode != 0 and "LANGFUSE_PUBLIC_KEY" in r.stderr and "unreadable" in r.stderr
    assert env.read_text() == before


def test_the_redis_and_session_files_are_still_generated_with_volumes(tmp_path):
    f = full_env(tmp_path, "langfuse/redis_auth")
    r = run(tmp_path, VOLS)
    assert r.returncode == 0 and f.read_text()


def test_an_existing_setup_with_volumes_and_no_viewer_file_gets_one_and_nothing_else_changes(tmp_path):
    f = full_env(tmp_path, "langfuse/viewer_password")  # mutant: VIEWER not regenerable -> refused
    env_before = (tmp_path / ".env").read_text()
    others = {p: p.read_bytes() for p in (tmp_path / ".secrets").rglob("*") if p.is_file()}
    r = run(tmp_path, VOLS)
    assert r.returncode == 0, r.stderr
    assert len(f.read_text()) > 30 and f.read_text() not in r.stdout + r.stderr
    assert (tmp_path / ".env").read_text() == env_before
    assert {p: p.read_bytes() for p in others} == others


def test_a_missing_livekit_key_is_told_to_be_set_by_hand(tmp_path):
    (tmp_path / ".env").write_text("LIVEKIT_API_KEY=\n")
    r = run(tmp_path)
    assert r.returncode != 0 and "LIVEKIT_API_KEY" in r.stderr and "by hand" in r.stderr


def test_ensure_secret_files_migrates_an_env_line_value_unchanged_and_never_prints_it(tmp_path):
    env = tmp_path / ".env"
    env.write_text('LIVEKIT_API_KEY=APIabc\nLANGFUSE_PUBLIC_KEY=pk-lf-dummy\nLANGFUSE_MINIO_USER=dummyuser\nLANGFUSE_SALT="quoted-dummy-salt"\nLANGFUSE_POSTGRES_PASSWORD=plain-dummy-pg\n')
    r = run(tmp_path)
    assert r.returncode == 0, r.stderr
    salt, pg = sec(tmp_path, "langfuse/salt"), sec(tmp_path, "langfuse/postgres_password")
    assert salt.read_bytes() == b"quoted-dummy-salt" and pg.read_bytes() == b"plain-dummy-pg"  # quotes stripped, no trailing newline
    assert stat.S_IMODE(salt.stat().st_mode) == 0o600
    assert "quoted-dummy-salt" not in r.stdout + r.stderr and "plain-dummy-pg" not in r.stdout + r.stderr
    assert "langfuse/salt: migrated from .env" in r.stdout


def test_an_existing_secret_file_is_never_overwritten(tmp_path):
    env = tmp_path / ".env"
    env.write_text("LIVEKIT_API_KEY=APIabc\nTEST_RESET_TOKEN=from-env-line\n")
    f = sec(tmp_path, "callstate/test_reset_token")
    f.parent.mkdir(parents=True)
    f.write_text("kept-dummy")
    f.chmod(0o644)
    r = run(tmp_path)
    assert r.returncode == 0, r.stderr
    assert f.read_text() == "kept-dummy" and stat.S_IMODE(f.stat().st_mode) == 0o600  # content kept, mode tightened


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
    root = repo_root(tmp_path)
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


def test_up_test_token_file_is_made_once_by_ensure_env_and_never_printed(tmp_path):
    r = run(tmp_path)  # no .env: ensure_env makes it and every file, so up --test needs no token step of its own
    assert r.returncode == 0, r.stderr
    f = sec(tmp_path, "callstate/test_reset_token")
    tok = f.read_text()
    assert len(tok) == 48 and stat.S_IMODE(f.stat().st_mode) == 0o600 and "TEST_RESET_TOKEN" not in (tmp_path / ".env").read_text()
    assert tok not in r.stdout + r.stderr
    assert run(tmp_path).returncode == 0 and f.read_text() == tok  # present: left alone
    f.write_text("")
    r = run(tmp_path)
    assert r.returncode != 0 and "callstate/test_reset_token is empty" in r.stderr


def test_the_posture_flag_comes_from_the_command_line_not_from_env():
    text = STACK.read_text()
    assert 'export SYNAPSE_TEST_POSTURE=1 ;;' in text and '"") export SYNAPSE_TEST_POSTURE= ;;' in text  # plain up sets it empty over any .env value
    assert "SYNAPSE_TEST_POSTURE" not in text[text.index("make_env() {"):text.index("# one .env line's value")]


def test_ensure_audit_key_makes_one_owner_only_key_once_and_prints_no_bytes(tmp_path):
    from synapse.audit.keys import KeyRing
    text = STACK.read_text()
    body = text[text.index("ensure_audit_key() {"):text.index("# down, reset and logs only")]
    script = f'ROOT="{repo_root(tmp_path)}"\nAUDIT_KEYS="{tmp_path}/.secrets/audit/callstate"\n{body}\nensure_audit_key\n'
    run_ = lambda: subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=30, env={**os.environ, "PATH": f"{sys.prefix}/bin:{os.environ['PATH']}"})
    r = run_()
    d = tmp_path / ".secrets" / "audit" / "callstate"
    assert r.returncode == 0, r.stderr
    k = d / "k0001.key"
    first = k.read_bytes()
    assert stat.S_IMODE(d.stat().st_mode) == 0o700 and stat.S_IMODE(k.stat().st_mode) == 0o600
    assert KeyRing(d).kids() == ["k0001"]
    assert first.hex() not in r.stdout + r.stderr
    assert run_().returncode == 0 and k.read_bytes() == first and [p.name for p in d.iterdir()] == ["k0001.key"]


def test_up_no_longer_passes_the_reset_token_through_the_environment():
    text = STACK.read_text()
    case = text[text.index('case "${1:-}" in'):text.index("report >/dev/null; then")]
    assert 'export SYNAPSE_TEST_POSTURE=1 ;;' in case and '"") export SYNAPSE_TEST_POSTURE= ;;' in case
    assert "TEST_RESET_TOKEN" not in case  # the token is a mounted file, read by the service only in the test posture


def test_secrets_check_prints_names_modes_and_states_and_fails_on_a_difference(tmp_path):
    env = tmp_path / ".env"
    env.write_text("LIVEKIT_API_KEY=APIabc\nLANGFUSE_SALT=dummy-salt-a\n")
    assert run(tmp_path).returncode == 0
    check = f'ROOT="{repo_root(tmp_path)}"; secrets_check'
    r = run(tmp_path, fn=check)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "langfuse/salt" in r.stdout and "same as .env" in r.stdout and "compose inline credentials: PASS" in r.stdout
    sec(tmp_path, "langfuse/salt").write_text("dummy-salt-b")
    r = run(tmp_path, fn=check)
    assert r.returncode == 1 and "DIFFERS from .env" in r.stdout
    sec(tmp_path, "langfuse/redis_auth").unlink()
    r = run(tmp_path, fn=check)
    assert r.returncode == 1 and "MISSING" in r.stdout
    values = [p.read_text() for p in (tmp_path / ".secrets").rglob("*") if p.is_file()]
    assert not [v for v in values if v in r.stdout + r.stderr]


def test_existing_secret_folders_are_tightened_and_a_planted_tmp_symlink_is_never_followed(tmp_path):
    (tmp_path / ".env").write_text("LIVEKIT_API_KEY=APIabc\n")
    d = tmp_path / ".secrets" / "langfuse"
    d.mkdir(parents=True)
    d.chmod(0o755)
    (tmp_path / ".secrets").chmod(0o755)
    victim = tmp_path / "victim"
    victim.write_text("untouched")
    (d / "salt.tmp").symlink_to(victim)  # an old fixed-name tmp path: a write through it would land in the victim
    r = run(tmp_path)
    assert r.returncode == 0, r.stderr
    assert victim.read_text() == "untouched" and sec(tmp_path, "langfuse/salt").is_file()
    assert stat.S_IMODE(d.stat().st_mode) == 0o700 and stat.S_IMODE((tmp_path / ".secrets").stat().st_mode) == 0o700
    assert not list(d.glob(".tmp.*"))  # no temp file left behind


def test_secrets_check_fails_on_a_wide_folder(tmp_path):
    (tmp_path / ".env").write_text("LIVEKIT_API_KEY=APIabc\n")
    assert run(tmp_path).returncode == 0
    (tmp_path / ".secrets" / "langfuse").chmod(0o755)
    r = run(tmp_path, fn=f'ROOT="{repo_root(tmp_path)}"; secrets_check')
    assert r.returncode == 1 and re.search(r"^langfuse +folder mode 755", r.stdout, re.M)


def test_secrets_check_reports_the_demo_peer_token_mode_and_fails_when_wide(tmp_path):
    (tmp_path / ".env").write_text("LIVEKIT_API_KEY=APIabc\n")
    assert run(tmp_path).returncode == 0
    check = f'ROOT="{repo_root(tmp_path)}"; secrets_check'
    assert "customer_peer_token" not in run(tmp_path, fn=check).stdout  # absent outside the demo: nothing to report
    t = tmp_path / ".secrets" / "demo" / "customer_peer_token"
    t.parent.mkdir(mode=0o700)
    t.write_text("a" * 48 + "\n")
    t.chmod(0o600)
    r = run(tmp_path, fn=check)
    assert r.returncode == 0 and re.search(r"^demo/customer_peer_token +mode 600", r.stdout, re.M), r.stdout
    t.chmod(0o644)
    r = run(tmp_path, fn=check)
    assert r.returncode == 1 and re.search(r"^demo/customer_peer_token +mode 644", r.stdout, re.M)
    assert "a" * 48 not in r.stdout + r.stderr  # the value is never printed
