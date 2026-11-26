"""A credential delivered as a file (NAME_FILE), never as a plain environment value.
TODO(feat/secrets): replace with synapse.providers.secrets.secret_from_env(name, required=False) once that branch merges;
this reads only NAME_FILE, so it already passes that branch's structural scan (tests/test_secret_reads_use_helper.py)."""
import os
from pathlib import Path

MIN_LEN = 32  # as the staff token (synapse/callstate/staff_auth.py)


def read_secret_file(name: str) -> str | None:
    """The text of the file NAME_FILE names, less one trailing newline; None when unset, unreadable or shorter than MIN_LEN."""
    path = os.environ.get(f"{name}_FILE", "")
    if not path:
        return None
    try:
        text = Path(path).read_text().removesuffix("\n")
    except (OSError, UnicodeDecodeError):
        return None
    return text if len(text) >= MIN_LEN else None
