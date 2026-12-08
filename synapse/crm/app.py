"""The demo CRM: the bank's record of a customer (seeded). Only the MCP server may reach it; it checks nothing itself."""
import datetime
import sqlite3
from contextlib import closing
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field

from synapse.bodylimit import BodyLimit

CustomerId = Annotated[str, Path(pattern=r"^C[0-9]{4}$")]

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS customers(id TEXT PRIMARY KEY, name TEXT, segment TEXT, preferred_channel TEXT)",
    "CREATE TABLE IF NOT EXISTS past_calls(customer_id TEXT, date TEXT, reason TEXT, outcome TEXT)",
    "CREATE TABLE IF NOT EXISTS tickets(id INTEGER PRIMARY KEY, customer_id TEXT, topic TEXT, status TEXT, note TEXT, opened TEXT)",
)
CUSTOMERS = [  # the ids and names call-state seeds (callstate/app.py, callstate/demo_seed.py)
    ("C1001", "Marta Lindqvist", "premier", "phone"), ("C1002", "Daniel Osei", "standard", "sms"),
    ("C2001", "Ana Demo", "standard", "email"), ("C2002", "Bo Demo (DOB check fails)", "standard", "phone"),
    ("C2003", "Cy Demo", "premier", "sms"), ("C2004", "Dee Demo", "standard", "phone"),
    ("C2005", "Eli Demo", "student", "email"), ("C2006", "Fay Demo", "business", "phone"),
]
PAST_CALLS = [
    ("C1001", "2026-09-02", "balance question", "resolved"), ("C1001", "2026-09-20", "card declined", "resolved"),
    ("C1001", "2026-10-05", "travel notice", "resolved"), ("C1001", "2026-10-28", "disputed payment", "transferred"),
    ("C1001", "2026-11-12", "dispute follow-up", "resolved"), ("C1001", "2026-11-30", "lost card", "card replaced"),
    ("C1002", "2026-11-18", "damaged card", "card replaced"), ("C2001", "2026-11-25", "stolen card", "card replaced"),
]
TICKETS = [
    ("C1001", "payment", "closed", "disputed card payment", "2026-10-28"),
    ("C1001", "delivery", "open", "replacement card on its way", "2026-11-30"),
    ("C1002", "card", "closed", "damaged card", "2026-11-18"),
]


class NewTicket(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    topic: Literal["card", "delivery", "payment", "account", "other"]
    note: str = Field(min_length=1, max_length=100)


def create_app(db_path) -> FastAPI:
    def connect():
        db = sqlite3.connect(db_path, timeout=5)
        db.row_factory = sqlite3.Row
        return closing(db)

    with connect() as db, db:
        db.execute("BEGIN IMMEDIATE")  # two starts at once seed once
        for ddl in SCHEMA:
            db.execute(ddl)
        if not db.execute("SELECT 1 FROM customers").fetchone():
            db.executemany("INSERT INTO customers VALUES(?,?,?,?)", CUSTOMERS)
            db.executemany("INSERT INTO past_calls VALUES(?,?,?,?)", PAST_CALLS)
            db.executemany("INSERT INTO tickets(customer_id,topic,status,note,opened) VALUES(?,?,?,?,?)", TICKETS)

    def customer(db, cid):
        row = db.execute("SELECT name, segment, preferred_channel FROM customers WHERE id=?", (cid,)).fetchone()
        if row is None:
            raise HTTPException(404, "unknown customer")
        return dict(row)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(BodyLimit, limit=2048)

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.get("/customers/{customer_id}/profile")
    def profile(customer_id: CustomerId):
        with connect() as db:
            return customer(db, customer_id)

    @app.get("/customers/{customer_id}/past-calls")
    def past_calls(customer_id: CustomerId):
        with connect() as db:
            customer(db, customer_id)
            rows = db.execute("SELECT date, reason, outcome FROM past_calls WHERE customer_id=? ORDER BY date DESC LIMIT 5",
                              (customer_id,))
            return {"calls": [dict(r) for r in rows]}

    @app.get("/customers/{customer_id}/tickets")
    def tickets(customer_id: CustomerId):
        with connect() as db:
            customer(db, customer_id)
            # every open ticket, and as many recent closed ones as fit in ten
            rows = db.execute("SELECT id, topic, status FROM tickets WHERE customer_id=? "
                              "ORDER BY status='open' DESC, id DESC LIMIT 10", (customer_id,))
            return {"tickets": [dict(r) for r in rows]}

    @app.post("/customers/{customer_id}/tickets", status_code=201)
    def open_ticket(customer_id: CustomerId, body: NewTicket):
        with connect() as db, db:
            customer(db, customer_id)
            cur = db.execute("INSERT INTO tickets(customer_id,topic,status,note,opened) VALUES(?,?,'open',?,?)",
                             (customer_id, body.topic, body.note, datetime.date.today().isoformat()))
            return {"id": cur.lastrowid, "topic": body.topic, "status": "open"}

    return app
