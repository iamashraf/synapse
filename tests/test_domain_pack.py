"""The knowledge domain pack: built-in values when none is named, a named bad pack refused with its file and key, a stable hash,
a non-default tag set through the answer record, and the drift pins between code and the seed prompts."""
import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from synapse.knowledge import answers, domain_pack
from synapse.knowledge.answerlog import AnswerLog, AnswerRecord
from synapse.knowledge.check import _DECLINE
from synapse.knowledge.doc_routes import UploadBody
from synapse.knowledge.domain_pack import ALIASES_ENV, DEFAULT, PACK_ENV, DomainPackError, load
from synapse.knowledge.passages import DOMAIN_TAGS
from synapse.studio.frozen import FROZEN_LIBRARY
from synapse.workers.knowledge_search import SEARCH_SUBJECT, SEARCH_TOOL_DOC, Searching

AGENTS = Path(__file__).resolve().parents[1] / "seed" / "sample-bank" / "studio" / "agent"


@pytest.fixture(autouse=True)
def fresh():
    domain_pack.active.cache_clear()
    answers._aliases.cache_clear()
    yield
    domain_pack.active.cache_clear()
    answers._aliases.cache_clear()


def pack(tmp_path, body, name="domain_pack.json") -> Path:
    p = tmp_path / name
    p.write_text(body if isinstance(body, str) else json.dumps(body))
    return p


def test_no_pack_named_is_the_built_in_values():
    assert load({}) is DEFAULT and DEFAULT.tags == DOMAIN_TAGS and len(DOMAIN_TAGS) == 10
    assert DEFAULT.aliases_path is None and DEFAULT.sha256 == "" and domain_pack.tags() == DOMAIN_TAGS


def test_a_pack_replaces_the_tags_and_its_hash_is_stable(tmp_path):
    a = load({PACK_ENV: str(pack(tmp_path, {"tags": ["billing", "plans"]}, "a.json"))})
    b = load({PACK_ENV: str(pack(tmp_path, '{ "tags" : ["plans", "billing"] }', "b.json"))})
    c = load({PACK_ENV: str(pack(tmp_path, {"tags": ["billing"]}, "c.json"))})
    assert a.tags == {"billing", "plans"} and re.fullmatch(r"[0-9a-f]{64}", a.sha256)
    assert a.sha256 == b.sha256 != c.sha256   # canonical: spacing and tag order never change it, content does


def test_an_alias_file_alone_is_hashed_by_its_content_and_logged_by_its_path(tmp_path, monkeypatch, caplog):
    p = pack(tmp_path, {"aliases": {"plann": "Plan"}, "products": ["Plan"]}, "a.json")
    first = load({ALIASES_ENV: str(p)})
    assert re.fullmatch(r"[0-9a-f]{64}", first.sha256) and first.aliases_path == p and first.tags == DOMAIN_TAGS
    pack(tmp_path, {"aliases": {"plann": "Planet"}, "products": []}, "a.json")
    assert load({ALIASES_ENV: str(p)}).sha256 != first.sha256   # an edited alias file changes the hash
    monkeypatch.setenv(ALIASES_ENV, str(p))
    with caplog.at_level(logging.INFO, logger="synapse.knowledge"):
        domain_pack.active()
    assert caplog.messages == [f"domain pack source=built-in aliases={p} sha256={load({ALIASES_ENV: str(p)}).sha256} tags=10"]


@pytest.mark.parametrize("body, key", [
    ('{"tags": ["fees"],', "not valid JSON"),
    ("[]", "must be a JSON object"),
    ({"tags": ["fees"], "products": []}, "'products': unknown section"),
    ({"version": 2}, "version: must be 1"),
    ({"version": "1"}, "version: must be 1"),
    ({"version": True}, "version: must be 1"),
    ({"tags": []}, "tags: must be a list"),
    ({"tags": "fees"}, "tags: must be a list"),
    ({"tags": [f"t{i}" for i in range(33)]}, "tags: must be a list"),
    ({"tags": ["fees", "Fees"]}, "tags[1]: must be a lowercase slug"),
    ({"tags": ["a, b"]}, "tags[0]: must be a lowercase slug"),
    ({"tags": ["fees\nevil: x"]}, "tags[0]: must be a lowercase slug"),
    ({"tags": ["x" * 33]}, "tags[0]: must be a lowercase slug"),
    ({"tags": ["fees", "fees"]}, "tags[1]: repeats"),
    ({"aliases_path": ""}, "aliases_path: must be a non-empty path"),
    ({"aliases_path": "missing.json"}, "aliases_path: "),
])
def test_a_named_bad_pack_is_refused_with_its_file_and_key(tmp_path, body, key):
    p = pack(tmp_path, body)
    with pytest.raises(DomainPackError) as e:
        load({PACK_ENV: str(p)})
    assert str(p) in str(e.value) and key in str(e.value)


def test_version_1_is_allowed_and_not_in_the_hash(tmp_path):
    a = load({PACK_ENV: str(pack(tmp_path, {"tags": ["billing"]}, "a.json"))})
    b = load({PACK_ENV: str(pack(tmp_path, {"version": 1, "tags": ["billing"]}, "b.json"))})
    assert b.tags == {"billing"} and a.sha256 == b.sha256   # the hash covers what is in effect, not the file format


def test_the_answer_record_holds_a_pack_of_the_most_tags_allowed(tmp_path, monkeypatch):
    many = [f"t{i}" for i in range(domain_pack.MAX_TAGS)]
    assert len(many) == 32
    monkeypatch.setenv(PACK_ENV, str(pack(tmp_path, {"tags": many})))
    domain_pack.active.cache_clear()
    assert rec(tags=many, searched_tags=many).tags == many
    with pytest.raises(ValidationError):
        rec(tags=[*many, "t0"])


def test_the_default_config_reads_no_file_and_keeps_todays_values(monkeypatch):
    from synapse.console.documents_models import TAGS
    monkeypatch.delenv(PACK_ENV, raising=False)
    monkeypatch.delenv(ALIASES_ENV, raising=False)
    def no_read(*a, **k):
        raise AssertionError("the default config read a file")
    monkeypatch.setattr(Path, "read_text", no_read)
    assert domain_pack.active() is DEFAULT
    monkeypatch.undo()
    assert DEFAULT.tags == DOMAIN_TAGS == set(TAGS) and len(DOMAIN_TAGS) == 10
    assert DEFAULT.aliases_path is None and DEFAULT.sha256 == "" and DEFAULT.source == ""
    assert rec(tags=sorted(DOMAIN_TAGS), searched_tags=sorted(DOMAIN_TAGS)).tags == sorted(DOMAIN_TAGS)
    assert answers.search_query("Premiere") == "Premier"   # answers.ALIASES_PATH, the built-in file


def test_a_named_pack_that_is_missing_is_refused(tmp_path):
    with pytest.raises(DomainPackError, match="cannot be read"):
        load({PACK_ENV: str(tmp_path / "nope.json")})


@pytest.mark.parametrize("alias_body", ["{", '{"aliases": {"x": 1}, "products": []}', '{"aliases": {}}', "[]"])
def test_a_named_alias_file_that_is_missing_or_invalid_is_refused(tmp_path, alias_body):
    with pytest.raises(DomainPackError, match=ALIASES_ENV):
        load({ALIASES_ENV: str(tmp_path / "missing.json")})
    bad = pack(tmp_path, alias_body, "aliases.json")
    with pytest.raises(DomainPackError) as e:
        load({ALIASES_ENV: str(bad)})
    assert ALIASES_ENV in str(e.value) and str(bad) in str(e.value)
    with pytest.raises(DomainPackError) as e:
        load({PACK_ENV: str(pack(tmp_path, {"aliases_path": "aliases.json"}))})
    assert "domain_pack.json: aliases_path" in str(e.value)


def test_an_alias_file_from_the_pack_or_the_env_reaches_the_search_query(tmp_path, monkeypatch):
    pack(tmp_path, {"aliases": {"plann": "Plan"}, "products": ["Plan"]}, "a.json")
    pack(tmp_path, {"aliases": {"plann": "Planet"}, "products": []}, "b.json")
    monkeypatch.setenv(PACK_ENV, str(pack(tmp_path, {"aliases_path": "a.json"})))
    assert answers.search_query("the plann fee") == "the Plan fee"
    monkeypatch.setenv(ALIASES_ENV, str(tmp_path / "b.json"))   # the env wins over the pack
    domain_pack.active.cache_clear()
    answers._aliases.cache_clear()
    assert answers.search_query("the plann fee") == "the Planet fee"


def test_no_alias_file_named_reads_the_built_in_one():
    assert answers.search_query("What does the Premiere account cost") == "What does the Premier account cost"


def test_outside_the_knowledge_service_a_bad_pack_is_an_error_and_the_built_in_values(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv(PACK_ENV, str(pack(tmp_path, {"tags": ["fees"], "extra": 1})))
    with caplog.at_level(logging.INFO, logger="synapse.knowledge"):
        assert domain_pack.active() is DEFAULT
    assert [r.levelno for r in caplog.records] == [logging.ERROR] and "'extra': unknown section" in caplog.text
    assert answers.search_query("Premiere") == "Premier"


def test_the_knowledge_service_does_not_start_on_a_bad_pack(tmp_path, monkeypatch):
    from synapse.knowledge import __main__ as service
    monkeypatch.setattr(service, "configure_logging", lambda: None)
    monkeypatch.setattr(service, "check_secret_env", lambda: None)
    p = pack(tmp_path, {"products": []})
    monkeypatch.setenv(PACK_ENV, str(p))
    with pytest.raises(SystemExit) as e:
        service.main()
    assert str(e.value) == f"knowledge: {p}: 'products': unknown section; allowed: aliases_path, tags"


def test_a_good_pack_logs_its_hash_once(tmp_path, monkeypatch, caplog):
    p = pack(tmp_path, {"tags": ["billing"]})
    monkeypatch.setenv(PACK_ENV, str(p))
    with caplog.at_level(logging.INFO, logger="synapse.knowledge"):
        sha = domain_pack.active().sha256
        domain_pack.active()
    assert caplog.messages == [f"domain pack source={p} aliases=built-in sha256={sha} tags=1"]


def rec(**kw) -> AnswerRecord:
    base = dict(answer_id="a" * 32, call_id="c" * 32, agent="products_loans", question="q", passages=[], cited=[], spoken="s",
                status="cited", failures=[], checks={"citation": "pass", "figures": "pass", "advice": "pass", "currency": "pass"},
                model_calls=1, tokens={"input": 1, "cache_read": 0, "cache_creation": 0, "output": 1}, first_text_ms=1, total_ms=2,
                created_at=datetime.now(UTC).isoformat())
    return AnswerRecord(**{**base, **kw})


def test_a_non_default_tag_set_validates_and_loads_through_the_answer_record(tmp_path, monkeypatch):
    log = AnswerLog(tmp_path / "a.db")
    log.add(rec(answer_id="b" * 32, tags=["fees"], searched_tags=["cards"]))   # written under the built-in set
    monkeypatch.setenv(PACK_ENV, str(pack(tmp_path, {"tags": ["billing", "plans"]})))
    domain_pack.active.cache_clear()
    log.add(rec(tags=["billing"], searched_tags=["plans", "billing"]))
    assert log.get("a" * 32)["tags"] == ["billing"] and log.get("a" * 32)["searched_tags"] == ["plans", "billing"]
    assert log.get("b" * 32)["tags"] == ["fees"]   # a stored row is read as written, never re-checked against the pack
    with pytest.raises(ValidationError):
        rec(tags=["fees"])
    with pytest.raises(ValidationError):
        UploadBody(filename="x.md", content_b64="", audience="public", tags=["billing", "plans", "plans"])   # more than the set holds


def test_the_built_in_set_still_refuses_an_unknown_tag_and_an_eleventh():
    with pytest.raises(ValidationError):
        rec(tags=["billing"])
    UploadBody(filename="x.md", content_b64="", audience="public", tags=["fees"] * 10)
    with pytest.raises(ValidationError):
        UploadBody(filename="x.md", content_b64="", audience="public", tags=["fees"] * 11)


def _decline_texts() -> dict[str, str]:
    """Every text that tells the model how to say it has no answer: frozen cite_passages and each seed agent that may search."""
    out = {"frozen:cite_passages": FROZEN_LIBRARY["cite_passages"]}
    for f in sorted(AGENTS.glob("*.json")):
        a = json.loads(f.read_text())
        if "search_knowledge" in a.get("grants", []):
            out[f.stem] = a["prompt"]["role"]
    return out


def test_the_decline_check_matches_the_wording_every_prompt_asks_for():
    texts = _decline_texts()
    assert {"frozen:cite_passages", "products_loans", "general_help"} <= set(texts)
    for name, text in texts.items():
        asked = re.findall(r"say (?:only )?(?:that )?you (do not|don't) have (that|this) information", text)
        assert asked, f"{name}: no decline wording found; check.py _DECLINE must match what the prompt asks for"
        for verb, what in asked:
            spoken = f"I {verb} have {what} information."
            assert _DECLINE.fullmatch(spoken), f"{name}: {spoken!r} is not matched by check.py _DECLINE"


def test_the_search_tool_names_one_subject_and_the_seed_prompts_name_the_same():
    tool = Searching.search_knowledge
    assert tool.__doc__ == SEARCH_TOOL_DOC and f"a question about {SEARCH_SUBJECT}.\n" in SEARCH_TOOL_DOC   # the docstring is built from it
    assert tool.info.description.startswith(f"Search the reference documents. Call it when you have no passages for a question about {SEARCH_SUBJECT}.")
    assert f"a question about {SEARCH_SUBJECT}," in FROZEN_LIBRARY["cite_passages"]
    roles = {f.stem: json.loads(f.read_text())["prompt"]["role"] for f in AGENTS.glob("*.json")}
    assert f"about {SEARCH_SUBJECT}'s" in roles["products_loans"] and f"the phone for {SEARCH_SUBJECT}" in roles["front_door"]
