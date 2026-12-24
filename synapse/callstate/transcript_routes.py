import logging
import threading
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Path, Response
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from synapse.versioned import iso_z
from synapse.callmemory import RECALL_ITEM_MAX, RECALL_ITEMS, SUMMARY_MAX
from synapse.guard import KEEP_MAX, PUBLIC_NUMBER, PUBLIC_VALUE, PUBLIC_VALUES_MAX, RESULT_MAX, cue_state, mask_display, mask_keeping, mask_partial, screen
from synapse.tiers import tier_ok

from .ctx import Ctx
from .studiopin import call_vocab
from .transcript import MAX_TEXT, actor_of, add_line, mark_truncated, mask, update_line

log = logging.getLogger(__name__)


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid")
    passage_id: str = Field(max_length=120)
    document: str = Field(max_length=200)
    heading_path: str = Field(max_length=300)
    effective_date: str | None = Field(None, max_length=10)


Verdict = Literal["pass", "fail", "not_run"]


class Checks(BaseModel):
    """The knowledge worker's output checks on the reply (workers/knowledge_record.py checks_for): verdicts only."""
    model_config = ConfigDict(extra="forbid")
    citation: Verdict
    figures: Verdict
    advice: Verdict
    currency: Verdict


class Grounding(BaseModel):
    """What backed an agent's reply (workers/knowledge.py): the sources it cited, or that it refused for want of any."""
    model_config = ConfigDict(extra="forbid")
    status: Literal["answered", "refused_below_floor", "uncited", "model_error"]
    gate_score: float | None = Field(None, ge=0, le=1)
    sources: list[Source] = Field(default_factory=list, max_length=6)
    checks: Checks | None = None  # absent from a worker before the checks rode the grounding
    public: list[Annotated[str, Field(pattern=f"^{PUBLIC_NUMBER}$")]] | None = Field(None, max_length=KEEP_MAX)  # published numbers the line may show


SEG = r"^[a-z]{1,16}$"  # letters only: the console masks digit runs in any field it does not know
Seconds = Annotated[float, Field(ge=0, le=86400)]
Timed = Field(default_factory=list, max_length=8)  # TurnEvidence.MAX: the worker keeps no more per list
Tokens = Annotated[int, Field(ge=0, le=10_000_000, strict=True)]  # workers/common.py TOKENS_MAX


class ToolRun(BaseModel):
    """One tool run of the turn (workers/common.py _tool_run): its name, seconds and, for a connector tool, its attempts."""
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    s: Seconds
    attempts: int | None = Field(None, ge=0, le=20, strict=True)
    # names, flags and this call's handles only; anything else arrives as "withheld" (workers/common.py shown_args)
    args: dict[Annotated[str, Field(pattern=r"^[a-z_]{1,32}$")], bool | Annotated[str, Field(pattern=r"^(?:(?:card|txn)-[0-9]{1,2}|withheld)$")]] | None = Field(None, max_length=8)
    # the worker's list of declared-public field values (workers/mcp_tools.py public_values); `result` keeps them, masks the rest
    public: list[Annotated[str, Field(pattern=f"^{PUBLIC_VALUE}$")]] | None = Field(None, max_length=PUBLIC_VALUES_MAX)
    result: Annotated[str, Field(max_length=RESULT_MAX), AfterValidator(lambda v, info: mask_keeping(v, info.data.get("public") or []))] | None = None  # a public tool's, masked again
    outcome: str | None = Field(None, pattern=r"^[a-z_]{1,32}$")
    from_s: Seconds | None = None  # start, from the turn's first tool: overlapping runs were parallel


class MemorySource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(pattern=r"^[a-z_]{1,20}$")
    at: str | None = Field(None, pattern=r"^\d{4}-\d\d-\d\d$")  # the day the item was saved


class Timings(BaseModel):
    """One agent turn's timings (workers/common.py turn_timings): numbers only, so nothing here needs masking."""
    model_config = ConfigDict(extra="forbid")
    end_of_turn_s: Seconds | None = None  # the end of the caller's speech to the turn decision (the library's end_of_turn_delay)
    first_audio_s: Seconds | None = None  # the end of the caller's turn to the first audio frame of the answer
    stt_s: list[Seconds] = Timed
    llm_ttft_s: list[Seconds] = Timed  # one per model request of the turn
    tts_ttfb_s: list[Seconds] = Timed
    # the turn's model input: uncached, read from the provider's cache, written to it (absent: no model request)
    input_tokens: Tokens | None = None
    cache_read_tokens: Tokens | None = None
    cache_creation_tokens: Tokens | None = None
    output_tokens: Tokens | None = None  # the turn's model output
    model: str | None = Field(None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,79}$")  # the voice model id (config, never text)
    cost_usd: Annotated[float, Field(ge=0, le=1000)] | None = None  # the voice model's cost of the turn (absent: unpriced)
    tools: list[ToolRun] = Field(default_factory=list, max_length=8)
    memory_sources: list[MemorySource] = Field(default_factory=list, max_length=8)  # each item memory gave the turn, never its text
    memory_reads: dict[Annotated[str, Field(pattern=r"^[a-z_]{1,20}$")], Annotated[int, Field(ge=0, le=8, strict=True)]] | None = Field(None, max_length=8)


class LineBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    who: Literal["caller", "agent", "person"]
    text: str = Field(max_length=2000)  # masked first, then cut to MAX_TEXT: a number split by the cut cannot leak
    seq: int = Field(ge=0)
    final: bool = True
    channel: Literal["voice", "chat"] | None = None  # the turn's own channel, for chat+voice calls; absent: the call's
    grounding: Grounding | None = None  # an agent line's retrieval evidence; masked like the text
    directive: int | None = Field(None, ge=0, le=2**62)  # a person line: the person_say directive it delivers, taken in the same step
    timings: Timings | None = None  # an agent line's turn timings
    seg: str | None = Field(None, pattern=SEG)  # the live segment this final ends: its partial row goes in the same step
    truncated: bool = False  # the caller cut the line off: its text is what was played
    person: str | None = Field(None, pattern=r"^[A-Za-z0-9_.-]{1,64}$")  # a spoken person line: the staff user whose track it came from
    cue: bool = False  # an agent line cut before it named the secret it asks for: the cue window opens as if it had


class PartialBody(BaseModel):
    """A line still being spoken, masked by the worker (guard.mask_partial) and again here. Never stored on the call."""
    model_config = ConfigDict(extra="forbid")
    who: Literal["caller", "agent", "person"]
    seg: str = Field(pattern=SEG)
    rev: int = Field(ge=0, le=2**31)  # rises within a seg
    text: str = Field(max_length=2000)
    held: bool  # a number at the end is withheld while it may still grow


class UpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=2000)
    final: bool


class RecallBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[str] = Field(max_length=RECALL_ITEMS)  # the memory service's recall pack as lines; masked, screened, cut here


class RatingBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rating: Annotated[int, Field(ge=1, le=5, strict=True)] | None  # the worker's word map; None: the answer was unrated


class SummaryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=4000)  # model output: masked, screened, then cut to SUMMARY_MAX


class SpeakingBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    who: Literal["caller", "agent", "person"]
    on: bool


MAX_TRACKED = 2000


class Window:
    """Sliding-window limit per key. The table is bounded: stale keys go first, then the oldest key."""

    def __init__(self, limit: int, window: float, max_tracked: int = MAX_TRACKED):
        self.limit, self.window, self.max_tracked = limit, window, max_tracked
        self.hits: dict = {}
        self._lock = threading.Lock()

    def admit(self, key, now: float) -> bool:
        with self._lock:
            if key not in self.hits and len(self.hits) >= self.max_tracked:
                self.hits = {k: v for k, v in self.hits.items() if v[-1] > now - self.window}
                if len(self.hits) >= self.max_tracked:
                    del self.hits[next(iter(self.hits))]
            times = [t for t in self.hits.get(key, []) if t > now - self.window]
            ok = len(times) < self.limit
            if ok:
                times.append(now)
            self.hits.pop(key, None)  # re-insert: dict order is least recently used first
            self.hits[key] = times
            return ok


def router(ctx: Ctx) -> APIRouter:
    r = APIRouter()
    updates, finals, speaking = Window(5, 1.0), Window(20, 1.0), Window(10, 1.0)  # all per call: a rotating seq is no new key
    partials = Window(10, 1.0)  # both speakers at the worker's 2/s each stay under it
    cuts = Window(5, 1.0)  # a barge-in marks one cut; the window only stops a loop
    summaries = Window(2, 1.0)  # the worker writes one about every three exchanges
    busy = HTTPException(429, "too many requests", headers={"Retry-After": "1"})

    @r.post("/calls/{call_id}/transcript", status_code=204)
    def transcript(call_id: str, body: LineBody, authorization: str = Header(""), x_caller_sid: str = Header(""),
                   _gate=ctx.gate("call.transcript_write")):
        ctx.worker_call(call_id, authorization)
        if not finals.admit(call_id, ctx.clock()):  # after auth, before the lock: a looping worker never holds it
            raise busy
        with ctx.mutate(call_id) as call:
            if call.get("channel") != "chat":  # a chat call has no participant sid; voice and chat+voice keep the check
                ctx.check_caller(call, x_caller_sid)
            if call["state"] == "ended":
                raise HTTPException(409, "call ended")
            if body.directive is not None:
                if body.who != "person" or ctx.directive_state is None or (st := ctx.directive_state(call_id, body.directive)) is None:
                    raise HTTPException(422, "no such person turn")
                if st == "taken":
                    return Response(status_code=204)  # a repeat of a delivered turn (a lost answer, a restarted worker): nothing to add
                if st == "stale":  # typed by someone who no longer holds the call: never shown inside another person's session
                    ctx.take_directive(call_id, body.directive)  # taken, so the worker does not retry it; the 409 is final for it
                    ctx.audit(call, "person_line", "refused", "person turn not current")
                    raise HTTPException(409, "person turn not current")
            person = None
            if body.who == "person":
                holder = ctx.call_owner(call_id) if ctx.call_owner is not None else None
                if holder is None:
                    raise HTTPException(409, "no person has the call")
                person = holder if body.directive is not None else body.person  # a typed turn is the holder's (checked above); a spoken one names its speaker
                if person is None:
                    raise HTTPException(422, "a spoken person line names its speaker")
                if person != holder and person not in (ctx.call_handlers(call_id) if ctx.call_handlers is not None else []):
                    raise HTTPException(409, "that person never held this call")  # a late line from a past holder keeps their name
            at = iso_z(ctx.wall())
            if body.cue and body.who == "agent":
                cue_state.step(call_id, "pin")  # opens or renews the window; a flag, never text from the worker
            line = add_line(call.setdefault("transcript", []), body.who, body.text, body.seq, at,
                            secrets=(call.get("keypad_token", ""), call.get("worker_token", "")), final=body.final, call_id=call_id,
                            grounding=body.grounding.model_dump() if body.grounding else None,
                            timings=body.timings.model_dump(exclude_none=True) if body.timings else None,
                            seg=body.seg, truncated=body.truncated, vocab=call_vocab(call))
            if line and body.who == "agent" and (by := actor_of(call)):
                line["by"] = by
            if line and person:
                line["by"] = {"person": person}
            if (line or body.seg) and ctx.store is not None:  # the same transaction: no moment shows the final and its partial together
                ctx.store.drop_partials(call_id, body.who, body.seg)
            if line and (chan := "chat" if call.get("channel") == "chat" else body.channel if call.get("channel") == "chat+voice" else None):
                line["channel"] = chan  # a chat call's lines are chat; chat+voice takes the worker's per-turn tag; a voice call's lines stay untagged
            if body.directive is not None:
                if line is None:  # its seq was already used: the turn is not stored, so it stays open for the retry
                    raise HTTPException(503, "seq repeat")
                ctx.take_directive(call_id, body.directive)  # the same transaction as the line: stored and taken, or neither
        return Response(status_code=204)  # events are written by create_app's mutate, which diffs the list

    @r.post("/calls/{call_id}/transcript/{seq}/cut", status_code=204)
    def cut(call_id: str, seq: int = Path(ge=0), authorization: str = Header(""), x_caller_sid: str = Header(""),
            _gate=ctx.gate("call.transcript_write")):
        ctx.worker_call(call_id, authorization)
        if not cuts.admit(call_id, ctx.clock()):
            raise busy
        with ctx.mutate(call_id) as call:
            if call.get("channel") != "chat":  # a chat call has no participant sid; voice and chat+voice keep the check
                ctx.check_caller(call, x_caller_sid)
            if call["state"] == "ended":
                raise HTTPException(409, "call ended")
            lines = call.get("transcript") or []
            if not any(l["seq"] == seq for l in lines):
                raise HTTPException(404, "no such line")
            mark_truncated(lines, seq)  # already cut: nothing changes, so no event and no write
        return Response(status_code=204)  # the event comes from create_app's mutate diff; no audit row

    @r.patch("/calls/{call_id}/transcript/{seq}", status_code=204)
    def update(call_id: str, body: UpdateBody, seq: int = Path(ge=0), authorization: str = Header(""), x_caller_sid: str = Header(""),
               _gate=ctx.gate("call.transcript_write")):
        ctx.worker_call(call_id, authorization)
        if not (finals if body.final else updates).admit(call_id, ctx.clock()):  # after auth, before the 404: made-up seqs count
            raise busy
        with ctx.mutate(call_id) as call:
            if call.get("channel") != "chat":  # a chat call has no participant sid; voice and chat+voice keep the check
                ctx.check_caller(call, x_caller_sid)
            if call["state"] == "ended":
                raise HTTPException(409, "call ended")
            done = update_line(call.setdefault("transcript", []), seq, body.text, body.final,
                               secrets=(call.get("keypad_token", ""), call.get("worker_token", "")), call_id=call_id, vocab=call_vocab(call))
            if done == "missing":
                raise HTTPException(404, "no such line")
            if done == "final":
                raise HTTPException(409, "line is final")
        return Response(status_code=204)  # "ignored" changed nothing, so the mutate diff writes no event

    @r.post("/calls/{call_id}/speaking", status_code=204)
    def speak(call_id: str, body: SpeakingBody, authorization: str = Header(""), x_caller_sid: str = Header(""),
              _gate=ctx.gate("call.transcript_live")):
        ctx.worker_call(call_id, authorization)
        if not speaking.admit(call_id, ctx.clock()):
            raise busy
        with ctx.mutate(call_id) as call:  # the ended check and the row share one lock and one transaction
            if call.get("channel") != "chat":  # a chat call has no participant sid; voice and chat+voice keep the check
                ctx.check_caller(call, x_caller_sid)
            if call["state"] == "ended":
                raise HTTPException(409, "call ended")
            at = iso_z(ctx.wall())
            ctx.store.add_events([{"call_id": call_id, "trace_id": call.get("trace_id"), "at": at, "kind": "call.speaking",
                                   "data": {"who": body.who, "on": body.on}, "replaces": "who"}])  # nothing is stored on the call
        return Response(status_code=204)

    @r.post("/calls/{call_id}/partial", status_code=204)
    def partial(call_id: str, body: PartialBody, authorization: str = Header(""), x_caller_sid: str = Header(""),
                _gate=ctx.gate("call.transcript_live")):
        """One live partial: an event row replaced per speaker, never a line of the record. 409 once its seg has a final
        or the call ended; an older rev of the current seg is ignored (204, nothing written)."""
        call = ctx.worker_call(call_id, authorization)
        if not partials.admit(call_id, ctx.clock()):
            raise busy
        # masked before the lock (the slow part), and no copy of the call: a partial changes nothing on it
        text, held = mask_partial(body.text + " ", (call.get("keypad_token", ""), call.get("worker_token", "")))
        at = iso_z(ctx.wall())
        with ctx.lock:  # the checks and the row in one step: an end or a final cannot land between them
            call = ctx.worker_call(call_id, authorization)
            if call.get("channel") != "chat":
                ctx.check_caller(call, x_caller_sid, read=True)  # read: refuses another sid and binds nothing
            if call["state"] == "ended":
                raise HTTPException(409, "call ended")
            if any(l.get("seg") == body.seg for l in call.get("transcript") or []):
                raise HTTPException(409, "segment is final")
            if any(r["kind"] == "call.transcript_partial" and r["data"].get("who") == body.who and r["data"].get("seg") == body.seg
                   and r["data"].get("rev", -1) >= body.rev for r in ctx.store.live_rows(call_id)):
                return Response(status_code=204)
            ctx.store.add_events([{"call_id": call_id, "trace_id": call.get("trace_id"), "at": at, "kind": "call.transcript_partial",
                                   "data": {"who": body.who, "seg": body.seg, "rev": body.rev, "text": text[-MAX_TEXT:],
                                            "held": body.held or held, "channel": call.get("channel", "voice")}, "replaces": "who"}])
        return Response(status_code=204)

    @r.post("/calls/{call_id}/rating", status_code=204)
    def rating(call_id: str, body: RatingBody, x_caller_sid: str = Header(""), _gate=ctx.gate("call.rating_write")):  # the gate checks the worker token
        """The caller's spoken answer to the feedback question, as a number or unrated: one call.feedback event per call,
        for the whole call (no agent). A repeat adds nothing. The web rating is a separate event (source absent)."""
        with ctx.mutate(call_id) as call:
            if call.get("channel") != "chat":
                ctx.check_caller(call, x_caller_sid)
            if call["state"] == "ended":
                raise HTTPException(409, "call ended")
            if call.get("spoken_rating_done"):
                return Response(status_code=204)
            call["spoken_rating_done"] = True
            ctx.store.add_events([{"call_id": call_id, "trace_id": call.get("trace_id"), "at": iso_z(ctx.wall()), "kind": "call.feedback",
                                   "data": {"source": "voice", "rating": body.rating, "status": "unrated" if body.rating is None else "rated"}}])
        return Response(status_code=204)

    @r.put("/calls/{call_id}/summary", status_code=204)
    def summary(call_id: str, body: SummaryBody, x_caller_sid: str = Header(""), _gate=ctx.gate("call.summary_write")):  # the gate checks the worker token
        """The worker's summary of the call so far, for the next handoff note. Model output: masked before it is
        stored, refused when the guard flags it, and the answer never depends on the account. No audit row and no event."""
        if not summaries.admit(call_id, ctx.clock()):
            raise busy
        with ctx.mutate(call_id) as call:
            if call.get("channel") != "chat":  # a chat call has no participant sid; voice and chat+voice keep the check
                ctx.check_caller(call, x_caller_sid)
            if call["state"] == "ended":
                raise HTTPException(409, "call ended")
            if call.get("summary_off"):  # the caller's data was forgotten on this call: a late write must not land
                raise HTTPException(409, "summary off")
            text = mask(body.text, (call.get("keypad_token", ""), call.get("worker_token", "")), call_id=call_id)
            rules = [] if not text.strip() else screen(text).reasons  # a blank one would erase the summary it replaces
            if not text.strip() or rules:
                code = "flagged" if rules else "blank"  # a fixed code and the closed rule ids only, never the text
                log.warning("call %s: summary refused: %s %s", call_id, code, ",".join(rules))
                raise HTTPException(422, "summary refused", headers={"X-Refused": code})
            call["record"].summary = text[:SUMMARY_MAX]  # cut after masking: a half number cannot leak
        return Response(status_code=204)

    @r.put("/calls/{call_id}/recall", status_code=204)
    def recall(call_id: str, body: RecallBody, x_caller_sid: str = Header(""), _gate=ctx.gate("call.recall_write")):
        """Memory of earlier calls, fetched once when the caller reached the recall tier, so every agent after a handoff or a
        resume reads the same lines. Stored data, never instructions: each line is masked and cut, a flagged line
        is dropped. The same clears and fence as the summary."""
        with ctx.mutate(call_id) as call:
            if call.get("channel") != "chat":
                ctx.check_caller(call, x_caller_sid)
            if call["state"] == "ended":
                raise HTTPException(409, "call ended")
            if call.get("summary_off"):  # forgotten on this call: the same fence as the summary
                raise HTTPException(409, "summary off")
            if call.get("guard_locked") or not tier_ok(call["record"].tier, "memory.recall"):
                raise HTTPException(403, "caller not verified")
            secrets = (call.get("keypad_token", ""), call.get("worker_token", ""))
            lines = [mask(x[:4 * RECALL_ITEM_MAX], secrets, call_id=call_id)[:RECALL_ITEM_MAX] for x in body.items]
            rec = call["record"]
            rec.recall = [x for x in lines if x.strip() and not screen(x).flagged]
            rec.recalled_facts = sum(x.startswith("Fact: ") for x in rec.recall)  # the lines recall_lines writes (workers/common.py)
            rec.recalled_open = sum(not x.startswith("Fact: ") and "; pending nothing;" not in x for x in rec.recall)
        return Response(status_code=204)

    return r
