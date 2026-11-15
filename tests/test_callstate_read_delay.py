"""TEST_READ_DELAY: a test-posture-only late answer on bank reads, so the slow-tool filler can be measured end to end."""
import time

import pytest
from test_callstate import mk, to_specialist, verify, worker
from test_callstate_store import client, make_app, posture_app


def _read(c, call, name):
    t = time.monotonic()
    r = c.post(f"/calls/{call['call_id']}/action/{name}", json={}, headers=worker(call))
    return r, time.monotonic() - t


def test_a_read_answers_late_by_the_set_time(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_READ_DELAY", "0.4")
    c = client(posture_app(tmp_path, monkeypatch))
    call = mk(c)
    assert verify(c, call).status_code == 200
    to_specialist(c, call)
    r, took = _read(c, call, "list_cards")
    assert r.status_code == 200 and took >= 0.4  # lower bound only: load cannot flake it


def test_unset_means_no_delay_and_a_bad_value_or_no_posture_refuses_to_start(tmp_path, monkeypatch):
    monkeypatch.delenv("TEST_READ_DELAY", raising=False)
    posture_app(tmp_path, monkeypatch)  # starts
    for bad, on in (("nan", "1"), ("0", "1"), ("11", "1"), ("abc", "1"), ("0.5", "")):
        monkeypatch.setenv("TEST_READ_DELAY", bad)
        with pytest.raises(ValueError, match="TEST_READ_DELAY"):
            posture_app(tmp_path, monkeypatch, on=on)
    monkeypatch.delenv("SYNAPSE_TEST_POSTURE", raising=False)
    monkeypatch.setenv("TEST_READ_DELAY", "0.5")
    with pytest.raises(ValueError, match="TEST_READ_DELAY"):
        make_app(tmp_path)  # product posture
