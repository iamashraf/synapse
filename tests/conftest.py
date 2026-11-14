import pytest


@pytest.fixture
def allow_heldout(request):
    """Only tests/test_answer_set.py asks for this; see heldout_read_guard."""
    request.config.heldout_allowed = True
    yield
    request.config.heldout_allowed = False


def install_heldout_guard(monkeypatch, protected) -> None:
    """Make every way of opening a file raise for a path or descriptor that `protected(file)` accepts: open, io.open, Path.open
    (so read_text and read_bytes), os.open, io.FileIO and os.fdopen. A descriptor is also checked by file identity after the real open,
    so dir_fd and opener= are caught. 
    shortcut: not covered are tarfile (binds the original open at import), io.open_code, _io.open/_io.FileIO called directly, other
    processes (subprocess cat, posix_spawn), sqlite3.connect, mmap and reads before the fixture; upgrade if one becomes a real route."""
    import builtins
    import io
    import os
    import pathlib

    def check(file):
        if protected(file):
            raise PermissionError("refusing to open a held-out answer file outside the gate")

    def check_fd(fd):
        """After the real open: the name told nothing (dir_fd, opener=), so test the file the descriptor leads to."""
        if protected(fd):
            raise PermissionError("refusing to open a held-out answer file outside the gate")

    def guarded_os_open(real):
        def wrapper(file, *a, **kw):
            check(file)
            fd = real(file, *a, **kw)
            try:
                check_fd(fd)
            except PermissionError:
                os.close(fd)
                raise
            return fd
        return wrapper

    def guarded(real):
        def wrapper(file, *a, **kw):
            check(file)
            f = real(file, *a, **kw)
            try:
                check_fd(f.fileno())
            except PermissionError:
                f.close()
                raise
            return f
        return wrapper

    class GuardedFileIO(io.FileIO):
        def __init__(self, file, *a, **kw):
            check(file)
            super().__init__(file, *a, **kw)
            try:
                check_fd(self.fileno())
            except PermissionError:
                self.close()
                raise
    monkeypatch.setattr(os, "open", guarded_os_open(os.open))
    for owner, name in ((builtins, "open"), (io, "open"), (os, "fdopen")):
        monkeypatch.setattr(owner, name, guarded(getattr(owner, name)))
    monkeypatch.setattr(io, "FileIO", GuardedFileIO)
    real_open = pathlib.Path.open
    monkeypatch.setattr(pathlib.Path, "open", lambda self, *a, **kw: (check(self), real_open(self, *a, **kw))[1])


@pytest.fixture(autouse=True)
def heldout_read_guard(request, monkeypatch):
    """Runtime backstop of the held-out rule: any open of an answers_* file in knowledge/eval other than the tuning file raises
    (by name in any case, and by file identity, so a link or another descriptor for it raises too), unless the test asked for
    `allow_heldout`. A static scan of the source cannot see every way to build that name; this sees what is opened."""
    try:
        from synapse.evals.answer_set import is_protected
    except ImportError:   # test_network_guard runs a copy of this file in a bare directory
        return
    install_heldout_guard(monkeypatch, lambda f: not getattr(request.config, "heldout_allowed", False) and is_protected(f))


@pytest.fixture(autouse=True)
def livekit_credentials(monkeypatch):
    monkeypatch.setenv("LIVEKIT_API_KEY", "test-key")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "t" * 32)


@pytest.fixture(autouse=True)
def state_db(monkeypatch, tmp_path):
    # each test gets its own call-state file; the default (results/state.db) would carry one test's bank into the next
    monkeypatch.setenv("STATE_DB", str(tmp_path / "state.db"))


@pytest.fixture
def mem():
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider, exporter


@pytest.fixture
def livekit_tracer():
    yield
    from livekit.agents.telemetry import tracer as lk_tracer
    from opentelemetry import trace

    lk_tracer.set_provider(trace.NoOpTracerProvider())


@pytest.fixture(autouse=True)
def close_session_harnesses():
    yield
    import sys

    if "session_harness" in sys.modules:  # only tests that built a harness pay for closing it
        sys.modules["session_harness"].close_all()


@pytest.fixture(autouse=True)
def no_outside_network(request, monkeypatch):
    """Fail any test that connects or resolves a name outside loopback; opt out with @pytest.mark.network."""
    if request.node.get_closest_marker("network") or request.node.get_closest_marker("claude"):
        return
    import ipaddress
    import socket

    def check(host):
        if isinstance(host, bytes):
            host = host.decode()
        if host in (None, "", "localhost"):
            return
        try:
            ip = ipaddress.ip_address(host.split("%")[0])
        except ValueError:
            ip = None
        if ip is None or not (ip.is_loopback or ip.is_unspecified):
            raise AssertionError(
                f"network guard: test tried to reach {host!r}, which is not loopback; "
                "mark the test @pytest.mark.network (deselected by default) if it must"
            )

    real_connect, real_connect_ex, real_getaddrinfo = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

    def guard_address(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            check(address[0])

    def connect(self, address):
        guard_address(self, address)
        return real_connect(self, address)

    def connect_ex(self, address):
        guard_address(self, address)
        return real_connect_ex(self, address)

    def getaddrinfo(host, *args, **kwargs):
        check(host)
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


@pytest.fixture
def no_llm_prewarm(monkeypatch):
    """The anthropic plugin's LLM warms its connection (a request to the provider) when a session is built; tests that
    build a real session must not send it."""
    async def nothing(self):
        return None
    monkeypatch.setattr("livekit.plugins.anthropic.LLM._prewarm_impl", nothing)
