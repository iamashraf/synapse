"""Races on one audit chain: writer threads, a rotation under load, competing openers, and operation sequences."""
import shutil
import tempfile
from pathlib import Path

import pytest
from hypothesis import HealthCheck, settings, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from race_util import race, race_ok
from synapse.audit.chain import AuditLocked, Chain
from synapse.audit.keys import KeyRing, keygen
from synapse.audit.row import AuditEvent, SubjectRef
from synapse.audit.verify import verify_dir

N, ROWS, ROUNDS = 8, 15, 6


def event(n):
    return AuditEvent(kind="outcome", action="tools.call", decision="ok", rule_id="P-TEST", reason="ok",
                      subject=SubjectRef(), resource=f"tool:t{n}")


def new_chain(tmp, **kw):
    keys = tmp / "keys"
    keygen(keys, if_absent=True)
    c = Chain("race", tmp / "log", KeyRing(keys), **kw)
    c.open()
    return c, keys


@pytest.mark.parametrize("segment_bytes", [4_194_304, 2_500])  # one segment, and a rotation every few rows
def test_writer_threads_never_fork_or_lose_a_row(tmp_path, segment_bytes):
    for rnd in range(ROUNDS):
        root = tmp_path / str(rnd)
        root.mkdir()
        c, keys = new_chain(root, segment_bytes=segment_bytes)
        rows = race_ok(N, lambda i: [c.write(event(i * 1000 + n)) for n in range(ROWS)])
        seqs = [r.seq for part in rows for r in part]
        assert len(set(seqs)) == len(seqs) == N * ROWS  # no duplicate seq, none lost
        rep = verify_dir(root / "log", KeyRing(keys))
        assert rep.ok, rep
        for part in rows:  # one thread's rows keep their order
            assert [r.seq for r in part] == sorted(r.seq for r in part)
        c.close()


def test_competing_openers_one_wins_and_the_lock_is_released_on_close(tmp_path):
    keys = tmp_path / "keys"
    keygen(keys)
    for _ in range(ROUNDS * 3):
        chains = [Chain("race", tmp_path / "log", KeyRing(keys)) for _ in range(N)]
        _, errors = race(N, lambda i: chains[i].open())
        locked = [e for e in errors if e is not None]
        assert len(locked) == N - 1 and all(isinstance(e, AuditLocked) for e in locked), errors
        winner = chains[errors.index(None)]
        winner.close()  # the lock goes with the writer: the next opener must get in
        again = Chain("race", tmp_path / "log", KeyRing(keys))
        again.open()
        again.write(event(0))
        again.close()
        assert verify_dir(tmp_path / "log", KeyRing(keys)).ok


def test_key_rotation_racing_writers_keeps_the_chain_verifying(tmp_path):
    c, keys = new_chain(tmp_path)
    keygen(keys)

    def work(i):
        if i == 0:
            return c.rotate_key()
        return [c.write(event(n)) for n in range(ROWS)]
    race_ok(N, work)
    assert c.kid == "k0002"
    rep = verify_dir(tmp_path / "log", KeyRing(keys))
    assert rep.ok, rep
    c.close()


class ChainMachine(RuleBasedStateMachine):
    """Any order of write, key rotation and reopen leaves a chain that verifies and holds every acknowledged row."""

    def __init__(self):
        super().__init__()
        self.tmp = Path(tempfile.mkdtemp(prefix="race-chain-"))
        self.keys = self.tmp / "keys"
        keygen(self.keys)
        self.acked = 0
        self.chain = self._open()

    def _open(self):
        c = Chain("race", self.tmp / "log", KeyRing(self.keys), segment_bytes=1_500)
        c.open()
        return c

    @rule(n=st.integers(1, 6))
    def write(self, n):
        for i in range(n):
            self.chain.write(event(i))
            self.acked += 1

    @rule()
    def rotate_key(self):
        keygen(self.keys)
        self.chain.rotate_key()

    @rule()
    def reopen(self):
        self.chain.close()
        self.chain = self._open()

    @invariant()
    def verifies(self):
        rep = verify_dir(self.tmp / "log", KeyRing(self.keys))
        assert rep.ok, rep
        assert rep.rows >= self.acked

    def teardown(self):
        self.chain.close()
        shutil.rmtree(self.tmp, ignore_errors=True)


TestChainMachine = ChainMachine.TestCase
TestChainMachine.settings = settings(max_examples=25, stateful_step_count=15, deadline=None,
                                     suppress_health_check=list(HealthCheck), derandomize=True)
