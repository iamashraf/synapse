import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from synapse.memory.app import MEMORY_TABLES, create_app
from synapse.tls.asgi import PolicyMiddleware
from synapse.tls.policies import MEMORY

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


class FakeCallState:
    """calls: call_id -> (worker_token, state, customer_id)"""

    def __init__(self):
        self.calls = {
            "a": ("tok-a", "verified", "C1001"),
            "b": ("tok-b", "verified", "C1002"),
            "u": ("tok-u", "unverified", None),
            "e": ("tok-e", "ended", "C1001"),
            "v": ("tok-v", "verified", "C1001"),
        }
        self.tiers = {"v": "voice_verified"}  # every other call is strong_verified
        self.extra = {}  # keys call-state adds to every state answer

    def get_state(self, call_id, token, caller_sid=""):
        tok, state, cust = self.calls.get(call_id, (None, None, None))
        if token != tok:
            raise PermissionError
        return {"state": state, "customer_id": cust, "tier": self.tiers.get(call_id, "strong_verified"), **self.extra}


class Clock:
    def __init__(self):
        self.t = T0

    def __call__(self):
        return self.t


@pytest.fixture
def env(tmp_path):
    clock = Clock()
    app = create_app(FakeCallState(), str(tmp_path / "m.db"), retention_days=90, now=clock)
    return TestClient(app), clock


def auth(call):
    return {"Authorization": f"Bearer tok-{call}"}


def save(c, call, text, kind="transcript"):
    return c.post(f"/calls/{call}/memory", json={"kind": kind, "text": text}, headers=auth(call))


def recall(c, call, q="", **kw):
    return c.get(f"/calls/{call}/memory", params={"q": q, **kw}, headers=auth(call))


def test_roundtrip_and_untrusted_flag(env):
    c, _ = env
    assert save(c, "a", "I lost my debit card in Paris").status_code == 200
    body = recall(c, "a", "paris").json()
    assert body["untrusted"] is True and body["source"] == "memory"
    (e,) = body["entries"]
    assert e["text"] == "I lost my debit card in Paris" and e["kind"] == "transcript"
    assert e["id"] and e["ts"].startswith("2026-01-01")


def test_scoped_per_customer(env):
    c, _ = env
    save(c, "a", "secret alpha")
    save(c, "b", "secret beta")
    texts = [e["text"] for e in recall(c, "a", "secret").json()["entries"]]
    assert texts == ["secret alpha"]


def test_unverified_is_403(env):
    c, _ = env
    assert save(c, "u", "x").status_code == 403
    assert recall(c, "u", "x").status_code == 403
    assert c.delete("/calls/u/memory", headers=auth("u")).status_code == 403


def test_voice_verified_caller_cannot_recall_but_can_save(env):
    c, _ = env
    assert save(c, "v", "x").status_code == 200
    r = recall(c, "v", "x")
    assert r.status_code == 403 and r.json()["detail"] == "caller not verified"
    assert recall(c, "a", "x").status_code == 200


def test_bad_token_and_unknown_call_403(env):
    c, _ = env
    bad = {"Authorization": "Bearer nope"}
    assert c.post("/calls/a/memory", json={"kind": "summary", "text": "x"}, headers=bad).status_code == 403
    assert c.get("/calls/a/memory", headers=bad).status_code == 403
    assert c.delete("/calls/a/memory", headers=bad).status_code == 403
    assert c.get("/calls/a/memory").status_code == 403
    assert c.get("/calls/zzz/memory", headers=bad).status_code == 403


def test_bare_token_is_refused(env):
    c, _ = env
    for header in ("tok-a", "Basic tok-a", "Bearer ", "Bearer " + "x" * 257):
        assert c.get("/calls/a/memory", headers={"Authorization": header}).status_code == 403


def test_bearer_token_is_accepted(env):
    c, _ = env
    assert c.get("/calls/a/memory", headers={"Authorization": "Bearer tok-a"}).status_code == 200


def test_forget_deletes_all_for_customer_only(env):
    c, _ = env
    save(c, "a", "one")
    save(c, "a", "two", kind="summary")
    save(c, "b", "one")
    r = c.delete("/calls/a/memory", headers=auth("a"))
    assert r.json() == {"deleted": 2}
    assert recall(c, "a", "one").json()["entries"] == []
    assert len(recall(c, "b", "one").json()["entries"]) == 1


def test_retention_drops_old_entries(env):
    c, clock = env
    save(c, "a", "old news")
    clock.t = T0 + timedelta(days=91)
    assert recall(c, "a", "news").json()["entries"] == []
    save(c, "a", "fresh news")
    assert [e["text"] for e in recall(c, "a", "news").json()["entries"]] == ["fresh news"]


def test_weird_queries_do_not_crash(env):
    c, _ = env
    save(c, "a", "card OR cash")
    for q in ['"', 'card"', "*", "OR", "card OR", 'a" OR "b', "NEAR(", "col:x", "-", "(", "'"]:
        assert recall(c, "a", q).status_code == 200, q
    assert len(recall(c, "a", "card OR").json()["entries"]) == 1


def test_bad_kind_rejected(env):
    c, _ = env
    assert c.post("/calls/a/memory", json={"kind": "x", "text": "t"}, headers=auth("a")).status_code == 422


def test_save_allowed_after_hangup_but_recall_is_not(env):
    c, _ = env
    assert save(c, "e", "summary at hang-up", "summary").status_code == 200
    assert c.get("/calls/e/memory", params={"q": "summary"}, headers=auth("e")).status_code == 403


def test_healthz_needs_no_token(env):
    c, _ = env
    r = c.get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok", "facts": 0}


def test_healthz_answers_while_every_worker_thread_waits_on_the_app_lock(tmp_path):
    import asyncio

    import anyio.to_thread
    import httpx
    app = create_app(FakeCallState(), str(tmp_path / "m.db"), retention_days=90)

    async def go():
        pool = anyio.to_thread.current_default_thread_limiter()
        pool.total_tokens = 1
        parked = object()
        await pool.acquire_on_behalf_of(parked)  # the pool's one token, as held by a request parked on the lock behind a VACUUM
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://m") as c:
                return await asyncio.wait_for(c.get("/healthz"), 5)
        finally:
            pool.release_on_behalf_of(parked)
    r = asyncio.run(go())
    assert r.status_code == 200 and r.json() == {"status": "ok", "facts": 0}


def stored_text(c, call="a"):
    return " ".join(e["text"] for e in c.get(f"/calls/{call}/memory", headers=auth(call)).json()["entries"])


def test_saved_summary_holds_no_keypad_factor(env):
    # the leak found in the e2e run: a summary that names the card's last 4
    c, _ = env
    assert save(c, "a", "The caller froze their debit card ending 1111 after saying one one one one.", "summary").status_code == 200
    text = stored_text(c)
    assert "1111" not in text and "one one one one" not in text.lower() and "froze their debit card" in text


def test_saved_transcript_holds_no_keypad_factor(env):
    c, _ = env
    save(c, "a", "caller: my pin is 4821 and the card ends One, one, one, one")
    assert "4821" not in stored_text(c) and "one, one" not in stored_text(c).lower()


@pytest.mark.parametrize("kind", ["transcript", "summary"])
@pytest.mark.parametrize("text", ["PIN 4, 8, 2, 1 and card ending one one one one", "digits 4821\n1111 across lines"])
def test_each_write_path_stores_the_redacted_text(tmp_path, kind, text):
    import sqlite3
    c = TestClient(create_app(FakeCallState(), str(tmp_path / "m.db"), now=Clock()))
    assert save(c, "a", text, kind).status_code == 200
    raw = sqlite3.connect(tmp_path / "m.db").execute("SELECT text FROM mem WHERE kind=?", (kind,)).fetchone()[0]
    assert "[number withheld]" in raw and not any(ch.isdigit() for ch in raw) and "one one" not in raw


@pytest.mark.parametrize("kind", ["transcript", "summary"])
@pytest.mark.parametrize("text", ["caller typed 4;;8;;2;;1", "card ends 4 - ; 8,,2 . 1", "pin ٤;;٨;;٢;;١", "it is 4 ;\n; 8 2 1"])
def test_each_write_path_withholds_a_split_run(tmp_path, kind, text):
    # doubled and mixed separators, other-script digits, a run across lines
    import sqlite3
    c = TestClient(create_app(FakeCallState(), str(tmp_path / "m.db"), now=Clock()))
    assert save(c, "a", text, kind).status_code == 200
    raw = sqlite3.connect(tmp_path / "m.db").execute("SELECT text FROM mem WHERE kind=?", (kind,)).fetchone()[0]
    assert "[number withheld]" in raw and not any(ch.isdigit() for ch in raw), raw
    assert not any(ch.isdigit() for ch in stored_text(c))


@pytest.mark.parametrize("kind", ["transcript", "summary"])
def test_each_write_path_withholds_a_token_whole(tmp_path, kind):
    import sqlite3
    c = TestClient(create_app(FakeCallState(), str(tmp_path / "m.db"), now=Clock()))
    assert save(c, "a", "used tok_abcdef123456 today", kind).status_code == 200
    raw = sqlite3.connect(tmp_path / "m.db").execute("SELECT text FROM mem WHERE kind=?", (kind,)).fetchone()[0]
    assert "[token]" in raw and "abcdef" not in raw


def test_recall_masks_rows_saved_before_the_write_filter(tmp_path):
    import sqlite3
    db = tmp_path / "m.db"
    c = TestClient(create_app(FakeCallState(), str(db), now=Clock()))
    old = sqlite3.connect(db)  # an old-style row: unredacted, inserted directly
    old.execute("INSERT INTO mem(text,customer_id,kind,ts) VALUES(?,?,?,?)",
                ("froze card ending 1111, pin 4, 8, 2, 1", "C1001", "summary", T0.isoformat(timespec="seconds")))
    old.commit()
    for q in ("", "froze"):
        text = " ".join(e["text"] for e in c.get("/calls/a/memory", params={"q": q}, headers=auth("a")).json()["entries"])
        assert "froze card ending [number withheld]" in text and not any(ch.isdigit() for ch in text)


def test_keyword_recall_is_newest_first_among_the_best_matches(env):
    c, clock = env
    save(c, "a", "aquarium on Monday")
    clock.t += timedelta(days=1)
    save(c, "a", "aquarium aquarium aquarium on Tuesday")  # the best text match, not the newest
    clock.t += timedelta(days=1)
    save(c, "a", "aquarium on Wednesday")
    clock.t += timedelta(days=1)
    save(c, "a", "market on Thursday")  # not a match
    got = recall(c, "a", "aquarium").json()["entries"]
    assert [e["text"].split()[-1] for e in got] == ["Wednesday", "Tuesday", "Monday"]
    assert [e["ts"][:10] for e in got] == ["2026-01-03", "2026-01-02", "2026-01-01"]
    two = recall(c, "a", "aquarium", limit=2).json()["entries"]  # the limit picks by rank first, then orders by date
    assert len(two) == 2 and two[0]["ts"] > two[1]["ts"] and "Tuesday" in {e["text"].split()[-1] for e in two}


def test_recall_ties_on_the_same_second_put_the_later_row_first(env):
    c, _ = env
    save(c, "a", "aquarium first")
    save(c, "a", "aquarium second")
    assert [e["text"] for e in recall(c, "a", "aquarium").json()["entries"]] == ["aquarium second", "aquarium first"]


# --- checkpoints: the running transcript of an unclosed call

def put_cp(c, call, text, **kw):
    return c.put(f"/calls/{call}/checkpoint", json={"text": text}, headers=auth(call), **kw)


def get_cp(c, call):
    return c.get(f"/calls/{call}/checkpoint", headers=auth(call))


def test_checkpoint_upsert_keeps_one_row_per_call(tmp_path):
    import sqlite3
    c = TestClient(create_app(FakeCallState(), str(tmp_path / "m.db"), now=Clock()))
    assert put_cp(c, "a", "first").status_code == 200 and put_cp(c, "a", "second").status_code == 200
    assert get_cp(c, "a").json() == {"text": "second"}
    assert sqlite3.connect(tmp_path / "m.db").execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0] == 1


def test_checkpoint_needs_a_verified_caller(env):
    c, _ = env
    assert put_cp(c, "u", "x").status_code == 403  # not verified
    assert put_cp(c, "e", "x").status_code == 403  # ended
    assert get_cp(c, "e").status_code == 403
    assert c.put("/calls/a/checkpoint", json={"text": "x"}).status_code == 403  # no token


def test_a_checkpoint_belongs_to_its_own_call(env):
    c, _ = env
    put_cp(c, "a", "mine")
    assert get_cp(c, "b").status_code == 404  # another customer's call has none
    assert c.get("/calls/a/checkpoint", headers=auth("b")).status_code == 403  # another call's token
    assert c.put("/calls/a/checkpoint", json={"text": "x"}, headers=auth("b")).status_code == 403
    assert get_cp(c, "a").json() == {"text": "mine"}


def test_checkpoint_text_is_masked_on_write(env):
    c, _ = env
    put_cp(c, "a", "caller: my pin is 4821 and the card ends one one one one")
    assert "4821" not in get_cp(c, "a").json()["text"] and "one one" not in get_cp(c, "a").json()["text"]


def test_transcript_save_deletes_the_checkpoint(env):
    c, _ = env
    put_cp(c, "a", "running")
    save(c, "a", "summary first", "summary")
    assert get_cp(c, "a").status_code == 200  # only the transcript replaces it
    save(c, "a", "the whole call")
    assert get_cp(c, "a").status_code == 404


def test_recall_includes_checkpoint_of_an_unclosed_call(env):
    c, _ = env
    save(c, "a", "old call about paris")
    put_cp(c, "a", "the running call")
    entries = recall(c, "a", "paris").json()["entries"]
    assert [e["kind"] for e in entries] == ["transcript", "checkpoint"] and entries[1]["text"] == "the running call"
    assert [e["kind"] for e in recall(c, "a", "paris", limit=1).json()["entries"]] == ["transcript"]  # within the limit
    assert recall(c, "b", "paris").json()["entries"] == []  # another customer's checkpoint never shows


def test_forget_and_retention_cover_checkpoints(env):
    c, clock = env
    put_cp(c, "a", "running")
    assert c.delete("/calls/a/memory", headers=auth("a")).status_code == 200
    assert get_cp(c, "a").status_code == 404
    put_cp(c, "b", "old")
    clock.t = T0 + timedelta(days=91)
    recall(c, "b")  # any request purges
    assert get_cp(c, "b").status_code == 404


def test_memory_db_with_the_old_schema_gains_the_table(tmp_path):
    import sqlite3
    path = tmp_path / "m.db"
    old = sqlite3.connect(path)
    old.execute("CREATE VIRTUAL TABLE mem USING fts5(text, customer_id UNINDEXED, kind UNINDEXED, ts UNINDEXED)")
    old.execute("INSERT INTO mem(text,customer_id,kind,ts) VALUES('earlier','C1001','summary','2026-01-01T00:00:00')")
    old.commit()
    old.close()
    c = TestClient(create_app(FakeCallState(), str(path), now=Clock()))
    assert put_cp(c, "a", "x").status_code == 200 and recall(c, "a", "earlier").json()["entries"][0]["text"] == "earlier"


@pytest.mark.parametrize("path,kind", [("checkpoint", None), ("memory", "transcript")])
def test_text_size_limited(env, path, kind):
    c, _ = env
    def send(n):
        body = {"text": "x" * n, **({"kind": kind} if kind else {})}
        return (c.put if path == "checkpoint" else c.post)(f"/calls/a/{path}", json=body, headers=auth("a"))
    assert send(50_000).status_code == 200  # fits the service's body cap
    assert send(50_001).status_code == 422


def test_the_workers_sid_header_is_forwarded_unchanged_to_call_state(tmp_path):
    import httpx

    from synapse.memory.app import HttpCallState
    seen = []

    def handler(request):
        seen.append(request.headers.get("x-caller-sid"))
        return httpx.Response(200, json={"state": "verified", "customer_id": "C1001", "tier": "strong_verified"})
    c = TestClient(create_app(HttpCallState("http://cs", transport=httpx.MockTransport(handler)), str(tmp_path / "m.db")))
    h = {"Authorization": "Bearer tok-a"}
    assert c.get("/calls/a/memory", headers={**h, "X-Caller-Sid": "PA_first"}).status_code == 200
    assert c.post("/calls/a/memory", json={"kind": "summary", "text": "s"}, headers={**h, "X-Caller-Sid": "PA_second"}).status_code == 200
    assert c.get("/calls/a/memory", headers=h).status_code == 200  # a missing header is not refused here: call-state decides
    assert seen == ["PA_first", "PA_second", None]


def test_call_state_refusing_the_sid_is_a_refusal_here(tmp_path):
    import httpx

    from synapse.memory.app import HttpCallState
    c = TestClient(create_app(HttpCallState("http://cs", transport=httpx.MockTransport(lambda r: httpx.Response(403, json={"detail": "caller sid required"}))), str(tmp_path / "m.db")))
    assert c.get("/calls/a/memory", headers={"Authorization": "Bearer tok-a"}).status_code == 403


@pytest.mark.parametrize("method", ["save", "recall"])
def test_a_reverify_answer_from_call_state_is_a_clean_refusal(tmp_path, method):  # not "bad token": that detail makes a worker leave
    import httpx

    from synapse.memory.app import HttpCallState
    t = httpx.MockTransport(lambda r: httpx.Response(409, json={"detail": "reverify", "reverify": True}))
    c = TestClient(create_app(HttpCallState("http://cs", transport=t), str(tmp_path / "m.db")), raise_server_exceptions=False)
    h = {"Authorization": "Bearer tok-a", "X-Caller-Sid": "PA_thief"}
    r = c.post("/calls/a/memory", json={"kind": "summary", "text": "s"}, headers=h) if method == "save" else c.get("/calls/a/memory", headers=h)
    assert (r.status_code, r.json()) == (403, {"detail": "call refused"})


# forget me: delete by customer, for call-state and the staff identity only (the route policy enforces who)

def audit_rows(tmp_path):
    return [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text().splitlines()]


def as_peer(app, peer):
    guard = PolicyMiddleware(app, MEMORY)

    async def asgi(scope, receive, send):
        if scope["type"] == "http":
            scope = {**scope, "state": {"peer": peer}}
        await guard(scope, receive, send)
    return asgi


STAFF = "s" * 40  # the staff token tests use (staff_auth wants 32+ characters, mode 600)


@pytest.fixture
def staff(tmp_path, monkeypatch):
    """STAFF_TOKEN_FILE holds STAFF; returns the header the customer delete needs."""
    p = tmp_path / "staff_token"
    p.write_text(STAFF)
    p.chmod(0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(p))
    return {"X-Staff-Token": STAFF}


def test_memory_delete_endpoint_needs_callstate_or_staff_identity(tmp_path, staff):
    app = create_app(FakeCallState(), str(tmp_path / "m.db"), now=Clock())
    seed = TestClient(app)
    save(seed, "a", "I lost my card")
    for peer in ("agent", "browser", "knowledge", None):
        assert TestClient(as_peer(app, peer)).delete("/customers/C1001/memory", headers=staff).status_code == 403
    assert len(recall(seed, "a").json()["entries"]) == 1
    for peer in ("callstate", "retention"):
        assert TestClient(as_peer(app, peer)).delete("/customers/C1001/memory", headers=staff).status_code == 200


def test_memory_delete_needs_the_staff_token_on_plain_http(tmp_path, staff):
    c = TestClient(create_app(FakeCallState(), str(tmp_path / "m.db"), now=Clock()))
    save(c, "a", "I lost my card")
    for bad in ({}, {"X-Staff-Token": ""}, {"X-Staff-Token": "x" * 40}, {"X-Staff-Token": STAFF[:-1]}, {"Authorization": f"Bearer {STAFF}"}):
        assert c.delete("/customers/C1001/memory", headers=bad).status_code == 403
    assert len(recall(c, "a").json()["entries"]) == 1 and not (tmp_path / "audit.jsonl").exists()
    assert c.delete("/customers/C1001/memory", headers=staff).json() == {"deleted": 1}


@pytest.mark.parametrize("token", [None, "short"])
def test_memory_delete_is_unavailable_without_a_usable_staff_token(tmp_path, monkeypatch, token):
    if token is None:
        monkeypatch.delenv("STAFF_TOKEN_FILE", raising=False)
    else:
        p = tmp_path / "staff_token"
        p.write_text(token)
        p.chmod(0o600)
        monkeypatch.setenv("STAFF_TOKEN_FILE", str(p))
    c = TestClient(create_app(FakeCallState(), str(tmp_path / "m.db"), now=Clock()))
    save(c, "a", "I lost my card")
    for h in ({}, {"X-Staff-Token": ""}, {"X-Staff-Token": "short"}):
        assert c.delete("/customers/C1001/memory", headers=h).status_code == 503
    assert len(recall(c, "a").json()["entries"]) == 1


def test_memory_delete_also_drops_the_customer_s_checkpoints(tmp_path, staff):
    c = TestClient(create_app(FakeCallState(), str(tmp_path / "m.db"), now=Clock()))
    assert c.put("/calls/a/checkpoint", json={"text": "running call, Paris"}, headers=auth("a")).status_code == 200  # the forgetting call's own
    assert c.put("/calls/b/checkpoint", json={"text": "other customer"}, headers=auth("b")).status_code == 200
    assert [e["kind"] for e in recall(c, "a").json()["entries"]] == ["checkpoint"]
    assert c.delete("/customers/C1001/memory", headers=staff).json() == {"deleted": 1}
    assert recall(c, "a").json()["entries"] == [] and c.get("/calls/a/checkpoint", headers=auth("a")).status_code == 404
    assert c.get("/calls/b/checkpoint", headers=auth("b")).json() == {"text": "other customer"}


def test_a_checkpoint_put_after_the_customer_delete_is_refused_and_writes_no_row(tmp_path, staff):
    clock = Clock()
    c = TestClient(create_app(FakeCallState(), str(tmp_path / "m.db"), now=clock))
    assert c.delete("/customers/C1001/memory", headers=staff).json() == {"deleted": 0}
    assert c.put("/calls/a/checkpoint", json={"text": "late write"}, headers=auth("a")).status_code == 409  # the forgetting call, in flight
    assert c.put("/calls/b/checkpoint", json={"text": "another customer"}, headers=auth("b")).status_code == 200
    import sqlite3
    assert sqlite3.connect(tmp_path / "m.db").execute("SELECT COUNT(*) FROM checkpoints WHERE customer_id='C1001'").fetchone()[0] == 0
    clock.t += timedelta(hours=2)  # the fence lapses: a later call of the same customer checkpoints again
    assert c.put("/calls/a/checkpoint", json={"text": "new call"}, headers=auth("a")).status_code == 200


def test_memory_delete_is_idempotent_and_audited_without_content(tmp_path, staff):
    app = create_app(FakeCallState(), str(tmp_path / "m.db"), now=Clock())
    c = TestClient(app)
    save(c, "a", "I lost my card in Paris")
    save(c, "a", "second", "summary")
    save(c, "b", "other customer")
    assert c.delete("/customers/C1001/memory", headers=staff).json() == {"deleted": 2}
    assert c.delete("/customers/C1001/memory", headers=staff).json() == {"deleted": 0}
    assert recall(c, "a").json()["entries"] == [] and len(recall(c, "b").json()["entries"]) == 1
    rows = audit_rows(tmp_path)
    assert [(r["action"], r["customer_id"], r["deleted"]) for r in rows] == [("forget_customer", "C1001", 2), ("forget_customer", "C1001", 0)]
    assert "Paris" not in (tmp_path / "audit.jsonl").read_text()


def test_memory_delete_rejects_a_bad_customer_id(tmp_path):
    c = TestClient(create_app(FakeCallState(), str(tmp_path / "m.db"), now=Clock()))
    assert c.delete("/customers/" + "x" * 100 + "/memory").status_code == 422


def test_a_state_answer_with_no_tier_is_refused_recall(tmp_path):
    class NoTier(FakeCallState):
        def get_state(self, *a, **kw):
            return {k: v for k, v in super().get_state(*a, **kw).items() if k != "tier"}
    c = TestClient(create_app(NoTier(), str(tmp_path / "m.db"), now=Clock()))
    assert save(c, "a", "x").status_code == 200
    assert recall(c, "a", "x").status_code == 403


def test_memory_flag_on_does_not_open_recall_unless_call_state_says_its_flag_is_on(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNAPSE_VOICE_AS_STRONG", "1")  # memory's own switch is on
    cs = FakeCallState()
    c = TestClient(create_app(cs, str(tmp_path / "m.db"), now=Clock()))
    assert recall(c, "v", "x").status_code == 403  # call-state (its flag off) says nothing: refuse, do not decide alone
    cs.extra = {"voice_as_strong": True}
    assert recall(c, "v", "x").status_code == 200  # both agree: the demo switch works
    monkeypatch.delenv("SYNAPSE_VOICE_AS_STRONG")
    assert recall(c, "v", "x").status_code == 403  # call-state on, memory off: refused too


def _bad_token_cases():
    return [(403, {"detail": "bad token"}, "bad token"), (403, {"detail": "caller sid required"}, "call refused"),
            (403, {"detail": "bad token detail"}, "call refused"), (403, None, "call refused"),
            (403, ["bad token"], "call refused"), (403, "bad token", "call refused"),
            (401, {"detail": "bad token"}, "call refused"), (404, {"detail": "bad token"}, "call refused"),
            (409, {"detail": "bad token"}, "call refused")]


@pytest.mark.parametrize("status,body,want", _bad_token_cases())
def test_only_a_call_state_403_bad_token_answers_bad_token(tmp_path, status, body, want):
    import httpx

    from synapse.memory.app import HttpCallState
    t = httpx.MockTransport(lambda r: httpx.Response(status, json=body) if body else httpx.Response(status, content=b"<html>x</html>"))
    c = TestClient(create_app(HttpCallState("http://cs", transport=t), str(tmp_path / "m.db")), raise_server_exceptions=False)
    r = c.get("/calls/a/memory", headers={"Authorization": "Bearer tok-a"})
    assert (r.status_code, r.json()) == (403, {"detail": want})


def test_a_bare_permission_error_from_any_client_is_a_call_refused(env):
    c, _ = env
    r = c.get("/calls/a/memory", headers={"Authorization": "Bearer wrong"})
    assert (r.status_code, r.json()) == (403, {"detail": "call refused"})


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Basic x"}, {"Authorization": "Bearer "}, {"Authorization": "Bearer " + "x" * 257}])
def test_a_missing_or_malformed_bearer_is_a_call_refused_not_bad_token(env, headers):
    c, _ = env
    r = c.get("/calls/a/memory", headers=headers)
    assert (r.status_code, r.json()) == (403, {"detail": "call refused"})


CANARY = "zanzibarquokka"  # no digits: masking must not be what removes it


def _scan(root, needle=CANARY.encode()):
    return [str(p) for p in root.rglob("*") if p.is_file() and needle in p.read_bytes()]


@pytest.mark.parametrize("route", ["call", "customer"])
def test_a_forget_leaves_no_text_in_the_raw_files(tmp_path, staff, route):
    data = tmp_path / "data"
    c = TestClient(create_app(FakeCallState(), str(data / "m.db"), now=Clock()))
    save(c, "e", f"caller: my dog is called {CANARY}. " * 200)  # longer than a page: overflow pages too
    save(c, "e", f"The caller's dog {CANARY} was mentioned.", kind="summary")
    c.put("/calls/a/checkpoint", json={"text": f"caller: {CANARY} checkpoint"}, headers=auth("a"))
    save(c, "b", "another customer's call stays")
    assert _scan(data)  # present before: a clean scan after means something
    r = c.delete("/calls/a/memory", headers=auth("a")) if route == "call" else c.delete("/customers/C1001/memory", headers=staff)
    assert r.json() == {"deleted": 3}
    assert _scan(data) == [], "forgotten text left in the raw store files"
    assert recall(c, "b", "stays").json()["entries"][0]["text"] == "another customer's call stays"


def _old_store(path):
    """A memory.db as builds before secure delete left it: a forget's text still on freed pages and in FTS5 segments."""
    import sqlite3
    db = sqlite3.connect(path)
    db.execute("PRAGMA secure_delete=OFF")
    db.execute("CREATE VIRTUAL TABLE mem USING fts5(text, customer_id UNINDEXED, kind UNINDEXED, ts UNINDEXED)")
    db.execute("CREATE TABLE checkpoints(call_id TEXT PRIMARY KEY, customer_id TEXT, ts TEXT, text TEXT)")
    db.execute("CREATE TABLE forgotten(customer_id TEXT PRIMARY KEY, ts TEXT)")
    ts = T0.isoformat(timespec="seconds")
    rows = [(f"caller: my dog is called {CANARY}. " * 200, "C1001", "transcript", ts), (f"dog {CANARY}", "C1001", "summary", ts),
            ("caller: another customer's call stays", "C1002", "transcript", ts)]
    db.executemany("INSERT INTO mem(text,customer_id,kind,ts) VALUES(?,?,?,?)", rows)
    db.execute("INSERT INTO checkpoints VALUES('a','C1001',?,?)", (ts, f"caller: {CANARY} checkpoint"))
    db.commit()
    db.execute("DELETE FROM mem WHERE customer_id='C1001'")
    db.execute("DELETE FROM checkpoints WHERE customer_id='C1001'")
    db.commit()
    db.close()


def test_the_first_start_clears_text_an_older_build_left(tmp_path, caplog):
    data = tmp_path / "data"
    data.mkdir()
    _old_store(data / "m.db")
    assert _scan(data)  # the defect: zero rows, text still in the file
    caplog.set_level("INFO", "synapse.memory")
    c = TestClient(create_app(FakeCallState(), str(data / "m.db"), now=Clock()))
    assert _scan(data) == [], "text an older build deleted is still in the raw store files"
    assert recall(c, "b", "stays").json()["entries"][0]["text"] == "caller: another customer's call stays"
    logged = [r.getMessage() for r in caplog.records if r.name == "synapse.memory"]
    assert len(logged) == 1 and "cleared" in logged[0] and CANARY not in logged[0]
    caplog.clear()
    create_app(FakeCallState(), str(data / "m.db"), now=Clock())  # a restart: the marker stops a second run
    assert [r for r in caplog.records if r.name == "synapse.memory"] == []


def test_a_locked_store_starts_and_retries_the_clear_next_time(tmp_path, caplog, monkeypatch):
    import sqlite3
    data = tmp_path / "data"
    data.mkdir()
    _old_store(data / "m.db")
    with sqlite3.connect(data / "m.db") as db:  # the tables the upgrade adds take the write lock once, at the first start
        for ddl in MEMORY_TABLES:
            db.execute(ddl)
    monkeypatch.setattr("synapse.memory.app.LOCK_WAIT", 0.1)
    other = sqlite3.connect(data / "m.db")
    other.execute("BEGIN")
    other.execute("SELECT count(*) FROM checkpoints").fetchone()  # a reader in another process holds a shared lock
    caplog.set_level("INFO", "synapse.memory")
    c = TestClient(create_app(FakeCallState(), str(data / "m.db"), now=Clock()))
    other.rollback()
    other.close()
    assert recall(c, "b", "stays").status_code == 200  # the service still serves
    assert any("not done" in r.getMessage() for r in caplog.records)
    create_app(FakeCallState(), str(data / "m.db"), now=Clock())
    assert _scan(data) == []


def test_a_clear_past_its_deadline_rolls_back_and_the_service_starts(tmp_path, caplog, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    _old_store(data / "m.db")
    import sqlite3
    with sqlite3.connect(data / "m.db") as db:  # enough rows that the statements reach the progress check
        db.executemany("INSERT INTO mem(text,customer_id,kind,ts) VALUES(?,'C1002','summary','2026-01-01T00:00:00+00:00')",
                       [(f"summary number {i} of many",) for i in range(500)])
    monkeypatch.setattr("synapse.memory.app.CLEAR_DEADLINE", -1.0)
    caplog.set_level("INFO", "synapse.memory")
    c = TestClient(create_app(FakeCallState(), str(data / "m.db"), now=Clock()))
    assert any("SQLITE_INTERRUPT" in r.getMessage() for r in caplog.records)
    with sqlite3.connect(data / "m.db") as db:  # the FTS5 option has its own commit: new forgets are clean already
        assert db.execute("SELECT v FROM mem_config WHERE k='secure-delete'").fetchone() == (1,)
    assert recall(c, "b", "stays").json()["entries"][0]["text"] == "caller: another customer's call stays"


def test_a_forget_in_a_grown_store_leaves_no_text(tmp_path, staff):
    """Hundreds of rows around the canary: b-tree splits and FTS5 segment merges, as a live store has had."""
    data = tmp_path / "data"
    c = TestClient(create_app(FakeCallState(), str(data / "m.db"), now=Clock()))
    filler = lambda n: [save(c, "b", f"caller {w} asked about fees and travel notices, round {w}") for w in
                        ("alpha bravo charlie delta echo foxtrot golf hotel india juliet".split() * n)]
    filler(20)
    save(c, "e", f"caller: my dog is called {CANARY}. " * 200)
    filler(20)
    save(c, "e", f"The caller's dog {CANARY} was mentioned.", kind="summary")
    c.put("/calls/a/checkpoint", json={"text": f"caller: {CANARY} checkpoint"}, headers=auth("a"))
    filler(20)
    assert _scan(data)
    c.delete("/customers/C1001/memory", headers=staff)
    assert _scan(data) == [], "forgotten text left in the raw store files"
    assert len(recall(c, "b", "fees", limit=50).json()["entries"]) == 50
