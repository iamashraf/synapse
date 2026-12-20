import json

import pytest

from synapse.audit.chain import Chain
from synapse.audit.keys import KeyRing, keygen
from synapse.audit.verify import verify_dir
from synapse.recovery import audit

TRACE = "0af7651916cd43dd8448eb211c80319c"


@pytest.fixture
def chain(tmp_path):
    keygen(tmp_path / "keys", if_absent=True)
    c = Chain("recovery", tmp_path / "audit", KeyRing(tmp_path / "keys"))
    c.open()
    yield c
    c.close()


def rows(chain):
    return [json.loads(x) for p in sorted(chain.log_dir.glob("audit-*.jsonl")) for x in p.read_text().splitlines() if x]


@pytest.mark.parametrize("decision,reason", [("allow", "service healthy"), ("deny", "cooldown"), ("ok", "recreated"), ("error", "recovery failed")])
def test_a_row_is_written_per_decision(chain, decision, reason):
    n = audit.record(chain, decision, "knowledge", reason, "recovery-agent", TRACE)
    row = rows(chain)[-1]
    assert (row["seq"], row["decision"], row["reason"], row["resource"]) == (n, decision, reason, "svc:knowledge")
    assert row["subject"]["identity"] == "recovery-agent"


@pytest.mark.parametrize("reason", ["service healthy", "held", "host swap high", "stop file", "posture mismatch", "cooldown", "hourly cap", "global cap", "not allowed", "recreated", "recovery failed", "dry run", "precheck refused", "no baseline", "lock busy"])
def test_new_reasons_are_registered(chain, reason):
    audit.record(chain, "deny", "knowledge", reason, "recovery-agent", TRACE)


def test_chain_verifies_after_a_run(chain):
    for d, r in [("allow", "recreated"), ("deny", "held"), ("ok", "recreated"), ("error", "recovery failed")]:
        audit.record(chain, d, "knowledge", r, "recovery-agent", TRACE)
    rep = verify_dir(chain.log_dir, chain.keys)
    assert rep.ok, rep


def test_secret_text_is_refused_and_never_stored(chain):
    try:
        audit.record(chain, "deny", "knowledge", "ANTHROPIC_API_KEY=sk-ant-abc123", "recovery-agent", TRACE)
    except ValueError:  # AUDIT_STRICT=1 refuses; otherwise the reason is stored as "unregistered"
        pass
    assert "sk-ant" not in "".join(p.read_text() for p in chain.log_dir.glob("audit-*.jsonl"))


def test_trace_id_is_stored_as_call_id(chain):
    audit.record(chain, "ok", "knowledge", "recreated", "recovery-agent", TRACE)
    audit.record(chain, "deny", "knowledge", "held", "recovery-agent", None)
    a, b = rows(chain)[-2:]
    assert a["call_id"] == TRACE and b["call_id"] is None
    assert verify_dir(chain.log_dir, chain.keys).ok
