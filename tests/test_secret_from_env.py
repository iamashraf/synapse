"""secret_from_env: NAME_FILE first, both set refused, plain only under the transition, fail closed, no value in any text."""
import logging
import os
import subprocess
import sys

import pytest

from synapse.providers.secrets import (ConfigError, Redacted, check_secret_env, plain_secret_names,
                                       secret_from_env)

SENTINEL = "sentinel-value-7f3a9c"


def f(tmp_path, content=SENTINEL, mode=0o600, name="s"):
    p = tmp_path / name
    p.write_bytes(content.encode() if isinstance(content, str) else content)
    os.chmod(p, mode)
    return str(p)


def no_value(*texts):
    for t in texts:
        assert SENTINEL not in t


def test_file_is_read_and_one_trailing_newline_stripped(tmp_path):
    assert secret_from_env("X", {"X_FILE": f(tmp_path)}).reveal() == SENTINEL
    assert secret_from_env("X", {"X_FILE": f(tmp_path, SENTINEL + "\n")}).reveal() == SENTINEL
    assert secret_from_env("X", {"X_FILE": f(tmp_path, SENTINEL + "\n\n")}).reveal() == SENTINEL + "\n"  # one only


def test_bytes_are_exact(tmp_path):
    raw = b"\x00\xffkey\n"
    assert secret_from_env("X", {"X_FILE": f(tmp_path, raw)}, as_bytes=True) == raw


def test_result_never_prints(tmp_path):
    v = secret_from_env("X", {"X_FILE": f(tmp_path)})
    assert isinstance(v, Redacted)
    no_value(repr(v), str(v), f"{v}")


def test_both_set_refused(tmp_path, caplog):
    with pytest.raises(ConfigError) as e:
        secret_from_env("X", {"X": SENTINEL, "X_FILE": f(tmp_path)})
    no_value(str(e.value), caplog.text)


def test_plain_value_warns_by_name_then_is_used(caplog):
    with caplog.at_level(logging.WARNING):
        assert secret_from_env("X", {"X": SENTINEL}).reveal() == SENTINEL
    assert "X is read from a plain environment value" in caplog.text
    no_value(caplog.text)


def test_plain_value_refused_under_strict(caplog):
    with pytest.raises(ConfigError) as e:
        secret_from_env("X", {"X": SENTINEL, "SYNAPSE_REQUIRE_SECRET_FILES": "1"})
    assert "X_FILE" in str(e.value)
    no_value(str(e.value), caplog.text)


def test_missing_fails_closed_unless_optional(tmp_path):
    with pytest.raises(ConfigError):
        secret_from_env("X", {})
    with pytest.raises(ConfigError):
        secret_from_env("X", {"X": "", "X_FILE": ""})  # compose ${X:-} empties count as unset
    assert secret_from_env("X", {}, required=False) is None
    with pytest.raises(ConfigError):
        secret_from_env("X", {"X_FILE": str(tmp_path / "absent")}, required=False)  # named but missing: never None


@pytest.mark.parametrize("content", ["", "\n"])
def test_empty_file_refused(tmp_path, content):
    with pytest.raises(ConfigError):
        secret_from_env("X", {"X_FILE": f(tmp_path, content)})


def test_symlink_refused(tmp_path):
    link = tmp_path / "link"
    link.symlink_to(f(tmp_path))
    with pytest.raises(ConfigError):
        secret_from_env("X", {"X_FILE": str(link)})


def test_wide_host_mode_warns_and_strict_mode_refuses(tmp_path, caplog):
    p = f(tmp_path, mode=0o644)
    with caplog.at_level(logging.WARNING):
        assert secret_from_env("X", {"X_FILE": p}).reveal() == SENTINEL  # container mounts may be 0444: read, but say so
    assert "mode 644" in caplog.text
    with pytest.raises(ConfigError) as e:
        secret_from_env("X", {"X_FILE": p}, strict_mode=True)
    no_value(caplog.text, str(e.value))


def test_mode_600_does_not_warn(tmp_path, caplog):
    with caplog.at_level(logging.WARNING):
        secret_from_env("X", {"X_FILE": f(tmp_path)})
    assert caplog.text == ""


def test_invalid_utf8_refused_without_bytes_in_the_error(tmp_path):
    with pytest.raises(ConfigError) as e:
        secret_from_env("X", {"X_FILE": f(tmp_path, b"\xff" + SENTINEL.encode())})
    assert e.value.__context__ is None
    no_value(str(e.value))


def test_plain_secret_names_and_startup_check():
    env = {"LIVEKIT_API_SECRET": SENTINEL, "LIVEKIT_API_KEY": "APIid", "STAFF_TOKEN_FILE": "/run/secrets/staff_token",
           "CALL_TOKEN_TTL": "600", "TEST_RESET_TOKEN": "", "LANGFUSE_PUBLIC_KEY": "pk"}
    assert plain_secret_names(env) == ["LIVEKIT_API_SECRET"]
    check_secret_env(env)  # off without the flag
    with pytest.raises(ConfigError) as e:
        check_secret_env({**env, "SYNAPSE_REQUIRE_SECRET_FILES": "1"})
    assert "LIVEKIT_API_SECRET" in str(e.value)
    no_value(str(e.value))
    check_secret_env({"SYNAPSE_REQUIRE_SECRET_FILES": "1", "LIVEKIT_API_SECRET_FILE": "/run/secrets/x"})


def test_reader_imports_the_standard_library_only():
    code = ("import sys; before = set(sys.modules); import synapse.providers.secrets; "
            "extra = {m.split('.')[0] for m in set(sys.modules) - before} - set(sys.stdlib_module_names) - {'synapse'}; "
            "print(sorted(extra))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip()
    assert out == "[]"
