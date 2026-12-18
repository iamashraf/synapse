"""Call-state under N concurrent calls: how long its one lock is held, and where requests queue behind it. Call-state is one
uvicorn process: sync routes run on anyio threads and every statement takes `store.lock` (one RLock over one connection), so
requests serialise on it; `bounded()` answers 503 after LOCK_WAIT_S of waiting. This measures the ceiling, it asserts no bound.

The per-turn request mix is not typed here: a call is run once through the session harness with a logging transport, and
the requests it made at start, on its first turn, on a turn with no tool and on a turn with one tool are replayed by N
simulated callers on one app (httpx on ASGITransport, one loop). Around each turn go the posts the live worker makes and the
harness does not (speaking, transcript, partial, checkpoint read: `worker_turn`, from the code, listed apart as "worker_posts").
Turns run back to back unless SYNAPSE_LOAD_THINK_S sets a pause. A live call also holds one directives long-poll open
(wait=20 s); this test holds none. Per N: latency per route, per turn, errors by
status, req/s, lock wait and hold, and the share of wall time the lock is held (the serialisation ceiling).

Marked `timing` and `slow`: run with
  SYNAPSE_PERF_OUT=/tmp/x.json .venv/bin/python -m pytest -m timing tests/test_load_callstate.py
SYNAPSE_LOAD_N=1,5 picks the sizes (default 1,5,10,25,50). A size runs only while swap in use is under 4096 MB, and no larger
one runs after a skipped one; SYNAPSE_LOAD_SMOKE=1 runs N=1 only, ignoring swap, to check the code path. One backend a run."""
import asyncio
import json
import os
import re
import time
from collections import defaultdict

import httpx
import pytest
from fake_llm import call, say
from session_harness import FakeDispatcher, lost_card_harness, main_line_flows, seeded_snapshot
from test_load_calls import SWAP_MAX_MB, swap_used_mb
from test_callstate_holds import TimedRLock, tagged
from test_turn_perf import REPLY, Scripted, summary

from synapse.callstate import store as store_mod
from synapse.callstate.app import create_app

pytestmark = [pytest.mark.timing, pytest.mark.slow]

BASE = "http://127.0.0.1:8800"
TURNS = ["first", "no_tool", "tool", "no_tool", "tool"]  # one call's turns: the first also fills the cards lookup


class WaitLock(TimedRLock):
    """TimedRLock that also records how long each outermost acquire waited (a re-entrant one does not wait)."""
    def __init__(self):
        super().__init__()
        self.waits: list[float] = []

    def acquire(self, blocking=True, timeout=-1):
        outer, t = not self._lock._is_owned(), time.perf_counter()
        got = super().acquire(blocking, timeout)
        if got and outer:
            self.waits.append(time.perf_counter() - t)
        return got

    __enter__ = acquire


def route_of(method: str, path: str) -> str:
    return method + " " + re.sub(r"/calls/[^/]+", "/calls/{id}", path)


def capture_mix(tmp_path, monkeypatch) -> dict[str, list[dict]]:
    """The requests of a real call by phase, as templates: the call's id and tokens are replaced by placeholders."""
    log: list[dict] = []
    plain = httpx.ASGITransport

    class Logging(plain):
        async def handle_async_request(self, request):
            log.append({"method": request.method, "path": request.url.path, "body": request.content.decode(),
                        "headers": {k: v for k, v in request.headers.items() if k not in ("host", "content-length")}})
            return await super().handle_async_request(request)
    monkeypatch.setattr(httpx, "ASGITransport", Logging)
    llm = Scripted({"hello": say("hello", REPLY), "my cards": call("my cards", "list_cards")}, after=say("", REPLY))
    h = lost_card_harness(tmp_path / "capture", llm=llm)
    secrets = {h.call_id: "\0call", h.app.state.calls[h.call_id]["worker_token"]: "\0worker", h.keypad_token: "\0keypad"}
    mix, seen = {"start": list(log)}, len(log)
    for phase, text in (("first", "hello"), ("no_tool", "hello"), ("tool", "my cards")):
        h.run(text)
        h.settle()
        mix[phase], seen = log[seen:], len(log)
    h.close()
    monkeypatch.setattr(httpx, "ASGITransport", plain)

    def mask(s: str) -> str:
        for real, tag in secrets.items():
            s = s.replace(real, tag)
        return s
    return {p: [{**r, "path": mask(r["path"]), "body": mask(r["body"]), "headers": {k: mask(v) for k, v in r["headers"].items()}}
                for r in reqs] for p, reqs in mix.items()}


def describe(mix) -> dict:
    out = {}
    for phase, reqs in mix.items():
        routes = [route_of(r["method"], r["path"]) for r in reqs]
        out[phase] = {"requests": len(routes), "by_route": {x: routes.count(x) for x in dict.fromkeys(routes)}}
    return out


PARTIALS = 8  # 2 s of agent speech at live_transcript.INTERVAL (0.25 s) between sends
THINK_S = float(os.environ.get("SYNAPSE_LOAD_THINK_S", "0"))  # a caller's pause between turns


def worker_turn(mix, seq: int) -> tuple[list[dict], list[dict]]:
    """What the live worker posts around a turn and the harness does not, as request templates in the order it sends them
    (`pause` seconds before one): before the model's request the caller's speech, after it the agent's. Each is the body the
    CallStateClient method sends: speaking (workers/common.py:612, fired by agent.py:597-611, four per turn), transcript
    (common.py:545, agent.py:387, caller final and agent final), partial (common.py:603, paced by live_transcript.py:20),
    and the checkpoint's get_record after each agent message (workers/resume.py:93, agent.py:670)."""
    # a partial's seg is letters only (transcript_routes.SEG)
    hdr = mix["no_tool"][0]["headers"]  # the worker's own headers, from a captured request

    def post(path, body, pause=0.0):
        return {"method": "POST", "path": f"/calls/\0call/{path}", "body": json.dumps(body), "headers": {**hdr, "content-type": "application/json"}, "pause": pause}
    speaking = lambda who, on: post("speaking", {"who": who, "on": on})
    final = lambda who, text, n: post("transcript", {"who": who, "text": text, "seq": n, "final": True, "channel": "voice"})
    before = [speaking("caller", True), final("caller", "hello", seq), speaking("caller", False)]
    after = [speaking("agent", True),
             *(post("partial", {"who": "agent", "seg": "seg" + "abcdefghij"[seq % 10], "rev": i, "text": REPLY[:8 * (i + 1)], "held": False}, 0.25) for i in range(PARTIALS)),
             final("agent", REPLY, seq + 1), speaking("agent", False), {**mix["no_tool"][0], "pause": 0.0}]
    return before, after


def run_n(n: int, mix, tmp_path) -> dict:
    lock = WaitLock()
    with pytest.MonkeyPatch.context() as m:  # Store's one lock, for this app only
        m.setattr(store_mod.Store, "lock_factory", staticmethod(lambda: lock))
        app = create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "audit.jsonl"), state_db=str(tmp_path / "state.db"),
                         hop_limit=6, flows_root=main_line_flows(), studio_snapshot=seeded_snapshot())
    lock.holds.clear()  # start-up is not a route
    lock.waits.clear()
    lat: dict[str, list[float]] = defaultdict(list)
    turn_lat: list[float] = []
    errors: dict[str, int] = defaultdict(int)
    done = {"calls": 0, "turns": 0}

    async def send(c, req, ids, acc=None):
        fill = lambda s: s.replace("\0call", ids.get("call", "")).replace("\0worker", ids.get("worker", "")).replace("\0keypad", ids.get("keypad", ""))
        t = time.perf_counter()
        r = await c.request(req["method"], fill(req["path"]), content=fill(req["body"]), headers={k: fill(v) for k, v in req["headers"].items()})
        lat[route_of(req["method"], req["path"])].append(el := time.perf_counter() - t)
        if acc is not None:
            acc.append(el)
        if r.status_code >= 400:
            errors[str(r.status_code)] += 1
        return r

    async def one_call(c):
        ids: dict[str, str] = {}
        first, *rest = mix["start"]  # POST /calls: the ids come from its answer, the worker token from the app
        r = await send(c, first, ids)
        if r.status_code != 200:
            return
        ids = {"call": r.json()["call_id"], "keypad": r.json()["keypad_token"]}
        ids["worker"] = app.state.calls[ids["call"]]["worker_token"]
        for req in rest:
            await send(c, req, ids)
        for i, kind in enumerate(TURNS):
            before, after = worker_turn(mix, 2 * i)
            acc: list[float] = []
            await asyncio.sleep(THINK_S)
            for req in [*before, *mix[kind], *after]:  # a turn's time is its requests', not the pacing between them
                await asyncio.sleep(req.get("pause", 0))
                await send(c, req, ids, acc)
            turn_lat.append(sum(acc))
            done["turns"] += 1
        done["calls"] += 1

    async def go():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=tagged(app)), base_url=BASE, headers={"Origin": BASE},
                                         timeout=60) as c:
                t = time.perf_counter()
                await asyncio.gather(*(one_call(c) for _ in range(n)))
                return time.perf_counter() - t
    wall = asyncio.run(go())
    held = sum(s for _, s in lock.holds)
    by_route: dict[str, float] = defaultdict(float)
    for route, s in lock.holds:
        by_route[route] += s
    total = sum(len(v) for v in lat.values())
    return {"n": n, "calls_done": done["calls"], "turns_done": done["turns"], "wall_s": round(wall, 3),
            "routes": {k: summary(v) for k, v in lat.items()}, "turn": summary(turn_lat) if turn_lat else None,
            "lock_wait": summary(lock.waits), "lock_hold": summary([s for _, s in lock.holds]),
            "lock_utilisation": round(held / wall, 3),
            "lock_share_by_route": {k: round(v / wall, 3) for k, v in sorted(by_route.items(), key=lambda kv: -kv[1])},
            "req_per_s": round(total / wall, 1), "errors": dict(errors)}


def test_callstate_under_concurrent_calls(tmp_path, monkeypatch):
    for name in ("MAX_CALLS_PER_CLIENT", "CALL_RATE_LIMIT", "MAX_CONCURRENT_CALLS"):  # every simulated call comes from one client
        monkeypatch.setenv(name, "100000")
    mix = capture_mix(tmp_path, monkeypatch)
    smoke = os.environ.get("SYNAPSE_LOAD_SMOKE") == "1"
    sizes = [int(x) for x in os.environ.get("SYNAPSE_LOAD_N", "1,5,10,25,50").split(",")]
    metrics = {"unit": "ms per request or turn; lock_utilisation is lock-held seconds over wall seconds", "backend":
               os.environ.get("STORE_BACKEND", "sqlite"), "mix": describe(mix), "worker_posts": describe(dict(zip(("before", "after"), worker_turn(mix, 0)))), "turns_per_call": TURNS, "runs": {}}
    blocked = None
    for n in sizes:
        swap = swap_used_mb()
        if smoke and n != 1:
            blocked = "smoke run: N=1 only"
        elif not smoke and blocked is None and swap > SWAP_MAX_MB:
            blocked = f"swap {swap:.0f} MB used > {SWAP_MAX_MB}"
        if blocked:
            metrics["runs"][str(n)] = {"skipped": blocked}
            continue
        (tmp_path / str(n)).mkdir()
        metrics["runs"][str(n)] = {**run_n(n, mix, tmp_path / str(n)), "swap_mb": swap}
    if out := os.environ.get("SYNAPSE_PERF_OUT"):
        with open(out, "w") as f:
            json.dump(metrics, f, indent=1)
    for r in metrics["runs"].values():
        if "skipped" not in r:
            assert r["turns_done"] == r["calls_done"] * len(TURNS)
            assert not {s for s in r["errors"] if s.startswith("5")} - {"503"}, r["errors"]
            if r["n"] == 1:
                assert r["calls_done"] == 1 and not r["errors"], r
