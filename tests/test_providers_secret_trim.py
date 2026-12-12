"""Both secret readers trim a key file the same way."""
import os

from synapse.providers.secrets import read_secret_file, secret_from_env


def test_one_key_file_gives_one_value_from_either_reader(tmp_path):
    p = tmp_path / "key"
    p.write_text("  sk-value \n\n")
    os.chmod(p, 0o600)
    assert secret_from_env("K", {"K_FILE": str(p)}).reveal() == read_secret_file(str(p), entry="e").reveal() == "sk-value"
