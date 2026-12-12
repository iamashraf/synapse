"""The control service's client for the call-state service. A failure returns False; the token is only ever a header."""
import asyncio
import logging
import time

import httpx

from synapse.control.supervisor import Intervention
from synapse.tracing import AGENT_HEADER, inject_headers

log = logging.getLogger("synapse.control.client")
TIMEOUT_S = 2.0
RETRY_AFTER_S = 0.3
FORBIDDEN_COOLDOWN_S = 60.0


class CallStateRefused(Exception):
    """call-state refused the observer read (403 sid missing or bad, 409 not joined or reverify). Status and short detail only."""

    def __init__(self, status: int, detail: str):
        super().__init__(f"call-state refused the state read: {status} {detail}")
        self.status, self.detail = status, detail


class CallStateControl:
    def __init__(self, base_url: str, token: str, transport: httpx.AsyncBaseTransport | None = None):
        self._http = httpx.AsyncClient(base_url=base_url, timeout=TIMEOUT_S, transport=transport)
        self._token = token
        self.refused = 0
        # 403 on a write: no accepted identity (no mTLS client certificate); the engine calls no model for a cool-down,
        # then tries once more (a rotated certificate or a restarted call-state heals without a restart here).
        self._forbidden_at: float | None = None

    @property
    def forbidden(self) -> bool:
        return self._forbidden_at is not None and time.monotonic() - self._forbidden_at < FORBIDDEN_COOLDOWN_S

    async def _send(self, method: str, path: str, **kw) -> httpx.Response:
        """One retry after 0.3 s on a connection error or a 5xx; the second failure raises or returns the 5xx."""
        kw["headers"] = inject_headers({**kw.get("headers", {}), AGENT_HEADER: "control"})
        for attempt in (0, 1):
            try:
                r = await self._http.request(method, path, **kw)
            except httpx.TransportError:
                if attempt:
                    raise
            else:
                if r.status_code < 500 or attempt:
                    return r
            await asyncio.sleep(RETRY_AFTER_S)
        raise AssertionError

    async def _request(self, method: str, call_id: str, path: str, body: dict | None = None) -> httpx.Response | None:
        """The response when it succeeded, else None after one error line (route word, status or class, call; never a body)."""
        what = path.rsplit("/", 1)[-1]
        try:
            r = await self._send(method, f"/calls/{call_id}/{path}", json=body, headers={"X-Control-Token": self._token})
            if not r.is_success:
                self.refused += 1
                if r.status_code == 403:
                    if not self.forbidden:
                        log.error("call-state refused this service's writes (403): no observer identity (mTLS off?). "
                                  "No model calls for %ds, then one more try", FORBIDDEN_COOLDOWN_S)
                    self._forbidden_at = time.monotonic()
                log.error("control post refused: route=%s status=%s call=%s refused_total=%d", what, r.status_code, call_id, self.refused)
                return None
            return r
        except Exception as e:
            self.refused += 1
            log.error("control post failed: route=%s %s call=%s refused_total=%d", what, type(e).__name__, call_id, self.refused)
            return None

    async def _post(self, call_id: str, path: str, body: dict) -> bool:
        return await self._request("POST", call_id, path, body) is not None

    async def post_verdict(self, call_id: str, turn: int, verdict: str, risk: str, reason: str) -> bool:
        return await self._post(call_id, f"turns/{turn}/verdict", {"verdict": verdict, "risk": risk, "reason": reason[:200]})

    async def post_signal(self, call_id: str, turn: int, name: str, value: str, reason: str, *, by: str | None = None,
                          code: str | None = None, sent: bool | None = None) -> int | None:
        """The signal's event seq (what an intervention cites as evidence), or None when it did not land."""
        extra = {k: v for k, v in (("by", by), ("code", code), ("sent", sent)) if v is not None}
        r = await self._request("POST", call_id, "signals", {"turn": turn, "name": name, "value": value[:40], "reason": reason[:200], **extra})
        try:
            seq = r.json()["seq"] if r is not None else None
        except (ValueError, KeyError, TypeError):
            return None
        return seq if type(seq) is int else None

    async def post_intervention(self, call_id: str, iv: Intervention, turn: int, evidence: list[int]) -> bool:
        return await self._post(call_id, "interventions", {
            "kind": iv.kind, "turn": turn, "code": iv.code, "reason": iv.reason[:200],
            "signals": [s[:80] for s in iv.signals[:8]], "evidence": evidence[:8]})

    async def post_coverage(self, call_id: str, items: list[dict]) -> bool:
        return await self._post(call_id, "coverage", {"items": items[:32]})

    async def review_input(self, call_id: str) -> dict | None:
        r = await self._request("GET", call_id, "review-input")
        try:
            return r.json() if r is not None else None
        except ValueError:
            return None

    async def post_review(self, call_id: str, body: dict) -> bool:
        return await self._post(call_id, "post-call-review", body)

    async def get_state(self, call_id: str, worker_token: str, caller_sid: str) -> str | None:
        """The call's state; None when the call is unknown. A 403 or 409 raises CallStateRefused; anything else raises."""
        r = await self._send("GET", f"/calls/{call_id}/state",
                             headers={"Authorization": f"Bearer {worker_token}", "X-Caller-Sid": caller_sid})
        if r.status_code in (403, 409):
            try:
                detail = str(r.json().get("detail", ""))[:40]
            except ValueError:
                detail = ""
            log.warning("state read refused: status=%s call=%s", r.status_code, call_id)
            raise CallStateRefused(r.status_code, detail)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()["state"]

    async def aclose(self) -> None:
        await self._http.aclose()
