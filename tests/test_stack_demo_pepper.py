"""stack.sh ensure_demo_pepper: the one-time move of the voiceprint key out of the store's folder, on a temp .secrets."""
import os
import stat
import subprocess
from pathlib import Path

STACK = Path(__file__).resolve().parents[1] / "scripts" / "stack.sh"
KEY = "k" * 64 + "\n"


def fn_of(name):
    text = STACK.read_text()
    start = text.index(f"{name}() {{")
    return text[start:text.index("\n}\n", start) + 3]


def run(root):
    script = f'ROOT="{root}"\n{fn_of("ensure_demo_pepper")}\nensure_demo_pepper\necho CONTINUED\n'
    return subprocess.run(["/bin/sh", "-c", script], capture_output=True, text=True, timeout=30,
                          env={"PATH": os.environ["PATH"], "STACK_DEMO": "1"})


def mode(p):
    return stat.S_IMODE(p.stat().st_mode)


def old_layout(root, key=KEY):
    d = root / ".secrets/demo/voiceprint"
    d.mkdir(parents=True, mode=0o700)
    (d / "key").write_text(key)
    (d / "key").chmod(0o600)
    (d / "store").write_text("sealed")
    return root / ".secrets/demo"


def test_an_old_key_moves_to_its_own_folder_once(tmp_path):
    d = old_layout(tmp_path)
    for _ in range(2):  # a second run changes nothing
        r = run(tmp_path)
        assert r.returncode == 0 and "CONTINUED" in r.stdout, r.stderr
        assert not (d / "voiceprint/key").exists() and (d / "voiceprint-key/key").read_text() == KEY
        assert mode(d / "voiceprint-key/key") == 0o600 and mode(d / "voiceprint-key") == 0o700
        assert (d / "voiceprint/store").read_text() == "sealed"


def test_a_fresh_stack_gets_both_folders_and_no_key(tmp_path):
    assert run(tmp_path).returncode == 0
    d = tmp_path / ".secrets/demo"
    assert mode(d / "voiceprint") == 0o700 and mode(d / "voiceprint-key") == 0o700
    assert list((d / "voiceprint-key").iterdir()) == [] and (d / "dob_pepper").exists()


def test_a_copy_left_behind_is_removed(tmp_path):
    d = old_layout(tmp_path)
    (d / "voiceprint-key").mkdir(mode=0o700)
    (d / "voiceprint-key/key").write_text(KEY)
    assert run(tmp_path).returncode == 0
    assert not (d / "voiceprint/key").exists() and (d / "voiceprint-key/key").read_text() == KEY


def test_two_different_keys_stop_the_stack_and_change_nothing(tmp_path):
    d = old_layout(tmp_path)
    (d / "voiceprint-key").mkdir(mode=0o700)
    (d / "voiceprint-key/key").write_text("n" * 64 + "\n")
    r = run(tmp_path)
    assert r.returncode == 1 and "CONTINUED" not in r.stdout and "two different voiceprint keys" in r.stderr
    assert (d / "voiceprint/key").read_text() == KEY and (d / "voiceprint-key/key").read_text() == "n" * 64 + "\n"
    assert KEY.strip() not in r.stderr  # never printed
