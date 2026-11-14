import socket
import subprocess
import sys
import tempfile
import time

import pytest


def test_connect_outside_loopback_fails_fast_with_the_address():
    s = socket.socket()
    s.settimeout(5)
    t = time.monotonic()
    with pytest.raises(AssertionError, match=r"192\.0\.2\.1.*pytest\.mark\.network"):
        s.connect(("192.0.2.1", 9))
    assert time.monotonic() - t < 0.5
    s.close()


def test_connect_ex_is_guarded_too():
    with socket.socket() as s, pytest.raises(AssertionError, match="network guard"):
        s.connect_ex(("192.0.2.1", 9))


def test_resolving_an_outside_name_fails_before_any_dns():
    with pytest.raises(AssertionError, match="api.anthropic.com"):
        socket.getaddrinfo("api.anthropic.com", 443)


def test_loopback_and_unix_sockets_still_work():
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        with socket.create_connection(srv.getsockname()):
            pass
    a, b = socket.socketpair()
    a.close()
    b.close()
    path = tempfile.mkdtemp(dir="/tmp") + "/u"  # AF_UNIX paths are short
    with socket.socket(socket.AF_UNIX) as srv:
        srv.bind(path)
        srv.listen()
        with socket.socket(socket.AF_UNIX) as c:
            c.connect(path)


def test_network_marker_opts_out(tmp_path):
    # inspects the patched functions instead of connecting, so no packet leaves
    (tmp_path / "test_marked.py").write_text(
        "import socket, pytest\n"
        "@pytest.mark.network\n"
        "def test_marked():\n"
        "    assert 'conftest' not in socket.getaddrinfo.__module__\n"
        "def test_unmarked():\n"
        "    assert 'conftest' in socket.getaddrinfo.__module__\n"
    )
    (tmp_path / "conftest.py").write_text(open(__file__.replace("test_network_guard", "conftest")).read())
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers =\n    network: x\n    claude: x\n")
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(tmp_path)],
                       capture_output=True, text=True, timeout=60, cwd=tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "2 passed" in r.stdout
