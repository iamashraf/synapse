import json

import pytest
from fastapi.testclient import TestClient

import synapse.callstate.app as cs_app
from synapse.callstate.app import create_app
from synapse.guard import redact_keypad

ORIGIN = "http://127.0.0.1:8800"
CARD = "4111111111111111"


class Dispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def env(tmp_path, monkeypatch):
    clk = Clock()
    # a joined call is otherwise ended at CALL_MAX_SECONDS (1800): long enough here to reach the chat's own 2 h cap
    monkeypatch.setenv("CALL_MAX_SECONDS", "100000")
    app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"), clock=clk,
                     state_db=str(tmp_path / "state.db"))
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    call = c.post("/calls", json={"channel": "chat"}).json()
    worker = c.app.state.calls[call["call_id"]]["worker_token"]  # joined, so the room token's life does not end the call
    assert c.post(f"/calls/{call['call_id']}/caller_joined", json={"sid": "PA_first"}, headers={"Authorization": f"Bearer {worker}"}).status_code == 200
    return c, clk, call, tmp_path


def say(c, call, text, token=None):
    return c.post(f"/calls/{call['call_id']}/messages", json={"text": text},
                  headers={"X-Keypad-Token": call["keypad_token"] if token is None else token})


def stored(c, call):
    return [r["text"] for r in c.app.state.store.inbound_after(call["call_id"], 0, limit=1000)]


def test_happy_path_stores_a_chat_turn_for_the_worker(env):
    c, clk, call, _ = env
    r = say(c, call, "press 1 please")
    assert r.status_code == 200 and r.json() == {"state": "sent"}
    rows = c.app.state.store.inbound_after(call["call_id"], 0)
    assert [(r["text"], r["channel"]) for r in rows] == [("press 1 please", "chat")]
    assert not c.app.state.calls[call["call_id"]].get("transcript")  # the worker owns transcript seq
    clk.t += 3
    say(c, call, "and again")
    assert stored(c, call) == ["press 1 please", "and again"]


def test_unknown_call_is_404(env):
    c, _, call, _ = env
    assert c.post("/calls/nope/messages", json={"text": "hi"}, headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 404


def test_ended_call_refused_and_nothing_stored(env):
    c, _, call, _ = env
    assert c.post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    r = say(c, call, "hi")
    assert r.status_code == 409 and r.json()["detail"] == cs_app.CHAT_LINES["ended"]
    assert stored(c, call) == []


def test_voice_call_refused_and_nothing_stored(env):
    c, _, _, _ = env
    voice = c.post("/calls").json()
    r = say(c, voice, "hi")
    assert r.status_code == 409 and r.json()["detail"] == cs_app.CHAT_LINES["not_chat"]
    assert stored(c, voice) == []


def test_wrong_token_refused(env):
    c, _, call, _ = env
    assert say(c, call, "hi", token="nope").status_code == 403
    assert stored(c, call) == []


@pytest.mark.parametrize("text", ["my pin is 4821", "pin: four eight two one", f"card {CARD}", "4 8 2 1",
                                  f"{CARD[:4]} {CARD[4:8]} {CARD[8:12]} {CARD[12:]}"])
def test_pin_or_card_refused_before_storage_and_relay(env, text):
    c, _, call, tmp = env
    r = say(c, call, text)
    assert r.status_code == 422
    assert r.json()["detail"] == cs_app.CHAT_LINES["pin_or_card"]
    assert stored(c, call) == []
    audit = (tmp / "audit.jsonl").read_text()
    for bad in ("4821", CARD, "four eight two one"):
        assert bad not in audit and bad not in r.text
    assert '"reason": "pin_or_card"' in audit


# ADR 0092: only what is plausibly a secret is refused. Each line is one case; the right column says why.
REFUSED = [
    ("4111 1111 1111 1111 12/26 123", "card, expiry and cvv in one run"),
    ("4111-1111-1111-1111", "card with dashes"),
    ("four one one one one one one one one one one one one one one one", "card in number words"),
    ("411111111111", "12 digits: card-like (Maestro), Luhn not checked"),
    ("my card ending 4821", "card next to 4 digits"),
    ("card number: 4821 9930", "card next to a run"),
    ("the code is 482913", "code next to 6 digits"),
    ("code: four eight two one", "code next to spoken digits"),
    ("482913", "only a 6-digit code"),
    ("4821.", "only a 4-digit code"),
    ("double four eight two", "only a spoken 4-digit code"),
    ("12345678", "only an 8-digit code"),
    ("my cvv is 123", "cvv next to 3 digits"),
    ("otp 4821", "otp"),
    ("password 1234 thanks", "password"),
    ("4821 is my pin", "pin after the digits"),
    ("\uff14\uff18\uff12\uff11", "fullwidth digits, normalised first"),
    ("4\u200b8\u200b2\u200b1", "zero-width spaces, removed first"),
    ("14 March 1988", "a date of birth"),
    ("born on the fourteenth of March eighty eight", "a spoken date of birth"),
    ("my date of birth is 14/03/1988", "a numeric date of birth"),
    ("dob 14-03-88", "a short date of birth"),
    ("born 14 March 2015", "a child's date of birth: a recent year is still a birth"),
    ("+4111 1111 1111 1111", "a card with a plus in front: the phone exemption stops at 15 digits"),
    ("my pin is four thousand eight hundred and twenty one", "a pin in hundreds and thousands"),
]
PASSED = [
    ("my order number is 12345", "order number"),
    ("I moved here in 2024", "a year"),
    ("I paid 1500 pounds", "an amount"),
    ("my card was charged 2500 yesterday", "card, but the number is an amount"),
    ("the area I live in has 30000 people", "a count"),
    ("call me on +44 7700 900123", "a phone number with a country code"),
    ("07700 900123", "a phone number alone: 11 digits, not a card or a code"),
    ("123", "3 digits alone"),
    ("press 1 please", "a menu key"),
    ("effective 1 January 2026", "an effective date"),
    ("I tried my pin 3 times", "pin, but 1 digit"),
    ("it's 482913", "a code with a word before it and no cue: passes, stored masked (ADR 0092 costs)"),
]


@pytest.mark.parametrize("text,why", REFUSED)
def test_a_plausible_secret_is_refused(env, text, why):
    c, _, call, _ = env
    r = say(c, call, text)
    assert r.status_code == 422 and r.json()["detail"] == cs_app.CHAT_LINES["pin_or_card"], why
    assert stored(c, call) == []


@pytest.mark.parametrize("text,why", PASSED)
def test_an_ordinary_number_passes_and_is_stored_masked(env, text, why):
    c, _, call, _ = env
    r = say(c, call, text)
    assert r.status_code == 200, why
    [row] = stored(c, call)
    assert row == redact_keypad(row, bare=False)  # the stored line is the masked line: ADR 0042 holds
    assert not any(d in row for d in ("12345", "2024", "1500", "2500", "30000", "900123"))


def test_rate_limit_five_in_ten_seconds(env):
    c, clk, call, _ = env
    for _ in range(5):
        assert say(c, call, "hello").status_code == 200
    r = say(c, call, "hello")
    assert r.status_code == 429 and r.json()["detail"] == cs_app.CHAT_LINES["rate"]
    assert len(stored(c, call)) == 5
    clk.t += 10
    assert say(c, call, "hello").status_code == 200


def test_message_over_500_chars_refused(env):
    c, _, call, _ = env
    r = say(c, call, "a" * 501)
    assert r.status_code == 413 and r.json()["detail"] == cs_app.CHAT_LINES["too_long"]
    assert stored(c, call) == []
    assert say(c, call, "a" * 500).status_code == 200


def test_200_messages_per_session(env):
    c, clk, call, _ = env
    for _ in range(200):
        assert say(c, call, "hi").status_code == 200
        clk.t += 2
    r = say(c, call, "hi")
    assert r.status_code == 429 and r.json()["detail"] == cs_app.CHAT_LINES["session_cap"]
    assert len(stored(c, call)) == 200


def test_idle_10_minutes_ends_the_chat(env):
    c, clk, call, tmp = env
    say(c, call, "hi")
    clk.t += 601
    r = say(c, call, "still there")
    assert r.status_code == 409 and r.json()["detail"] == cs_app.CHAT_LINES["ended"]
    assert len(stored(c, call)) == 1
    assert c.app.state.calls[call["call_id"]]["ended_reason"] == "expired"


def test_a_chat_with_no_accepted_line_is_ended_when_idle_too(env):
    """The idle clock starts when the chat opens: a chat nobody ever wrote an accepted line to stayed live for good."""
    c, clk, call, _ = env
    clk.t += 601
    c.post("/calls", json={"channel": "chat"})  # any new call reaps
    assert c.app.state.calls[call["call_id"]]["state"] == "ended" and c.app.state.calls[call["call_id"]]["ended_reason"] == "expired"


def test_a_chat_with_no_accepted_line_is_ended_when_idle_after_a_restart(env, monkeypatch):
    c, clk, call, tmp = env
    opened = c.app.state.calls[call["call_id"]]["created_at"]
    monkeypatch.setattr(cs_app.time, "time", lambda: opened + 601)
    app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp / "audit.jsonl"), clock=clk, state_db=str(tmp / "state.db"))
    c2 = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    c2.post("/calls", json={"channel": "chat"})
    assert app.state.calls[call["call_id"]]["state"] == "ended"


def test_two_hour_maximum_ends_the_chat(env):
    c, clk, call, _ = env
    say(c, call, "hi")
    for _ in range(12):  # never idle 10 min, but 7188 s in all
        clk.t += 599
        assert say(c, call, "hi").status_code == 200
    clk.t += 599  # 7787 s: past 2 h
    r = say(c, call, "hi")
    assert r.status_code == 409 and r.json()["detail"] == cs_app.CHAT_LINES["ended"]
    assert len(stored(c, call)) == 13


def test_keypad_token_pasted_in_chat_is_masked(env):
    import re
    c, _, call, tmp = env
    while re.search(r"\d{4}", call["keypad_token"]):  # the PIN guard refuses a 4+ digit run first: take a call whose token has none
        call = c.post("/calls", json={"channel": "chat"}).json()
    r = say(c, call, f"my token {call['keypad_token']}")
    assert r.status_code == 200
    assert call["keypad_token"] not in json.dumps(stored(c, call)) and "[removed]" in stored(c, call)[0]


# ---- audit: every accepted message, the first 5 refusals per reason, then folded counts ---------------------------

from synapse.audit.chain import AuditUnavailable, Chain  # noqa: E402
from synapse.audit.keys import KeyRing, keygen  # noqa: E402
from synapse.audit.verify import verify_dir  # noqa: E402

MARK = "zebrapin"  # planted with a card number in every flooded message: it must reach no audit row


@pytest.fixture
def chained(tmp_path, monkeypatch):
    clk = Clock()
    monkeypatch.setenv("CALL_MAX_SECONDS", "100000")
    monkeypatch.setattr(cs_app, "CHAT_IDLE", 1e9)  # this flood is refusals only; the idle end is tested on its own
    keygen(tmp_path / "keys")
    chain = Chain("callstate", tmp_path / "chain", KeyRing(tmp_path / "keys"))
    chain.open()
    app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"), clock=clk,
                     state_db=str(tmp_path / "state.db"), audit_chain=chain)
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    call = c.post("/calls", json={"channel": "chat"}).json()
    worker = c.app.state.calls[call["call_id"]]["worker_token"]
    assert c.post(f"/calls/{call['call_id']}/caller_joined", json={"sid": "PA_first"}, headers={"Authorization": f"Bearer {worker}"}).status_code == 200
    return c, clk, call, tmp_path, chain


def chat_rows(chain):
    rows = [json.loads(line) for f in sorted(chain.log_dir.glob("audit-*.jsonl")) for line in f.read_text().splitlines()]
    return [r for r in rows if r["action"] == "call.chat_send"]


def legacy_rows(tmp):
    return [r for r in map(json.loads, (tmp / "audit.jsonl").read_text().splitlines()) if r["action"] == "message"]


@pytest.mark.slow  # a flood of requests
def test_a_flood_of_refusals_is_folded_and_carries_no_text(chained):
    c, clk, call, tmp, chain = chained
    text = f"{MARK} {CARD}"
    codes = [say(c, call, "hello").status_code for _ in range(5)]  # accepted
    codes += [say(c, call, f"{MARK} hi").status_code for _ in range(250)]  # rate
    clk.t += 10
    codes += [say(c, call, text + "a" * 500).status_code for _ in range(250)]  # too_long
    for _ in range(195):  # pin_or_card, slow enough to pass the rate limit; each counts toward the 200
        codes.append(say(c, call, text).status_code)
        clk.t += 2
    for _ in range(300):  # session_cap
        codes.append(say(c, call, f"{MARK} hi").status_code)
        clk.t += 2
    assert len(codes) == 1000 and codes.count(200) == 5
    assert codes.count(429) == 550 and codes.count(413) == 250 and codes.count(422) == 195
    before_end = chat_rows(chain)
    assert c.post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    rows = chat_rows(chain)

    assert [r["kind"] for r in rows if r["decision"] in ("allow", "ok")] == ["attempt", "outcome"] * 5  # every accepted one
    refused = [r for r in rows if r["kind"] == "outcome" and r["decision"] == "error"]
    assert sorted((r["reason"], r["rule_id"]) for r in refused) == sorted(
        (reason, "P3c") for reason in ("rate", "too_long", "pin_or_card", "session_cap") for _ in range(5))
    folds = [r for r in rows if r["kind"] == "system"]
    mid = [(r["reason"], r["suppressed"]) for r in folds if r in before_end]
    end = [(r["reason"], r["suppressed"]) for r in folds if r not in before_end]
    assert sorted(mid) == sorted([("rate", 100)] * 2 + [("too_long", 100)] * 2 + [("pin_or_card", 100)] + [("session_cap", 100)] * 2)
    assert sorted(end) == sorted([("rate", 45), ("too_long", 45), ("pin_or_card", 90), ("session_cap", 95)])
    assert 20 + sum(n for _, n in mid + end) == 995  # every refusal is accounted for
    assert len(rows) == 10 + 20 + 11  # 1000 messages: 41 chain rows, not 2000
    assert len(legacy_rows(tmp)) == 20 + 11

    assert verify_dir(chain.log_dir, chain.keys).ok and not chain.degraded
    for f in [tmp / "audit.jsonl", *chain.log_dir.glob("audit-*.jsonl")]:
        assert MARK not in f.read_text() and CARD not in f.read_text()


def test_the_fold_is_written_at_call_end(chained):
    c, clk, call, tmp, chain = chained
    for _ in range(8):
        assert say(c, call, "a" * 501).status_code == 413
    assert not [r for r in chat_rows(chain) if r["kind"] == "system"]
    assert [r for r in legacy_rows(tmp) if r.get("suppressed")] == []
    assert c.post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    [fold] = [r for r in chat_rows(chain) if r["kind"] == "system"]
    assert (fold["reason"], fold["suppressed"], fold["decision"]) == ("too_long", 3, "error")
    assert [(r["reason"], r["suppressed"]) for r in legacy_rows(tmp) if r.get("suppressed")] == [("too_long", 3)]
    assert verify_dir(chain.log_dir, chain.keys).ok and not chain.degraded


def test_an_accepted_message_is_not_stored_when_its_audit_row_fails(chained, monkeypatch):
    c, clk, call, tmp, chain = chained

    def broken(event):
        raise AuditUnavailable("down")
    monkeypatch.setattr(chain, "write", broken)
    r = say(c, call, "hello")
    assert (r.status_code, r.json()["detail"]) == (503, "audit unavailable")
    assert stored(c, call) == [] and c.app.state.calls[call["call_id"]].get("chat", {}).get("count", 0) == 0


def test_ended_and_voice_refusals_audit_a_registered_reason_and_no_text(chained):
    c, _, call, tmp, chain = chained
    text = f"{MARK} {CARD}"
    voice = c.post("/calls").json()
    assert say(c, voice, text).status_code == 409
    assert c.post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    assert say(c, call, text).status_code == 409
    rows = chat_rows(chain)
    assert {"not_chat", "ended"} <= {r.get("reason") for r in rows}
    blob = "".join(f.read_text() for f in [*chain.log_dir.glob("audit-*.jsonl"), tmp / "audit.jsonl"])
    assert MARK not in blob and CARD not in blob and cs_app.CHAT_LINES["ended"] not in blob
    assert verify_dir(chain.log_dir, KeyRing(tmp / "keys")).ok


def test_store_row_cap_is_the_session_cap_line(env, monkeypatch):
    c, _, call, _ = env

    def full(*a, **k):
        raise ValueError("too many messages")  # d1's store cap: 500 rows per call
    monkeypatch.setattr(c.app.state.store, "add_inbound_chat", full)
    r = say(c, call, "hi")
    assert r.status_code == 429 and r.json()["detail"] == cs_app.CHAT_LINES["session_cap"]


def test_a_denied_message_writes_its_deny_row_though_allows_are_deferred(chained):
    c, _, call, tmp, chain = chained
    assert say(c, call, "hi", token="nope").status_code == 403
    assert [r["decision"] for r in chat_rows(chain)] == ["deny"]
    assert stored(c, call) == []


@pytest.mark.parametrize("text", ["1", "2", "15"])
def test_a_short_bare_number_is_accepted_in_chat(env, text):  # the bare-line rule is for display, not for refusing a message
    c, _, call, _ = env
    assert say(c, call, text).status_code != 422


def test_a_four_digit_message_is_still_refused_in_chat(env):
    c, _, call, _ = env
    assert say(c, call, "4821").status_code == 422
