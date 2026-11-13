"""Prompt file text: whole-line frozen markers and the render rule that turns a version file into instructions."""
FROZEN_START = "<!-- frozen -->"
FROZEN_END = "<!-- /frozen -->"


def frozen_sections(raw: str) -> list[str]:
    """The raw text between each marker pair, byte for byte. Nested, unclosed or stray markers raise ValueError."""
    sections, current = [], None
    for n, line in enumerate(raw.split("\n"), 1):
        if line == FROZEN_START:
            if current is not None:
                raise ValueError(f"line {n}: nested frozen marker")
            current = []
        elif line == FROZEN_END:
            if current is None:
                raise ValueError(f"line {n}: frozen end marker without a start")
            sections.append("\n".join(current))
            current = None
        elif "<!-- frozen" in line or "<!-- /frozen" in line:
            raise ValueError(f"line {n}: a frozen marker must be a whole line")
        elif current is not None:
            current.append(line)
    if current is not None:
        raise ValueError("frozen section is not closed")
    return sections


def frozen_intact(candidate_raw: str, parent_raw: str) -> bool:
    return frozen_sections(candidate_raw) == frozen_sections(parent_raw)


def render(raw: str) -> str:
    """Drop marker lines; lines in a paragraph join with one space, paragraphs with a blank line."""
    frozen_sections(raw)  # refuse bad markers
    paragraphs, current = [], []
    for line in raw.split("\n"):
        if line in (FROZEN_START, FROZEN_END):
            continue
        if line.strip():
            current.append(line)
        elif current:
            paragraphs.append(" ".join(current))
            current = []
    if current:
        paragraphs.append(" ".join(current))
    return "\n\n".join(paragraphs).strip()
