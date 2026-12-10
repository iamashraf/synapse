"""scripts/pg_lock_report.py fails on deadlocks and long lock waits, passes on a clean log."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("pg_lock_report", Path(__file__).resolve().parent.parent / "scripts" / "pg_lock_report.py")
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)

WAIT = "LOG:  process 41 still waiting for ShareLock on transaction 900 after 1000.1 ms"
ACQUIRED = "LOG:  process 41 acquired ShareLock on transaction 900 after 5200.4 ms"
DEADLOCK = "ERROR:  deadlock detected"
SLOW = "LOG:  duration: 2500.0 ms  statement: select 1"


def test_clean_log_passes():
    assert report.parse("LOG:  ready\n" + SLOW, 2000) == ([], [], [SLOW])


def test_short_wait_passes_long_wait_fails():
    assert report.parse(WAIT, 2000)[1] == []
    assert report.parse(WAIT + "\n" + ACQUIRED, 2000)[1] == [ACQUIRED]


def test_deadlock_found():
    assert report.parse(DEADLOCK, 2000)[0] == [DEADLOCK]


def test_exit_codes(tmp_path, monkeypatch):
    log = tmp_path / "pg.log"
    for text, code in (("LOG:  ready", 0), (DEADLOCK, 1), (ACQUIRED, 1)):
        log.write_text(text)
        monkeypatch.setattr("sys.argv", ["x", "--log-file", str(log)])
        assert report.main() == code
