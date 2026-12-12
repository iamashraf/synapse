"""The console as the seed operator: the same routes the pages call, so a script and a person do the same thing.

Login, the CSRF token from /api/me, a step-up (one password re-check, then the request once more) and a 429 wait.
The operator's password comes from the 0600 credential file only; it is never printed. Errors name the request and the
status, never the response body (it can echo what was sent). The console must be on loopback: the password goes nowhere else."""
import json
import time
from collections.abc import Callable
from typing import Any
from pathlib import Path
from urllib.parse import urlparse

import httpx

from synapse import seedfile
from .core import Ctx, Refuse, StepFailed, is_loopback

CREDENTIALS = ".secrets/seed/console.env"  # [operator]: kind, name, password; written by `scripts/seed staff`
RETRY_CAP = 65.0  # seconds: one rate window is 60
RATE_RETRIES = 5


def open_http(ctx: Ctx) -> httpx.Client:
    url = urlparse(ctx.console_url)
    if not is_loopback(url.hostname):
        raise Refuse(f"the console must be on loopback, not {url.hostname}: the seed operator's password goes nowhere else")
    if ctx.http is not None:
        return ctx.http
    ca = ctx.root / ".pki" / "ca" / "ca.crt"
    return httpx.Client(base_url=ctx.console_url, timeout=30.0, verify=str(ca) if url.scheme == "https" and ca.exists() else url.scheme == "https")


class ConsoleClient:
    def __init__(self, http: httpx.Client, origin: str, user: str, password: str, sleep: Callable[[float], None] = time.sleep):
        self.http, self.origin, self._user, self._password, self._sleep = http, origin, user, password, sleep
        self._csrf: str | None = None

    @classmethod
    def from_ctx(cls, ctx: Ctx) -> "ConsoleClient":
        http = ctx.http_client()
        path = Path(ctx.env.get("SEED_CONSOLE_CREDENTIALS") or ctx.root / CREDENTIALS)
        try:
            entries = seedfile.read_section(path, "operator")
        except seedfile.SeedFileError:
            raise Refuse("no seed operator credentials; run first: scripts/seed staff") from None
        if not entries or len(entries[0]) != 3:
            raise Refuse("no seed operator credentials; run first: scripts/seed staff")
        return cls(http, ctx.console_url, entries[0][1], entries[0][2], ctx.sleep)

    def rekey(self, password: str) -> None:
        """After a password change the old session is gone: the next request signs in again with the new password."""
        self._password, self._csrf = password, None

    def _send(self, method: str, path: str, body: Any = None) -> httpx.Response:
        headers = {"Origin": self.origin}
        if method != "GET":
            headers["X-CSRF-Token"] = self._csrf or ""
        content = None if body is None else json.dumps(body).encode()
        if content is not None:
            headers["Content-Type"] = "application/json"
        return self.http.request(method, path, content=content, headers=headers)

    def _login(self) -> None:
        r = self.http.post("/api/login", content=json.dumps({"username": self._user, "password": self._password}).encode(),
                           headers={"Origin": self.origin, "Content-Type": "application/json"})
        if r.status_code != 204:
            raise StepFailed(f"sign in as the seed operator: HTTP {r.status_code}")
        me = self.http.get("/api/me", headers={"Origin": self.origin})
        if me.status_code != 200:
            raise StepFailed(f"read the session: HTTP {me.status_code}")
        self._csrf = me.json()["csrf"]

    def request(self, method: str, path: str, body: Any = None) -> httpx.Response:
        """The response, after one sign-in, one step-up and up to RATE_RETRIES rate waits. Raises StepFailed on a transport error."""
        try:
            if self._csrf is None:
                self._login()
            stepped = relogged = False
            waits = 0
            while True:
                r = self._send(method, path, body)
                code = _code(r)
                if r.status_code == 429 and waits < RATE_RETRIES:
                    waits += 1
                    self._sleep(min(float(r.headers.get("Retry-After", "5") or 5), RETRY_CAP))
                elif r.status_code == 403 and code == "step_up_required" and not stepped:
                    stepped = True
                    self._step_up(r)
                elif r.status_code == 401 and not relogged:
                    relogged = True
                    self._login()
                else:
                    return r
        except httpx.HTTPError as e:
            raise StepFailed(f"{method} {path}: {type(e).__name__}") from None

    def _step_up(self, refused: httpx.Response) -> None:
        challenge = (refused.json().get("error", {}).get("details") or {}).get("challenge")
        r = self._send("POST", "/api/studio/stepup", {"password": self._password, "challenge": challenge})
        if r.status_code != 200:
            raise StepFailed(f"step-up: HTTP {r.status_code}")

    def call(self, method: str, path: str, body: Any = None, *, ok: tuple[int, ...] = (200, 201, 204)) -> Any:
        """The JSON answer (None for 204); anything outside `ok` is a StepFailed naming the request, status and error code."""
        r = self.request(method, path, body)
        if r.status_code not in ok:
            raise StepFailed(f"{method} {path}: HTTP {r.status_code} {_code(r)}".rstrip())
        return r.json() if r.content else None


def _code(r: httpx.Response) -> str:
    try:
        c = r.json()["error"]["code"]
        return c if isinstance(c, str) and len(c) <= 40 else ""
    except (ValueError, KeyError, TypeError):
        return ""
