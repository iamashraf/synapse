"""mask_display(years=True): a plain year (1900..2100, standing alone) stays readable in staff-facing document titles and previews;
every secret around it is still withheld. The default masker is unchanged."""
import pytest

from synapse.guard import mask_display

W = "[number withheld]"


@pytest.mark.parametrize("text", [
    "Card fees (2025 edition, superseded)",
    "replace the 2025 edition",
    "for example to check a charge on a 2025 statement",
    "rules from 1900 and 2100",
    "Card fees 2025",
])
def test_a_plain_year_stays_readable(text):
    assert mask_display(text, years=True) == text


@pytest.mark.parametrize("text", [
    "PIN 2025", "pin2025", "my pin is 2025", "cvv 2025", "the code is 2025", "code 2025",
    "card ending 2025", "card 2025", "card number 2025",
    "born 1985", "date of birth 1985",
    "4929 3847 5566 2025", "4929384755662025", "2025", "12/2025", "2025-01",
    "the 2101 edition", "the 1899 edition", "the 20250 edition",
    "C2025", "card2025", "ref2025", "2025A", "x2025y", "2025th", "the_2025",
    "ID 2025", "account ending 2025", "acct 2025", "ref: 2025", "number 2025", "last 4 are 2025", "ends 2025", "ext. 2025",
])
def test_secrets_and_other_numbers_stay_withheld(text):
    out = mask_display(text, years=True)
    assert W in out
    assert not any(y in out for y in ("2025", "1985", "2101", "1899", "0123")), out


def test_the_library_masks_every_chain_before_the_keypad_pass():
    assert mask_display("call 07700 900123") == "call [withheld]"
    assert mask_display("mail john1234@x.com") == "mail [withheld]"  # not "john[number withheld]@x.com"


def test_the_default_masker_still_withholds_a_year():
    assert mask_display("Card fees (2025 edition)") == f"Card fees ({W} edition)"


def test_a_live_cue_on_a_call_still_withholds_it(monkeypatch):
    from synapse.guard import cue_state
    monkeypatch.setattr(cue_state, "step", lambda call_id, text: True)
    assert "2025" not in mask_display("the 2025 edition", "c1", years=True)


def test_many_years_on_one_line_are_kept():
    line = "the 2025 edition, " * 5
    assert mask_display(line, years=True) == line


@pytest.mark.load_sensitive  # asserts a wall-clock bound
def test_many_years_on_one_long_line_stay_linear():
    import time
    line = "the 2025 edition, " * 5000
    t = time.perf_counter()
    assert mask_display(line, years=True) == line
    assert time.perf_counter() - t < 2


def test_years_true_is_passed_only_for_document_titles_and_previews():
    """The per-line cue limit of years=True is acceptable only for these callers (see redact_keypad's docstring)."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "synapse"
    found = sorted(str(p.relative_to(root)) for p in root.rglob("*.py")
                   if p.relative_to(root) != Path("guard/__init__.py") and re.search(r"years\s*=\s*True", p.read_text(encoding="utf-8")))
    assert found == ["console/masking.py", "knowledge/docstore.py"]
    users = sorted(str(p.relative_to(root)) for p in root.rglob("*.py")
                   if p.relative_to(root) != Path("guard/__init__.py") and re.search(r"\bDocMasked\b|\bmask_doc_capped\b", p.read_text(encoding="utf-8")))
    assert users == ["console/documents_models.py", "console/masking.py"]
