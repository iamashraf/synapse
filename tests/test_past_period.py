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


def past(window: PastRange | None = None) -> gr.Ask:
    window = window or PastRange(date(2025, 1, 1), date(2025, 12, 31))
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


def service(tmp_path, store, f):
    from test_ground_service import FakeCallState

    from synapse.knowledge.answerlog import AnswerLog
    from synapse.redteam.ground_fakes import knowledge_app
    return TestClient(knowledge_app(tmp_path, f, callstate=FakeCallState(), answer_log=AnswerLog(tmp_path / "answers.db"), docstore=store))


def test_the_service_turns_the_workers_period_into_a_history_ask_and_a_period_before_the_record_into_a_404(tmp_path, store, fakes):
    from test_ground_service import post
    f = fakes(RETAIN, [V1, V2])
    client = service(tmp_path, store, f)
    r = post(client, query="how did I restart the worker in [number withheld]", tier="unverified", past={"start": "2025-01-01", "end": "2025-12-31"})   # the masked query has lost the year
    sent = f.calls[-1][1]
    assert r.status_code == 200 and sent["include_superseded"] is True and "as_of" not in sent and None not in sent.values()
    assert [p["passage_id"] for p in r.json()["passages"]] == ["fake:runbook-v1"]
    r = post(client, query="how did I restart the worker", tier="unverified", past={"start": "2020-01-01", "end": "2020-12-31"})
    assert r.status_code == 404 and r.json()["detail"] == "no edition in that period" and "2025-01-01" in r.json()["note"]   # NM3, m-new-3: no outage


def test_the_service_never_reads_a_period_from_the_query_text(tmp_path, store, fakes):   # NM3
    from test_ground_service import post
    f = fakes(RETAIN, [V2])
    r = post(service(tmp_path, store, f), query="can I transfer 2000 pounds today but how do I restart the worker in 2025", tier="unverified")
    assert r.status_code == 200 and "include_superseded" not in f.calls[-1][1]


@pytest.mark.parametrize("past", [{"start": "2025-1-1"}, {"start": "2025-12-31", "end": "2025-01-01"}, {"year": 2025}, {"start": 20250101}])
def test_a_bad_period_is_a_422(tmp_path, store, fakes, past):
    from test_ground_service import post
    assert post(service(tmp_path, store, fakes(RETAIN)), tier="unverified", past=past).status_code == 422


def test_a_document_that_never_changed_is_kept_for_any_period_and_a_past_ask_without_a_period_still_gets_it(store, fakes):   # NM2
    fee = ev("fake:fee", "A wire costs twelve pounds.", document_id="fee", effective_date="2026-03-01")
    r = router(store, ("a", fakes(RETAIN, [fee])))
    for window in (PastRange(date(2025, 1, 1), date(2025, 12, 31)), PastRange(), PastRange(date(2026, 3, 1), date(2026, 3, 1))):
        assert [p.doc_id for p, _ in run(r.search(past(window), 3.0)).result.passages] == ["fee"]


def as_of(day: date) -> gr.Ask:
    return gr.Ask(ASK.query, ASK.tier, ASK.tag, ASK.scope, ASK.cfg, as_of=day, window=PastRange(day, day))


def test_a_document_that_never_changed_does_not_answer_for_a_date_before_it_existed(store, fakes):   # R3-m7
    fee = ev("fake:fee", "A wire costs twelve pounds.", document_id="fee", effective_date="2026-03-01")
    r = router(store, ("a", fakes(RETAIN, [fee])))
    assert [p.doc_id for p, _ in run(r.search(as_of(date(2026, 6, 1)), 3.0)).result.passages] == ["fee"]
    with pytest.raises(Unavailable, match="no_edition_in_range") as e:
        run(r.search(as_of(date(2024, 1, 1)), 3.0))
    assert e.value.note == "The earliest edition on file is in force from 2026-03-01."


def test_a_date_is_held_to_the_host_table_so_a_lone_successor_never_answers_for_a_date_before_it_began(store, fakes):   # NM4, P2 and P2b, R3-M1
    for caps in (RETAIN, {"supports": {}}):
        r = router(store, ("a", fakes(caps, [V2])))
        with pytest.raises(Unavailable, match="past_edition_missing"):   # v1 is on file for that date and the provider did not return it: a retry, not "no record"
            run(r.search(as_of(date(2025, 6, 1)), 3.0))
        with pytest.raises(Unavailable, match="no_edition_in_range") as e:
            run(r.search(as_of(date(2024, 6, 1)), 3.0))
        assert e.value.note == "The earliest edition on file is in force from 2025-01-01."


def test_a_period_the_provider_misses_an_edition_for_is_a_retry_never_no_record(store, fakes):   # R3-M1
    r = router(store, ("a", fakes(RETAIN, [V2])))
    with pytest.raises(Unavailable, match="past_edition_missing"):
        run(r.search(past(), 3.0))


def test_an_explicit_history_ask_to_a_provider_with_no_history_is_not_answered_with_todays_text(store, fakes):   # NM4, P2c
    r = router(store, ("a", fakes({"supports": {}}, [V2])))
    with pytest.raises(Unavailable, match="past_unsupported"):
        run(r.search(past(PastRange()), 3.0))


def test_a_withdraw_that_moves_a_file_mid_scan_is_scanned_again_once(store, monkeypatch):   # m-new-4
    table, real, calls = EditionTable(store), EditionTable._scan, []

    def flaky(self):
        calls.append(1)
        if len(calls) == 1:
            raise FileNotFoundError
        return real(self)
    monkeypatch.setattr(EditionTable, "_scan", flaky)
    assert "runbook-v1" in table.superseded_ids() and len(calls) == 2


def test_the_edition_table_is_read_off_the_event_loop(store, fakes, monkeypatch):   # m-new-6
    import threading
    where = []
    real = EditionTable._scan
    monkeypatch.setattr(EditionTable, "_scan", lambda self: (where.append(threading.current_thread() is threading.main_thread()), real(self))[1])
    run(router(store, ("a", fakes(RETAIN))).search(past(), 3.0))
    assert where and not any(where)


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
    assert r.status_code == 503 and f.calls[-1][1].get("include_superseded") is None   # the provider returns only v1: withdrawn_evidence, and no past flag
