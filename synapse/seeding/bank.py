"""bank and callers: the sample bank's customers (C1001, C1002) and test callers (C2001..C2006), inserted by call-state's own
one-shots (scripts/seed_bank.sh runs them in a throwaway container). call-state starts with an empty bank.

Plan counts the customers through scripts/seed_bank.sh count (the writer's own throwaway container, so it works under mTLS) and reads
the credential file: the count is the live truth of what the bank holds; the file says whether the generated credentials survived.
Credentials go to SEED_BANK_DIR/bank.env (default .secrets/seed/bank), sections `bank` and `callers`. `callers --reset` replaces C2001..C2003."""
import subprocess
from pathlib import Path

from synapse import seedfile
from synapse.callstate import bankdata

from .core import Construct, Ctx, Item, Refuse, StepFailed
from .media import run_script


def _rows(ctx: Ctx, name: str, key: str) -> list[dict]:
    pack = ctx.pack_dir("sample-bank")
    if pack is None:
        raise Refuse("the sample bank is data of the sample-bank pack: select it")
    return bankdata.load(pack / name, key)


def _file(ctx: Ctx) -> Path:
    return Path(ctx.env.get("SEED_BANK_DIR") or ctx.root / ".secrets" / "seed" / "bank") / "bank.env"


def _count_script(ctx: Ctx) -> subprocess.CompletedProcess:
    return subprocess.run(["scripts/seed_bank.sh", "count"], cwd=ctx.root, env=dict(ctx.env), capture_output=True, text=True, timeout=120, check=False)


def _count(ctx: Ctx) -> int:
    """Customers in call-state's bank, counted by the same throwaway container the writer uses: under mTLS the host holds no staff identity."""
    r = _count_script(ctx)
    if r.returncode:
        raise Refuse(f"could not count the bank (scripts/seed_bank.sh count exited {r.returncode}): start the stack first")
    last = (r.stdout.strip().splitlines() or [""])[-1]
    if not last.isdigit():   # anything else on stdout is a broken count, not a number of customers
        raise Refuse("could not count the bank (scripts/seed_bank.sh count printed no number): check the stack")
    return int(last)


def _in_file(ctx: Ctx, section: str, ids: set[str]) -> bool:
    """Whether the credential file lists every id. An unreadable or unsafe file counts as missing credentials."""
    try:
        got = {e[2] for e in seedfile.read_section(_file(ctx), section) if e[0] == "customer-id"} if _file(ctx).exists() else set()
    except seedfile.SeedFileError:
        return False
    return ids <= got


def _run(ctx: Ctx, mode: str, *flags: str) -> None:
    code = run_script(["scripts/seed_bank.sh", mode, *flags], {**ctx.env, "SEED_BANK_DIR": str(_file(ctx).parent)}, ctx.root)
    if code:
        raise StepFailed(f"scripts/seed_bank.sh {mode} exited {code} (is the stack up with SYNAPSE_DEMO_SEED=1?)")


def bank_plan(ctx: Ctx) -> list[Item]:
    ids = {r["id"] for r in _rows(ctx, "customers.json", "customers")}
    have = _count(ctx)
    if have < len(ids):
        return [Item("customers", "create", f"{have} of {len(ids)} customers present")]
    if not _in_file(ctx, "bank", ids):
        return [Item("customers", "invalid", "present, but the credential file does not list them: wipe the bank, then seed again")]
    return [Item("customers", "unchanged", f"{have} customers")]


def bank_apply(ctx: Ctx, item: Item) -> None:
    _run(ctx, "bank")


def callers_plan(ctx: Ctx) -> list[Item]:
    rows = _rows(ctx, "callers.json", "callers")
    ids = {r["id"] for r in rows}
    base = {r["id"] for r in rows if r.get("base")}
    if ctx.reset:
        return [Item("base", "update", "replace " + ", ".join(sorted(base)), "reset")]
    # shortcut: every other customer (added C3xxx ones too) counts as a caller; the credential file check below is the exact one
    have = _count(ctx) - len(_rows(ctx, "customers.json", "customers"))
    if have < len(ids):
        return [Item("callers", "create", f"{max(have, 0)} of {len(ids)} callers present")]
    if not _in_file(ctx, "callers", ids):
        return [Item("callers", "invalid", "present, but the credential file does not list them: scripts/seed callers --reset")]
    return [Item("callers", "unchanged", f"{len(ids)} callers")]


def callers_apply(ctx: Ctx, item: Item) -> None:
    _run(ctx, "callers", *(["--reset"] if item.data == "reset" else []))
    if item.data == "reset":
        ctx.out("callers: the memory service still holds the old call summaries of the reset callers; clear them before the next call")


BANK = Construct("bank", "S", "the sample bank's customers C1001, C1002 (call-state starts empty)", bank_plan, bank_apply)
CALLERS = Construct("callers", "S", "the test callers C2001..C2006; --reset replaces C2001..C2003", callers_plan, callers_apply, requires=("bank",))
