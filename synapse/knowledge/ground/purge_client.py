"""The purge call and the state read that verifies it (contract rev 8 proposal). Its own client with its own purge token: a leaked write token
can withdraw but never destroy. The same pinned peer and write certificate as IngestClient, whose transport and error rules it reuses."""
import json
from dataclasses import dataclass

from synapse.knowledge.ground.ingest_client import IngestClient, IngestError
from synapse.knowledge.ground.ingest_wire import RemoteDoc, WireError
from synapse.knowledge.ground.purge_wire import DryRun, Receipt, dry_run_of, receipt_of, request_body


@dataclass(frozen=True)
class PurgeResult:
    status: int   # 200 every store is hidden or erased; 202 stores still moving
    dry: DryRun | None = None
    receipt: Receipt | None = None


class PurgeClient(IngestClient):
    """`token` is the purge token. The IngestClient methods that write are not for this client: it is built with the purge credential only."""

    def purge(self, doc_id: str, *, purge_request_id: str, expected_record_sha256: str, reason: str, dry_run: bool, audit_id: str, approved_by: str) -> PurgeResult:
        try:
            body = request_body(purge_request_id=purge_request_id, expected_record_sha256=expected_record_sha256, reason=reason, dry_run=dry_run,
                                audit_id=audit_id, approved_by=approved_by)
        except WireError:
            raise IngestError("invalid") from None
        status, raw, _ = self._call("POST", f"/v1/documents/{doc_id}/purge", body=body, ok=(200, 202))
        try:
            obj = json.loads(raw)
            return PurgeResult(status, dry=dry_run_of(obj)) if dry_run else PurgeResult(status, receipt=receipt_of(obj))
        except (ValueError, RecursionError, WireError):
            raise IngestError("schema", status) from None

    def state(self, doc_id: str) -> RemoteDoc | Receipt | None:
        """What the provider holds for the id: its record, the receipt of a purge (a 410), or None for an id it never held."""
        try:
            status, raw, _ = self._call("GET", f"/v1/documents/{doc_id}", ok=(200, 410))
        except IngestError as e:
            if e.status == 404:
                return None
            raise
        if status == 200:
            return self._state(raw, status)
        try:
            return receipt_of(json.loads(raw))
        except (ValueError, RecursionError, WireError):
            raise IngestError("schema", status) from None
