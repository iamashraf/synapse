import ast
import re
from pathlib import Path

import pytest

from synapse.audit.reasons import check as check_reason
from synapse.audit.reasons import REASONS, registered
from synapse.audit.row import AuditEvent, AuditRefused, AuditRow, SubjectRef, scan

ROOT = Path(__file__).resolve().parent.parent
GOOD = dict(kind="decision", action="call.verify", decision="deny", rule_id="P2", reason="account locked",
            subject=SubjectRef(identity="browser", listener="public", audience="caller", user=None, role=None),
            call_id="a" * 32, customer="C1001")


def test_a_good_event_builds():
    AuditEvent(**GOOD)


@pytest.mark.parametrize("field,value", [
    ("reason", "pin 4821"), ("reason", "card 4111 1111 1111 1111"), ("reason", "Bearer abc"),
    ("reason", "state is 1234"), ("reason", "free text the model wrote"),
    ("resource", "1111"), ("resource", "4821"), ("resource", "card-1; DROP"),
    ("call_id", "a" * 31), ("customer", "4821"), ("action", "Call.Verify"), ("rule_id", "p2"),
    ("customer", "C12345678"), ("suppressed", -1), ("policy", "abc"), ("kind", "note"), ("decision", "maybe"),
])
def test_forbidden_values_cannot_be_typed(field, value):  # the negative test for "no secret in a row"
    with pytest.raises(ValueError):
        AuditEvent(**{**GOOD, field: value})


def test_a_row_type_cannot_carry_free_text():
    with pytest.raises(ValueError):
        AuditEvent(**GOOD, detail="anything")
    with pytest.raises(ValueError):
        SubjectRef(note="anything")
    names = set(AuditEvent.model_fields) | set(AuditRow.model_fields) | set(SubjectRef.model_fields)
    assert not {"detail", "message", "text", "note", "body", "headers"} & names
    # every string field carries a pattern or an enum in the schema (reason is pinned by the registry validator)
    def pinned(prop):
        alts = prop.get("anyOf", [prop])
        return all(x.get("type") != "string" or "pattern" in x or "enum" in x for x in alts)
    bare = [n for m in (AuditRow, SubjectRef) for n, p in m.model_json_schema()["properties"].items()
            if n != "reason" and not pinned(p)]
    assert bare == []


@pytest.mark.parametrize("value", ["1234", "4111111111111111", "4111 1111 1111 1111", "4111-1111-1111-1111"])
def test_a_pin_or_card_shaped_value_is_rejected_in_every_string_field(value):
    for field in ("reason", "resource", "action", "customer", "call_id"):
        with pytest.raises(ValueError):
            AuditEvent(**{**GOOD, field: value})


def test_subject_ref_has_no_token_field():
    assert not {"token", "authorization", "keypad_token", "worker_token"} & set(SubjectRef.model_fields)
    with pytest.raises(ValueError):
        SubjectRef(identity="agent", listener="internal", audience="capability", user="x" * 65, role=None)


def test_scan_rejects_a_digit_run_a_bearer_and_a_token_shaped_run():
    # these values pass the field types only because the test builds the event with model_construct (no validation)
    for field, value in (("reason", "4111 1111 1111 1111"), ("reason", "Bearer q"), ("resource", "A" * 24)):
        with pytest.raises(AuditRefused):
            scan(AuditEvent.model_construct(**{**GOOD, field: value}))


def test_a_customer_ref_is_typed_and_passes_the_scan():  # the opaque ref (synapse.callstate.customer_refs) replaces the bank id
    scan(AuditEvent(**{**GOOD, "customer": "cus_" + "q" * 30}))
    for bad in ("cus_" + "q" * 29, "cus_" + "Q" * 30, "cus_" + "1" * 30):
        with pytest.raises(ValueError):
            AuditEvent(**{**GOOD, "customer": bad})
    with pytest.raises(AuditRefused):  # only the exact ref shape skips the scan
        scan(AuditEvent.model_construct(**{**GOOD, "customer": "cus_" + "a" * 20 + "41111111"}))


def test_scan_looks_at_subject_values_too():
    bad = SubjectRef.model_construct(identity="4111111111111111", listener=None, audience=None, user=None, role=None)
    with pytest.raises(AuditRefused):
        scan(AuditEvent.model_construct(**{**GOOD, "subject": bad}))


def test_scan_accepts_a_good_event_and_ignores_call_id_and_policy():
    scan(AuditEvent(**GOOD))  # call_id is 32 hex chars: it is not scanned as a token
    scan(AuditEvent(**{**GOOD, "policy": "f" * 64}))


def test_unregistered_reason_raises_in_strict_mode_and_is_replaced_in_production(monkeypatch):
    with pytest.raises(AuditRefused):
        check_reason("something new")
    monkeypatch.delenv("AUDIT_STRICT")
    assert check_reason("something new") == "unregistered"
    assert AuditEvent(**{**GOOD, "reason": "pin 4821"}).reason == "unregistered"  # replaced, not written


def test_template_slots_allow_no_digit():
    assert registered("state is ended") and registered("not allowed for lost_card")
    assert not registered("state is 1") and not registered("not allowed for agent7")


def _literals(node: ast.AST) -> list[str]:
    """String literals in a reason position, f-strings with each slot replaced by a sample."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        out = []
        for sample in ("verified", "lost_card"):
            out.append("".join(p.value if isinstance(p, ast.Constant) else sample for p in node.values))
        return out
    return []


def _reason_literals(path: Path) -> list[tuple[str, int, list[str]]]:
    found = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", getattr(node.func, "attr", ""))
            args = []
            if name in ("refuse", "audit_refusal"):
                args = node.args[-1:]
            elif name == "audit" and len(node.args) >= 4:
                args = [node.args[3]]
            elif name == "HTTPException" and len(node.args) >= 2:
                args = [node.args[1]]
            for a in args:
                if lits := _literals(a):
                    found.append((str(path), a.lineno, lits))
        elif isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if isinstance(k, ast.Constant) and k.value == "detail" and (lits := _literals(v)):
                    found.append((str(path), v.lineno, lits))
        elif isinstance(node, ast.Return) and node.value is not None and path.name == "policy.py":
            if lits := _literals(node.value):  # the rule functions return their refusal reason
                found.append((str(path), node.lineno, lits))
    return found


def test_every_reason_literal_in_the_services_is_registered():
    files = []
    for d in ("callstate", "memory", "knowledge", "policy"):
        files += sorted((ROOT / "synapse" / d).glob("**/*.py")) if (ROOT / "synapse" / d).is_dir() else []
    seen = [x for f in files for x in _reason_literals(f)]
    assert len(seen) > 20  # the scan really finds the callers
    missing = [(p, line, lits) for p, line, lits in seen if not any(registered(s) for s in lits)]
    assert not missing


ESC_REASONS = ["escalation queued", "escalation offered", "escalation connecting", "escalation live",
               "escalation returned", "escalation unstaffed", "escalation closed", "escalation offer accepted",
               "escalation offer declined", "escalation wrap-up saved"]


def test_esc_resource_accepts_hex_ids():
    assert AuditEvent(**{**GOOD, "resource": "esc:0a1b2c3d4e5f"}).resource == "esc:0a1b2c3d4e5f"


@pytest.mark.parametrize("value", [
    "esc:0A1B2C3D4E5F", "esc:" + "a" * 33, "esc:" + "a" * 7, "esc:xyz12345abcd", "esc:1234567", "esc:123", "esc:",
    "esc:0a1b2c3d4e5f ", "esc:0a1b2c3d4e5f\n", " esc:0a1b2c3d4e5f", "ESC:0a1b2c3d4e5f",
])
def test_esc_resource_refuses_everything_else(value):
    with pytest.raises(ValueError):
        AuditEvent(**{**GOOD, "resource": value})


@pytest.mark.parametrize("reason", ESC_REASONS)
def test_escalation_reasons_are_registered(reason):
    assert registered(reason) and check_reason(reason) == reason


# ---- optional ref and sha (piece 32) ------------------------------------------------------------------------

NEW_REASONS = ["created", "updated", "submitted", "validation failed", "gate passed", "gate failed", "approved",
               "rejected", "activated", "superseded", "rolled back", "retired", "disabled", "kill switch on",
               "kill switch off", "published", "publish failed", "bound", "rebound", "unbound",
               "self approval refused", "second approver required", "cosign required", "stale hash", "stale revision",
               "step-up required", "not permitted"]


def test_ref_and_sha_are_optional_and_left_out_of_the_json_when_none():
    e = AuditEvent(**GOOD)
    assert e.ref is None and e.sha is None
    assert "ref" not in e.model_dump(mode="json") and "sha" not in e.model_dump(mode="json")
    assert "ref" not in e.model_dump_json()
    e2 = AuditEvent(**GOOD, ref="block:alpha@v002", sha="f" * 64)
    d = e2.model_dump(mode="json")
    assert d["ref"] == "block:alpha@v002" and d["sha"] == "f" * 64


@pytest.mark.parametrize("ref", ["block:alpha", "flow:a_b-c/d", "binding:x@v001", "bundle:b", "policy:p@v999"])
def test_good_refs(ref):
    AuditEvent(**GOOD, ref=ref)


@pytest.mark.parametrize("ref", ["block:../etc/passwd", "block:a b", "block: a", "agent:x", "block:A", "block:", "block:a@v1",
                                 "block:a@v0001", "block:a.b", "block:/a", "block:" + "a" * 65, "x", "block:a\n"])
def test_ref_pattern_refuses_path_traversal_and_spaces(ref):
    with pytest.raises(ValueError):
        AuditEvent(**GOOD, ref=ref)


@pytest.mark.parametrize("sha", ["f" * 63, "F" * 64, "g" * 64, "f" * 65])
def test_sha_must_be_64_lower_hex(sha):
    with pytest.raises(ValueError):
        AuditEvent(**GOOD, sha=sha)


def test_scan_refuses_secret_shaped_ref():
    for ref in ("block:a1b2c3d4e5f6a1b2c3d4e5f6a1b2", "block:x-12345678", "block:x-1234-5678"):
        with pytest.raises(AuditRefused):
            scan(AuditEvent.model_construct(**{**GOOD, "ref": ref}))
    scan(AuditEvent(**GOOD, ref="block:" + "a_" * 16 + "@v001"))  # a long letters-only name is a name, not a token
    scan(AuditEvent(**GOOD, ref="flow:lost_card_replacement_and_follow_up@v012"))


def test_every_new_reason_registered_and_slotless():
    assert len(NEW_REASONS) == 27
    for r in NEW_REASONS:
        assert registered(r) and check_reason(r) == r
        assert "{" not in "".join(p.pattern for k, p in REASONS.items() if k == r)
        assert REASONS[r].pattern == re.escape(r)  # a fixed text: no slot
        assert AuditEvent(**{**GOOD, "reason": r}).reason == r
    assert not registered("created twice")


@pytest.mark.parametrize("value", ["tool:lookup_crm", "tool:*", "tool:a-b_c"])
def test_tool_resource_accepts_a_tool_name_or_star(value):
    assert AuditEvent(**{**GOOD, "resource": value}).resource == value


@pytest.mark.parametrize("value", ["tool:", "tool:Bad", "tool:1x", "tool:a b", "tool:" + "a" * 65, "tool:*x", "tool:a/b"])
def test_tool_resource_refuses_everything_else(value):
    with pytest.raises(ValueError):
        AuditEvent(**{**GOOD, "resource": value})


def test_a_registered_long_name_passes_the_scan_only_when_the_caller_lists_it():
    name = "a_long_runtime_built_tool_name"  # 30 chars, lowercase: shaped like a token
    ev = AuditEvent(**{**GOOD, "resource": f"tool:{name}"})
    with pytest.raises(AuditRefused):
        scan(ev)
    scan(ev, frozenset({name}))
    scan(AuditEvent(**{**GOOD, "resource": f"agent:{name}"}), frozenset({f"agent:{name}"}))  # an agent is listed by its full ref


def test_an_unregistered_long_lowercase_string_is_refused_even_when_other_ids_are_listed():
    secret = "tool:" + "qzxwvutsrponmlkjihgfedcbazxy"  # 28 chars, no digit or capital
    with pytest.raises(AuditRefused):
        scan(AuditEvent.model_construct(**{**GOOD, "resource": secret}), frozenset({"a_long_runtime_built_tool_name"}))
    with pytest.raises(AuditRefused):
        scan(AuditEvent.model_construct(**{**GOOD, "resource": "qzxwvutsrponmlkjihgfedcbazxy"}), frozenset({"x"}))


@pytest.mark.parametrize("resource,known", [
    ("tool:" + "a1" * 14, {"tool:" + "a1" * 14}), ("tool:" + "a1" * 14, {"a1" * 14}), ("agent:" + "a" * 20, {"agent:" + "a" * 20})])
def test_a_registered_ref_is_exempt_from_the_token_scan(resource, known):
    scan(AuditEvent.model_construct(**{**GOOD, "resource": resource}), frozenset(known))


@pytest.mark.parametrize("resource,known", [
    ("evil:" + "a1" * 14, {"a1" * 14}), ("evil:" + "a1" * 14, {"tool:" + "a1" * 14}),
    ("agent:" + "a1" * 14, {"a1" * 14}), ("tool:" + "a1" * 14, {"agent:" + "a1" * 14})])
def test_a_wrong_prefix_with_a_known_tail_is_still_scanned(resource, known):
    with pytest.raises(AuditRefused):
        scan(AuditEvent.model_construct(**{**GOOD, "resource": resource}), frozenset(known))
