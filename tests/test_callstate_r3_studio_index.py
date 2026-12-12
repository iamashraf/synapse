"""callstate-4:M5: a bundled flow the loader refuses drops its own line (flow_format), never the whole index."""
from types import SimpleNamespace

from synapse.callstate import studiosnap


def _binding(flow):
    return {"line": SimpleNamespace(flow=flow, version="v1", exposure="public", number=None), "version": 1}


def test_a_flow_that_does_not_load_drops_only_its_line():
    vb = SimpleNamespace(
        dropped={"binding/old": "x"}, bindings={"a": _binding("f"), "b": _binding("g")}, disabled=frozenset(),
        flows={("f", "v1"): SimpleNamespace(document={"not": "a flow"}, locks={}, sha256="s1"),
               ("g", "v1"): SimpleNamespace(document=None, locks={}, sha256="s2")},
        manifest=SimpleNamespace(seq=3))
    idx = studiosnap.index(vb)
    assert idx.lines == {} and idx.dropped == {"binding/old": "x", "binding/a": "flow_format", "binding/b": "flow_format"}
