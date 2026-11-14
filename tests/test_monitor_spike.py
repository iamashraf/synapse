import importlib.util
import pathlib

import pytest

spec = importlib.util.spec_from_file_location("monitor_spike", pathlib.Path(__file__).parent.parent / "scripts" / "monitor_spike.py")
spike = importlib.util.module_from_spec(spec)
spec.loader.exec_module(spike)

OK = ["--key-env", "K", "--secret-env", "S"]


@pytest.mark.parametrize("url", ["ws://127.0.0.1:7880", "ws://localhost:7880", "ws://[::1]:7880"])
def test_loopback_accepted(url):
    assert spike.parse_args(["--url", url, *OK]).url == url


@pytest.mark.parametrize("url", ["wss://example.com", "ws://10.0.0.5:7880", "ws://127.0.0.1.evil.com", "nonsense"])
def test_non_loopback_refused(url):
    with pytest.raises(SystemExit):
        spike.parse_args(["--url", url, *OK])


def test_keys_not_accepted_as_args():
    with pytest.raises(SystemExit):
        spike.parse_args(["--url", "ws://127.0.0.1:1", *OK, "--key", "x"])
