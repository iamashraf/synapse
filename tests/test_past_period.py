"""Past-period answers end to end on the host: the question names its period, the host's edition table dates every item, a provider that keeps no
history never passes today's text off as the past. Content is a runbook with two editions, so no provider type or domain is assumed."""
import asyncio
import logging
from datetime import date

import pytest
from fastapi.testclient import TestClient

from synapse.knowledge import result as gate
from synapse.knowledge.docstore import DocStore
from synapse.knowledge.editions import EditionTable
from synapse.knowledge.ground import router as gr
from synapse.knowledge.ground.client import GroundClient
from synapse.knowledge.ground.config import Route
from synapse.knowledge.ground.mapping import Unavailable
from synapse.knowledge.passages import Passage
from synapse.knowledge.pastrange import PastRange
from synapse.knowledge.settings import RetrievalSettings
from synapse.redteam.ground_fakes import CAPS, FakeProvider, Reply, body, ev

DOC = "---\naudience: public\napproved_by: gov-team\neffective_date: {eff}\n{extra}---\n# Runbook\n\n{text}\n"
V1 = ev("fake:runbook-v1", "Restart the worker.", document_id="runbook-v1", effective_date="2025-01-01")   # the provider forgot the link
V2 = ev("fake:runbook-v2", "Drain, then restart the worker.", document_id="runbook-v2", effective_date="2026-01-01")
RETAIN = {"supports": {"include_superseded": True, "supersedes_mode": "retain"}}
ASK = gr.Ask("how do I restart the worker", "unverified", None, "shared", RetrievalSettings())


def past(window=PastRange(date(2025, 1, 1), date(2025, 12, 31))) -> gr.Ask:
    return gr.Ask(ASK.query, ASK.tier, ASK.tag, ASK.scope, ASK.cfg, include_superseded=True, window=window)


@pytest.fixture
def store(tmp_path):
    s = DocStore(tmp_path / "bank", tmp_path / "drafts", tmp_path / "approved", tmp_path / "withdrawn")
    for d in (s.bank, s.drafts, s.approved, s.withdrawn):
        d.mkdir()
    (s.approved / "runbook-v1.md").write_text(DOC.format(eff="2025-01-01", extra="superseded_by: runbook-v2\n", text="Restart the worker."))
    (s.approved / "runbook-v2.md").write_text(DOC.format(eff="2026-01-01", extra="", text="Drain, then restart the worker."))
    return s


@pytest.fixture
def fakes():
    made = []

    def make(caps=None, payload=None):
        f = FakeProvider()
        f.caps = Reply(payload=CAPS | (caps or {}))
        f.reply = Reply(payload=body(evidence=payload or [V1, V2]))
        made.append(f)
        return f
    yield make
    for f in made:
        f.close()


def router(store, *named: tuple[str, FakeProvider]) -> gr.GroundRouter:
    providers = {n: gr.RemoteProvider(n, GroundClient(f.url, "secret-token"), judges=True) for n, f in named}
    r = gr.GroundRouter(providers, [Route(primary=named[0][0], fallback=[n for n, _ in named[1:]])])
    r.editions = EditionTable(store)
    r.superseded = r.editions.superseded_ids
    return r


def run(coro):
    return asyncio.run(coro)


def test_the_host_dates_every_item_and_logs_a_provider_that_differs_as_drift(store, fakes, caplog):
    r = router(store, ("a", fakes(RETAIN)))
    with caplog.at_level(logging.WARNING, logger="synapse.knowledge.ground"):
        served = run(r.search(past(), 3.0))
    (p, _), = served.result.passages
    assert (p.doc_id, p.effective_date, p.superseded_by, p.valid_until) == ("runbook-v1", "2025-01-01", "runbook-v2", "2026-01-01")   # v2 began after the period
    assert "drift on edition dates doc=runbook-v1" in caplog.text and "Restart the worker" not in caplog.text


def test_a_default_ask_never_gets_a_replaced_edition_even_when_the_provider_says_it_is_current(store, fakes):
    r = router(store, ("a", fakes(RETAIN, [V1])))
    with pytest.raises(Unavailable, match="withdrawn_evidence"):
        run(r.search(ASK, 3.0))


def test_a_table_that_cannot_be_read_fails_the_ask_closed(store, fakes, monkeypatch):
    r = router(store, ("a", fakes(RETAIN, [V2])))
    monkeypatch.setattr("synapse.knowledge.passages.document_paths", lambda root: (_ for _ in ()).throw(PermissionError()))
    with pytest.raises(Unavailable, match="editions_unreadable"):
        run(r.search(ASK, 3.0))


def test_the_provider_that_keeps_history_is_asked_first(store, fakes):
    plain, keeps = fakes({"supports": {}}, [V2]), fakes(RETAIN)
    r = router(store, ("plain", plain), ("keeps", keeps))
    run(r.providers["plain"].refresh_caps())
    run(r.providers["keeps"].refresh_caps())
    served = run(r.search(past(), 3.0))
    assert served.by == "keeps" and plain.calls == []


def test_a_provider_with_no_history_that_has_only_todays_text_is_not_a_past_answer_and_the_next_one_is_tried(store, fakes):
    plain, keeps = fakes({"supports": {}}, [V2]), fakes(RETAIN)
    r = router(store, ("plain", plain), ("keeps", keeps))
    run(r.providers["plain"].refresh_caps())
    served = run(r.search(past(PastRange(None, date(2026, 12, 31))), 3.0))   # the retain provider is not loaded yet, so the plain one goes first
    assert served.by == "keeps" and served.primary_error == "past_unsupported"


def test_a_provider_with_no_history_that_leaked_an_old_edition_is_labelled_from_the_host_table(store, fakes):
    r = router(store, ("plain", fakes({"supports": {}}, [V1, V2])))
    served = run(r.search(past(), 3.0))
    assert [(p.doc_id, p.valid_until) for p, _ in served.result.passages] == [("runbook-v1", "2026-01-01")]


def test_a_period_no_edition_covers_says_where_the_record_starts_and_is_never_a_none(store, fakes):
    r = router(store, ("a", fakes(RETAIN)))
    with pytest.raises(Unavailable, match="no_edition_in_range") as e:
        run(r.search(past(PastRange(date(2020, 1, 1), date(2020, 12, 31))), 3.0))
    assert e.value.note == "The earliest edition on file is in force from 2025-01-01."


def test_with_no_period_named_every_edition_comes_newest_first(store, fakes):
    r = router(store, ("a", fakes(RETAIN)))
    assert [p.doc_id for p, _ in run(r.search(past(PastRange()), 3.0)).result.passages] == ["runbook-v2", "runbook-v1"]


def test_an_old_edition_is_labelled_with_its_period_inside_its_text():
    from synapse.knowledge.app import response_body
    old = Passage("fake:runbook-v1", "runbook-v1", "Runbook", "Runbook", "public", "Restart the worker.", "runbook-v2", "2025-01-01", valid_until="2026-01-01")
    out = response_body(gate.SearchResult("ok", 1.0, [(old, 1.0)]), "q", lambda t: len(t.split()))
    assert out["passages"][0]["text"].startswith("[Old edition, in force from 2025-01-01 until 2026-01-01. Say this period")


def test_the_service_turns_a_past_question_into_a_history_ask_and_a_refusal_into_could_not_be_retrieved(tmp_path, store, fakes):
    from test_ground_service import FakeCallState, post

    from synapse.knowledge.answerlog import AnswerLog
    from synapse.redteam.ground_fakes import knowledge_app
    f = fakes(RETAIN, [V1, V2])
    client = TestClient(knowledge_app(tmp_path, f, callstate=FakeCallState(), answer_log=AnswerLog(tmp_path / "answers.db"), docstore=store))
    r = post(client, query="how did I restart the worker in 2025", tier="unverified")
    sent = f.calls[-1][1]
    assert r.status_code == 200 and sent["include_superseded"] is True and "as_of" not in sent and None not in sent.values()
    assert [p["passage_id"] for p in r.json()["passages"]] == ["fake:runbook-v1"]
    r = post(client, query="how did I restart the worker in 2020", tier="unverified")
    assert r.status_code == 503 and r.json()["detail"] == "past edition could not be retrieved" and "2025-01-01" in r.json()["note"]


def test_a_bank_edition_the_provider_lost_the_link_for_is_never_served_to_a_default_ask(tmp_path, store, fakes):
    (store.bank / "manual-v1.md").write_text(DOC.format(eff="2025-01-01", extra="superseded_by: manual-v2\n", text="Old manual."))
    (store.bank / "manual-v2.md").write_text(DOC.format(eff="2026-01-01", extra="", text="New manual."))
    old = ev("fake:manual-v1", "Old manual.", document_id="manual-v1", effective_date="2025-01-01")   # the provider forgot the link
    r = router(store, ("a", fakes(RETAIN, [old])))
    with pytest.raises(Unavailable, match="withdrawn_evidence"):
        run(r.search(ASK, 3.0))


def test_a_service_with_no_sync_engine_still_never_serves_a_replaced_edition_to_a_default_ask(tmp_path, store, fakes):
    from test_ground_service import FakeCallState, post

    from synapse.knowledge.answerlog import AnswerLog
    from synapse.redteam.ground_fakes import knowledge_app
    f = fakes(RETAIN, [V1])
    client = TestClient(knowledge_app(tmp_path, f, callstate=FakeCallState(), answer_log=AnswerLog(tmp_path / "answers.db"), docstore=store))
    r = post(client, query="how do I restart the worker", tier="unverified")
    assert r.status_code == 503 or all(p["passage_id"] != "fake:runbook-v1" for p in r.json()["passages"])
