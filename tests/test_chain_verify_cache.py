"""The console's chain reader verifies a closed segment once; a segment changed after that is still reported."""
import pytest

from synapse.audit import verify
from synapse.audit.chain import Chain
from synapse.audit.keys import KeyRing, keygen
from synapse.console.tools_api import _chain_rows
from synapse.console.errors import ApiError
from synapse.workers.connector_tools import ChainAudit

RES = "tool:lookup_crm"


@pytest.fixture
def world(tmp_path, monkeypatch):
    keygen(tmp_path / "keys")
    chain = Chain("tools-worker", tmp_path / "root" / "w-1-aaaa", KeyRing(tmp_path / "keys"), segment_bytes=2000)
    chain.open()
    sink = ChainAudit(chain)
    for i in range(30):
        sink.write("worker", "tools.call", RES, "success", call_id="%032x" % i, reason="tool_ok")
    walked = []
    real = verify.walk_segment
    monkeypatch.setattr(verify, "walk_segment", lambda p, *a, **k: (walked.append(p.name), real(p, *a, **k))[1])
    assert len(verify.segments(chain.log_dir)) >= 3
    return tmp_path / "root", tmp_path / "keys", chain, sink, walked


def test_second_read_walks_only_the_open_segment(world):
    root, keys, chain, sink, walked = world
    assert len(_chain_rows(root, keys, RES)) == 30
    first = len(walked)
    sink.write("worker", "tools.call", RES, "success", call_id="f" * 32, reason="tool_ok")
    assert len(_chain_rows(root, keys, RES)) == 31
    assert len(walked) - first <= 2, walked  # the open segment, and the one a rotation just closed; before the cache: all of them


def test_an_earlier_row_altered_after_the_cache_is_reported(world):
    root, keys, chain, sink, walked = world
    _chain_rows(root, keys, RES)  # fills the cache
    seg = verify.segments(chain.log_dir)[0]
    seg.write_bytes(seg.read_bytes().replace(b"tool_ok", b"tool_ko", 1))  # same size
    with pytest.raises(ApiError) as e:
        _chain_rows(root, keys, RES)
    assert (e.value.status, e.value.code) == (503, "audit_chain_broken")


def test_a_replaced_old_key_after_the_cache_is_reported(world):
    root, keys, chain, sink, walked = world
    keygen(keys)
    chain.rotate_key()
    for i in range(30):  # the open segment now uses k0002, so only the closed segments depend on k0001
        sink.write("worker", "tools.call", RES, "success", call_id="%032x" % (100 + i), reason="tool_ok")
    assert len(_chain_rows(root, keys, RES)) == 60  # verified under key A, cached
    (keys / "k0001.key").write_bytes(b"\x01" * 32)  # key B for the same kid
    with pytest.raises(ApiError) as e:
        _chain_rows(root, keys, RES)
    assert (e.value.status, e.value.code) == (503, "audit_chain_broken")


def test_closed_segments_are_parsed_once_and_rows_are_copies(world, monkeypatch):
    """console H1 + console-3 M4: a second read parses only the open segment; a caller that edits a row does not change the cache."""
    from synapse.console import tools_api
    root, keys, chain, sink, walked = world
    tools_api._PARSED.clear()
    parsed = []
    real = tools_api._trail_rows
    monkeypatch.setattr(tools_api, "_trail_rows", lambda raw: (parsed.append(1), real(raw))[1])
    first = list(tools_api._chain_iter(root, keys))
    assert len(parsed) == len(verify.segments(chain.log_dir))
    parsed.clear()
    was = first[0][1]["reason"]
    first[0][1]["reason"] = "mutated"
    again = list(tools_api._chain_iter(root, keys))
    assert len(parsed) == 1 and len(again) == len(first) and again[0][1]["reason"] == was  # only the open segment
