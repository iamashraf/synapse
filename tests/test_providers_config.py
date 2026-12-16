import pytest

from second_agent import second_agent  # noqa: F401
from synapse.providers.config import ConfigError, load_config
from synapse.providers.roles import ROLES, parent_role, role_names_valid, subject_for

OPENAI = 'kind="openai"\nmodel="m"\nsecret_file="/x"\n'
COMPAT = 'kind="openai-compatible"\nmodel="m"\nbase_url="http://127.0.0.1:11434/v1"\n'


def write(tmp_path, text):
    p = tmp_path / "providers.toml"
    p.write_text(text)
    return p


def refused(tmp_path, text):
    with pytest.raises(ConfigError) as e:
        load_config(write(tmp_path, text))
    return str(e.value)


def test_default_file_loads_and_names_one_default():
    cfg = load_config()
    assert cfg.default == "claude" and cfg.providers["claude"].kind == "anthropic-login"
    assert cfg.providers["claude"].model == "claude-haiku-5-5" and cfg.providers["claude"].prices == "builtin"


def test_env_names_the_file(tmp_path):
    p = write(tmp_path, f'default="a"\n[providers.a]\n{COMPAT}')
    assert load_config(env={"SYNAPSE_PROVIDERS_FILE": str(p)}).default == "a"


def test_unknown_key_refused_naming_entry_and_field(tmp_path):
    msg = refused(tmp_path, f'default="a"\n[providers.a]\n{OPENAI}bogus=1\n')
    assert "providers.a" in msg and "bogus" in msg


@pytest.mark.parametrize("field", ["api_key", "key", "token", "password", "secret", "authorization"])
def test_secret_looking_field_refused_and_value_not_echoed(tmp_path, field):
    p = write(tmp_path, f'default="a"\n[providers.a]\nkind="openai"\nmodel="m"\n{field}="sk-SENTINEL-123"\n')
    with pytest.raises(ConfigError) as e:
        load_config(p)
    assert "secret_file" in str(e.value) and f"providers.a.{field}" in str(e.value)
    assert "SENTINEL" not in str(e.value) and "SENTINEL" not in repr(e.value)


@pytest.mark.parametrize("url", ["http://u:SENTINEL@h/v1", "https://h/v1?key=SENTINEL", "https://h/v1#SENTINEL",
                                 "ftp://h/v1", "http:///v1", "http://h:99999/v1"])
def test_url_with_userinfo_query_or_bad_form_refused_value_not_echoed(tmp_path, url):
    msg = refused(tmp_path, f'default="a"\n[providers.a]\nkind="openai-compatible"\nmodel="m"\nbase_url="{url}"\n')
    assert "providers.a.base_url" in msg and "SENTINEL" not in msg


@pytest.mark.parametrize("bad", ["", " m", "-m", "m\\n", "a b", "m" * 101, "m\\u0000"])
def test_bad_model_id_refused(tmp_path, bad):
    msg = refused(tmp_path, f'default="a"\n[providers.a]\nkind="openai-compatible"\nbase_url="http://h/v1"\n'
                            f'model="{bad}"\n')
    assert "providers.a.model" in msg


def test_good_model_ids_load(tmp_path):
    for m in ("llama3.2:3b", "meta/llama-3.1@q4", "gpt-5.1"):
        load_config(write(tmp_path, f'default="a"\n[providers.a]\nkind="openai-compatible"\nbase_url="http://h/v1"\n'
                                    f'model="{m}"\n'))


def test_openai_compatible_needs_base_url_and_openai_needs_secret_file(tmp_path):
    assert "base_url" in refused(tmp_path, 'default="a"\n[providers.a]\nkind="openai-compatible"\nmodel="m"\n')
    assert "secret_file" in refused(tmp_path, 'default="a"\n[providers.a]\nkind="openai"\nmodel="m"\n')
    assert "secret_file" in refused(tmp_path, 'default="a"\n[providers.a]\nkind="anthropic-key"\nmodel="m"\n')


def test_anthropic_login_refuses_base_url_and_secret_file(tmp_path):
    for extra in ('base_url="http://h/v1"', 'secret_file="/x"'):
        assert "providers.a" in refused(tmp_path, f'default="a"\n[providers.a]\nkind="anthropic-login"\nmodel="m"\n{extra}\n')


def test_role_must_name_known_provider_and_default_must_exist(tmp_path):
    assert "default" in refused(tmp_path, f'default="zzz"\n[providers.a]\n{COMPAT}')
    msg = refused(tmp_path, f'default="a"\n[providers.a]\n{COMPAT}[roles.summariser]\nprovider="nope"\n')
    assert "roles.summariser" in msg


def test_eval_subject_cannot_be_configured(tmp_path):
    msg = refused(tmp_path, f'default="a"\n[providers.a]\n{COMPAT}[roles."eval.subject"]\nprovider="a"\n')
    assert "eval.subject" in msg and "voice.<agent>" in msg


def test_unknown_role_refused(tmp_path):
    assert "nonsense" in refused(tmp_path, f'default="a"\n[providers.a]\n{COMPAT}[roles.nonsense]\nprovider="a"\n')
    assert "voice.No-body" in refused(tmp_path, f'default="a"\n[providers.a]\n{COMPAT}[roles."voice.No-body"]\nprovider="a"\n')


def test_known_role_names_are_valid():
    assert all(role_names_valid(r) for r in ("voice", "voice.lost_card", "voice.front_door", "observer.guardrail",
                                             "summariser", "eval.judge"))
    assert not role_names_valid("observer.mood") and not role_names_valid("eval.subject")
    assert parent_role("voice.lost_card") == "voice" and parent_role("observer.quality") == "observer"
    assert parent_role("summariser") is None


def test_fallback_cannot_repeat_the_primary_or_exceed_three(tmp_path):
    base = f'default="a"\n[providers.a]\n{COMPAT}[providers.b]\n{COMPAT}[providers.c]\n{COMPAT}[providers.d]\n{COMPAT}'
    assert "fallback" in refused(tmp_path, base + '[roles.voice]\nfallback=["a"]\n')
    assert "fallback" in refused(tmp_path, base + '[roles.voice]\nprovider="b"\nfallback=["b"]\n')
    assert "fallback" in refused(tmp_path, base + '[roles.voice]\nfallback=["b","c","d","a"]\n')
    assert load_config(write(tmp_path, base + '[roles.voice]\nfallback=["b","c","d"]\n')).roles["voice"].fallback == ["b", "c", "d"]


def test_oversize_file_refused(tmp_path):
    assert "bytes" in refused(tmp_path, "# " + "x" * 70_000)


def test_missing_and_malformed_file_refused(tmp_path):
    with pytest.raises(ConfigError):
        load_config(tmp_path / "none.toml")
    assert "TOML" in refused(tmp_path, "default = [")


def test_default_config_reproduces_todays_role_numbers():
    r = load_config().roles
    assert (r["summariser"].timeout_s, r["summariser"].retries) == (3.5, 1)
    assert (r["eval.judge"].timeout_s, r["eval.judge"].retries) == (30.0, 2)
    assert (r["simcaller"].timeout_s, r["simcaller"].retries) == (30.0, 2)
    assert (r["optimiser"].timeout_s, r["optimiser"].retries) == (30.0, 2)


def test_role_table_defaults_are_todays_numbers():
    assert (ROLES["summariser"].timeout_s, ROLES["summariser"].retries) == (3.5, 1)
    assert "compactor" not in ROLES  # compaction runs in code on the summariser role
    assert ROLES["voice"].timeout_s is None and ROLES["voice"].needs == {"streaming", "tools", "usage"}
    assert ROLES["eval.judge"].needs == {"forced_tool", "usage"} and not ROLES["eval.judge"].sees_caller_content
    assert ROLES["summariser"].sees_caller_content and ROLES["builder"].service == "studio-assistant"


def test_subject_for_follows_voice_role(tmp_path):
    cfg = load_config(write(tmp_path, f'default="a"\n[providers.a]\n{COMPAT}[providers.b]\n{COMPAT}'
                                      '[roles."voice.lost_card"]\nprovider="b"\n'))
    assert subject_for("lost_card", cfg) == "b"
    assert subject_for("front_door", cfg) == "a"
    cfg2 = load_config(write(tmp_path, f'default="a"\n[providers.a]\n{COMPAT}[providers.b]\n{COMPAT}'
                                       '[roles.voice]\nprovider="b"\n'))
    assert subject_for("lost_card", cfg2) == "b"


def test_speech_defaults_and_a_custom_section(tmp_path):
    base = f'default="a"\n[providers.a]\n{COMPAT}'
    assert load_config(write(tmp_path, base)).speech.model == "kokoro"
    cfg = load_config(write(tmp_path, base + '[speech]\nmodel="mlx/x"\nvoices=["v1","v2","v3"]\n'))
    assert cfg.speech.model == "mlx/x" and cfg.speech.voices == ["v1", "v2", "v3"]


@pytest.mark.parametrize("body", ['voices=[]', 'voices=["a","a"]', 'voices=["bad name"]', 'model="-x"', 'bogus=1'])
def test_a_bad_speech_section_is_refused(tmp_path, body):
    assert "speech" in refused(tmp_path, f'default="a"\n[providers.a]\n{COMPAT}[speech]\n{body}\n')


def test_config_sha_is_the_files_digest_and_none_when_unreadable(tmp_path):
    import hashlib

    from synapse.providers.config import config_sha
    f = tmp_path / "p.toml"
    f.write_bytes(b"x = 1\n")
    assert config_sha({"SYNAPSE_PROVIDERS_FILE": str(f)}) == hashlib.sha256(b"x = 1\n").hexdigest()
    assert config_sha({"SYNAPSE_PROVIDERS_FILE": str(tmp_path / "none.toml")}) is None


def test_shipped_voice_role_turns_thinking_off_and_its_entry_accepts_that():
    from synapse.providers.registry import Providers
    reg = Providers(load_config(), env={})
    r = reg.resolve("voice")
    assert r.thinking == "disabled"  # default thinking spent ~450 hidden tokens before the first spoken word
    assert reg._setting_problem("voice", r.entry_name, r, r.capabilities) is None
