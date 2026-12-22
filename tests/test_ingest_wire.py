"""The write path's pure pieces: the hashes the contract fixes (I2, with its test vector), the body rule (M4), the labels (I6) and the
provider's DocumentState, read strictly."""
import hashlib
import json

import pytest

from synapse.knowledge.ground.ingest_wire import Doc, WireError, body_of, parse_state
from synapse.knowledge.ground.mapping import doc_labels, labels_for

VECTOR = Doc(id="fees-cards-2026", text="# Card fees\n\nThe late payment fee is £12.\n", labels=("verified", "public"), effective_date="2026-01-01")


def test_the_record_hash_matches_the_contract_test_vector():
    assert VECTOR.record_sha256 == "2e758a3ab774073243b06a686ee5c2896fb6abfb15634525bbf5a906e7aac1cb"


def test_the_content_hash_is_over_the_body_utf8_with_no_normalisation():
    assert VECTOR.content_sha256 == hashlib.sha256(VECTOR.text.encode("utf-8")).hexdigest()
    combining, precomposed = "e" + chr(0x301), chr(0xE9)   # NFKC would make these equal; the hash must not
    assert Doc(id="a", text=combining, labels=("public",), effective_date="2026-01-01").content_sha256 != \
        Doc(id="a", text=precomposed, labels=("public",), effective_date="2026-01-01").content_sha256


def test_sets_are_sorted_and_empty_optionals_are_left_out():
    a = Doc(id="a", text="t", labels=("b", "a", "a"), effective_date="2026-01-01", tags=("y", "x"), supersedes=("o2", "o1"))
    b = Doc(id="a", text="t", labels=("a", "b"), effective_date="2026-01-01", tags=("x", "y"), supersedes=("o1", "o2"))
    assert a.record_sha256 == b.record_sha256
    assert a.put_json()["labels"] == ["a", "b"] and a.put_json()["supersedes"] == ["o1", "o2"]
    plain = VECTOR.put_json()
    assert not {"tags", "approved_by", "source", "supersedes", "revision"} & set(plain)


@pytest.mark.parametrize("change", [{"labels": ("public",)}, {"tags": ("fees",)}, {"approved_by": "x-y"}, {"supersedes": ("old",)}, {"effective_date": "2026-01-02"}, {"text": "# Card fees\n\nOther.\n"}])
def test_every_hashed_field_changes_the_record_hash(change):
    other = Doc(**{**VECTOR.__dict__, **change})
    assert other.record_sha256 != VECTOR.record_sha256


def test_the_revision_is_sent_but_never_hashed():
    assert VECTOR.put_json(revision=3)["revision"] == 3
    assert VECTOR.record_sha256 == Doc(**VECTOR.__dict__).record_sha256


def test_the_body_is_what_follows_the_front_matter_and_is_never_the_whole_file():
    file = "---\naudience: public\napproved_by: gov\neffective_date: 2026-01-01\n---\n# T\n\nBody.\n"
    assert body_of(file) == "# T\n\nBody.\n"
    assert body_of(file) != file


@pytest.mark.parametrize("bad", ["", "no front matter", "---\nunterminated"])
def test_a_file_without_front_matter_has_no_body(bad):
    with pytest.raises(WireError):
        body_of(bad)


@pytest.mark.parametrize("audience,scope,tier,agent,visible", [
    ("public", "", "unverified", "", True), ("public", "", "verified", "", True),
    ("verified", "", "unverified", "", False), ("verified", "", "verified", "", True),
    ("public", "loans", "verified", "", False), ("public", "loans", "verified", "loans", True), ("public", "loans", "verified", "cards", False),
    ("verified", "loans", "unverified", "loans", False), ("verified", "loans", "verified", "loans", True),
    ("public", "shared", "unverified", "", True),
])
def test_written_labels_are_visible_to_exactly_the_callers_the_read_side_sends(audience, scope, tier, agent, visible):
    assert (set(doc_labels(audience, scope)) <= set(labels_for(tier, agent))) is visible


STATE = {"id": "fees", "revision": 1, "state": "indexed", "index_version": "v7", "content_sha256": "a" * 64, "record_sha256": "b" * 64}


def test_a_state_is_read_with_its_optional_fields():
    s = parse_state(json.dumps(STATE | {"withdrawn_index_version": "v8", "supersedes": ["o"], "poll_after_ms": 50, "error": {"code": "backend_down"}}).encode())
    assert (s.id, s.state, s.index_version, s.withdrawn_index_version, s.poll_after_ms, s.error_code) == ("fees", "indexed", "v7", "v8", 50, "backend_down")


@pytest.mark.parametrize("bad", [
    b"not json", b"[]", b"{}", json.dumps(STATE | {"state": "done"}).encode(), json.dumps(STATE | {"revision": "1"}).encode(),
    json.dumps(STATE | {"index_version": ""}).encode(), json.dumps(STATE | {"content_sha256": "xyz"}).encode(),
    json.dumps(STATE | {"id": 3}).encode(), json.dumps(STATE | {"poll_after_ms": -1}).encode(), b"[" * 5000,
])
def test_a_malformed_state_is_a_wire_error_never_another_exception(bad):
    with pytest.raises(WireError):
        parse_state(bad)
