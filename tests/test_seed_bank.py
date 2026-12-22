"""bank and callers: plan from the count script and the credential file; apply runs scripts/seed_bank.sh."""
import os
import subprocess
from pathlib import Path

import pytest

from synapse import seedfile
from synapse.seeding import bank
from synapse.seeding.core import DRIFT, FAILED, OK, Ctx, Refuse, run

ROOT = Path(__file__).resolve().parent.parent
REG = {"bank": bank.BANK, "callers": bank.CALLERS}


class Env:
    def __init__(self, tmp_path, monkeypatch, customers=0, count_code=0):
        self.root = tmp_path / "root"
        (self.root / "seed").mkdir(parents=True)
        os.symlink(ROOT / "seed" / "sample-bank", self.root / "seed" / "sample-bank")
        self.customers, self.count_code, self.ran, self.out = customers, count_code, [], []
        monkeypatch.setattr(bank, "run_script", self.script)
        monkeypatch.setattr(bank, "_count_script", self.count)

    def count(self, ctx):
        return subprocess.CompletedProcess(["count"], self.count_code, f"{self.customers}\n", "")

    def script(self, args, env, cwd):
        self.ran.append((args, env["SEED_BANK_DIR"]))
        return self.code

    code = 0

    def ctx(self, **kw):
        return Ctx(root=self.root, env={}, out=self.out.append, **kw)

    def go(self, name, **kw):
        flags = {k: kw.pop(k) for k in ("dry_run", "check") if k in kw}
        return run(REG[name], self.ctx(**kw), REG, **flags)

    def creds(self, section, ids):
        f = self.root / ".secrets/seed/bank/bank.env"
        f.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        seedfile.write_section(f, section, [("customer-id", i, i) for i in ids])


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def test_an_empty_bank_is_created_by_the_script_and_a_dry_run_changes_nothing(env):
    assert env.go("bank", check=True) == DRIFT and env.ran == []
    assert env.go("bank") == OK
    assert env.ran == [(["scripts/seed_bank.sh", "bank"], str(env.root / ".secrets/seed/bank"))]
    assert "bank/customers: created" in "\n".join(env.out)


def test_a_bank_with_its_credentials_is_unchanged(env):
    env.customers = 2
    env.creds("bank", ["C1001", "C1002"])
    assert env.go("bank", check=True) == OK and env.go("bank") == OK and env.ran == []


def test_a_bank_without_its_credentials_is_invalid_and_never_reseeded(env):
    env.customers = 2
    assert env.go("bank", check=True) == DRIFT
    assert env.go("bank") == FAILED and env.ran == []


def test_callers_need_the_bank_and_seed_only_what_is_missing(env):
    env.customers = 0
    with pytest.raises(Refuse, match="seed bank"):
        env.go("callers")
    env.customers = 2
    env.creds("bank", ["C1001", "C1002"])
    assert env.go("callers") == OK and env.ran[0][0] == ["scripts/seed_bank.sh", "callers"]


def test_callers_in_place_are_unchanged(env):
    env.customers = 8
    env.creds("bank", ["C1001", "C1002"])
    env.creds("callers", [f"C200{n}" for n in range(1, 7)])
    assert env.go("callers", check=True) == OK and env.ran == []


def test_reset_replaces_the_base_callers_and_says_memory_needs_clearing(env):
    env.customers = 8
    env.creds("bank", ["C1001", "C1002"])
    assert env.go("callers", reset=True) == OK
    assert env.ran[0][0] == ["scripts/seed_bank.sh", "callers", "--reset"] and any("memory service" in o for o in env.out)


def test_a_failing_script_fails_the_construct(env):
    env.code = 5
    assert env.go("bank") == FAILED and any("exited 5" in o for o in env.out)


def test_a_failing_count_is_a_missing_prerequisite(env):
    env.count_code = 1
    with pytest.raises(Refuse, match="could not count the bank"):
        env.go("bank")


@pytest.mark.parametrize("out", ["", "\n", "WARN podman machine\n", "-1\n"])
def test_a_count_that_is_not_a_number_is_a_refusal_not_a_traceback(env, monkeypatch, out):
    monkeypatch.setattr(bank, "_count_script", lambda ctx: subprocess.CompletedProcess(["count"], 0, out, ""))
    with pytest.raises(Refuse, match="could not count the bank"):
        env.go("bank", dry_run=True)
