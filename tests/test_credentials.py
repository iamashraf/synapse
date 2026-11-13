import logging

import pytest

from synapse.credentials import AUDIENCES, audience_of, bearer, check, digest, mint, rotate

ALL = sorted(AUDIENCES)


def test_audience_table_is_fixed():
    assert AUDIENCES == {"caller": "", "capability": "", "memory": "mem_", "knowledge": "knw_", "control": "ctl_"}


def test_mint_gives_a_prefixed_token_and_only_its_digest_matches():
    t, d = mint("memory")
    assert t.startswith("mem_") and len(t) > 40 and check(d, t) and digest(t) == d
    assert len(digest(t)) == 64


def test_unprefixed_audiences_use_the_24_byte_token():
    for aud in ("caller", "capability"):
        t, _ = mint(aud)
        assert len(t) == 32 and not t.startswith(("mem_", "knw_", "ctl_"))


@pytest.mark.parametrize("a", ALL)
@pytest.mark.parametrize("b", ALL)
def test_a_token_for_one_audience_never_matches_another_audiences_digest(a, b):
    if a == b:
        return
    ta, _ = mint(a)
    _, db = mint(b)
    assert not check(db, ta)


def test_check_refuses_empty_oversize_and_wrong_tokens():
    _, d = mint("capability")
    assert not check(d, "") and not check(d, "x" * 257) and not check(d, "nope")


def test_missing_malformed_and_wrong_tokens_are_all_plain_false():
    # one outcome for every failure: the caller cannot tell which kind of bad credential it sent
    t, d = mint("memory")
    for bad in ("", "x" * 257, t[:-1], t + "x", t.upper(), " " + t, "\x00", "é" * 10, "\ud800"):
        assert check(d, bad) is False


def test_audience_of_reads_the_prefix_only():
    assert audience_of(mint("memory")[0]) == "memory" and audience_of(mint("capability")[0]) is None
    assert audience_of(mint("knowledge")[0]) == "knowledge" and audience_of(mint("control")[0]) == "control"
    assert audience_of("") is None


def test_rotate_kills_the_old_token():
    call = {"credentials": {}}
    old = "oldtoken"
    call["credentials"]["capability"] = digest(old)
    new = rotate(call, "capability")
    assert not check(call["credentials"]["capability"], old) and check(call["credentials"]["capability"], new)


def test_rotate_one_audience_leaves_the_others():
    kt = mint("knowledge")
    call = {"credentials": {"memory": mint("memory")[1], "knowledge": kt[1]}}
    rotate(call, "memory")
    assert check(call["credentials"]["knowledge"], kt[0])


def test_rotate_unknown_audience_refused():
    with pytest.raises(ValueError):
        rotate({"credentials": {}}, "nope")


def test_mint_unknown_audience_refused():
    with pytest.raises(ValueError):
        mint("nope")


def test_bearer_parser():
    assert bearer("Bearer abc") == "abc"
    assert bearer("Basic abc") is None and bearer("Bearer") is None and bearer("Bearer ") is None
    assert bearer("Bearer " + "x" * 257) is None and bearer("Bearer " + "x" * 256) == "x" * 256
    assert bearer("") is None


def test_two_mints_never_collide_and_tokens_are_not_logged(caplog):
    with caplog.at_level(logging.DEBUG):
        toks = [mint("memory")[0] for _ in range(50)]
        for t in toks:
            check(digest(t), t)
    assert len(set(toks)) == 50
    assert not any(t in caplog.text for t in toks)
