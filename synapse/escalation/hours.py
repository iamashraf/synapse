"""Queue business hours. Zones: IANA names when tz data exists, else only UTC and UTC+hh:mm."""
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_OFFSET = re.compile(r"^UTC([+-])([01]\d|2[0-3]):([0-5]\d)$")


@dataclass(frozen=True)
class Hours:
    always: bool
    days: dict  # day key -> tuple of (start_min, end_min)


def _minutes(s) -> int:
    m = _HHMM.match(s) if isinstance(s, str) else None
    if not m:
        raise ValueError(f"time {s!r} is not HH:MM")
    return int(m[1]) * 60 + int(m[2])


def parse_hours(obj) -> Hours:
    if obj == "always":
        return Hours(True, {})
    if not isinstance(obj, dict):
        raise ValueError('hours must be "always" or a day map')
    days = {}
    for day, spans in obj.items():
        if day not in DAYS:
            raise ValueError(f"unknown day {day!r}")
        if not isinstance(spans, list) or len(spans) > 4:
            raise ValueError(f"{day}: at most 4 windows")
        parsed = []
        for span in spans:
            if not isinstance(span, (list, tuple)) or len(span) != 2:
                raise ValueError(f"{day}: a window is [start, end]")
            a, b = _minutes(span[0]), _minutes(span[1])
            if a >= b:
                raise ValueError(f"{day}: start must be before end; a window cannot cross midnight, so split a night shift "
                                 "into two windows (until 23:59, then from 00:00 the next day)")
            parsed.append((a, b))
        parsed.sort()
        if any(n[0] < p[1] for p, n in zip(parsed, parsed[1:])):
            raise ValueError(f"{day}: windows overlap")
        days[day] = tuple(parsed)
    return Hours(False, days)


def _zone(tz: str):
    if tz == "UTC":
        return timezone.utc
    m = _OFFSET.match(tz)
    if m:
        d = timedelta(hours=int(m[2]), minutes=int(m[3]))
        return timezone(d if m[1] == "+" else -d)
    try:
        return ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"time zone {tz!r} is unknown, or this image has no time-zone data "
                         "(then only UTC and UTC+hh:mm / UTC-hh:mm are accepted)") from None


def check_tz(tz: str) -> None:
    _zone(tz)


def is_open(hours: Hours, tz: str, now_unix: float) -> bool:
    if hours.always:
        return True
    local = datetime.fromtimestamp(now_unix, _zone(tz))
    minute = local.hour * 60 + local.minute
    return any(a <= minute < b for a, b in hours.days.get(DAYS[local.weekday()], ()))
