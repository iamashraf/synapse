"""deploy/grounding.toml: the schema, its refusals (file, entry and field, never a value) and the start-up checks."""
import pytest

from synapse.knowledge.ground.config import DEFAULT_FILE, load_grounding
from synapse.knowledge.ground.router import from_file
from synapse.providers.secrets import ConfigError, SecretFileError

GOOD = """
[providers.citetrail]
url = "https://ground-relay:8720"
secret_file = "{token}"
server_name = "host.containers.internal"
timeout_s = 5.0
judges = true

[providers.citesearch]
url = "http://search.local:9000"
secret_file = "{token}"

[[route]]
name = "cards"
scope = ["support"]
tags = ["cards"]
primary = "citetrail"
fallback = ["citesearch"]

[[route]]
name = "general"
primary = "citetrail"
"""


@pytest.fixture
def token(tmp_path):
    t = tmp_path / "token"
    t.write_text("bearer-value-123")
    t.chmod(0o600)
    return t


def write(tmp_path, text, token=None):
    f = tmp_path / "grounding.toml"
    f.write_text(text.replace("{token}", str(token or "/x")))
    return f


def refusal(tmp_path, text, token=None) -> str:
    with pytest.raises(ConfigError) as e:
        load_grounding(write(tmp_path, text, token))
    return str(e.value)


def test_the_shipped_file_loads_with_citetrail_and_citemind_defined_and_the_default_route_citetrail_alone():
    cfg = load_grounding(DEFAULT_FILE)
    assert list(cfg.providers) == ["citetrail", "citemind"] and len(cfg.route) == 1 and cfg.route[0].primary == "citetrail" and cfg.route[0].fallback == []
    e = cfg.providers["citetrail"]
    assert (e.url, e.secret_file, e.server_name, e.peer, e.timeout_s) == \
        ("https://ground-relay:8720", "/run/secrets/knowledge_ground_token", "host.containers.internal", "ground-provider", 5.0)


def test_a_full_file_loads(tmp_path, token):
    cfg = load_grounding(write(tmp_path, GOOD, token))
    assert cfg.default_max_query_chars == 300 and cfg.providers["citesearch"].peer == "ground-provider"
    assert cfg.route[0].scope == ["support"] and cfg.route[0].fallback == ["citesearch"] and cfg.route[1].scope is None


def test_the_error_names_the_file_and_the_field_never_a_value(tmp_path):
    msg = refusal(tmp_path, GOOD.replace('timeout_s = 5.0', 'timeout_s = -7.25'))
    assert msg.startswith("grounding.toml: ") and "providers.citetrail.timeout_s" in msg and "-7.25" not in msg


def test_a_literal_token_field_is_refused_by_name_without_its_value(tmp_path):
    msg = refusal(tmp_path, GOOD.replace('timeout_s = 5.0', 'api_key = "sk-very-secret"'))
    assert "providers.citetrail.api_key" in msg and "secret_file" in msg and "sk-very-secret" not in msg
    assert "sk-very-secret" not in refusal(tmp_path, GOOD.replace('timeout_s = 5.0', 'token = "sk-very-secret"'))


@pytest.mark.parametrize("old,new,needle", [
    ('primary = "citetrail"\nfallback', 'primary = "nope"\nfallback', "route 1 names a provider that is not in providers"),
    ('fallback = ["citesearch"]', 'fallback = ["nope"]', "route 1 names a provider that is not in providers"),
    ('fallback = ["citesearch"]', 'fallback = ["citetrail"]', "route 1 repeats a provider"),
    ('fallback = ["citesearch"]', 'fallback = ["citesearch", "citesearch"]', "route 1 repeats a provider"),
    ('fallback = ["citesearch"]', 'fallback = ["a", "b", "c", "d"]', "route.0.fallback"),
    ('scope = ["support"]\n', 'scope = []\n', "route.0.scope"),
    ('tags = ["cards"]', 'tags = ["pizza"]', "route.0.tags"),
    ('server_name = "host.containers.internal"\n', 'server_name = "  "\n', "providers.citetrail.server_name"),
    ('url = "http://search.local:9000"', 'url = "http://search.local:9000"\nserver_name = "x"', "server_name needs an https url"),
    ('url = "http://search.local:9000"', 'url = "ftp://u:p@h"', "providers.citesearch.url"),
    ('timeout_s = 5.0', 'timeout_s = 5.0\nextra = 1', "providers.citetrail.extra"),
    ('timeout_s = 5.0', 'timeout_s = 5.0\npeer = "has space"', "providers.citetrail.peer"),
    ('timeout_s = 5.0', 'timeout_s = 5.0\npeer = "nobody"', "providers.citetrail.peer"),
    ('timeout_s = 5.0', 'timeout_s = 5.0\npeer = "agent"', "providers.citetrail.peer"),   # a client-only identity cannot serve
])
def test_refusals(tmp_path, old, new, needle):
    assert needle in refusal(tmp_path, GOOD.replace(old, new))


def test_an_unknown_peer_is_refused_without_its_name(tmp_path):
    msg = refusal(tmp_path, GOOD.replace('timeout_s = 5.0', 'timeout_s = 5.0\npeer = "nobody"'))
    assert msg.startswith("grounding.toml: ") and "nobody" not in msg and "stack identity" in msg


def test_a_route_may_not_name_an_unknown_provider_whatever_the_name(tmp_path):
    assert "secret-name" not in refusal(tmp_path, GOOD.replace('primary = "citetrail"\nfallback', 'primary = "secret-name"\nfallback'))


def test_exactly_one_default_route_and_it_comes_last(tmp_path):
    two_defaults = GOOD + '\n[[route]]\nname = "again"\nprimary = "citetrail"\n'
    assert "exactly one route has no scope and no tags" in refusal(tmp_path, two_defaults)
    no_default = GOOD.rsplit("[[route]]", 1)[0]
    assert "exactly one route has no scope and no tags" in refusal(tmp_path, no_default)
    first = '[[route]]\nname = "a"\nprimary = "citetrail"\n\n[[route]]\nname = "b"\nscope = ["support"]\nprimary = "citetrail"\n'
    assert "and it comes last" in refusal(tmp_path, GOOD.split("[[route]]")[0] + first)


def test_no_providers_or_no_routes_is_refused(tmp_path):
    assert "providers" in refusal(tmp_path, '[[route]]\nprimary = "x"\n')
    assert "route" in refusal(tmp_path, GOOD.split("[[route]]")[0])
    assert "providers" in refusal(tmp_path, "providers = {}\n[[route]]\nprimary = 'x'\n")


def test_a_missing_oversize_or_broken_file_is_refused_by_name(tmp_path):
    with pytest.raises(ConfigError, match="grounding.toml: cannot read the file"):
        load_grounding(tmp_path / "grounding.toml")
    assert "not valid TOML" in refusal(tmp_path, "[providers\n")
    assert "over" in refusal(tmp_path, "# " + "x" * 70_000)


# ---- start-up ----

def env_for(tmp_path, **kw):
    return {"KNOWLEDGE_GROUNDING_FILE": str(tmp_path / "grounding.toml"), **kw}


PLAIN = GOOD.replace('url = "https://ground-relay:8720"', 'url = "http://ground.local:8720"').replace('server_name = "host.containers.internal"\n', "")


def test_it_builds_one_provider_per_entry_with_the_entrys_peer_name_and_timeout(tmp_path, token):
    write(tmp_path, GOOD.replace('timeout_s = 5.0', 'timeout_s = 2.0\npeer = "stt"').replace("http://search.local:9000", "https://search.local:9000"), token)
    r = from_file(env=env_for(tmp_path, TLS_CLIENT_DIR="/x"))   # every entry is https here
    a, b = r.providers["citetrail"], r.providers["citesearch"]
    assert (a.client.peer, a.client.server_name, a.timeout_s, a.max_query_chars) == ("stt", "host.containers.internal", 2.0, 300)
    assert (b.client.peer, b.timeout_s) == ("ground-provider", None) and r.routes[0].fallback == ["citesearch"]
    assert a.client._token == "bearer-value-123"


def test_the_file_path_comes_from_the_environment_or_the_shipped_default(tmp_path, token, monkeypatch):
    write(tmp_path, PLAIN, token)
    assert set(from_file(env=env_for(tmp_path)).providers) == {"citetrail", "citesearch"}
    monkeypatch.setattr("synapse.knowledge.ground.router.DEFAULT_FILE", tmp_path / "grounding.toml")
    assert set(from_file(env={}).providers) == {"citetrail", "citesearch"}


def test_no_grounding_file_stops_the_start(tmp_path):
    with pytest.raises(ConfigError, match="grounding.toml: cannot read the file"):
        from_file(env=env_for(tmp_path))


def test_a_provider_timeout_above_the_search_budget_is_clamped_at_start_with_a_warning(tmp_path, token, caplog):
    from synapse.knowledge.ground.client import GRACE_S
    from synapse.knowledge.ground.router import SEARCH_BUDGET_S
    write(tmp_path, PLAIN.replace("timeout_s = 5.0", f"timeout_s = {SEARCH_BUDGET_S + 10}"), token)
    with caplog.at_level("WARNING", logger="synapse.knowledge.ground"):
        r = from_file(env=env_for(tmp_path))
    assert r.providers["citetrail"].timeout_s == pytest.approx(SEARCH_BUDGET_S - GRACE_S)
    assert "providers.citetrail" in caplog.text and "KNOWLEDGE_TIMEOUT_S" in caplog.text
    assert r.providers["citesearch"].timeout_s is None   # none set: nothing to clamp, nothing logged for it
    assert caplog.text.count("clamped") == 1


def test_a_provider_timeout_inside_the_budget_is_kept_and_silent(tmp_path, token, caplog):
    write(tmp_path, PLAIN.replace("timeout_s = 5.0", "timeout_s = 0.75"), token)
    with caplog.at_level("WARNING", logger="synapse.knowledge.ground"):
        assert from_file(env=env_for(tmp_path)).providers["citetrail"].timeout_s == 0.75
    assert "clamped" not in caplog.text


def test_the_shipped_timeouts_agree_the_compose_budget_reaches_the_providers_timeout(monkeypatch):
    """deploy/compose.yaml's KNOWLEDGE_TIMEOUT_S default is the code default, and less the reply's 0.2 s and the client's grace it
    covers grounding.toml's timeout_s."""
    import re
    from pathlib import Path

    from synapse.knowledge.ground.client import GRACE_S
    from synapse.knowledge.timeout import knowledge_timeout_s
    text = (Path(__file__).resolve().parents[1] / "deploy" / "compose.yaml").read_text()
    defaults = {float(m) for m in re.findall(r"KNOWLEDGE_TIMEOUT_S: [$][{]KNOWLEDGE_TIMEOUT_S:-([0-9.]+)[}]", text)}
    assert len(defaults) == 1   # knowledge and the agent read the same value
    monkeypatch.delenv("KNOWLEDGE_TIMEOUT_S", raising=False)
    assert defaults == {knowledge_timeout_s()}   # one default: a run outside compose (the eval gate) gets the same budget
    assert defaults.pop() - 0.2 - GRACE_S >= load_grounding(DEFAULT_FILE).providers["citetrail"].timeout_s


def test_an_https_entry_on_a_stack_with_no_client_certificates_stops_the_start(tmp_path, token):
    write(tmp_path, GOOD, token)
    with pytest.raises(ConfigError, match=r"grounding.toml: providers.citetrail: an https URL needs client certificates") as e:
        from_file(env=env_for(tmp_path))
    assert "ground-relay" not in str(e.value) and "\n" not in str(e.value)


def test_a_plain_http_url_under_require_tls_stops_the_start(tmp_path, token):
    write(tmp_path, PLAIN, token)
    with pytest.raises(ConfigError, match=r"grounding.toml: providers.citetrail: a plain http URL is refused: this stack uses mutual TLS") as e:
        from_file(env=env_for(tmp_path, SYNAPSE_REQUIRE_TLS="1"))
    assert "ground.local" not in str(e.value)


def test_a_plain_http_url_is_refused_whenever_the_stack_has_client_certificates(tmp_path, token):
    write(tmp_path, PLAIN, token)
    with pytest.raises(ConfigError, match=r"grounding.toml: providers.citetrail: a plain http URL is refused: this stack uses mutual TLS") as e:
        from_file(env=env_for(tmp_path, TLS_CLIENT_DIR="/x"))
    assert "ground.local" not in str(e.value)


def test_an_open_or_missing_token_file_names_the_entry_not_the_value(tmp_path, token):
    write(tmp_path, PLAIN, token)
    token.chmod(0o644)
    with pytest.raises(SecretFileError, match="grounding.toml providers.citetrail") as e:
        from_file(env=env_for(tmp_path))
    assert "bearer-value-123" not in str(e.value)


def test_a_provider_that_is_down_does_not_stop_the_start(tmp_path, token):
    write(tmp_path, PLAIN.replace("http://ground.local:8720", "http://127.0.0.1:9"), token)
    assert from_file(env=env_for(tmp_path)).providers["citetrail"].caps is None   # nothing contacted it


def test_a_relative_secret_file_is_read_from_the_repo_root_not_the_working_directory(tmp_path, token, monkeypatch):
    write(tmp_path, PLAIN.replace(f'secret_file = "{token}"', 'secret_file = "token"'), token)
    monkeypatch.chdir("/")
    monkeypatch.setattr("synapse.knowledge.ground.router.REPO_ROOT", tmp_path)
    assert from_file(env=env_for(tmp_path)).providers["citetrail"].client._token == "bearer-value-123"


HOST_FILE = DEFAULT_FILE.with_name("grounding.host.toml")


def test_the_host_file_is_the_shipped_file_reached_from_the_host():
    """scripts/eval_gate.py on the host: the same providers, routes, names, peers and timeouts; only the url and the token path differ."""
    host, shipped = load_grounding(HOST_FILE), load_grounding(DEFAULT_FILE)
    assert host.route == shipped.route and host.default_max_query_chars == shipped.default_max_query_chars
    differ = {"url", "secret_file", "write_secret_file", "write_tls_dir"}   # the container's paths against the host's
    assert {n: e.model_dump(exclude=differ) for n, e in host.providers.items()} == {n: e.model_dump(exclude=differ) for n, e in shipped.providers.items()}
    e = host.providers["citetrail"]
    assert (e.url, e.secret_file) == ("https://127.0.0.1:8720", ".secrets/knowledge/ground_token")
    assert (e.write_secret_file, e.write_tls_dir) == (".secrets/knowledge/ground_write_token", ".pki/live/knowledge-ingest-client")   # both from the repo root
    assert bool(e.write_secret_file) == bool(shipped.providers["citetrail"].write_secret_file) and bool(e.write_tls_dir) == bool(shipped.providers["citetrail"].write_tls_dir)
