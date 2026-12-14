import json
import os
import secrets
import tempfile
import uuid

import pytest

# Mem0 reads MEM0_DIR once, at import (synapse/memory/mem0_store.py): a throwaway folder, never ~/.mem0 or the repo
os.environ.setdefault("MEM0_DIR", tempfile.mkdtemp(prefix="synapse-mem0-tests-"))
# stack.sh refuses STACK_CONSOLE_TLS=1 without STACK_MTLS=1, and tests build its env from this shell's: a test that wants it sets it
os.environ.pop("STACK_CONSOLE_TLS", None)


_NO_DIGITS = str.maketrans("0123456789", "abcdefabcd")  # stays valid hex and base64url


@pytest.fixture(autouse=True)
def word_bag_support_matcher(monkeypatch, request):
    """The knowledge check's support matcher never loads the bge model in a test: a word-bag embedder stands in. A test marked
    needs_models gets the real matcher."""
    if request.node.get_closest_marker("needs_models"):
        return
    try:
        from support_fakes import bag_matcher
    except ImportError:  # this conftest copied into a bare directory (test_network_guard): no knowledge check there
        return
    matcher = bag_matcher()
    monkeypatch.setattr("synapse.knowledge.check.default_matcher", lambda: matcher)


@pytest.fixture(autouse=True)
def letter_only_random_ids(monkeypatch):
    """Many tests assert that a PIN or card digits ("0000", "482", "1111") are nowhere in an audit file, body or log that
    also holds random call ids and tokens: an id can spell the digits by chance. Ids made in a test carry no digits."""
    hex_, url, u4 = secrets.token_hex, secrets.token_urlsafe, uuid.uuid4
    monkeypatch.setattr(secrets, "token_hex", lambda nbytes=None: hex_(nbytes).translate(_NO_DIGITS))
    monkeypatch.setattr(secrets, "token_urlsafe", lambda nbytes=None: url(nbytes).translate(_NO_DIGITS))
    monkeypatch.setattr(uuid, "uuid4", lambda: uuid.UUID(hex=u4().hex.translate(_NO_DIGITS), version=4))


@pytest.fixture(autouse=True)
def no_usage_ledger(monkeypatch):
    """A test never reaches a real usage ledger (USAGE_DB) or a budget mode set in the shell (budgets are off here); one that wants a ledger sets its own."""
    monkeypatch.delenv("USAGE_DB", raising=False)
    monkeypatch.setenv("SPEND_ENFORCE", "off")  # a test that wants a cap sets its own mode (the shipped default is on)
    try:
        from synapse import usage_store
    except ImportError:  # a pytest run inside a test's own folder (test_network_guard) has no synapse
        yield
        return
    usage_store.set_ledger(None)
    yield
    usage_store.set_ledger(None)


@pytest.fixture(autouse=True)
def fixed_seed_credentials(request, monkeypatch):
    """A started call-state seeds nothing (the seed-bank one-shot does). Tests that call as C1001 or C1002 get the simulator's
    fixed fixture (synapse/sim/seed.py) through the hermetic seam, with or without the flag; @pytest.mark.real_seed keeps the real start."""
    if request.node.get_closest_marker("real_seed"):
        return
    try:
        from synapse.callstate import app
        from synapse.sim.seed import FIXTURE
    except ImportError:  # a pytest run inside a test's own folder (test_network_guard) has no synapse
        return
    monkeypatch.setattr(app, "seed_credentials", lambda demo: FIXTURE)


@pytest.fixture(autouse=True)
def mcp_bank_relay(monkeypatch):
    """SYNAPSE_TEST_MCP_RELAY=1: every session harness's bank actions go through an in-process MCP server, so the existing
    bank tool tests run unchanged over the relay (MCP spec slice 6). Off by default."""
    if os.environ.get("SYNAPSE_TEST_MCP_RELAY") == "1":
        import sys
        from mcp_relay import enable
        mods = ("session_harness", "tests.session_harness")  # imported under both names
        enable(monkeypatch, lambda: [h.app for m in mods if m in sys.modules for h in sys.modules[m]._open])


@pytest.fixture
def allow_heldout(request):
    """Only tests/test_answer_set.py asks for this; see heldout_read_guard."""
    request.config.heldout_allowed = True
    yield
    request.config.heldout_allowed = False


def install_heldout_guard(monkeypatch, protected) -> None:
    """Make every way of opening a file raise for a path or descriptor that `protected(file)` accepts: open, io.open, Path.open
    (so read_text and read_bytes), _io.open, io.open_code, os.open, io.FileIO, _io.FileIO, os.fdopen, tarfile's bound open, and a
    subprocess, posix_spawn or os.system whose argv names one. A descriptor is also checked by file identity after the real open,
    so dir_fd and opener= are caught. 
    shortcut: not covered are sqlite3.connect, mmap of an earlier descriptor, reads before the fixture, a command that builds the
    name itself (glob, `$(...)`) and anything below Python; upgrade if one becomes a real route (full list in is_protected)."""
    import _io
    import builtins
    import io
    import os
    import pathlib
    import subprocess
    import tarfile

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
    def named_in(argv, cwd=None):
        """A command line that names a protected file (a list, or a shell string split on whitespace) is refused before it runs."""
        for tok in (argv.split() if isinstance(argv, str) else list(argv)):
            try:
                tok = os.fsdecode(tok)
                check(tok if os.path.isabs(tok) or not cwd else os.path.join(cwd, tok))
            except (ValueError, TypeError):
                continue

    real_init, real_spawn, real_system = subprocess.Popen.__init__, os.posix_spawn, os.system

    def popen_init(self, args, *a, **kw):
        named_in(args, kw.get("cwd"))
        real_init(self, args, *a, **kw)

    monkeypatch.setattr(subprocess.Popen, "__init__", popen_init)
    monkeypatch.setattr(os, "posix_spawn", lambda path, argv, *a, **kw: (named_in(argv), real_spawn(path, argv, *a, **kw))[1])
    monkeypatch.setattr(os, "system", lambda cmd: (named_in(cmd), real_system(cmd))[1])
    monkeypatch.setattr(os, "open", guarded_os_open(os.open))
    for owner, name in ((builtins, "open"), (io, "open"), (_io, "open"), (os, "fdopen"), (io, "open_code"), (_io, "open_code"),
                        (tarfile, "bltn_open")):
        monkeypatch.setattr(owner, name, guarded(getattr(owner, name)))
    monkeypatch.setattr(io, "FileIO", GuardedFileIO)
    monkeypatch.setattr(_io, "FileIO", GuardedFileIO)
    real_open = pathlib.Path.open
    monkeypatch.setattr(pathlib.Path, "open", lambda self, *a, **kw: (check(self), real_open(self, *a, **kw))[1])


@pytest.fixture(autouse=True)
def heldout_read_guard(request, monkeypatch):
    """Runtime backstop of the held-out rule: any open of an answers_* file in knowledge/eval other than the tuning file raises
    (by name in any case, and by file identity, so a link or another descriptor for it raises too), unless the test asked for
    `allow_heldout`. A static scan of the source cannot see every way to build that name; this sees what is opened."""
    try:
        from synapse.evals.answer_set import active_pin, is_protected, load_pin
    except ImportError:   # test_network_guard runs a copy of this file in a bare directory
        return
    # Names, sizes and digests only: this harness never reads a held-out file. No pin yet: copy check inert, one warning. Pin tracked
    # by git but missing, or malformed: raises. A stale pin (file size changed): raises when SYNAPSE_PIN_STRICT=1 (the gate sets it), else a loud warning and inert.
    pin = active_pin(load_pin(), strict=os.environ.get("SYNAPSE_PIN_STRICT") == "1")
    install_heldout_guard(monkeypatch, lambda f: not getattr(request.config, "heldout_allowed", False) and is_protected(f, pin=pin))


@pytest.fixture(autouse=True)
def stack_choices(monkeypatch, tmp_path):
    """scripts/stack.sh reads and writes remembered choices under results/stack: a test sees only its own."""
    monkeypatch.setenv("STACK_CHOICE_DIR", str(tmp_path / "choices"))


@pytest.fixture(autouse=True)
def usage_process_scope(monkeypatch):
    """A job entrypoint under test calls usage.declare_process (LIVE); the process default must not leak into the next test of the shard."""
    try:
        from synapse import usage
    except ImportError:   # test_network_guard runs a copy of this file in a bare directory
        return
    monkeypatch.setattr(usage, "_PROCESS", usage._PROCESS)


@pytest.fixture(autouse=True)
def livekit_credentials(monkeypatch):
    monkeypatch.setenv("LIVEKIT_API_KEY", "test-key")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "t" * 32)


# Call-state's store backends to run each test on: STORE_BACKENDS=sqlite,postgres runs both (parity). Postgres needs the
# CALLSTATE_PG_* keys of a throwaway server; each test then gets its own schema, dropped afterwards.
STORE_BACKENDS = os.environ.get("STORE_BACKENDS", "sqlite").split(",")


@pytest.fixture(autouse=True, params=STORE_BACKENDS if len(STORE_BACKENDS) > 1 else None)
def state_db(request, monkeypatch, tmp_path):
    # each test gets its own call-state file; the default (results/state.db) would carry one test's bank into the next
    monkeypatch.setenv("STATE_DB", str(tmp_path / "state.db"))
    backend = getattr(request, "param", STORE_BACKENDS[0])
    monkeypatch.setenv("STORE_BACKEND", backend)
    marker = request.node.get_closest_marker("sqlite_only")
    if marker and backend == "postgres":
        pytest.skip(f"SQLite file mechanics: {marker.args[0]}")
    if backend != "postgres":
        yield
        return
    from synapse.callstate import pgconn, store
    schema = "t_" + uuid.uuid4().hex
    monkeypatch.setenv("CALLSTATE_PG_SCHEMA", schema)
    monkeypatch.setenv("CALLSTATE_STRICT_TX", "1")  # rule 3: a write outside a transaction fails the test
    plain = {k: v for k, v in os.environ.items() if k != "CALLSTATE_PG_SCHEMA"}

    def admin(sql):  # a fresh connection each time: a test may restart the server in between
        conn = pgconn.connect(env=plain)
        try:
            conn.execute(sql)
        finally:
            conn.close()
    admin(f"CREATE SCHEMA {schema}")
    try:
        yield
    finally:
        store.close_all()  # the test's apps never close their stores: their connections would hold the schema
        admin(f"DROP SCHEMA {schema} CASCADE")


@pytest.fixture
def operator_shell(state_db, monkeypatch):
    """For tests that run the operator scripts: an operator's shell has no STORE_BACKEND (.env holds the choice), so the
    backend state_db set for in-process code must not reach them. A test that wants a shell value passes it itself."""
    monkeypatch.delenv("STORE_BACKEND", raising=False)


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
def reset_moments_tracer():
    """An app or worker built with a tracer provider calls use_moments, which is process-wide: left set, every later
    test's emit_span goes to that provider instead of the tracer the test patched."""
    yield
    import sys

    if tracing := sys.modules.get("synapse.tracing"):
        tracing.use_moments(None)


@pytest.fixture(autouse=True)
def root_logger_restored():
    """A service main() calls configure_logging, which sets the root level to INFO and adds a handler. Left set, a later
    test's caplog also gets every library's INFO lines (httpx's request lines name ids from the path)."""
    import logging

    root = logging.getLogger()
    level, before = root.level, list(root.handlers)
    yield
    root.setLevel(level)
    for h in [h for h in root.handlers if h not in before and getattr(h, "_synapse", False)]:
        root.removeHandler(h)


@pytest.fixture(autouse=True)
def close_session_harnesses():
    yield
    import sys

    if "session_harness" in sys.modules:  # only tests that built a harness pay for closing it
        sys.modules["session_harness"].close_all()


@pytest.fixture(autouse=True)
def seeded_studio_for_call_state(monkeypatch):
    """Call-state runs only beside a seeded studio: an app built with no snapshot and no STUDIO_PUBLISHED gets the seeded
    one. A test that passes its own environment to from_env is untouched."""
    try:
        from synapse.callstate.studiosnap import StudioSnapshot
    except ImportError:  # test_network_guard runs this file outside the repo
        return
    real = StudioSnapshot.from_env.__func__

    def from_env(cls, env=None, **kw):
        if env is None and not os.environ.get("STUDIO_PUBLISHED"):
            import seeded
            return seeded.snapshot()
        return real(cls, os.environ if env is None else env, **kw)
    monkeypatch.setattr(StudioSnapshot, "from_env", classmethod(from_env))


@pytest.fixture(autouse=True)
def audit_strict(monkeypatch):
    monkeypatch.setenv("AUDIT_STRICT", "1")


@pytest.fixture(autouse=True)
def no_public_connectors_left(monkeypatch):
    """A connector offer tells the trace exporter which tools are public (process-wide): each test starts from none."""
    import sys
    if tracing := sys.modules.get("synapse.tracing"):  # not imported yet: its set starts empty anyway
        monkeypatch.setattr(tracing, "_public_connectors", frozenset())


@pytest.fixture(autouse=True)
def cheap_scrypt(request, monkeypatch):
    """Staff passwords, PINs and dates of birth hash with scrypt at a test cost (n = 2**10): at the production cost each
    hash takes about 40 ms, a third of the console and call-state suites. Salt, format and comparison are unchanged; a
    staff hash still records its cost, so check_hash follows it. Tests marked real_scrypt keep the production cost."""
    if request.node.get_closest_marker("real_scrypt"):
        return
    import hashlib
    import sys
    if users := sys.modules.get("synapse.console.users"):
        monkeypatch.setattr(users, "LOG_N", 10)
    for name in ("synapse.callstate.app", "synapse.callstate.demo_seed"):  # demo_seed imports _scrypt by name
        if mod := sys.modules.get(name):
            monkeypatch.setattr(mod, "_scrypt", lambda pin, salt: hashlib.scrypt(pin.encode(), salt=salt, n=2**10, r=8, p=1))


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


_log_fd = None
_write = os.write  # bound now: tests patch os.write (test_seedfile fails it on purpose)


def pytest_configure(config):
    """scripts/run_tests.py names a file in SYNAPSE_TEST_LOG: one JSON line per event, written as it happens, so a shard
    stopped by its timeout still shows what passed and which test was running. Opened here, before any test patches
    open() (the held-out guard, a test that asserts nothing is opened for writing)."""
    global _log_fd
    if path := os.environ.pop("SYNAPSE_TEST_LOG", None):  # popped: a pytest a test starts must not write here
        _log_fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)


def _test_log(**row) -> None:
    if _log_fd is not None:
        _write(_log_fd, (json.dumps(row) + "\n").encode())


def pytest_runtest_logstart(nodeid, location):
    _test_log(id=nodeid, when="start")


def _models_missing(message: str) -> bool:
    """The error that ended the test is a missing file under models/ (absolute, or relative to the repo)."""
    return message.startswith("FileNotFoundError") and "models/" in message


def pytest_runtest_logreport(report):
    row = dict(id=report.nodeid, when=report.when, outcome=report.outcome, s=round(report.duration, 3))
    if hasattr(report, "wasxfail"):  # pytest reports an expected failure as skipped and an unexpected pass as passed
        row["xfail"] = True
    elif report.skipped:
        row["reason"] = str(report.longrepr[2] if isinstance(report.longrepr, tuple) else report.longrepr).removeprefix("Skipped: ")
    crash = getattr(getattr(report, "longrepr", None), "reprcrash", None)
    if report.failed and "needs_models" in report.keywords and crash and _models_missing(crash.message):
        row["models_cause"] = True  # scripts/run_tests.py names these apart when models/ is missing; any other failure stays a failure
    _test_log(**row)


def pytest_collectreport(report):
    if report.failed:
        _test_log(id=report.nodeid, when="collect", outcome="failed", s=0)


@pytest.fixture(params=[pytest.param(False, id="functional"), pytest.param(True, id="bounded", marks=pytest.mark.load_sensitive)])
def clock_bound(request):
    """A test that asserts a wall-clock bound runs twice: `functional` asserts everything but the clock, in every tier; `bounded` also
    asserts the bound and is load_sensitive, so only `scripts/run_tests.py load` runs it. Write the bound as `assert not clock_bound or took < 2`
    (tests/test_wall_clock_asserts_are_marked.py finds a bound written any other way)."""
    return request.param
