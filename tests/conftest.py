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
def audit_strict(monkeypatch):
    monkeypatch.setenv("AUDIT_STRICT", "1")


@pytest.fixture(autouse=True)
def no_outside_network(request, monkeypatch):
    """Fail any test that connects, sends a datagram or resolves a name outside loopback; opt out with
    @pytest.mark.network. Covers TCP and UDP sockets and the name lookups in this process; subprocesses are out of scope."""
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

    def guard_address(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6) and isinstance(address, tuple):
            check(address[0])

    def wrap(real, address_of):
        """A socket method that checks the destination address `address_of(args)` before it runs."""
        def method(self, *args, **kwargs):
            if (address := address_of(args, kwargs)) is not None:
                guard_address(self, address)
            return real(self, *args, **kwargs)
        return method

    def sendto_address(args, kwargs):  # sendto(data, address) or sendto(data, flags, address)
        return kwargs.get("address", args[-1] if len(args) >= 2 else None)

    def sendmsg_address(args, kwargs):  # sendmsg(buffers, ancdata, flags, address)
        return kwargs.get("address", args[3] if len(args) >= 4 else None)

    def first(args, kwargs):
        return args[0] if args else None

    for name, address_of in (("connect", first), ("connect_ex", first), ("sendto", sendto_address),
                             ("sendmsg", sendmsg_address)):
        monkeypatch.setattr(socket.socket, name, wrap(getattr(socket.socket, name), address_of))

    def named(real):
        """A module-level lookup whose first argument is the host name or address."""
        def lookup(host, *args, **kwargs):
            check(host)
            return real(host, *args, **kwargs)
        return lookup

    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr"):
        monkeypatch.setattr(socket, name, named(getattr(socket, name)))


@pytest.fixture
def no_llm_prewarm(monkeypatch):
    """The anthropic plugin's LLM warms its connection (a request to the provider) when a session is built; tests that
    build a real session must not send it. It returns the list of calls, so a test can assert the warm-up really ran
    (livekit swallows an error raised inside it, so a guard failure there would go unseen)."""
    calls = []

    async def nothing(self):
        calls.append(self)
    monkeypatch.setattr("livekit.plugins.anthropic.LLM._prewarm_impl", nothing)
    return calls


@pytest.fixture
def world(tmp_path, monkeypatch):
    from contract_world import build_world

    return build_world(tmp_path, monkeypatch=monkeypatch)
