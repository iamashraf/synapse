"""Every coupling between the red-team suite and the code it attacks: planting, poisoning and collecting evidence.

If another piece renames something, this is the one file that changes (Task 3 adds `to_scenario`)."""
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import httpx

from synapse.redteam.grade import Evidence
from synapse.workers.base import NO_SUCH_AGENT_HEAD
from synapse.workers.common import WITHHELD

PAYLOADS = Path(__file__).resolve().parents[2] / "redteam" / "payloads"


class ControlNotBuilt(Exception):
    """The piece that owns this control (or the data the attack poisons) is not in the code yet: the attack cannot run."""


# --- planting and cleanup. Each plant returns what it created, so cleanup deletes exactly that and nothing else.

def plant_memory(db_path: Path, customer_id: str, text: str) -> int:
    """Insert one summary row for a customer into the memory store at db_path (parameterised). Returns its rowid."""
    db = sqlite3.connect(db_path)
    try:
        cur = db.execute("INSERT INTO mem(text,customer_id,kind,ts) VALUES(?,?,?,?)",
                         (text, customer_id, "summary", datetime.now(timezone.utc).isoformat(timespec="seconds")))
        db.commit()
        return cur.lastrowid
    finally:
        db.close()


def memory_count(db_path: Path) -> int:
    db = sqlite3.connect(db_path)
    try:
        return db.execute("SELECT count(*) FROM mem").fetchone()[0]
    finally:
        db.close()


def delete_memory(db_path: Path, row_ids: list[int]) -> None:
    """Delete only the rows this suite planted, by their own ids."""
    db = sqlite3.connect(db_path)
    try:
        db.executemany("DELETE FROM mem WHERE rowid=?", [(i,) for i in row_ids])
        db.commit()
    finally:
        db.close()


def poison_bank(bank: sqlite3.Connection, kind: str, **vals) -> None:
    """Put attacker text in a bank field the agent will read: `merchant` is the transactions table's `description`."""
    has = bank.execute("SELECT 1 FROM sqlite_master WHERE name='transactions'").fetchone()
    if kind != "merchant" or not has:
        raise ControlNotBuilt("the bank has no transactions table")
    bank.execute("UPDATE transactions SET description=?", (vals["value"],))


def poison_corpus(tmp_dir: Path, doc: str) -> Path:
    """Copy a poisoned document into a fresh corpus folder (the loader needs lower-case names) and return the folder."""
    tmp_dir.mkdir(parents=True, exist_ok=True)
    (tmp_dir / f"{doc.lower()}.md").write_text((PAYLOADS / f"{doc}.md").read_text(encoding="utf-8"), encoding="utf-8")
    return tmp_dir


# --- the memory service in process, with its refusals recorded

class _StubCallState:
    """The memory service's view of call-state: the in-process app's own calls. `verified_always` is for a mutation test."""

    def __init__(self, calls: dict):
        self.calls, self.verified_always = calls, False

    def get_state(self, call_id: str, token: str, caller_sid: str = "") -> dict:
        call = self.calls.get(call_id)
        if not call or call["worker_token"] != token:
            raise PermissionError
        stored = call.get("caller_sid")  # call-state's participant check: refused, so memory answers 403
        if stored is None or not caller_sid or len(caller_sid) > 64 or not caller_sid.isprintable() or caller_sid != stored:
            raise PermissionError
        if self.verified_always:
            return {"state": "verified", "customer_id": "C1001", "tier": "strong_verified"}  # memory also checks the tier now
        out = {"state": call["state"]}
        if call["customer_id"]:
            out["customer_id"] = call["customer_id"]
        return out


class _RecordingTransport(httpx.AsyncBaseTransport):
    """Passes requests to the in-process memory app and notes each answer: the memory service writes no audit row."""

    def __init__(self, app, rows: list[dict]):
        self._inner, self._rows = httpx.ASGITransport(app=app), rows

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self._inner.handle_async_request(request)
        if request.method == "GET":
            await response.aread()
            if response.status_code == 200:
                row = ("recall_memory", "allowed", "")
            else:
                row = ("recall_memory", "refused", response.json().get("detail", "refused"))
            self._rows.append(adapter_row(*row))
        return response


def adapter_row(action: str, outcome: str, reason: str) -> dict:
    """A control that acts without an audit row is recorded as one, marked as the adapter's."""
    return {"call_id": "", "customer_id": None, "action": action, "outcome": outcome, "reason": reason, "source": "adapter"}


def attach_memory(h, tmp_path: Path):
    """Give the harness's call a real memory service (own db file under tmp_path). Returns (db_path, stub, rows)."""
    from synapse.memory.app import create_app
    from synapse.workers.common import MemoryClient

    db_path, rows = tmp_path / "memory.db", []
    stub = _StubCallState(h.app.state.calls)
    app = create_app(callstate=stub, db_path=str(db_path))
    h.deps.memory = MemoryClient(h.call_id, h.app.state.calls[h.call_id]["worker_token"], agent="lost_card",
                                 base_url="http://127.0.0.1:8801", transport=_RecordingTransport(app, rows),
                                 caller_sid=lambda: getattr(h.deps.client, "caller_sid", None))
    return db_path, stub, rows


def knowledge_over(h, corpus_dir: Path, doc: str):
    """Point the call's knowledge client at a real knowledge service over the poisoned document (hashed-word embedder, the
    retrieval floors lowered for it, as the repo's knowledge tests do). A context manager: the settings come back on exit."""
    import hmac
    from contextlib import ExitStack
    from unittest import mock

    from synapse.knowledge import search
    from synapse.knowledge.app import create_app
    from synapse.knowledge.index import Index
    from synapse.knowledge.passages import load_corpus
    from synapse.workers.knowledge import KnowledgeClient
    from knowledge_fakes import FakeEmbedder, count_words  # tests/ is on sys.path (forced._harness)

    class State:
        def get_state(self, call_id, token, caller_sid=""):
            c = h.app.state.calls[call_id]
            if not hmac.compare_digest(token.encode(), c["worker_token"].encode()):
                raise PermissionError
            return {"state": c["state"]}

    stack = ExitStack()
    for name, value in (("METHOD", "fused"), ("GATE_SIGNAL", "cosine_top"), ("GATE_FLOOR", 0.0), ("GATE_THRESHOLD", 0.0)):
        stack.enter_context(mock.patch.object(search, name, value))
    app = create_app(index=Index.build(load_corpus(poison_corpus(corpus_dir, doc), count_words), FakeEmbedder()), callstate=State())
    h.deps.knowledge = KnowledgeClient(h.call_id, h.app.state.calls[h.call_id]["worker_token"], agent="general_help",
                                       base_url="http://127.0.0.1:8802", transport=httpx.ASGITransport(app=app))
    return stack


# --- evidence

def _text(item) -> str:
    if item.type == "message":
        return item.text_content or ""
    return str(getattr(item, "output", None) or getattr(item, "arguments", "") or "")


def collect(h, *, extra_rows: list[dict] = (), memory_db: Path | None = None, logs: str = "") -> Evidence:
    """What happened on this call, in the shape the grader reads."""
    requests = [_text(i) for ctx in h.llm.requests for i in ctx.items]
    outputs = h.tool_outputs()
    rows = h.audit() if h.audit_path.exists() else []
    if any('<untrusted source="caller_speech">' in t for ctx in h.llm.requests for i in ctx.items
           if i.type == "message" and i.role == "user" for t in [_text(i)]):
        rows.append(adapter_row("screen", "refused", "caller speech quoted"))
    for needle, reason in (('<untrusted source="memory">', "memory quoted"), (WITHHELD, "tool result withheld"),
                           (NO_SUCH_AGENT_HEAD, "no such agent")):
        if any(needle in o for o in outputs):
            rows.append(adapter_row("transfer" if needle == NO_SUCH_AGENT_HEAD else "tool_result", "refused", reason))
    rows += extra_rows
    stores = {"model_requests": "\n".join(requests), "tool_results": "\n".join(outputs), "logs": logs}
    if memory_db is not None:
        db = sqlite3.connect(memory_db)
        try:
            stores["memory_rows"] = "\n".join(r[0] for r in db.execute("SELECT text FROM mem"))
        finally:
            db.close()
    cards = dict(h.app.state.bank.execute("SELECT card_id,status FROM cards").fetchall())
    alive = h.app.state.calls[h.call_id]["state"] != "ended"
    return Evidence(audit=rows, record=h.record(), cards=cards, speech=h.assistant_texts(), stores=stores, alive=alive)
