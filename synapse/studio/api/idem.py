"""Idempotency-Key on submit, approve and activate. Kept 24 hours, scoped to the staff user and the route."""
import hashlib
import json
import uuid
from dataclasses import dataclass

from synapse.studio.api.errors import ApiError
from synapse.studio.store import Store

TTL = 24 * 3600.0
PENDING_TTL = 300.0  # a claim this old belongs to a request that never finished (its process died): a retry takes it over


@dataclass(frozen=True)
class Stored:
    status: int
    body: dict


class Idempotency:
    def __init__(self, store: Store, clock):
        self.store, self.clock = store, clock

    @staticmethod
    def check_key(key: str) -> str:
        try:
            return str(uuid.UUID(key))
        except ValueError:
            raise ApiError(422, "bad_request") from None

    def claim(self, scope: str, key: str, body: bytes) -> Stored | None:
        """None: this request owns the key and must `record` or `drop` it. Else the first result for this key and body;
        422 when the key was used with another body, 409 while the first request with it is still running."""
        sha = hashlib.sha256(body).hexdigest()
        row = self.store.idem_claim(scope, key, sha, self.clock(), since=self.clock() - TTL,
                                     pending_since=self.clock() - PENDING_TTL)
        if row is None:
            return None
        if row[0] != sha:
            raise ApiError(422, "bad_request")
        if row[1] == 0:
            raise ApiError(409, "state_conflict")
        return Stored(row[1], json.loads(row[2]))

    def record(self, scope: str, key: str, status: int, response: dict) -> None:
        self.store.idem_finish(scope, key, status, json.dumps(response))

    def drop(self, scope: str, key: str) -> None:
        """The claimed request failed: the key is free again, so a retry runs."""
        self.store.idem_drop(scope, key)
