"""bank and callers: the sample bank's customers (C1001, C1002) and test callers (C2001..C2006), inserted by call-state's own
one-shots (scripts/seed_bank.sh runs them in a throwaway container). call-state starts with an empty bank.

Plan reads call-state's staff counts route (the way stack.sh seed did) and the credential file. The route is the only live
truth of what the bank holds, and it needs no podman; the file says whether the generated credentials survived.
Credentials go to SEED_BANK_DIR/bank.env (default .secrets/seed/bank), sections `bank` and `callers`. `callers --reset` replaces C2001..C2003."""
from pathlib import Path

import httpx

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


def _count(ctx: Ctx) -> int:
    """Customers in call-state's bank, from GET /staff/bank/counts with the stack's staff token."""
    token_file = Path(ctx.env.get("SEED_STAFF_TOKEN_FILE") or ctx.root / "results" / "stack" / "staff_token")
    try:
        token = token_file.read_text().strip()
    except OSError:
        raise Refuse(f"no staff token at {token_file}: start the stack first") from None
    url = ctx.env.get("SEED_CALLSTATE_URL", "http://127.0.0.1:8800").rstrip("/") + "/staff/bank/counts"
    try:
        r = (ctx.http or httpx.Client(verify=ctx.env.get("SEED_CALLSTATE_CA") or True, timeout=5)).get(url, headers={"X-Staff-Token": token})
    except httpx.HTTPError:
        raise Refuse("call-state is not reachable: start the stack first (SEED_CALLSTATE_URL, SEED_CALLSTATE_CA for TLS)") from None
    if r.status_code != 200:
        raise Refuse(f"call-state refused the bank check (HTTP {r.status_code})")
    return r.json()["customers"]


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
