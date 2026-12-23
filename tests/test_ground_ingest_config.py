"""The write credential of a provider entry: a separate file, never the read bearer, and the provider is read-only without it."""
import pytest

from synapse.knowledge.ground.ingest_client import IngestClient
from synapse.knowledge.ground.router import RemoteProvider, from_file
from synapse.providers.secrets import ConfigError

FILE = """
[providers.p]
url = "http://127.0.0.1:9"
secret_file = "{read}"
judges = true
{write}

[[route]]
primary = "p"
"""


def secret(tmp_path, name, value):
    f = tmp_path / name
    f.write_text(value)
    f.chmod(0o600)
    return f


def build(tmp_path, write_value="write-value-456", with_write=True):
    read = secret(tmp_path, "read", "read-value-123")
    w = secret(tmp_path, "write", write_value)
    (tmp_path / "grounding.toml").write_text(FILE.replace("{read}", str(read)).replace("{write}", f'write_secret_file = "{w}"' if with_write else ""))
    return from_file(env={"KNOWLEDGE_GROUNDING_FILE": str(tmp_path / "grounding.toml")})


def test_an_entry_with_a_write_file_gets_a_write_client_and_one_without_is_read_only(tmp_path):
    assert isinstance(build(tmp_path).providers["p"].ingest, IngestClient)
    assert build(tmp_path, with_write=False).providers["p"].ingest is None


def test_a_write_token_equal_to_the_read_token_stops_the_start_without_naming_either(tmp_path):
    with pytest.raises(ConfigError) as e:
        build(tmp_path, write_value="read-value-123")
    assert "providers.p" in str(e.value) and "read-value-123" not in str(e.value)


def test_a_missing_write_file_stops_the_start_naming_the_entry(tmp_path):
    read = secret(tmp_path, "read", "read-value-123")
    (tmp_path / "grounding.toml").write_text(FILE.replace("{read}", str(read)).replace("{write}", 'write_secret_file = "/nope/write"'))
    with pytest.raises(ConfigError, match="providers.p"):
        from_file(env={"KNOWLEDGE_GROUNDING_FILE": str(tmp_path / "grounding.toml")})


def test_the_write_token_is_never_a_field_of_the_file(tmp_path):
    read = secret(tmp_path, "read", "read-value-123")
    (tmp_path / "grounding.toml").write_text(FILE.replace("{read}", str(read)).replace("{write}", 'write_token = "literal"'))
    with pytest.raises(ConfigError) as e:
        from_file(env={"KNOWLEDGE_GROUNDING_FILE": str(tmp_path / "grounding.toml")})
    assert "literal" not in str(e.value)


def test_a_provider_takes_documents_only_with_a_write_client_and_the_capability(tmp_path):
    p: RemoteProvider = build(tmp_path).providers["p"]
    assert p.takes_documents() is None   # capabilities not loaded yet: unknown, not read-only
    p.caps = {"supports": {"ingest": True}}
    assert p.takes_documents() is True
    p.caps = {"supports": {"ingest": False}}
    assert p.takes_documents() is False
    p.caps = {"supports": {}}
    assert p.takes_documents() is False
    ro = build(tmp_path, with_write=False).providers["p"]
    ro.caps = {"supports": {"ingest": True}}
    assert ro.takes_documents() is False
