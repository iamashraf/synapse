import datetime as dt
import zoneinfo

import pytest

from synapse.escalation import hours as h

MON = {"mon": [["09:00", "17:00"]]}


def at(y, mo, d, hh, mm, tz=dt.timezone.utc):
    return dt.datetime(y, mo, d, hh, mm, tzinfo=tz).timestamp()


def test_always_is_open_at_any_time():
    assert h.is_open(h.parse_hours("always"), "UTC", 0.0)


def test_open_inside_and_closed_outside_a_day_window_in_utc():
    hrs = h.parse_hours(MON)
    assert not h.is_open(hrs, "UTC", at(2026, 11, 16, 8, 59))
    assert h.is_open(hrs, "UTC", at(2026, 11, 16, 9, 0))
    assert h.is_open(hrs, "UTC", at(2026, 11, 16, 16, 59))
    assert not h.is_open(hrs, "UTC", at(2026, 11, 16, 17, 0))


def test_missing_day_is_closed():
    assert not h.is_open(h.parse_hours(MON), "UTC", at(2026, 11, 17, 10, 0))


def test_fixed_offset_zone_shifts_the_window():
    hrs = h.parse_hours(MON)
    assert h.is_open(hrs, "UTC+02:00", at(2026, 11, 16, 7, 0))
    assert not h.is_open(hrs, "UTC-02:00", at(2026, 11, 16, 7, 0))


def _has_tz():
    try:
        zoneinfo.ZoneInfo("America/New_York")
        return True
    except zoneinfo.ZoneInfoNotFoundError:
        return False


@pytest.mark.skipif(not _has_tz(), reason="no tz data")
def test_named_zone_when_data_exists():
    hrs = h.parse_hours(MON)
    assert h.is_open(hrs, "America/New_York", at(2026, 10, 26, 13, 0))
    assert not h.is_open(hrs, "America/New_York", at(2026, 10, 26, 12, 59))
    assert h.is_open(hrs, "America/New_York", at(2026, 11, 2, 14, 0))
    assert not h.is_open(hrs, "America/New_York", at(2026, 11, 2, 13, 59))


def test_unknown_zone_name_is_refused_with_a_clear_error():
    with pytest.raises(ValueError, match="Mars/Base"):
        h.check_tz("Mars/Base")


def test_named_zone_with_no_tz_data_is_refused_but_utc_and_offsets_work(monkeypatch):
    def nodata(_):
        raise zoneinfo.ZoneInfoNotFoundError("x")
    monkeypatch.setattr(h, "ZoneInfo", nodata)
    with pytest.raises(ValueError, match="UTC"):
        h.check_tz("America/New_York")
    h.check_tz("UTC")
    h.check_tz("UTC+05:30")
    assert h.is_open(h.parse_hours(MON), "UTC+02:00", at(2026, 11, 16, 7, 0))


@pytest.mark.parametrize("bad", [{"mon": [["17:00", "09:00"]]}, {"mon": [["09:00", "12:00"], ["11:00", "13:00"]]},
                                 {"xyz": []}, {"mon": [["9:00", "10:00"]]}, "sometimes",
                                 {"mon": [["09:00", "10:00"]] * 5}])
def test_parse_hours_refuses_bad_shapes(bad):
    with pytest.raises(ValueError):
        h.parse_hours(bad)


def test_a_window_across_midnight_is_refused_with_the_way_to_split_it():
    with pytest.raises(ValueError, match="split a night shift into two windows"):
        h.parse_hours({"mon": [["22:00", "06:00"]]})
    h.parse_hours({"mon": [["22:00", "23:59"]], "tue": [["00:00", "06:00"]]})
