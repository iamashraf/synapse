"""Per-scope retrieval settings for admins (top_k, ranking, chunking, embedding, temperature, top_p). A scope is an agent that grants search_knowledge.

The settings file IS the store: the same JSON the knowledge service loads from KNOWLEDGE_SETTINGS at start, so the console
validates with the service's own RetrievalSettings and a value the console accepts can never stop the service starting.
temperature and top_p are offered only when the model that speaks knowledge answers accepts them (RetrievalConfig.sampling).
A saved change is picked up by the knowledge service on its next request, with no restart.
"""
import json
import os
import tempfile
import threading
from dataclasses import dataclass
from collections.abc import Callable
from pathlib import Path

import anyio
from fastapi import APIRouter, Depends, Request
from pydantic import ConfigDict, model_validator

from synapse.knowledge.settings import RetrievalSettings, available_embeddings, load_settings
from .auth import Subject, audit, require
from .errors import ApiError

@dataclass
class RetrievalConfig:
    path: Path | None = None
    sampling: bool = False
    embeddings: Callable[[], list[str]] = available_embeddings   # the embedding models a setting may name
    catalogue: Callable | None = None  # async (request, who) -> the studio's flow catalogue; create_app wires it


class SettingsIn(RetrievalSettings):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    @model_validator(mode="before")
    @classmethod
    def _citation_is_not_a_setting(cls, data):
        return data  # the API refuses the key; only an old settings file may still hold it


def build_router(cfg: RetrievalConfig) -> APIRouter:
    r = APIRouter(prefix="/api")
    write = threading.Lock()  # two admins saving two scopes must not read the same file and lose one

    def current() -> dict[str, RetrievalSettings]:
        if cfg.path is None:
            raise ApiError(503, "retrieval_unavailable", "Retrieval settings are not configured.")
        try:
            return load_settings(cfg.path) if cfg.path.exists() else {}
        except Exception:   # never overwrite a file the service itself would refuse
            raise ApiError(503, "retrieval_unavailable", "The settings file is unreadable.") from None

    def scopes(request: Request, who: Subject) -> list[str]:
        if cfg.catalogue is None:
            raise ApiError(503, "not_configured", "The studio is not configured on this server.")
        cat = anyio.from_thread.run(cfg.catalogue, request, who)
        return sorted({a for t in cat.tools if t.searches for a in t.agents})

    @r.get("/retrieval/settings")
    def list_settings(request: Request, who: Subject = Depends(require("retrieval.read"))):
        have = current()
        return {"items": [{"scope": s, "settings": have.get(s, RetrievalSettings()).model_dump()} for s in scopes(request, who)],
                "sampling": cfg.sampling, "embeddings": cfg.embeddings()}

    @r.put("/retrieval/settings/{scope}")
    def put_settings(scope: str, body: SettingsIn, request: Request, who: Subject = Depends(require("retrieval.write"))):
        ctx, res = request.app.state.ctx, f"scope:{scope}"
        if scope not in scopes(request, who):
            raise ApiError(404, "not_found", "Nothing was found here.")
        if not cfg.sampling and (body.temperature is not None or body.top_p is not None):
            audit(ctx, who.user.staff_id, "retrieval.update", res, "refused", "sampling_unsupported")
            raise ApiError(422, "sampling_unsupported", "The model that answers knowledge questions does not accept temperature or "
                                                        "top-p. Leave both empty.")
        if body.embedding not in cfg.embeddings():
            audit(ctx, who.user.staff_id, "retrieval.update", res, "refused", "embedding_unknown")
            raise ApiError(422, "embedding_unknown", "That embedding model is not installed.")
        with write:
            have = current()
            reindex = body.index_profile != have.get(scope, RetrievalSettings()).index_profile
            audit(ctx, who.user.staff_id, "retrieval.update", res, "attempt", "ok")
            raw = {k: v.model_dump(mode="json") for k, v in have.items()} | {scope: body.model_dump(mode="json")}
            fd, tmp = tempfile.mkstemp(dir=cfg.path.parent, prefix=".ks-")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(raw, f)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, cfg.path)   # atomic: the service never reads half a file
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)   # a failed write leaves no .ks-* file behind
        audit(ctx, who.user.staff_id, "retrieval.update", res, "success", "ok")
        return {"scope": scope, "settings": body.model_dump(), "reindex": reindex}   # the service re-indexes on this agent's next search

    return r
