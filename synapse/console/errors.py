"""One error shape for every response: {"error": {"code", "message", "ref", "details"?}}."""
import base64
import json
import logging
import secrets

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("synapse.console")

# status -> (code, plain-words message) for errors raised without an ApiError
DEFAULTS = {
    400: ("bad_request", "The request is not valid."),
    401: ("unauthorized", "Sign in to continue."),
    403: ("forbidden", "You are not allowed to do this."),
    404: ("not_found", "Nothing was found here."),
    405: ("method_not_allowed", "This method is not allowed here."),
    409: ("conflict", "The request conflicts with the current state."),
    413: ("body_too_large", "The request body is too large."),
    422: ("invalid_request", "The request has the wrong shape."),
    429: ("rate_limited", "Too many requests. Try again later."),
    503: ("unavailable", "A service this needs is not available."),
}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: dict | None = None, headers: dict | None = None):
        super().__init__(code)
        self.status, self.code, self.message, self.details, self.headers = status, code, message, details, headers or {}


def new_ref() -> str:
    """A short opaque reference for support: random, never derived from the request."""
    return base64.b32encode(secrets.token_bytes(7)).decode()[:10]


def error_body(code: str, message: str, ref: str, details: dict | None = None) -> dict:
    return {"error": {"code": code, "message": message, "ref": ref, **({"details": details} if details else {})}}


def error_response(status: int, code: str, message: str, details: dict | None = None, *, event: str = "api_error",
                   **fields) -> JSONResponse:
    """Every error response gets a fresh ref, written in the one log line for it (with `fields`: no input data)."""
    ref = new_ref()
    line = json.dumps({"event": event, "ref": ref, "status": status, "code": code, **fields})
    (log.error if status >= 500 else log.info)(line)
    return JSONResponse(error_body(code, message, ref, details), status_code=status)


def default_error(status: int) -> JSONResponse:
    code, message = DEFAULTS.get(status, ("error", "The request failed."))
    return error_response(status, code, message)


def install(app: FastAPI, secure) -> None:
    """secure(request, response): adds the security headers to a response built outside the middleware stack."""

    @app.exception_handler(ApiError)
    async def _api(request: Request, exc: ApiError):
        response = error_response(exc.status, exc.code, exc.message, exc.details)
        response.headers.update(exc.headers)
        return response

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        return default_error(exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError):
        # location and kind only: the message and input can carry what the caller typed
        fields = [{"loc": list(e["loc"]), "type": e["type"]} for e in exc.errors()]
        code, message = DEFAULTS[422]
        return error_response(422, code, message, {"fields": fields})

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        # type name only: never the exception text, the query, headers or cookies
        response = error_response(500, "internal_error", "Something went wrong on our side.", event="unhandled_error",
                                  method=request.method, path=request.url.path, error_type=type(exc).__name__)
        secure(request.url.path, response.headers)  # ServerErrorMiddleware sits outside our middleware
        return response
