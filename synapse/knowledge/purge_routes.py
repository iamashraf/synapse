"""The purge routes (the write bearer, console identity only): a dry run, the real purge and the status of one. A purge is a separate action from a withdraw:
the document must already be withdrawn. The reply carries ids, fixed words and counts, never document text."""
import logging
from typing import Annotated, Literal

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

from synapse.knowledge.sync.purge import PurgeEngine, PurgeRefused

log = logging.getLogger("synapse.knowledge")
NOT_FOUND, UNREACHABLE = "not_found", "provider_unreachable"


class PurgeBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    purge_request_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{8,64}$")] | None = None
    reason: Literal["retention", "erasure", "legal", "mistake"]
    dry_run: bool = False
    audit_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")] | None = None
    approved_by: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{1,40}$")] | None = None

    @model_validator(mode="after")
    def _real_purge_is_approved(self):
        """A dry run changes nothing and needs no approval; a real purge names its request, its audit row and the person who approved it."""
        if not self.dry_run and None in (self.purge_request_id, self.audit_id, self.approved_by):
            raise ValueError("a purge needs purge_request_id, audit_id and approved_by")
        return self


def add_purge_routes(app: FastAPI, purge: PurgeEngine) -> None:
    def refused(e: PurgeRefused) -> JSONResponse:
        log.info("document purge refused code=%s", e.code)
        return JSONResponse({"detail": e.code}, status_code=404 if e.code == NOT_FOUND else 503 if e.code == UNREACHABLE else 422 if e.code == "invalid" else 409)

    @app.post("/documents/{doc_id}/purge")
    def purge_document(doc_id: str, body: PurgeBody):
        try:
            if body.dry_run:
                return purge.dry_run(doc_id, body.reason)
            out = purge.request(doc_id, body.purge_request_id, body.reason, body.approved_by, body.audit_id)
        except PurgeRefused as e:
            return refused(e)
        log.info("document purge requested id=%s reason=%s by=%s", doc_id, body.reason, body.approved_by)
        return out

    @app.get("/documents/{doc_id}/purge")
    def purge_status(doc_id: str):
        out = purge.status(doc_id)
        return out if out["purged"] else JSONResponse({"detail": NOT_FOUND}, status_code=404)
