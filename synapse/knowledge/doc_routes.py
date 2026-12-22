"""The document routes: list, read, upload a draft, approve, withdraw, reject. The write bearer only (gates.WriteGate)."""
import logging
import os
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from synapse.knowledge.answerlog import db_path
from synapse.knowledge.docstore import DocRefused, DocStore
from synapse.knowledge.passages import DOMAIN_TAGS

log = logging.getLogger("synapse.knowledge")
DEFAULT_DOCS = Path(__file__).resolve().parents[2] / "seed" / "sample-bank" / "knowledge" / "docs"


class UploadBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    filename: Annotated[str, StringConstraints(max_length=120)]
    content_b64: str   # the body cap bounds it; docstore checks the decoded size
    audience: Literal["public", "verified"]
    tags: list[Literal[tuple(sorted(DOMAIN_TAGS))]] = Field([], max_length=len(DOMAIN_TAGS))   # a set from the closed list


class ApproveBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    approved_by: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{1,40}$")]
    supersedes: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,40}$")] | None = None   # an approved upload this draft replaces


class WithdrawBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    withdrawn_by: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{1,40}$")]


def store_dirs() -> tuple[Path, Path, Path, Path]:
    """(the bank's own documents, drafts, approved uploads, withdrawn ones); the last three sit in the data volume beside the answer log."""
    data = db_path().parent
    return (Path(os.environ.get("KNOWLEDGE_DOCS") or DEFAULT_DOCS), Path(os.environ.get("KNOWLEDGE_DRAFTS") or data / "drafts"),
            Path(os.environ.get("KNOWLEDGE_APPROVED") or data / "approved"), Path(os.environ.get("KNOWLEDGE_WITHDRAWN") or data / "withdrawn"))


def add_document_routes(app: FastAPI, docstore: DocStore) -> None:
    def refused(e: DocRefused) -> JSONResponse:
        code = 404 if e.reason == "not found" else 503 if e.reason in ("write failed", "rollback failed") else 422
        return JSONResponse({"detail": e.reason}, status_code=code)

    @app.get("/documents")
    def list_documents():
        return {"documents": docstore.list()}

    @app.get("/documents/{doc_id}")
    def get_document(doc_id: str):
        try:
            return docstore.get(doc_id)
        except DocRefused as e:
            return refused(e)

    @app.post("/documents")
    def upload_document(body: UploadBody):
        try:
            out = docstore.upload(body.filename, body.content_b64, body.audience, date.today(), tuple(body.tags))
        except DocRefused as e:
            log.info("document upload refused reason=%s", e.reason)
            return refused(e)
        log.info("document uploaded id=%s sha=%s bytes=%d", out["id"], out["upload_sha256"], out["upload_bytes"])
        return out

    @app.post("/documents/{doc_id}/approve")
    def approve_document(doc_id: str, body: ApproveBody):
        try:
            out = docstore.approve(doc_id, body.approved_by, body.supersedes)
        except DocRefused as e:
            if e.reason == "rollback failed":   # the edition is complete on disk but a folder sync failed and the old file could not move back
                log.error("document edition rollback failed id=%s supersedes=%s", doc_id, body.supersedes)   # both matched to file names by the store
            else:
                log.info("document approve refused reason=%s", e.reason)   # no id: a path parameter is the caller's text
            return refused(e)
        log.info("document approved id=%s by=%s%s", out["id"], body.approved_by, f" supersedes={body.supersedes}" if body.supersedes else "")
        return out

    @app.post("/documents/{doc_id}/withdraw")
    def withdraw_document(doc_id: str, body: WithdrawBody):
        try:
            out = docstore.withdraw(doc_id, body.withdrawn_by)
        except DocRefused as e:
            if e.reason == "rollback failed":   # a folder sync failed and the file could not move back: it stays withdrawn
                log.error("document withdraw rollback failed id=%s", doc_id)   # the store matched the id to a file name: not free text
            else:
                log.info("document withdraw refused reason=%s", e.reason)   # no id: a path parameter is the caller's text
            return refused(e)
        log.info("document withdrawn id=%s by=%s", out["id"], body.withdrawn_by)
        return out

    @app.delete("/documents/{doc_id}")
    def reject_document(doc_id: str):
        try:
            docstore.reject(doc_id)
        except DocRefused as e:
            return refused(e)
        return {"rejected": True}
