"""scripts/demo_voice_enrol.sh reenrol and scripts/demo_reseed.sh's re-enrol and recreate steps, run for real against copies of the
scripts in tmp_path, with podman, openssl and the scripts they call replaced by fakes that log what they were asked. Nothing here
reaches a container, the shared podman machine or the real .secrets/demo."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("operator_shell")  # runs the operator scripts

ROOT = Path(__file__).resolve().parents[1]
ENROL = (ROOT / "scripts" / "demo_voice_enrol.sh").read_text()
RESEED = (ROOT / "scripts" / "demo_reseed.sh").read_text()
KEY = "ab" * 32  # a stand-in key value: it must never show in a log, an argument or the output


def fake(bin_dir: Path, name: str, body: str) -> None:
    p = bin_dir / name
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(0o755)


def demo_root(tmp_path, wavs=True, key=True, store=True) -> Path:
    """A repo copy holding the two scripts, a model file, the WAVs and the demo secrets in their stack layout."""
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    for s in ("demo_voice_enrol.sh", "demo_reseed.sh", "demo_store.sh"):
        shutil.copy(ROOT / "scripts" / s, root / "scripts" / s)
    (root / "models").mkdir()
    (root / "models" / "wespeaker-resnet34-lm.onnx").write_bytes(b"m")
    sec = root / ".secrets" / "demo"
    for d in ("voiceprint", "voiceprint-key"):
        (sec / d).mkdir(parents=True, mode=0o700)
    if key:
        (sec / "voiceprint-key" / "key").write_text(KEY + "\n")
    if store:
        (sec / "voiceprint" / "voiceprints.sealed").write_bytes(b"sealed")
    (sec / "seed-callers.env").write_text("x=1\n")
    (sec / "dob_pepper").write_text("p\n")
    if wavs:
        w = root / "results" / "demo-out" / "wav-voice"
        w.mkdir(parents=True)
        for i in (1, 2, 3):
            (w / f"enrol-{i}.wav").write_bytes(b"RIFF")
    return root


def env_with_fakes(tmp_path, out="re-enrolled", rc=0, ps="", **extra) -> dict:
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    log = tmp_path / "calls.log"
    # podman: one log line per call (its arguments); `ps` lists $PS_NAMES; a run prints $FAKE_OUT and exits $FAKE_RC; the reseed's
    # backup run makes the backup file the script then chmods
    fake(b, "podman", f'''echo "podman $*" >> "{log}"
[ "$1" = ps ] && {{ [ "${{PS_RC:-0}}" = 0 ] || exit "$PS_RC"; printf '%s\\n' $PS_NAMES; exit 0; }}
[ "$1" = inspect ] && {{ [ -n "${{CS_ENV:-}}" ] || exit 125; echo "$CS_ENV"; exit 0; }}
for a in "$@"; do case "$a" in *"/backup/state-backup-"*) n="${{a#*/backup/}}"; n="${{n%%.db*}}.db"; : > "$BACKUP_DIR/$n" ;; esac; done
case "$*" in *synapse-reseed-*|*synapse-wipe-*) exit 0 ;; esac
printf '%s\\n' "$FAKE_OUT"; exit "$FAKE_RC"
''')
    fake(b, "openssl", f'echo "openssl $*" >> "{log}"; echo {KEY}\n')
    return {**os.environ, "PATH": f"{b}:{os.environ['PATH']}", "FAKE_OUT": out, "FAKE_RC": str(rc), "PS_NAMES": ps, **extra}


def calls(tmp_path) -> list[str]:
    f = tmp_path / "calls.log"
    return f.read_text().splitlines() if f.exists() else []


def enrol(root, env, *args):
    return subprocess.run(["sh", str(root / "scripts" / "demo_voice_enrol.sh"), *args], capture_output=True, text=True, timeout=30,
                          env={**env, "SECRETS_DIR": str(root / ".secrets" / "demo")})


def branch(text: str, mode: str) -> str:
    return text[text.index(f"\n{mode})"):].split("\n  ;;", 1)[0]


# --- demo_voice_enrol.sh reenrol ---

def test_reenrol_never_makes_a_key():
    body = branch(ENROL, "reenrol|replace")
    assert "openssl" not in body and "key.tmp" not in body and "> \"$KD" not in body


def test_reenrol_mounts_the_store_writable_and_the_key_folder_read_only_and_passes_no_key(tmp_path):
    root = demo_root(tmp_path)
    r = enrol(root, env_with_fakes(tmp_path), "reenrol", str(root / "results/demo-out/wav-voice"))
    assert (r.returncode, r.stdout.strip().splitlines()[-1]) == (0, "re-enrolled"), r.stderr
    [run] = [c for c in calls(tmp_path) if c.startswith("podman run")]
    sec = root / ".secrets" / "demo"
    assert f"-v {sec}/voiceprint:/vp " in run and f"-v {sec}/voiceprint-key:/vpk:ro " in run
    assert "--network none" in run and "--read-only" in run and "--cap-drop all" in run
    assert KEY not in run and KEY not in r.stdout + r.stderr  # the key file is read inside the container, never passed
    assert not [c for c in calls(tmp_path) if c.startswith("openssl")]
    assert (sec / "voiceprint" / "voiceprints.sealed").stat().st_mode & 0o777 == 0o600


def test_reenrol_says_already_enrolled_when_c2001_is_in_the_store(tmp_path):
    root = demo_root(tmp_path)
    r = enrol(root, env_with_fakes(tmp_path, out="already enrolled"), "reenrol", str(root / "results/demo-out/wav-voice"))
    assert (r.returncode, r.stdout.strip()) == (0, "already enrolled")
    assert "if sys.argv[2]=='reenrol' and vp.has(sys.argv[1]): print('already enrolled'); sys.exit(0)" in branch(ENROL, "reenrol|replace")  # checked before any enrol


def test_replace_runs_the_reenrol_container_with_its_mode_so_c2001_is_replaced_even_when_enrolled(tmp_path):
    root = demo_root(tmp_path)
    r = enrol(root, env_with_fakes(tmp_path), "replace", str(root / "results/demo-out/wav-voice"))
    assert (r.returncode, r.stdout.strip()) == (0, "re-enrolled"), r.stderr
    log = "\n".join(calls(tmp_path))  # one podman call; its python -c body spans lines
    assert log.count("podman run") == 1 and log.endswith(" C2001 replace")
    assert "-v " + str(root / ".secrets/demo/voiceprint-key") + ":/vpk:ro " in log


@pytest.mark.parametrize("missing", ["key", "store", "wav"])
def test_reenrol_refuses_loudly_without_its_key_store_or_wavs(tmp_path, missing):
    root = demo_root(tmp_path, key=missing != "key", store=missing != "store")
    wav = root / "results/demo-out/wav-voice"
    if missing == "wav":
        (wav / "enrol-2.wav").unlink()
    r = enrol(root, env_with_fakes(tmp_path), "reenrol", str(wav))
    assert r.returncode == 1 and "refusing" in r.stderr
    assert calls(tmp_path) == []  # no container, no key made
    assert not (root / ".secrets/demo/voiceprint-key/key").exists() or missing != "key"


def test_enrol_writes_the_key_into_its_own_folder_and_check_mounts_both_read_only():
    body = branch(ENROL, "enrol")
    assert '"$KD/key"' in body and '-v "$KD:/vpk:ro"' in body and "read_key_file('/vpk/key')" in body
    assert "'/vp/key'" not in ENROL
    check = branch(ENROL, "check")
    assert '-v "$VP:/run/demo/voiceprint:ro"' in check and '-v "$KD:/run/demo/voiceprint-key:ro"' in check
    assert "'/run/demo/voiceprint-key/key'" in check


# --- demo_reseed.sh ---

def stub_scripts(root, tmp_path, enrol_out="re-enrolled", enrol_rc=0, recreate_rc=0):
    log = tmp_path / "calls.log"
    fake(root / "scripts", "demo_voice_enrol.sh", f'echo "enrol $* SECRETS_DIR=$SECRETS_DIR" >> "{log}"; echo "{enrol_out}"; exit {enrol_rc}\n')
    fake(root / "scripts", "stack.sh", f'echo "stack $* STACK_DEMO=${{STACK_DEMO:-}} STACK_MTLS=${{STACK_MTLS:-}}" >> "{log}"; exit {recreate_rc}\n')


def reseed(root, env, *args, **extra):
    e = {**env, "DEMO_RESEED_CONFIRM": "1", "BACKUP_DIR": str(root / "results" / "demo-out"), **extra}
    e.pop("SECRETS_DIR", None)
    e.pop("STACK_MTLS", None)
    e.update(extra)
    return subprocess.run(["sh", str(root / "scripts" / "demo_reseed.sh"), *args], capture_output=True, text=True, timeout=30, env=e)


def order(tmp_path) -> list[str]:
    out = []
    for c in calls(tmp_path):
        if c.startswith("enrol"):
            out.append("reenrol" if c.split()[1] == "reenrol" else c)
        elif c.startswith("stack"):
            out.append(" ".join(c.split()[1:3]))
        elif "synapse-reseed-" in c:
            out.append(c.split("synapse-reseed-")[1].split("-")[0])
    return out


def test_reseed_re_enrols_before_consent_and_recreates_callstate_last(tmp_path):
    root = demo_root(tmp_path)
    stub_scripts(root, tmp_path)
    r = reseed(root, env_with_fakes(tmp_path))
    assert r.returncode == 0, r.stderr
    assert order(tmp_path) == ["backup", "oneshot", "reenrol", "consent", "verify", "recreate callstate"]
    [e] = [c for c in calls(tmp_path) if c.startswith("enrol")]
    assert e.startswith(f"enrol reenrol {root}/results/demo-out/wav-voice ") and e.endswith(f"SECRETS_DIR={root}/.secrets/demo")
    [s] = [c for c in calls(tmp_path) if c.startswith("stack")]
    assert s == "stack recreate callstate STACK_DEMO=1 STACK_MTLS=0"  # explicit: the posture of the running stack, never a silent default
    assert r.stdout.strip().splitlines()[-1] == "done; C2001 voice re-enrolled"
    [consent] = [c for c in calls(tmp_path) if "synapse-reseed-consent" in c]
    sec = root / ".secrets" / "demo"
    assert f"-v {sec}/voiceprint-key:/run/demo/voiceprint-key:ro" in consent and "--key /run/demo/voiceprint-key/key" in RESEED
    assert f"{sec}/voiceprint:/run/demo/voiceprint:ro" in consent  # the consent step only reads the store
    assert KEY not in "\n".join(calls(tmp_path)) + r.stdout + r.stderr


def test_reseed_skips_the_recreate_when_c2001_was_already_enrolled(tmp_path):
    root = demo_root(tmp_path)
    stub_scripts(root, tmp_path, enrol_out="already enrolled")
    r = reseed(root, env_with_fakes(tmp_path))
    assert r.returncode == 0 and "recreate callstate" not in order(tmp_path)
    assert "already enrolled" in r.stdout.strip().splitlines()[-1]


def test_reseed_with_no_store_skips_re_enrol_and_recreate(tmp_path):
    root = demo_root(tmp_path, store=False, wavs=False)
    stub_scripts(root, tmp_path)
    r = reseed(root, env_with_fakes(tmp_path))
    assert r.returncode == 0 and order(tmp_path) == ["backup", "oneshot", "verify"]
    assert "no voiceprint store" in r.stdout.strip().splitlines()[-1]


def test_add_callers_seeds_with_add_and_skips_every_voice_step(tmp_path):
    root = demo_root(tmp_path, wavs=False)  # a store but no WAVs: a reset would refuse, --add never needs them
    stub_scripts(root, tmp_path)
    r = reseed(root, env_with_fakes(tmp_path), "add-callers")
    assert r.returncode == 0, r.stderr
    assert order(tmp_path) == ["backup", "oneshot", "verify"]
    [one] = [c for c in calls(tmp_path) if "synapse-reseed-oneshot" in c]
    assert one.endswith("seed-callers --db /state/state.db --out /out/seed.env --add")
    assert "voice untouched" in r.stdout.strip().splitlines()[-1]


@pytest.mark.parametrize("mode,flags", [("all", "--reset --all"), ("bogus", None)])
def test_reseed_modes(tmp_path, mode, flags):
    root = demo_root(tmp_path)
    stub_scripts(root, tmp_path)
    r = reseed(root, env_with_fakes(tmp_path), mode)
    if flags is None:
        assert r.returncode == 2 and "usage" in r.stderr and calls(tmp_path) == []
        return
    assert r.returncode == 0, r.stderr
    [one] = [c for c in calls(tmp_path) if "synapse-reseed-oneshot" in c]
    assert one.endswith(f"--out /out/seed.env {flags}") and "reenrol" in order(tmp_path)


@pytest.mark.parametrize("missing", ["wav folder", "one wav", "key", "key not moved yet"])
def test_reseed_that_could_not_re_enrol_stops_before_changing_anything(tmp_path, missing):
    root = demo_root(tmp_path, wavs=missing != "wav folder", key=missing not in ("key", "key not moved yet"))
    if missing == "one wav":
        (root / "results/demo-out/wav-voice/enrol-3.wav").unlink()
    if missing == "key not moved yet":  # a stack enrolled before the key had its own folder
        (root / ".secrets/demo/voiceprint/key").write_text(KEY + "\n")
    stub_scripts(root, tmp_path)
    r = reseed(root, env_with_fakes(tmp_path))
    assert r.returncode == 1 and "C2001" in r.stderr and "nothing was changed" in r.stderr
    assert calls(tmp_path) == []  # nothing backed up, nothing reseeded
    assert ("one-time key move" in r.stderr) == (missing == "key not moved yet")
    assert KEY not in r.stdout + r.stderr


def test_a_failed_re_enrol_stops_the_reseed_loudly(tmp_path):
    root = demo_root(tmp_path)
    stub_scripts(root, tmp_path, enrol_out="", enrol_rc=1)
    r = reseed(root, env_with_fakes(tmp_path))
    assert r.returncode == 1 and "C2001" in r.stderr and "re-enrol failed" in r.stderr
    assert order(tmp_path) == ["backup", "oneshot", "reenrol"]  # no consent for a store that may not hold C2001, no recreate


def test_no_recreate_flag_prints_the_command_instead(tmp_path):
    root = demo_root(tmp_path)
    stub_scripts(root, tmp_path)
    r = reseed(root, env_with_fakes(tmp_path), DEMO_RESEED_NO_RECREATE="1")
    assert r.returncode == 0 and "recreate callstate" not in order(tmp_path)
    assert "STACK_DEMO=1 STACK_MTLS=0 scripts/stack.sh recreate callstate" in r.stdout


def snapshot(root) -> dict:
    import hashlib
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.rglob("*")) if p.is_file()}


def refused_before_any_change(root, tmp_path, r, before):
    assert r.returncode == 1 and "nothing was changed" in r.stderr, r.stderr
    assert [c for c in calls(tmp_path) if not c.startswith(("podman ps", "podman inspect"))] == []  # no backup, reseed, re-enrol, consent or recreate
    assert snapshot(root) == before  # the seed file, the store and the key are byte for byte as they were


def test_reseed_refuses_a_running_mtls_stack_from_a_plain_shell_before_any_change(tmp_path):
    root = demo_root(tmp_path)
    stub_scripts(root, tmp_path)
    before = snapshot(root)
    r = reseed(root, env_with_fakes(tmp_path, ps="synapse-callstate-1 synapse-langfuse-tls-1"))
    refused_before_any_change(root, tmp_path, r, before)
    assert "STACK_MTLS=1" in r.stderr
    (tmp_path / "calls.log").unlink()
    r = reseed(root, env_with_fakes(tmp_path, ps="synapse-callstate-1 synapse-langfuse-tls-1"), STACK_MTLS="1")
    assert r.returncode == 0 and order(tmp_path)[-1] == "recreate callstate"
    assert [c for c in calls(tmp_path) if c.startswith("stack")] == ["stack recreate callstate STACK_DEMO=1 STACK_MTLS=1"]


def test_reseed_refuses_a_plain_running_stack_from_an_mtls_shell_before_any_change(tmp_path):
    root = demo_root(tmp_path)
    stub_scripts(root, tmp_path)
    before = snapshot(root)
    refused_before_any_change(root, tmp_path, reseed(root, env_with_fakes(tmp_path, ps="synapse-callstate-1"), STACK_MTLS="1"), before)


def test_reseed_refuses_when_podman_ps_fails_before_any_change(tmp_path):
    root = demo_root(tmp_path)
    stub_scripts(root, tmp_path)
    before = snapshot(root)
    r = reseed(root, env_with_fakes(tmp_path, PS_RC="125"))
    refused_before_any_change(root, tmp_path, r, before)
    assert "podman ps failed" in r.stderr


def test_reseed_refuses_a_store_this_checkout_does_not_mount_before_any_change(tmp_path):
    root = demo_root(tmp_path)
    other = tmp_path / "other-secrets"
    shutil.copytree(root / ".secrets" / "demo", other)
    stub_scripts(root, tmp_path)
    before = snapshot(root)
    refused_before_any_change(root, tmp_path, reseed(root, env_with_fakes(tmp_path), SECRETS_DIR=str(other)), before)


def test_a_failed_recreate_fails_the_reseed(tmp_path):
    root = demo_root(tmp_path)
    stub_scripts(root, tmp_path, recreate_rc=1)
    r = reseed(root, env_with_fakes(tmp_path))
    assert r.returncode == 1 and "recreate callstate" in r.stderr


def test_reseed_runs_the_recreate_through_stack_sh_only():
    assert "compose" not in RESEED and "podman stop" not in RESEED and "podman rm" not in RESEED and "podman exec" not in RESEED
    assert '"$ROOT/scripts/stack.sh" recreate callstate' in RESEED


# --- the stale-image guard still blocks a recreate of call-state ---

@pytest.mark.slow  # runs scripts/stack.sh, which hashes the whole source tree
@pytest.mark.load_sensitive  # the hash of that tree has to finish inside the 60 s subprocess timeout
def test_stack_recreate_of_callstate_on_a_stale_image_is_refused_before_compose(tmp_path):
    b = tmp_path / "bin"
    b.mkdir()
    log = tmp_path / "podman.log"
    fake(b, "podman", f'echo "$*" >> "{log}"; case "$*" in "image inspect"*) echo old-label ;; esac; exit 0\n')
    r = subprocess.run(["sh", str(ROOT / "scripts" / "stack.sh"), "recreate", "callstate"], capture_output=True, text=True, timeout=60,
                       env={**os.environ, "PATH": f"{b}:{os.environ['PATH']}", "STACK_DEMO": "1", "STACK_MTLS": "0"})
    assert r.returncode == 1 and "stale synapse-app image" in r.stderr
    assert [c for c in log.read_text().splitlines() if "compose" in c] == []


def test_check_after_an_erasure_prints_fail_instead_of_crashing(tmp_path):
    """`check` runs its Python in a container; here the same code runs on the host, against a real sealed store that no longer holds
    C2001, with the embedder and the Opus round trip stubbed (no model needed)."""
    import sys
    import wave
    import numpy as np
    from synapse.callstate.voiceprints import VoicePrints
    root = demo_root(tmp_path, store=False)
    sec = root / ".secrets" / "demo"
    key = bytes(range(32))
    (sec / "voiceprint-key" / "key").write_bytes(key)
    (sec / "voiceprint-key" / "key").chmod(0o600)
    v = np.zeros(256)
    v[1] = 1
    VoicePrints(path=sec / "voiceprint" / "voiceprints.sealed", key=key).enrol("C2002", [v])  # C2001 erased
    for d in ("wav", "stranger"):
        (tmp_path / d).mkdir()
        with wave.open(str(tmp_path / d / "id.wav"), "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000), w.writeframes(b"\x01\x00" * 32000)
    code = tmp_path / "check.py"
    b = tmp_path / "bin"
    b.mkdir()
    fake(b, "podman", f'while [ $# -gt 0 ]; do [ "$1" = -c ] && {{ printf "%s" "$2" > "{code}"; exit 0; }}; shift; done\n')
    r = enrol(root, {**os.environ, "PATH": f"{b}:{os.environ['PATH']}"}, "check", str(tmp_path / "wav"), str(tmp_path / "stranger"))
    assert r.returncode == 0, r.stderr
    src = code.read_text()
    for a, z in (("/run/demo/voiceprint-key/", f"{sec}/voiceprint-key/"), ("/run/demo/voiceprint/", f"{sec}/voiceprint/"),
                 ("'/wav/", f"'{tmp_path}/wav/"), ("'/stranger/", f"'{tmp_path}/stranger/")):
        src = src.replace(a, z)
    stub = ("import sys,types,numpy as np\n"
            "e=types.ModuleType('synapse.voiceprint.embedder')\n"
            "class Embedder:\n    def embed_utterance(self,x,sr): return np.ones(256)\n"
            "e.Embedder=Embedder; sys.modules[e.__name__]=e\n"
            "a=types.ModuleType('synapse.voiceprint.audio'); a.opus_roundtrip=lambda x: x; sys.modules[a.__name__]=a\n")
    runner = tmp_path / "run.py"
    runner.write_text(stub + src)
    out = subprocess.run([sys.executable, str(runner), "C2001"], capture_output=True, text=True, timeout=60, cwd=ROOT,
                         env={**os.environ, "PYTHONPATH": str(ROOT)})
    assert out.returncode == 1 and "Traceback" not in out.stderr, out.stderr
    assert "FAIL same voice: not enrolled" in out.stdout and "pass stranger: not enrolled" in out.stdout


# --- demo_wipe.sh ---

def wipe_root(tmp_path) -> Path:
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    for s in ("demo_wipe.sh", "demo_store.sh"):
        shutil.copy(ROOT / "scripts" / s, root / "scripts" / s)
    mem = root / "results" / "stack" / "memory"
    (mem / "mem0").mkdir(parents=True)
    for f in ("memory.db", "audit.jsonl", "mem0/x"):
        (mem / f).write_text(f)
    return root


def wipe(root, env, **extra):
    return subprocess.run(["sh", str(root / "scripts" / "demo_wipe.sh")], capture_output=True, text=True, timeout=30,
                          env={**env, "BACKUP_DIR": str(root / "results" / "demo-out"), **extra})


def test_wipe_needs_confirm_and_refuses_while_callstate_or_memory_runs(tmp_path):
    root = wipe_root(tmp_path)
    assert wipe(root, env_with_fakes(tmp_path)).returncode == 2
    for ps in ("synapse-callstate-1", "synapse-memory-1"):
        r = wipe(root, env_with_fakes(tmp_path, ps=f"synapse-langfuse-web-1 {ps}"), DEMO_WIPE_CONFIRM="1")
        assert r.returncode == 1 and "nothing was changed" in r.stderr
    assert (root / "results" / "stack" / "memory" / "memory.db").exists() and not [c for c in calls(tmp_path) if " run " in c]


def test_wipe_backs_up_first_then_wipes_only_our_stores(tmp_path):
    root = wipe_root(tmp_path)
    r = wipe(root, env_with_fakes(tmp_path, ps="synapse-langfuse-web-1 sibling-agent-1"), DEMO_WIPE_CONFIRM="1")
    assert r.returncode == 0, r.stderr
    runs = [c for c in calls(tmp_path) if " run " in c]
    assert [c.split("synapse-wipe-")[1].split("-")[0] for c in runs] == ["backup", "wipe"]
    assert all("synapse_callstate_state:/state" in c and "langfuse" not in c for c in runs) and ":ro" in runs[0]
    mem = root / "results" / "stack" / "memory"
    assert not (mem / "memory.db").exists() and not (mem / "mem0").exists() and (mem / "audit.jsonl").exists()  # the audit stays
    [bk] = (root / "results" / "demo-out").glob("wipe-*")
    assert (bk / "memory.db").read_text() == "memory.db" and (bk / "mem0" / "x").exists()


@pytest.mark.parametrize("path, pattern", [
    ("scripts/demo_caller_wavs.sh", r'VOICE="\$\{VOICE:-(\w+)\}"'),
    ("e2e/lib/caller.mjs", r'\\"voice\\":\\"(\w+)\\"|"voice":"(\w+)"'),
])
def test_the_demo_caller_defaults_to_am_echo_never_an_agent_voice(path, pattern):
    import re
    from synapse.workers import fixed_audio
    m = re.search(pattern, (ROOT / path).read_text())
    voice = next(g for g in m.groups() if g)
    assert voice == "am_echo" and voice not in fixed_audio.VOICES  # C2001 is enrolled from am_echo; an agent's voice would confuse the speakers


# --- STORE_BACKEND=postgres ---

PG_PS = "synapse-callstate-postgres-1 synapse-langfuse-tls-1"
PG_PASSWORD = "pg-stand-in-value"  # mounted, never read or passed


def pg_files(root, tmp_path, dump_rc=0):
    (root / ".secrets" / "callstate").mkdir(parents=True)
    (root / ".secrets" / "callstate" / "pg_password").write_text(PG_PASSWORD)
    (root / ".pki" / "live" / "callstate-client").mkdir(parents=True)
    fake(root / "scripts", "callstate_pg.sh", f'echo "pg $*" >> "{tmp_path}/calls.log"; exit {dump_rc}\n')


def assert_pg_wiring(run, root):
    assert "--network synapse_csdb " in run and "--network none" not in run and "synapse_callstate_state" not in run
    for e in ("STORE_BACKEND=postgres", "CALLSTATE_PG_HOST=db.callstate", "CALLSTATE_PG_DBNAME=callstate", "CALLSTATE_PG_USER=callstate",
              "CALLSTATE_PG_PASSWORD_FILE=/run/secrets/callstate_pg_password", "CALLSTATE_PG_SSLMODE=verify-full"):
        assert f"-e {e} " in run
    assert f"-v {root}/.secrets/callstate/pg_password:/run/secrets/callstate_pg_password:ro " in run
    assert f"-v {root}/.pki/live/callstate-client:/run/synapse/tls/client:ro " in run
    assert PG_PASSWORD not in run


def test_reseed_on_postgres_dumps_first_writes_through_the_server_and_restarts_callstate(tmp_path):
    root = demo_root(tmp_path)
    stub_scripts(root, tmp_path)
    pg_files(root, tmp_path)
    r = reseed(root, env_with_fakes(tmp_path, ps=PG_PS), STORE_BACKEND="postgres")
    assert r.returncode == 0, r.stderr
    log = calls(tmp_path)
    dump = next(i for i, c in enumerate(log) if c.startswith("pg dump "))
    runs = [c for c in log if c.startswith("podman run")]
    assert [c.split("synapse-reseed-")[1].split("-")[0] for c in runs] == ["oneshot", "consent", "verify"]
    assert dump < log.index(runs[0])
    for c in runs:
        assert_pg_wiring(c, root)
    assert runs[2].endswith("python -m synapse.callstate demo-counts")
    # stack.sh does not layer the Postgres overlay: its recreate would put call-state back on SQLite
    assert not [c for c in log if c.startswith("stack")] and "podman restart synapse-callstate-1" in log


@pytest.mark.parametrize("backend,ps", [("sqlite", PG_PS), ("postgres", "synapse-callstate-1")])
def test_a_backend_the_running_stack_does_not_use_changes_nothing(tmp_path, backend, ps):
    root = demo_root(tmp_path)
    stub_scripts(root, tmp_path)
    pg_files(root, tmp_path)
    before = snapshot(root)
    refused_before_any_change(root, tmp_path, reseed(root, env_with_fakes(tmp_path, ps=ps), STORE_BACKEND=backend), before)
    w = wipe_root(tmp_path / "w")
    pg_files(w, tmp_path)
    r = wipe(w, env_with_fakes(tmp_path, ps=ps.replace("synapse-callstate-1", "x")), DEMO_WIPE_CONFIRM="1",
             STORE_BACKEND=backend if backend == "sqlite" else "postgres")
    assert r.returncode == 1 and "nothing was changed" in r.stderr
    assert (w / "results" / "stack" / "memory" / "memory.db").exists()


def test_callstates_own_setting_wins_over_a_running_postgres(tmp_path):
    root = demo_root(tmp_path)
    stub_scripts(root, tmp_path)
    pg_files(root, tmp_path)
    before = snapshot(root)
    env = env_with_fakes(tmp_path, ps=PG_PS, CS_ENV="STORE_BACKEND=sqlite")  # Postgres up, call-state not cut over
    refused_before_any_change(root, tmp_path, reseed(root, env, STORE_BACKEND="postgres"), before)


def test_wipe_on_postgres_runs_beside_its_server_dumps_first_and_drops_through_the_store(tmp_path):
    root = wipe_root(tmp_path)
    pg_files(root, tmp_path)
    r = wipe(root, env_with_fakes(tmp_path, ps=PG_PS), DEMO_WIPE_CONFIRM="1", STORE_BACKEND="postgres")
    assert r.returncode == 0, r.stderr
    log = calls(tmp_path)
    [run] = [c for c in log if c.startswith("podman run")]
    assert log.index(next(c for c in log if c.startswith("pg dump "))) < log.index(run)
    assert_pg_wiring(run, root)
    assert "-e SYNAPSE_DEMO_SEED=1 " in run and run.endswith("python -m synapse.callstate wipe-store")
    assert not (root / "results" / "stack" / "memory" / "memory.db").exists()


def test_wipe_on_postgres_stops_at_a_failed_dump(tmp_path):
    root = wipe_root(tmp_path)
    pg_files(root, tmp_path, dump_rc=1)
    r = wipe(root, env_with_fakes(tmp_path, ps=PG_PS), DEMO_WIPE_CONFIRM="1", STORE_BACKEND="postgres")
    assert r.returncode != 0 and not [c for c in calls(tmp_path) if c.startswith("podman run")]
    assert (root / "results" / "stack" / "memory" / "memory.db").exists()
