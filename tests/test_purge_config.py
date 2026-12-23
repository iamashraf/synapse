"""The purge credential of a provider entry: a third file that must differ from the other two, and one that needs the write fields."""
import pytest

from synapse.knowledge.ground import purge_clients
from synapse.knowledge.ground.purge_client import PurgeClient
from synapse.providers.secrets import ConfigError

FILE = """
[providers.p]
url = "http://127.0.0.1:9"
secret_file = "{read}"
judges = true
{extra}

[[route]]
primary = "p"
"""


def secret(tmp_path, name, value):
    f = tmp_path / name
    f.write_text(value)
    f.chmod(0o600)
    return str(f)


def build(tmp_path, purge="purge-value-789", write="write-value-456", with_write=True, with_purge=True):
    extra = (f'write_secret_file = "{secret(tmp_path, "write", write)}"\n' if with_write else "") + (f'purge_secret_file = "{secret(tmp_path, "purge", purge)}"' if with_purge else "")
    (tmp_path / "grounding.toml").write_text(FILE.replace("{read}", secret(tmp_path, "read", "read-value-123")).replace("{extra}", extra))
    return purge_clients.build(env={"KNOWLEDGE_GROUNDING_FILE": str(tmp_path / "grounding.toml")})


def test_an_entry_with_a_purge_file_gets_a_purge_client_and_one_without_gets_none(tmp_path):
    assert isinstance(build(tmp_path)["p"], PurgeClient)
    assert build(tmp_path, with_purge=False) == {}


@pytest.mark.parametrize("same", ["read-value-123", "write-value-456"])
def test_a_purge_token_equal_to_another_token_stops_the_start_without_naming_a_value(tmp_path, same):
    with pytest.raises(ConfigError) as e:
        build(tmp_path, purge=same)
    assert "providers.p" in str(e.value) and same not in str(e.value)


def test_a_purge_file_without_a_write_file_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="purge_secret_file needs write_secret_file"):
        build(tmp_path, with_write=False)


TWO = """
[providers.p]
url = "http://127.0.0.1:9"
secret_file = "{read}"
judges = true
write_secret_file = "{write}"
purge_secret_file = "{purge}"

[providers.q]
url = "http://127.0.0.1:10"
secret_file = "{qread}"
write_secret_file = "{qwrite}"
purge_secret_file = "{qpurge}"

[[route]]
primary = "p"
fallback = ["q"]
"""


def two(tmp_path, qpurge="q-purge-value-0", qread="q-read-value-000", host=None):
    env = {"KNOWLEDGE_GROUNDING_FILE": str(tmp_path / "grounding.toml")}
    if host:
        env["KNOWLEDGE_WRITE_TOKEN_FILE"] = secret(tmp_path, "host-write", host)
    names = {"read": "p-read-value-000", "write": "p-write-value-00", "purge": "p-purge-value-00", "qread": qread, "qwrite": "q-write-value-00", "qpurge": qpurge}
    (tmp_path / "grounding.toml").write_text(TWO.format(**{k: secret(tmp_path, k, v) for k, v in names.items()}))
    return purge_clients.build(env=env)


def test_every_purge_token_may_be_its_own_and_the_build_names_a_client_per_entry(tmp_path):
    assert set(two(tmp_path)) == {"p", "q"}


@pytest.mark.parametrize(("kw", "what"), [({"qpurge": "p-read-value-000"}, "providers.p read"), ({"qpurge": "p-write-value-00"}, "providers.p write"),
                                          ({"qpurge": "p-purge-value-00"}, "also providers.q purge"), ({"qread": "q-purge-value-0"}, "providers.q read")])
def test_a_purge_token_equal_to_any_other_providers_token_stops_the_start(tmp_path, kw, what):
    with pytest.raises(ConfigError) as e:
        two(tmp_path, **kw)
    assert what in str(e.value) and not any(v in str(e.value) for v in kw.values())


def test_a_purge_token_equal_to_the_hosts_own_write_bearer_stops_the_start(tmp_path):
    with pytest.raises(ConfigError, match="KNOWLEDGE_WRITE_TOKEN_FILE"):
        two(tmp_path, qpurge="x" * 40, host="x" * 40)   # the host's own bearer must be long enough to count as one
