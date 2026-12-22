"""A caller asking about weekend hours must be able to hear that Sunday is closed (the shipped seed document)."""
from pathlib import Path

DOC = Path(__file__).resolve().parents[1] / "seed" / "sample-bank" / "knowledge" / "docs" / "guide-opening-hours-contact.md"


def test_every_section_with_saturday_hours_says_sunday_too():
    sections = DOC.read_text(encoding="utf-8").split("\n## ")
    with_saturday = [s for s in sections if "Saturday" in s]
    assert with_saturday
    assert [s.splitlines()[0] for s in with_saturday if "Sunday" not in s] == []
