"""Cursor paging: ?limit=1..100 (default 25) and ?after=<cursor>. The cursor is the url-safe base64 of the last key."""
import base64
import binascii
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

from synapse.studio.api.errors import ApiError

T = TypeVar("T")
MAX_CURSOR = 200


@dataclass(frozen=True)
class PageParams:
    limit: int
    after: str | None  # the decoded key of the last item of the previous page


def encode_cursor(key: str) -> str:
    return base64.urlsafe_b64encode(key.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> str:
    try:
        if not cursor or len(cursor) > MAX_CURSOR:
            raise ValueError
        return base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True).decode()
    except (ValueError, binascii.Error):  # UnicodeDecodeError is a ValueError
        raise ApiError(400, "bad_cursor") from None


def page_params(limit: int = 25, after: str | None = None) -> PageParams:
    return PageParams(min(max(limit, 1), 100), None if after is None else decode_cursor(after))


def page_of(items: Sequence[T], p: PageParams, key: Callable[[T], str], render: Callable[[T], Any] = lambda x: x) -> dict:
    """`items` is in key order (creation sequence, then name). Returns {"items": [...], "next": cursor | None}."""
    rest = [i for i in items if p.after is None or key(i) > p.after]
    out = rest[:p.limit]
    return {"items": [render(i) for i in out], "next": encode_cursor(key(out[-1])) if len(rest) > p.limit else None}
