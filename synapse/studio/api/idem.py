"""Idempotency-Key on submit, approve, activate and rollback. Kept 24 hours, scoped to the staff user and the route."""
import hashlib
import json
import uuid
from dataclasses import dataclass

from synapse.studio.api.errors import ApiError
from synapse.studio.store import Store

TTL = 24 * 3600.0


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

    def lookup(self, scope: str, key: str, body: bytes) -> Stored | None:
        """The first result for this key and body; 422 when the key was used with another body."""
        row = self.store.idem_get(scope, key, since=self.clock() - TTL)
        if row is None:
            return None
        if row[0] != hashlib.sha256(body).hexdigest():
            raise ApiError(422, "bad_request")
        return Stored(row[1], json.loads(row[2]))

    def record(self, scope: str, key: str, body: bytes, status: int, response: dict) -> None:
        self.store.idem_put(scope, key, hashlib.sha256(body).hexdigest(), status, json.dumps(response), self.clock())
