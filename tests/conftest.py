import pytest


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


@pytest.fixture
def world(tmp_path, monkeypatch):
    from contract_world import build_world

    return build_world(tmp_path, monkeypatch=monkeypatch)
