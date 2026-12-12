"""The call-state staff routes (S1-S3, P1, P2) as a Protocol and an httpx client.

Later mTLS on 8803 with identity `console` is a config change: pass a base URL and an `httpx.AsyncClient`
built with the client certificate. Every request continues the current trace (`traceparent`). Any failure
(transport, status, bad JSON, wrong shape) is `CallStateDown` with a fixed message: upstream text never travels on.
"""
import json
import logging
from typing import Protocol

import httpx

from synapse.providers.secrets import SecretFileError, read_secret_file
from synapse.tls.clients import async_transport
from synapse.tracing import inject_headers

log = logging.getLogger("synapse.console")
TIMEOUT = httpx.Timeout(5.0, connect=2.0)
STAFF_SECRET_HEADER = "X-Staff-Token"  # the one place the header name lives
STAFF_USER_HEADER = "X-Staff-User"
MIN_SECRET = 32
UNLOCK_PATHS = {"pin": "pin_unlock", "dob": "dob_unlock"}  # a closed map: no other kind reaches a URL
# call-state's escalation refusal codes (synapse/callstate/staff_escalation.py ERRORS): only these pass through
REFUSALS = frozenset({"bad_request", "not_offered_to_you", "session_expired", "move_not_allowed", "invalid_disposition",
                      "not_in_wrap_up", "conflict", "media_unavailable", "unavailable",
                      "forbidden", "not_monitorable", "no_human_agent", "monitor_busy", "rate_limited",
                      "take_over_forbidden", "take_over_refused", "take_over_busy", "take_over_rate_limited", "take_over_claimed", "end_forbidden", "end_refused",
                      "separation_of_duties"})
# the transfer refusals: the console's own status and words, so call-state's text never travels on
OWN_REFUSALS = {"bad_target": (422, "That queue cannot take a transfer."),
                "target_unavailable": (409, "That queue cannot take the call right now."),
                "transfer_limit": (409, "This call cannot be transferred again."),
                "transfer_rate_limited": (429, "Too many transfers. Try again in a minute.")}


def _refusal(r: httpx.Response) -> tuple[int, str, str, str] | None:
    """(status, code, message, ref) of a call-state error body whose code is one of REFUSALS (their messages are fixed there)
    or OWN_REFUSALS (the console's words); anything else keeps the usual mapping."""
    try:
        e = r.json()["error"]
        code, message = e["code"], e["message"]
    except (ValueError, KeyError, TypeError):
        return None
    ref = e.get("ref")
    ref = ref if isinstance(ref, str) and len(ref) <= 32 else ""
    if code in OWN_REFUSALS:
        return OWN_REFUSALS[code][0], code, OWN_REFUSALS[code][1], ref
    return (r.status_code, code, message, ref) if code in REFUSALS and isinstance(message, str) and len(message) <= 200 else None


class CallStateDown(Exception):
    """`status` is call-state's HTTP status when it answered with one, else None (transport, bad JSON, wrong shape)."""

    def __init__(self, cause: str, status: int | None = None):
        super().__init__(cause)
        self.status = status


class NotConfigured(CallStateDown):
    """No usable staff secret (`missing`) or call-state refused it (`rejected`). Never a user-facing 401."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class Refused(Exception):
    """call-state refused a desk request with its own error body (e.g. 403 not_offered_to_you): not a down, not a bad token."""

    def __init__(self, status: int, code: str, message: str, ref: str = ""):
        super().__init__(code)
        self.status, self.code, self.message, self.ref = status, code, message, ref


class CallState(Protocol):
    configured: bool
    async def list_calls(self, state: str = "live", limit: int = 50, overview: bool = False) -> list[dict]: ...
    async def get_call(self, id: str) -> dict | None: ...
    async def call_actions(self, id: str) -> dict | None: ...
    async def call_refusals(self, id: str) -> dict | None: ...
    async def call_explain(self, id: str) -> dict | None: ...
    async def refusals(self, limit: int) -> dict: ...
    async def prompt_usage(self, call_id: str | None = None) -> dict: ...
    async def health_calls(self) -> dict: ...
    async def breakers(self) -> dict: ...
    async def events(self, after: int | None = None, limit: int = 200, wait: float = 0.0) -> dict: ...
    async def reload_flows(self) -> dict: ...
    async def adopted(self) -> dict: ...
    async def desk(self, method: str, path: str, user: str, body: dict | None = None, role: str | None = None, staff_id: str | None = None) -> dict: ...
    async def simulator(self) -> dict: ...
    async def monitor(self) -> dict: ...
    async def forget_customer(self, customer_id: str) -> dict: ...
    async def voice_summary(self) -> dict: ...
    async def customer_locks(self, customer_id: str) -> dict: ...
    async def unlock(self, customer_id: str, kind: str, user: str | None = None) -> dict: ...
    async def customer_ref(self, body: dict) -> dict | None: ...
    async def aclose(self) -> None: ...


class HttpCallState:
    def __init__(self, base_url: str, client: httpx.AsyncClient | None = None, *, staff_token_file: str | None = None,
                 staff_token: str | None = None):
        """The secret comes from `staff_token_file` (read once here and again after a refusal) or, in tests, `staff_token`.
        Requests are relative to the client's base URL, so the secret only ever goes to the configured origin."""
        self.client = client or httpx.AsyncClient(base_url=base_url, timeout=TIMEOUT, transport=async_transport(base_url))  # https: mTLS from TLS_CLIENT_DIR; http: plain
        self._file, self._token = staff_token_file, (staff_token if staff_token and len(staff_token) >= MIN_SECRET else None)
        if staff_token is None:
            self._reload()
        log.info(json.dumps({"event": "staff_token", "configured": self.configured}))

    @property
    def configured(self) -> bool:
        return self._token is not None

    def _reload(self) -> None:
        self._token = None
        if not self._file:
            return
        try:
            value = read_secret_file(self._file, entry="staff_token").reveal()
        except SecretFileError:
            return
        self._token = value if len(value) >= MIN_SECRET else None

    async def _call(self, method: str, path: str, params: dict | None = None, ok_404: bool = False,
                    user: str | None = None, body: dict | None = None, role: str | None = None,
                    staff_id: str | None = None, timeout: httpx.Timeout | None = None) -> dict | None:
        for attempt in (0, 1):
            token = self._token
            if token is None:
                raise NotConfigured("missing")
            extra = {STAFF_USER_HEADER: user} if user is not None else {}
            if staff_id is not None:
                extra["X-Staff-Id"] = staff_id  # the stable id, for call-state's audit rows; the user name above stays the key
            if role is not None:
                extra["X-Staff-Role"] = role  # the console vouches for the role it just authorised, like the user
            try:
                r = await self.client.request(method, path, params=params, json=body,
                                              headers={**inject_headers({}), STAFF_SECRET_HEADER: token, **extra},
                                              **({"timeout": timeout} if timeout is not None else {}))
            except httpx.HTTPError as e:
                raise CallStateDown(type(e).__name__) from None
            if user is not None and r.status_code != 200 and (refusal := _refusal(r)):
                raise Refused(*refusal)
            if r.status_code in (401, 403):
                if attempt == 0 and self._file:
                    self._reload()  # rotation: one re-read, one retry when it changed
                    if self._token != token:
                        continue
                raise NotConfigured("rejected")
            break
        if ok_404 and r.status_code == 404:
            return None
        if r.status_code != 200:
            raise CallStateDown(f"status {r.status_code}", status=r.status_code)
        try:
            body = r.json()
        except ValueError:
            raise CallStateDown("json") from None
        if not isinstance(body, dict):
            raise CallStateDown("shape")
        return body

    async def list_calls(self, state: str = "live", limit: int = 50, overview: bool = False) -> list[dict]:
        params = {"state": state, "limit": limit, **({"overview": "true"} if overview else {})}
        items = (await self._call("GET", "/staff/calls", params)).get("items")
        if not isinstance(items, list):
            raise CallStateDown("shape")
        return items

    async def get_call(self, id: str) -> dict | None:
        return await self._call("GET", f"/staff/calls/{id}", ok_404=True)

    async def call_actions(self, id: str) -> dict | None:
        return await self._call("GET", f"/staff/calls/{id}/actions", ok_404=True)

    async def call_refusals(self, id: str) -> dict | None:
        return await self._call("GET", f"/staff/calls/{id}/refusals", ok_404=True)

    async def call_explain(self, id: str) -> dict | None:
        """The call's decisions (callstate/explain.py); None for an unknown call, or a call-state older than the route."""
        return await self._call("GET", f"/staff/calls/{id}/explain", ok_404=True)

    async def refusals(self, limit: int) -> dict:
        """Refused verification and hand-off attempts across calls, newest first (call ref, never the call id)."""
        return await self._call("GET", "/staff/refusals", {"limit": limit})

    async def prompt_usage(self, call_id: str | None = None) -> dict:
        """Per prompt version call counts and the image's active versions (callstate/prompt_usage.py); call_id: that call only."""
        return await self._call("GET", "/staff/prompts/usage", None if call_id is None else {"call_id": call_id})

    async def breakers(self) -> dict:
        """{"breakers": {"connector:<id>": "closed" | "open" | "half_open"}}; a connector not listed is closed."""
        return await self._call("GET", "/staff/connectors/breakers")

    async def health_calls(self) -> dict:
        """Per call: day, agent, prompt version, refusal/hand-off/guard counts and turn first-audio gaps (callstate/health_calls.py)."""
        return await self._call("GET", "/staff/health/calls")

    async def events(self, after: int | None = None, limit: int = 200, wait: float = 0.0) -> dict:
        params = {"limit": limit} if after is None else {"after": after, "limit": limit, **({"wait": int(wait)} if wait else {})}
        return await self._call("GET", "/staff/events", params, timeout=httpx.Timeout(5.0 + wait, connect=2.0) if wait else None)

    async def reload_flows(self) -> dict:
        return await self._call("POST", "/staff/flows/reload")

    async def adopted(self) -> dict:
        return await self._call("GET", "/staff/flows/adopted")

    async def desk(self, method: str, path: str, user: str, body: dict | None = None, role: str | None = None,
                   staff_id: str | None = None) -> dict:
        """An agent-desk /staff route on behalf of `user` (the signed-in console user, which only the gateway vouches for)."""
        return await self._call(method, path, user=user, body=body, role=role, staff_id=staff_id)

    async def simulator(self) -> dict:
        """The demo callers (ids only matter downstream); call-state serves this only in its own demo posture."""
        return await self._call("GET", "/demo/simulator")

    async def monitor(self) -> dict:
        """Presence, queues, waiting callers and alerts in one read (the supervisor wall)."""
        return await self._call("GET", "/staff/monitor")

    async def forget_customer(self, customer_id: str) -> dict:
        """Erase one customer (memory, voiceprint, consent): call-state's admin route; the id is checked there too."""
        return await self._call("POST", f"/admin/customers/{customer_id}/forget")

    async def voice_summary(self) -> dict:
        """Aggregate voice opt-in counts: no ids."""
        return await self._call("GET", "/staff/voice/summary")

    async def customer_locks(self, customer_id: str) -> dict:
        """Two booleans for an id staff typed; an unknown id reads as not locked."""
        return await self._call("GET", f"/staff/customers/{customer_id}/locks")

    async def unlock(self, customer_id: str, kind: str, user: str | None = None) -> dict:
        """Lift a PIN or date-of-birth lock: call-state's admin routes, `{"unlocked": bool}`. `user` names the supervisor, so
        call-state can refuse one who handled this customer's call (Refused separation_of_duties)."""
        return await self._call("POST", f"/admin/customers/{customer_id}/{UNLOCK_PATHS[kind]}", user=user)

    async def customer_ref(self, body: dict) -> dict | None:
        """The ref store: {"customer_id": id} answers {"ref": ref or None}; {"ref": ref} answers who it is, None when unknown."""
        return await self._call("POST", "/staff/customers/ref", body=body, ok_404=True)

    async def aclose(self) -> None:
        await self.client.aclose()
