"""A span leaf under a cue key withholds a year-less date too, like mask_display does."""
import pytest

from synapse.tracing import _cued


@pytest.mark.parametrize("text", ["14 March", "the fourteenth of March", "March 14th"])
def test_cued_leaf_withholds_yearless_date(text):
    out = _cued(text)
    assert "March" not in out and not any(c.isdigit() for c in out) and "fourteenth" not in out
