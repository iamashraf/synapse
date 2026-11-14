import pytest


@pytest.fixture
def allow_heldout(request):
    """Only tests/test_answer_set.py asks for this; see heldout_read_guard."""
    request.config.heldout_allowed = True
    yield
    request.config.heldout_allowed = False


@pytest.fixture(autouse=True)
def heldout_read_guard(request, monkeypatch):
    """Runtime backstop of the held-out rule: an open of any answers_* file in knowledge/eval other than the tuning file raises
    (open, io.open, Path.open, read_text, read_bytes; by name, so a file that does not exist raises too), unless the test asked
    for `allow_heldout`. A static scan of the source cannot see every way to build that name; this sees the path that is opened."""
    import builtins
    import io
    import os
    import pathlib

    try:
        from synapse.evals.answer_set import EVAL_DIR, TUNE
    except ImportError:   # test_network_guard runs a copy of this file in a bare directory
        return

    def check(file):
        if not getattr(request.config, "heldout_allowed", False) and isinstance(file, (str, bytes, os.PathLike)):
            p = pathlib.Path(os.fsdecode(file))
            if p.name.startswith("answers_") and p.name != TUNE.name and p.resolve().parent == EVAL_DIR.resolve():
                raise PermissionError("refusing to open a held-out answer file outside the gate")

    def guarded(real):
        def wrapper(file, *a, **kw):
            check(file)
            return real(file, *a, **kw)
        return wrapper
    monkeypatch.setattr(builtins, "open", guarded(builtins.open))
    monkeypatch.setattr(io, "open", guarded(io.open))
    real_open = pathlib.Path.open
    monkeypatch.setattr(pathlib.Path, "open", lambda self, *a, **kw: (check(self), real_open(self, *a, **kw))[1])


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
