"""wavs and voice: the generic phrase set, and the voiceprint states the script acts on."""
import os
import subprocess


from seed_fixtures import ROOT, seed  # noqa: F401  the fixture
from synapse.seeding import media


def test_wavs_run_the_generic_set_only_when_a_clip_is_missing(seed, tmp_path, monkeypatch):
    calls = []
    wav = tmp_path / "wavs"
    seed.env["SEED_WAV_DIR"] = str(wav)

    def fake(args, env, cwd):
        calls.append((args, env["DEMO_SET"]))
        wav.mkdir(exist_ok=True)
        for c in media.CLIPS:
            (wav / c).write_bytes(b"w")
        return 0
    monkeypatch.setattr(media, "run_script", fake)
    assert seed("wavs", "--check") == 3 and calls == []
    assert seed("wavs") == 0 and calls == [(["scripts/demo_caller_wavs.sh", str(wav)], "generic")]
    assert seed("wavs") == 0 and len(calls) == 1 and seed("wavs", "--check") == 0


def test_a_failed_script_is_exit_1_and_prints_only_its_code(seed, tmp_path, monkeypatch):
    seed.env["SEED_WAV_DIR"] = str(tmp_path / "w")
    monkeypatch.setattr(media, "run_script", lambda *a: 7)
    assert seed("wavs") == 1 and "exited 7" in seed.text


def test_voice_follows_the_state_of_the_sealed_store(seed, tmp_path, monkeypatch):
    secrets_dir = tmp_path / "sec"
    seed.env.update(DEMO_VOICE_DIR=str(secrets_dir), SEED_WAV_DIR=str(tmp_path / "w"))
    (tmp_path / "w").mkdir()
    for c in media.CLIPS:
        (tmp_path / "w" / c).write_bytes(b"w")
    ran = []
    monkeypatch.setattr(media, "run_script", lambda args, env, cwd: ran.append((args[1], env["ENROL_CUSTOMER"])) or 0)
    assert seed("voice", "--check") == 3
    assert seed("voice") == 0 and ran == [("enrol", "C2001")]
    (secrets_dir / "voiceprint").mkdir(parents=True)
    (secrets_dir / "voiceprint" / "voiceprints.sealed").write_bytes(b"x")  # a store with no key
    assert seed("voice", "--check") == 3 and "out of step" in seed.text and seed("voice") == 1
    (secrets_dir / "voiceprint-key").mkdir()
    (secrets_dir / "voiceprint-key" / "key").write_bytes(b"x")

    class Store:
        def __init__(self, who):
            self.who = who
        def has(self, who):
            return who == self.who
    monkeypatch.setattr("synapse.callstate.voiceprints.VoicePrints.load", lambda path, key: Store("C2001"))
    assert seed("voice", "--check") == 0
    monkeypatch.setattr("synapse.callstate.voiceprints.VoicePrints.load", lambda path, key: Store("C9"))
    ran.clear()
    assert seed("voice") == 0 and ran == [("reenrol", "C2001")]


def test_voice_needs_the_wavs_first(seed, tmp_path, capsys):
    seed.env["SEED_WAV_DIR"] = str(tmp_path / "none")
    assert seed("voice") == 2 and "run first: scripts/seed wavs" in capsys.readouterr().err


def test_the_generic_wav_set_needs_no_callers_file(tmp_path):
    bin_, out = tmp_path / "bin", tmp_path / "out"
    bin_.mkdir()
    (bin_ / "podman").write_text("#!/bin/sh\ncat >/dev/null; printf raw\n")
    (bin_ / "ffmpeg").write_text('#!/bin/sh\nfor a; do l=$a; done; : > "$l"\n')
    for f in bin_.iterdir():
        f.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "DEMO_SET": "generic", "DEMO_CALLERS": str(tmp_path / "absent")}
    r = subprocess.run(["sh", str(ROOT / "scripts" / "demo_caller_wavs.sh"), str(out)], capture_output=True, text=True, env=env, timeout=30)
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in out.glob("*.wav")) == ["enrol-1.wav", "enrol-2.wav", "enrol-3.wav"]



def _wavs_env(seed, tmp_path, monkeypatch, **env):
    seen = []
    seed.env["SEED_WAV_DIR"] = str(tmp_path / "w")
    seed.env.update(env)
    monkeypatch.setattr(media, "run_script", lambda a, e, c: seen.append(e) or 0)
    assert seed("wavs") == 0
    return seen[0]


def test_wavs_use_the_agent_client_cert_when_mtls_is_on(seed, tmp_path, monkeypatch):
    got = _wavs_env(seed, tmp_path, monkeypatch, STACK_MTLS="1", SYNAPSE_PKI_DIR=str(tmp_path / "pki"))
    assert got["PKI_DIR"] == str(tmp_path / "pki" / "live" / "agent-client")


def test_wavs_use_the_remembered_mtls_choice(seed, tmp_path, monkeypatch):
    (seed.root / "results" / "stack").mkdir(parents=True, exist_ok=True)
    (seed.root / "results" / "stack" / "choice.STACK_MTLS").write_text("1\n")
    got = _wavs_env(seed, tmp_path, monkeypatch)
    assert got["PKI_DIR"] == str(seed.root / ".pki" / "live" / "agent-client")


def test_wavs_stay_plain_http_when_mtls_is_off(seed, tmp_path, monkeypatch):
    assert "PKI_DIR" not in _wavs_env(seed, tmp_path, monkeypatch, STACK_MTLS="0")


def test_an_explicit_pki_dir_wins(seed, tmp_path, monkeypatch):
    assert _wavs_env(seed, tmp_path, monkeypatch, STACK_MTLS="1", PKI_DIR="/mine")["PKI_DIR"] == "/mine"
