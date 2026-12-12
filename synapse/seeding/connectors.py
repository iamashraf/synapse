"""connectors: the owner's list of outside systems a tool may call. Owner config, so the script only copies the template when the file is absent."""
from pathlib import Path

from .core import Construct, Ctx, Item, Refuse, StepFailed
from .files import write_atomic

TEMPLATE = "connectors.template.json"
TARGET = "results/stack/connectors/connectors.json"


def _target(ctx: Ctx) -> Path:
    return Path(ctx.env.get("SEED_CONNECTORS_FILE") or ctx.root / TARGET)


def _template(ctx: Ctx) -> Path:
    pack = ctx.pack_dir("sample-bank")
    if pack is None or not (pack / TEMPLATE).is_file():
        raise Refuse("no connector template: select the sample-bank pack, or write the connectors file by hand")
    return pack / TEMPLATE


def plan(ctx: Ctx) -> list[Item]:
    from synapse.console.tools_api import load_connectors
    target = _target(ctx)
    if not target.exists():
        return [Item("connectors.json", "create", "from the template", _template(ctx))]
    try:
        n = len(load_connectors(target))
    except Exception as e:  # noqa: BLE001  the loader refuses with ValueError, KeyError or a JSON error: all mean "not usable"
        return [Item("connectors.json", "invalid", f"{type(e).__name__}: fix the file or remove it")]
    return [Item("connectors.json", "unchanged", f"{n} connectors")]


def apply(ctx: Ctx, item: Item) -> None:
    try:
        write_atomic(_target(ctx), item.data.read_bytes())
    except OSError as e:
        raise StepFailed(f"write the connectors file: {type(e).__name__}") from None


def after(ctx: Ctx) -> None:
    ctx.out("connectors: the console and agent read the file at start: scripts/stack.sh recreate console agent")


CONSTRUCT = Construct("connectors", "C", "the owner's connector list (copied from the template only when absent)", plan, apply, after=after)
