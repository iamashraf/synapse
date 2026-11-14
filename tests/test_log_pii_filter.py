import io
import logging
import subprocess
import sys

from synapse.workers import common


class _Dump(logging.Formatter):  # formats every extra, as livekit's JsonFormatter does
    def format(self, record):
        skip = set(logging.makeLogRecord({}).__dict__) | {"message", "asctime"}
        return repr({k: v for k, v in record.__dict__.items() if k not in skip})


def run(extra, name="livekit.agents"):
    buf = io.StringIO()
    h = logging.StreamHandler(buf)
    h.setFormatter(_Dump())
    lg = logging.getLogger(name)
    lg.addHandler(h)  # added after the filter was installed, like the `start` command's handler
    old = lg.propagate
    lg.propagate = False
    try:
        lg.warning("skipping user input", extra=extra)
    finally:
        lg.removeHandler(h)
        lg.propagate = old
    return buf.getvalue()


def test_pin_masked_sentence_and_other_extras_kept():
    out = run({"lk.pii.user_input": "my pin is 4821", "speech_id": "sp_9"})
    assert "4821" not in out
    out = run({"lk.pii.user_input": "I lost my card", "speech_id": "sp_9"})
    assert "I lost my card" in out and "sp_9" in out


def test_nested_and_non_str_values():
    out = run({"lk.pii.event": {"a": ["my pin is 4821", {"b": "pin 4821"}], "n": 3}, "lk.pii.x": 5, "lk.pii.y": None})
    assert "4821" not in out and "'n': 3" in out


def test_odd_values_never_raise():
    class Bad:
        def __str__(self):
            raise RuntimeError

    out = run({"lk.pii.obj": Bad(), "lk.pii.set": {1, 2}, "lk.pii.bytes": b"pin 4821"})
    assert "4821" not in out and "[withheld]" in out
    assert "pin 4821" not in run({"lk.pii.t": ("pin 4821",)}, name="dtmf-inputs")


def test_install_is_idempotent_and_reinstalls(monkeypatch):
    lg = logging.getLogger("livekit.agents")
    lg.removeFilter(common._PII_FILTER)
    assert "4821" in run({"lk.pii.user_input": "my pin is 4821"})  # control: without the install it leaks
    common.install_pii_filter()
    common.install_pii_filter()
    assert lg.filters.count(common._PII_FILTER) == 1
    assert "4821" not in run({"lk.pii.user_input": "my pin is 4821"})


def test_worker_start_up_module_installs_it():
    # a fresh interpreter: reloading common here would leave a second JobMeta class that breaks other tests' equality
    code = "import logging, synapse.workers.common as c; assert c._PII_FILTER in logging.getLogger('livekit.agents').filters"
    subprocess.run([sys.executable, "-c", code], check=True)
