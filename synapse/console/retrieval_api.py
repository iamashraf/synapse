"""Per-scope retrieval settings for admins (top_k, temperature, top_p, citation_required).

The settings file IS the store: the same JSON the knowledge service loads from KNOWLEDGE_SETTINGS at start, so the console
validates with the service's own RetrievalSettings and a value the console accepts can never stop the service starting.
temperature and top_p are offered only when the model that speaks knowledge answers accepts them (RetrievalConfig.sampling).
A saved change is picked up by the knowledge service on its next request, with no restart. The index type is one service-wide switch (KNOWLEDGE_INDEX_TYPE), not a scope setting.
"""
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from pydantic import ConfigDict

from synapse.knowledge.settings import RetrievalSettings, load_settings
from .auth import Subject, audit, require
from .errors import ApiError

SCOPES = ("general_help", "products_loans")   # the knowledge agents' labels (synapse/workers/knowledge.py)
CITATION_LOCKED = frozenset({"products_loans"})   # rates, fees and limits are financial figures: an uncited reply is never allowed there


@dataclass(frozen=True)
class RetrievalConfig:
    path: Path | None = None   # the file named by KNOWLEDGE_SETTINGS on the service; None: not configured
    sampling: bool = False   # the serving model accepts temperature and top_p (synapse.knowledge.settings.sampling_offered)


class SettingsIn(RetrievalSettings):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)   # a string "3" is not a number


def build_router(cfg: RetrievalConfig) -> APIRouter:
    r = APIRouter(prefix="/api")

    def current() -> dict[str, RetrievalSettings]:
        if cfg.path is None:
            raise ApiError(503, "retrieval_unavailable", "Retrieval settings are not configured.")
        try:
            return load_settings(cfg.path) if cfg.path.exists() else {}
        except Exception:   # never overwrite a file the service itself would refuse
            raise ApiError(503, "retrieval_unavailable", "The settings file is unreadable.") from None

    @r.get("/retrieval/settings")
    def list_settings(_: Subject = Depends(require("retrieval.read"))):
        have = current()
        return {"items": [{"scope": s, "settings": have.get(s, RetrievalSettings()).model_dump(), "citation_locked": s in CITATION_LOCKED}
                          for s in SCOPES], "sampling": cfg.sampling}

    @r.put("/retrieval/settings/{scope}")
    def put_settings(scope: str, body: SettingsIn, request: Request, who: Subject = Depends(require("retrieval.write"))):
        ctx, res = request.app.state.ctx, f"scope:{scope}"
        if scope not in SCOPES:
            raise ApiError(404, "not_found", "Nothing was found here.")
        if scope in CITATION_LOCKED and not body.citation_required:
            audit(ctx, who.user.id, "retrieval.update", res, "refused", "citation_mandatory")
            raise ApiError(422, "citation_mandatory", "Answers for this scope must always carry a citation.")
        if not cfg.sampling and (body.temperature is not None or body.top_p is not None):
            audit(ctx, who.user.id, "retrieval.update", res, "refused", "sampling_unsupported")
            raise ApiError(422, "sampling_unsupported", "The model that answers knowledge questions does not accept temperature or "
                                                        "top-p. Leave both empty.")
        have = current()   # after validation: a refusal never depends on the store
        audit(ctx, who.user.id, "retrieval.update", res, "attempt", "ok")
        raw = {k: v.model_dump(mode="json") for k, v in have.items()} | {scope: body.model_dump(mode="json")}
        fd, tmp = tempfile.mkstemp(dir=cfg.path.parent, prefix=".ks-")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(raw, f)
        os.replace(tmp, cfg.path)   # atomic: the service never reads half a file
        audit(ctx, who.user.id, "retrieval.update", res, "success", "ok")
        return {"scope": scope, "settings": body.model_dump()}

    return r
