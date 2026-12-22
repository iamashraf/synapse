"""ASGI gates in front of the knowledge routes: body caps per route, the bearer's shape, and the read and write tokens."""
import hmac
import logging
import os
import re

from fastapi.responses import JSONResponse

from synapse.bodylimit import BodyLimit
from synapse.knowledge.docstore import MAX_UPLOAD
from synapse.knowledge.ground.config import OUTER_QUERY_CHARS
from synapse.providers.secrets import SecretFileError, read_secret_file

log = logging.getLogger("synapse.knowledge")
MAX_BODY = OUTER_QUERY_CHARS * 12 + 1024   # the query ceiling is OUTER_QUERY_CHARS alone: 12 bytes is the longest JSON escape of one character
MAX_ANSWER_BODY = 32768
MAX_REVIEW_BODY = 8192   # a 500-character note sent JSON-escaped is up to 12 bytes a character
MAX_DOC_BODY = MAX_UPLOAD * 4 // 3 + 4096   # a base64 upload and its JSON frame
MAX_TOKEN = 256
MIN_READ_TOKEN = 32
REVIEW_PATH = re.compile(r"/answers/[^/]+/review")


class RouteBodyLimit:
    """ASGI middleware: the body cap is larger for /answers, /documents and the answer review than for the rest."""

    def __init__(self, app):
        self.search, self.answers, self.docs = BodyLimit(app, MAX_BODY), BodyLimit(app, MAX_ANSWER_BODY), BodyLimit(app, MAX_DOC_BODY)
        self.review = BodyLimit(app, MAX_REVIEW_BODY)

    async def __call__(self, scope, receive, send):
        path = scope["path"] if scope["type"] == "http" else ""
        await (self.docs if path == "/documents" else self.answers if path == "/answers" else self.review if REVIEW_PATH.fullmatch(path)
               else self.search)(scope, receive, send)


class BearerShape:
    """ASGI middleware: 403 before the body is read or validated unless there is a "Bearer <token>" header of sane length.

    The token itself can only be checked with the call ID from the body, so call state checks it after validation.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "POST" and scope["path"] in ("/search", "/answers"):   # the console's reads carry no bearer
            header = dict(scope["headers"]).get(b"authorization", b"")
            token = header[len(b"Bearer "):] if header.startswith(b"Bearer ") else b""
            if not token.strip() or len(token) > MAX_TOKEN:
                return await JSONResponse({"detail": "forbidden"}, status_code=403)(scope, receive, send)
        await self.app(scope, receive, send)


def _bearer_ok(scope, token: bytes) -> bool:
    header = dict(scope["headers"]).get(b"authorization", b"")
    given = header[len(b"Bearer "):] if header.startswith(b"Bearer ") else b""
    return len(given) <= MAX_TOKEN and hmac.compare_digest(given, token)


class ReadGate:
    """ASGI middleware for the answer-log reads (GET /answers, GET /answers/{id}): a shared-secret bearer on top of the peer identity.

    No token configured (or a short one): every read is 503, never open. A missing or wrong bearer is one 403 whatever was wrong.
    The check runs before the route, so a bad query string cannot tell an unauthenticated caller anything."""

    def __init__(self, app, token: str | None):
        self.app, self.token = app, token.encode() if token else None

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "GET" and (scope["path"] == "/answers" or scope["path"].startswith("/answers/")):
            if self.token is None:
                return await JSONResponse({"detail": "not configured"}, status_code=503)(scope, receive, send)
            if not _bearer_ok(scope, self.token):
                return await JSONResponse({"detail": "forbidden"}, status_code=403)(scope, receive, send)
        await self.app(scope, receive, send)


class WriteGate(ReadGate):
    """The same check for every /documents route, any method, and POST /answers/{id}/review, with its own token
    (KNOWLEDGE_WRITE_TOKEN_FILE): the read token does not open them."""

    def __init__(self, app, token: str | None):
        super().__init__(app, token if token and len(token) >= MIN_READ_TOKEN else None)   # a short token is no token

    async def __call__(self, scope, receive, send):
        path = scope["path"] if scope["type"] == "http" else ""
        if path == "/documents" or path.startswith("/documents/") or (scope.get("method") == "POST" and REVIEW_PATH.fullmatch(path)):
            if self.token is None:
                return await JSONResponse({"detail": "not configured"}, status_code=503)(scope, receive, send)
            if not _bearer_ok(scope, self.token):
                return await JSONResponse({"detail": "forbidden"}, status_code=403)(scope, receive, send)
        await self.app(scope, receive, send)


def write_token_from_env(env=os.environ) -> str | None:
    """KNOWLEDGE_WRITE_TOKEN_FILE: as the read token, a separate file. Unset, unreadable or short: None (every /documents route and the answer review are 503)."""
    path = env.get("KNOWLEDGE_WRITE_TOKEN_FILE")
    if not path:
        return None
    try:
        value = read_secret_file(path, entry="knowledge-write-token").reveal()
    except SecretFileError:
        log.warning("write token unusable: the documents routes and the answer review stay closed")
        return None
    return value if len(value) >= MIN_READ_TOKEN else None


def read_token_from_env(env=os.environ) -> str | None:
    """KNOWLEDGE_READ_TOKEN_FILE names a mode-600 file of at least MIN_READ_TOKEN characters. Unset, unreadable or short: None (reads answer 503)."""
    path = env.get("KNOWLEDGE_READ_TOKEN_FILE")
    if not path:
        return None
    try:
        value = read_secret_file(path, entry="knowledge-read-token").reveal()
    except SecretFileError:
        log.warning("answers read token unusable: the answers reads stay closed")
        return None
    return value if len(value) >= MIN_READ_TOKEN else None
