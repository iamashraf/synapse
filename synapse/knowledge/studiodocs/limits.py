"""Upload limits and the checks that need no database. Messages never quote the document."""
import re

MAX_BYTES = 262_144
MAX_LINE = 4000
DAILY_UPLOADS = 20
MAX_DOCS = 200

_HTML = re.compile(r"<[A-Za-z!]")
_FENCE = re.compile(r"(`{3,}|~{3,})")


class DocRefused(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def strip_front_matter(text: str) -> str:
    """Remove a leading --- block. An opening --- with no closing one is left as it is."""
    lines = text.split("\n")
    if lines[0].strip() != "---":
        return text
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return "\n".join(lines[i + 1:])
    return text


def check_bytes(data: bytes) -> str:
    """Return the text to store (front matter stripped) or raise DocRefused."""
    if len(data) > MAX_BYTES:
        raise DocRefused("too_large")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise DocRefused("not_utf8") from None
    if "\x00" in text:
        raise DocRefused("nul_byte")
    text = strip_front_matter(text)
    if not text.strip():
        raise DocRefused("empty")
    fence = None
    for line in text.split("\n"):
        if len(line) > MAX_LINE:
            raise DocRefused("line_too_long")
        m = _FENCE.match(line.lstrip())
        if m:
            if fence is None:
                fence = m.group(1)[0]
            elif m.group(1)[0] == fence:
                fence = None
        elif fence is None and _HTML.match(line.lstrip()):
            raise DocRefused("raw_html")
    return text
