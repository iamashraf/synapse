"""The demo card delivery service: orders for replacement cards (seeded). Only the MCP server may reach it."""
import sqlite3
from datetime import datetime, timezone
from contextlib import closing
from typing import Annotated

from fastapi import FastAPI, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field

from synapse.bodylimit import BodyLimit

CustomerId = Annotated[str, Path(pattern=r"^C[0-9]{4}$")]

SCHEMA = ("CREATE TABLE IF NOT EXISTS orders(customer_id TEXT PRIMARY KEY, card_id TEXT, status TEXT, carrier_step TEXT, "
          "expected_date TEXT, address TEXT)")
CHANGES = "CREATE TABLE IF NOT EXISTS address_changes(customer_id TEXT, old TEXT, new TEXT, at TEXT)"
# one order per customer; ids and cards as call-state seeds them
ORDERS = [
    ("C1001", "CARD-1001-A", "in_transit", "at the local depot", "2026-12-10", "14 Harbour Road, Bristol"),
    ("C1002", "CARD-1002-A", "delivered", "delivered to the door", "2026-11-24", "3 Mill Lane, York"),
    ("C2001", "CARD-2001-A", "printing", "not yet with the carrier", "2026-12-14", "8 Example Street, Leeds"),
    ("C2003", "CARD-2003-B", "dispatched", "collected by the carrier", "2026-12-11", "21 Sample Avenue, Bath"),
]


class NewAddress(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    address: str = Field(min_length=5, max_length=100)


def create_app(db_path) -> FastAPI:
    def connect():
        db = sqlite3.connect(db_path, timeout=5)
        db.row_factory = sqlite3.Row
        return closing(db)

    with connect() as db, db:
        db.execute("BEGIN IMMEDIATE")  # two starts at once seed once
        db.execute(SCHEMA)
        db.execute(CHANGES)
        # a seed order added later reaches an existing volume; an existing order keeps its runtime address and status
        db.executemany("INSERT OR IGNORE INTO orders VALUES(?,?,?,?,?,?)", ORDERS)

    def order(db, cid):
        row = db.execute("SELECT status, carrier_step, expected_date FROM orders WHERE customer_id=?", (cid,)).fetchone()
        if row is None:
            raise HTTPException(404, "no replacement card order")
        return dict(row)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(BodyLimit, limit=2048)

    @app.get("/healthz")
    def healthz():
        with connect() as db:
            db.execute("SELECT 1 FROM orders LIMIT 1")  # a DB that cannot answer is not healthy: the error is a 500
        return {"ok": True}

    @app.get("/customers/{customer_id}/delivery")
    def track(customer_id: CustomerId):
        with connect() as db:
            return order(db, customer_id)

    @app.put("/customers/{customer_id}/delivery/address")
    def change_address(customer_id: CustomerId, body: NewAddress):
        with connect() as db, db:
            db.execute("BEGIN IMMEDIATE")  # the old address and the change are one transaction
            before = db.execute("SELECT address FROM orders WHERE customer_id=? AND status!='delivered'", (customer_id,)).fetchone()
            if before is None:
                order(db, customer_id)  # 404 when there is no order at all
                raise HTTPException(409, "already delivered")
            db.execute("UPDATE orders SET address=? WHERE customer_id=?", (body.address, customer_id))
            db.execute("INSERT INTO address_changes VALUES(?,?,?,?)",
                       (customer_id, before["address"], body.address, datetime.now(timezone.utc).isoformat(timespec="seconds")))
        return {"address": body.address}

    return app
