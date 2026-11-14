"""One error shape: {"error": {"code", "message", "issues", "request_id"}}. The message is fixed text per code, never an
exception message or caller input."""
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from synapse.studio.blocks.common import BlockIssue

MESSAGES = {
    "validation_failed": "the document has issues", "no_staff": "staff identity required", "forbidden": "not allowed",
    "not_found": "not found", "state_conflict": "state conflict", "stale_revision": "revision is stale",
    "stale_hash": "version hash is stale", "too_large": "request too large", "unsupported_media_type": "json required",
    "bad_request": "request not valid", "precondition_required": "precondition required", "bad_cursor": "cursor not valid",
    "rate_limited": "slow down", "studio_unavailable": "studio unavailable", "publish_pending": "publish pending",
    "internal_error": "internal error", "secret_in_message": "the message holds a secret or a long number",
    "assistant_unavailable": "the assistant is unavailable",
    "proposal_expired": "the proposal has expired",
}
HTTP_CODES = {400: "bad_request", 401: "no_staff", 403: "forbidden", 404: "not_found", 405: "not_found", 409: "state_conflict",
              413: "too_large", 415: "unsupported_media_type", 422: "bad_request", 428: "precondition_required",
              429: "rate_limited", 503: "studio_unavailable"}


class ApiError(Exception):
    """`extra` is merged into the error object: rule_id and reason on 403, current_rev on 412."""

    def __init__(self, status: int, code: str, issues: tuple[BlockIssue, ...] = (), **extra: Any):
        super().__init__(code)  # the code, never a message with caller input
        if code not in MESSAGES:
            raise ValueError(f"unknown error code {code}")
        self.status, self.code, self.issues, self.extra = status, code, issues, extra


def error_response(err: ApiError, request_id: str) -> JSONResponse:
    issues = [{"code": i.code, "path": i.path[:40], "message": i.message[:80]} for i in err.issues]
    body = {"code": err.code, "message": MESSAGES[err.code], "issues": issues, "request_id": request_id, **err.extra}
    return JSONResponse({"error": body}, status_code=err.status)


def request_id_of(request: Request) -> str:
    return request.scope.get("state", {}).get("request_id", "0" * 32)


def api_error_for_status(status: int) -> ApiError:
    return ApiError(status, HTTP_CODES.get(status, "internal_error" if status >= 500 else "bad_request"))
