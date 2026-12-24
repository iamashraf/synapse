"""Every code the purge engine and the ingest client can put on a row or a refusal has words on the screen, never a bare code."""
import re
from pathlib import Path

from synapse.console.documents_purge import REFUSALS
from synapse.knowledge.ground.ingest_client import BODY_CODES, KNOWN

ROOT = Path(__file__).parent.parent
MESSAGES = (ROOT / "synapse/console/web/src/features/documents/messages.ts").read_text()
PURGE_ONLY = {"purged", "current_edition", "purge_conflict", "unsupported", "sha_mismatch", "reappeared", "unknown_after_purge",
              "no_record_hash", "sync_conflict", "provider_unreachable"}   # a document sync never meets these
ROW_CODES = {"provider_unreachable", "reappeared", "unknown_after_purge", "too_large", "no_record_hash", "sync_conflict"}   # set by the ledger or the dry run, not by IngestError
NO_WORDS_NEEDED = {"not_found", "invalid"}   # 404 has its own sentence; a refused request shape is the generic refusal


def words(which: int) -> set[str]:
    """The keys of the first (sync) or second (purge) code map in messages.ts."""
    blocks = re.findall(r"const words: Record<string, string> = \{(.*?)\n      \};", MESSAGES, re.S)
    assert len(blocks) == 2
    return set(re.findall(r"^\s+([a-z_0-9]+): ", blocks[which], re.M))


def ingest_codes() -> set[str]:
    lines = [ln.split("IngestError(", 1)[1] for p in (ROOT / "synapse/knowledge/ground").glob("*.py") for ln in p.read_text().splitlines() if "IngestError(" in ln]
    assert lines, "no IngestError raise found: the scan listed nothing"
    literal = {c for ln in lines for c in re.findall(r'"([a-z_]+)"', ln)}   # one raise can pick between codes: "tls" if ... else "closed" ...
    return set(KNOWN) | set(BODY_CODES) | literal


def test_the_screen_has_words_for_every_code_the_engine_can_show():
    sync, purge = words(0), words(1)
    codes = ingest_codes() | ROW_CODES
    assert codes - (sync | purge) == set()
    assert (codes - PURGE_ONLY) - sync == set()   # a sync row shows the same codes, without the purge map


def test_every_refusal_the_purge_engine_raises_has_its_own_sentence():
    raised = set(re.findall(r'PurgeRefused\("([a-z_]+)"', (ROOT / "synapse/knowledge/sync/purge.py").read_text()))
    assert raised - set(REFUSALS) - NO_WORDS_NEEDED == set()
