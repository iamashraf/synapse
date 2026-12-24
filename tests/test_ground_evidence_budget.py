"""Evidence budget (contract v0.5, consumer side): a provider that declares supports.evidence_budget is sent max_evidence_chars and its evidence is
never trimmed again; any other provider is asked and trimmed as before. Feature-detected from the capabilities, never from a name or the contract number."""
import asyncio
import json
from pathlib import Path

import pytest

from synapse.knowledge.app import response_body
from synapse.knowledge.ground import mapping
from synapse.knowledge.ground import router as gr
from synapse.knowledge.ground.client import GroundClient
from synapse.knowledge.ground.config import EVIDENCE_CHARS, Route
from synapse.knowledge.quote import format_passages
from synapse.knowledge.result import SearchResult
from synapse.knowledge.settings import RetrievalSettings
from synapse.knowledge.trim import PASSAGE_TOKEN_CAP, trim_passage
from synapse.redteam.ground_fakes import CAPS, FakeProvider, Reply, body, count_words, ev

SIZED_CAPS = CAPS | {"contract": "0.5", "supports": {"evidence_budget": True}, "limits": {"max_query_chars": 300, "evidence_chars_per_token": 4}}
ASK = gr.Ask("what does a SWIFT payment cost", "unverified", None, "shared", RetrievalSettings())
LONG = " ".join(f"Sentence {i} says a SWIFT payment costs {i} pounds." for i in range(120))   # far over PASSAGE_TOKEN_CAP words
DATA = json.loads((Path(__file__).parent / "fixtures" / "conformance_evidence_figures.json").read_text(encoding="utf-8"))


@pytest.fixture
def fakes():
    made = [FakeProvider(), FakeProvider()]
    yield made
    for f in made:
        f.close()


def router(*pairs, **kw) -> gr.GroundRouter:
    """pairs: (name, fake); the first is the primary, the rest its fallbacks."""
    providers = {n: gr.RemoteProvider(n, GroundClient(f.url, "secret-token"), judges=True, **kw) for n, f in pairs}
    names = [n for n, _ in pairs]
    return gr.GroundRouter(providers, [Route(primary=names[0], fallback=names[1:])])


def search(r, ask=ASK):
    return asyncio.run(r.search(ask, 3.0))


def test_budget_sent_only_to_the_provider_that_declares_it(fakes):
    sized, plain = fakes
    sized.caps = Reply(payload=SIZED_CAPS)
    sized.reply = plain.reply = Reply(payload=body(evidence=[ev(text=LONG, exceeds_budget=True)]))
    a, b = search(router(("a", sized))), search(router(("b", plain)))
    assert sized.calls[-1][1]["max_evidence_chars"] == EVIDENCE_CHARS == 1280
    assert "max_evidence_chars" not in plain.calls[-1][1] and "max_evidence_tokens" not in sized.calls[-1][1]
    assert (a.budget, b.budget) == (1280, None)
    (pa, _), = a.result.passages
    (pb, _), = b.result.passages
    assert pa.sized and not pb.sized
    sized_text = response_body(a.result, ASK.query, count_words)["passages"][0]["text"]
    plain_text = response_body(b.result, ASK.query, count_words)["passages"][0]["text"]
    assert sized_text == LONG   # longer than PASSAGE_TOKEN_CAP, still whole
    assert plain_text == trim_passage(LONG, ASK.query, PASSAGE_TOKEN_CAP, count_words) and len(plain_text.split()) <= PASSAGE_TOKEN_CAP


def test_configured_budget_is_sent_and_changes_the_cache_key(fakes):
    sized, _ = fakes
    sized.caps = Reply(payload=SIZED_CAPS)
    r1, r2 = router(("a", sized), evidence_chars=640), router(("a", sized), evidence_chars=1280)
    search(r1)
    search(r2)
    assert [c[1]["max_evidence_chars"] for c in sized.calls] == [640, 1280]
    assert r1._key(r1.providers["a"], ASK) != r2._key(r2.providers["a"], ASK)


def test_exceeds_budget_is_never_trimmed_and_flags_are_carried(fakes):
    sized, _ = fakes
    sized.caps = Reply(payload=SIZED_CAPS)
    sized.reply = Reply(payload=body(evidence=[ev(text=LONG, evidence_truncated=True, exceeds_budget=True)]))
    served = search(router(("a", sized)))
    (p, _), = served.result.passages
    assert (p.sized, p.evidence_truncated, p.exceeds_budget) == (True, True, True)
    assert response_body(served.result, ASK.query, count_words)["passages"][0]["text"] == LONG


@pytest.mark.parametrize("junk", [None, "yes", 1, [], {"a": 1}])
def test_garbage_budget_flags_never_break_the_reply(junk):
    raw = json.dumps(body(evidence=[ev(evidence_truncated=junk, exceeds_budget=junk)])).encode()
    (p, _), = mapping.parse(raw, frozenset({"public"}), 3, False, "fake", budget=1280).result.passages
    assert p.sized and not p.evidence_truncated and not p.exceeds_budget


def test_flags_ignored_when_no_budget_was_sent():
    raw = json.dumps(body(evidence=[ev(evidence_truncated=True, exceeds_budget=True)])).encode()
    (p, _), = mapping.parse(raw, frozenset({"public"}), 3, False, "fake").result.passages
    assert (p.sized, p.evidence_truncated, p.exceeds_budget) == (False, False, False)


@pytest.mark.parametrize(("contract", "usable"), [("0.5", True), ("0.4", True), ("1.0", False)])
def test_contract_major_zero_accepted_other_major_refused(fakes, contract, usable):
    sized, _ = fakes
    sized.caps = Reply(payload=SIZED_CAPS | {"contract": contract})
    p = router(("a", sized)).providers["a"]
    asyncio.run(p.refresh_caps())
    assert p.usable() is usable and p.budget_sized()


def test_flag_must_be_true_not_truthy(fakes):
    sized, _ = fakes
    sized.caps = Reply(payload=SIZED_CAPS | {"supports": {"evidence_budget": "true"}})
    search(router(("a", sized)))
    assert "max_evidence_chars" not in sized.calls[-1][1]


def test_real_v05_capabilities_are_accepted_and_sized(fakes):
    """citetrail's own 0.5 capabilities body, verbatim (fixtures/ground_capabilities_0.5.json)."""
    real = json.loads((Path(__file__).parent / "fixtures" / "ground_capabilities_0.5.json").read_text(encoding="utf-8"))
    sized, _ = fakes
    sized.caps = Reply(payload=real)
    sized.reply = Reply(payload=body(evidence=[ev(text="x" * 381, evidence_truncated=False)]))   # the shape citetrail sent for 1280: a whole 381-char section
    r = router(("a", sized))
    p = r.providers["a"]
    asyncio.run(p.refresh_caps())
    assert p.usable() and p.budget_sized() and p.sent_budget() == 1280
    (got, _), = search(r).result.passages
    assert sized.calls[-1][1]["max_evidence_chars"] == 1280 and got.sized and not got.evidence_truncated and not got.exceeds_budget


def test_grounding_file_key_default_and_refusal(tmp_path, fakes):
    from synapse.knowledge.ground.config import load_grounding
    from synapse.providers.secrets import ConfigError
    from synapse.redteam.ground_fakes import grounding
    path = Path(grounding(tmp_path, fakes[0]))
    assert load_grounding(path).providers["p0"].max_evidence_chars == 1280
    path.write_text(path.read_text().replace("judges = true\n", "judges = true\nmax_evidence_chars = 640\n", 1))
    assert gr.from_file(path).providers["p0"].evidence_chars == 640
    path.write_text(path.read_text().replace("max_evidence_chars = 640", "max_evidence_chars = 0"))
    with pytest.raises(ConfigError, match="providers.p0.max_evidence_chars"):
        load_grounding(path)


@pytest.mark.parametrize("fx", DATA["fixtures"], ids=lambda f: f["id"])
def test_conformance_fixture_sized_evidence_reaches_the_prompt_untouched(fx):
    raw = json.dumps(body(evidence=[ev(text=fx["evidence_text"])])).encode()
    result = mapping.parse(raw, frozenset({"public"}), 3, False, "fake", budget=len(fx["evidence_text"])).result   # a budget the text fits: sized
    text = response_body(result, fx["question"], count_words, cap=1)["passages"][0]["text"]   # a cap of 1 would cut anything it touched
    assert text == mapping.normalise(fx["evidence_text"])
    block = format_passages([{"passage_id": fx.get("document_id", fx["id"]), "heading_path": fx["id"], "text": text}]).text
    assert text in block and all(" ".join(e.casefold().split()) in " ".join(block.casefold().split()) for e in fx["expect"])


def test_disobeying_provider_is_trimmed_like_an_unsized_one(fakes, caplog):
    sized, _ = fakes
    sized.caps = Reply(payload=SIZED_CAPS)
    five_k = LONG[:5000].rstrip(".").rstrip()[:4999] + "."
    sized.reply = Reply(payload=body(evidence=[ev(text=five_k)]))
    with caplog.at_level("WARNING", logger="synapse.knowledge.ground"):
        served = search(router(("a", sized)))
    (p, _), = served.result.passages
    assert not p.sized and len(p.text) == 5000
    assert len(response_body(served.result, ASK.query, count_words)["passages"][0]["text"].split()) <= PASSAGE_TOKEN_CAP
    (rec,) = [r for r in caplog.records if "ignored evidence budget" in r.message]
    assert "1280" in rec.message and "5000" in rec.message and "Sentence" not in rec.message


def test_exceeds_budget_flag_keeps_long_text_sized_and_whole(fakes):
    sized, _ = fakes
    sized.caps = Reply(payload=SIZED_CAPS)
    text = LONG[:4999] + "."
    sized.reply = Reply(payload=body(evidence=[ev(text=text, exceeds_budget=True)]))
    served = search(router(("a", sized)))
    (p, _), = served.result.passages
    assert p.sized and response_body(served.result, ASK.query, count_words)["passages"][0]["text"] == mapping.normalise(text)


def test_text_within_budget_is_sized(fakes):
    sized, _ = fakes
    sized.caps = Reply(payload=SIZED_CAPS)
    sized.reply = Reply(payload=body(evidence=[ev(text="x" * 1280)]))
    (p, _), = search(router(("a", sized))).result.passages
    assert p.sized
