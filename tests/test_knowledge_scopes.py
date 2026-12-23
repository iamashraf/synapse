"""The per-agent retrieval settings and the agent scope: the call-state agent label is the provider label, the settings are per scope."""
import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from knowledge_fakes import count_words
from pydantic import ValidationError
from test_knowledge_app import FakeCallState, auth
from test_output_check import agen, collect

from synapse.knowledge.app import create_app
from synapse.knowledge.check import KnowledgeCheck
from synapse.knowledge.ground.router import from_file
from synapse.knowledge.settings import RetrievalSettings, load_settings
from synapse.redteam.ground_fakes import FakeProvider, grounding, knowledge_app
from synapse.workers.output import checked_text


@pytest.fixture
def fake():
    f = FakeProvider()
    yield f
    f.close()


@pytest.fixture
def second():
    f = FakeProvider()
    yield f
    f.close()


def test_defaults():
    assert RetrievalSettings().model_dump() == {"top_k": 3, "temperature": None, "top_p": None}
    assert RetrievalSettings().model_kwargs() == {}


def test_a_file_that_still_holds_min_score_is_refused(tmp_path):
    f = tmp_path / "s.json"
    f.write_text('{"cards": {"top_k": 2, "min_score": 0.9}}')
    with pytest.raises(ValidationError, match="min_score"):
        load_settings(f)


@pytest.mark.parametrize("bad", [{"top_k": 0}, {"top_k": 7}, {"temperature": 1.5}, {"top_p": 0}, {"temperature": .2, "top_p": .9}, {"x": 1}])
def test_bad_settings_refused(bad):
    with pytest.raises(ValidationError):
        RetrievalSettings(**bad)


def test_settings_file_loads_and_validates(tmp_path):
    f = tmp_path / "s.json"
    f.write_text('{"cards": {"top_k": 1, "temperature": 0.2}}')
    assert load_settings(f)["cards"].model_kwargs() == {"temperature": 0.2}
    f.write_text('{"cards": {"top_k": 99}}')
    with pytest.raises(ValidationError):
        load_settings(f)


class AgentState(FakeCallState):
    """Call state naming an agent, as the real one does; `agent` None: names none."""
    agent: str | None = None

    def get_state(self, *a, **kw) -> dict:
        return super().get_state(*a, **kw) | ({} if self.agent is None else {"agent": self.agent})


def _client(tmp_path, fake, settings):
    c = TestClient(knowledge_app(tmp_path, fake, callstate=(state := AgentState()), settings=settings))
    c.callstate = state
    return c


def _post(c, agent, header=None):
    """Searches as `agent` (what call state names). `header` is the worker's X-Synapse-Agent claim, which must not matter."""
    c.callstate.agent = agent
    return c.post("/search", json={"call_id": "u", "query": "lost card complaint rate loans", "tier": "unverified"},
                  headers={**auth("u"), **({"X-Synapse-Agent": header} if header else {})}).json()


def _top_k(fake) -> int:   # top_k goes out as max_items
    return fake.calls[-1][1]["max_items"]


def test_service_applies_top_k_and_settings_per_agent(tmp_path, fake):
    c = _client(tmp_path, fake, {"cards": RetrievalSettings(top_k=1, temperature=0.2)})
    cards = _post(c, "cards")
    assert _top_k(fake) == 1 and cards["settings"] == {"temperature": 0.2}
    loans = _post(c, "loans")
    assert _top_k(fake) == 3 and loans["settings"] == {}


def test_an_invalid_call_state_agent_gets_the_shared_settings_and_no_agent_label(tmp_path, fake):
    c = _client(tmp_path, fake, {"cards": RetrievalSettings(top_k=1)})
    for bad in ("Cards", "cards;x", "cards loans", "../cards", "c" * 41, "1cards"):
        assert _post(c, bad)["settings"] == {}, bad
    assert (_top_k(fake), fake.calls[-1][1]["labels"]) == (3, ["public"])   # the repeats are served from the router's cache


def test_the_call_state_agent_picks_the_settings_and_the_label(tmp_path, fake):
    _post(_client(tmp_path, fake, {"cards": RetrievalSettings(top_k=1)}), "cards")
    assert _top_k(fake) == 1 and fake.calls[-1][1]["labels"] == ["public", "agent:cards"]


def test_a_header_never_chooses_the_scope_the_route_or_a_label(tmp_path, fake, second):
    """Call state names no agent: the X-Synapse-Agent claim must not pick settings, a route or a label."""
    path = Path(grounding(tmp_path, fake, second))   # p0 is the default route's primary
    path.write_text(path.read_text().replace("[[route]]", '[[route]]\nname = "cards"\nscope = ["cards"]\nprimary = "p1"\n\n[[route]]\nname = "default"', 1))
    c = TestClient(create_app(from_file(path), count_words, callstate=AgentState(), settings={"cards": RetrievalSettings(top_k=1)}))
    got = c.post("/search", json={"call_id": "u", "query": "lost card complaint rate loans", "tier": "unverified"},
                 headers={**auth("u"), "X-Synapse-Agent": "cards"}).json()
    assert got["settings"] == {} and len(fake.calls) == 1 and second.calls == [] and fake.calls[0][1]["labels"] == ["public"] and _top_k(fake) == 3


def test_search_is_logged_with_scope_and_top_k(tmp_path, fake, caplog):
    c = _client(tmp_path, fake, {})
    with caplog.at_level("INFO", logger="synapse.knowledge"):
        _post(c, "cards")
    assert "scope=cards top_k=3" in caplog.text and "lost card" not in caplog.text


VIS = {1: dict(passage_id="d#0", document="Doc", effective_date="2026-01-01", text="Freeze a lost card in the app.")}


def run(text, **kw):
    c = KnowledgeCheck(VIS, refusal="REFUSAL", partial="PARTIAL", disclosure="ADVICE", **kw)
    return "".join(collect(checked_text(agen([text]), [c])))


def test_an_uncited_answer_is_always_refused():
    assert run("You can freeze a lost card in the app.") == "REFUSAL"


@pytest.mark.parametrize("key, value", [("method", "fused"), ("chunk_tokens", 320), ("chunk_overlap", 60), ("embedding", "bge-small-en-v1.5"),
                                        ("answer_cache", True), ("cache_similarity", 0.95), ("citation_required", False),
                                        ("min_score", 0.9), ("never_a_setting", 1)])
def test_a_saved_file_with_any_key_that_is_not_a_setting_is_refused(tmp_path, key, value):
    f = tmp_path / "knowledge_settings.json"
    f.write_text(json.dumps({"general_help": {"top_k": 2, key: value}}))
    with pytest.raises(ValidationError, match=key):
        load_settings(f)


def _file_client(tmp_path, monkeypatch, fake, body):
    f = tmp_path / "ks.json"
    f.write_text(body)
    monkeypatch.setenv("KNOWLEDGE_SETTINGS", str(f))
    calls = []
    import synapse.knowledge.app as appmod
    real = appmod.load_settings
    monkeypatch.setattr(appmod, "load_settings", lambda *a: (calls.append(1), real(*a))[1])
    return _client(tmp_path, fake, None), f, calls


def _rewrite(f, body, ns):
    f.write_text(body)
    os.utime(f, ns=(ns, ns))


def test_unchanged_file_is_not_reloaded(tmp_path, monkeypatch, fake):
    c, f, calls = _file_client(tmp_path, monkeypatch, fake, '{"cards": {"top_k": 1}}')
    for _ in range(3):
        _post(c, "cards")
        assert _top_k(fake) == 1
    assert len(calls) == 1


def test_changed_file_takes_effect_on_next_search(tmp_path, monkeypatch, fake):
    c, f, calls = _file_client(tmp_path, monkeypatch, fake, '{"cards": {"top_k": 1}}')
    _post(c, "cards")
    assert _top_k(fake) == 1
    _rewrite(f, '{"cards": {"top_k": 2}}', 5_000_000_000)
    _post(c, "cards")
    assert _top_k(fake) == 2
    _post(c, "cards")
    assert len(calls) == 2


def test_bad_file_keeps_old_value_and_logs_fixed_warning(tmp_path, monkeypatch, fake, caplog):
    c, f, calls = _file_client(tmp_path, monkeypatch, fake, '{"cards": {"top_k": 1}}')
    for n, bad in enumerate(('{"cards": {"top_k": 99, "secret-marker": 1}', '{"cards": {"top_k": 99}}'), 1):
        _rewrite(f, bad, 5_000_000_000 * n)
        with caplog.at_level("WARNING", logger="synapse.knowledge"):
            _post(c, "cards")
    assert _top_k(fake) == 1
    assert "code=settings_reload_invalid" in caplog.text and "secret-marker" not in caplog.text and "99" not in caplog.text
    n = len(calls)
    _post(c, "cards")
    assert len(calls) == n


def test_missing_file_keeps_old_value(tmp_path, monkeypatch, fake):
    c, f, calls = _file_client(tmp_path, monkeypatch, fake, '{"cards": {"top_k": 1}}')
    f.unlink()
    _post(c, "cards")
    assert _top_k(fake) == 1
    assert len(calls) == 1
