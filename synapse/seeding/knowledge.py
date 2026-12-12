"""knowledge: the corpus folder the knowledge service mounts, filled from one source folder of Markdown files.

The corpus is never in the image. KNOWLEDGE_CORPUS_SOURCE names the source (default: the sample bank's documents),
KNOWLEDGE_CORPUS_DIR the mounted folder (default results/stack/knowledge/docs). The service indexes the folder when it
starts, so a change needs `scripts/stack.sh recreate knowledge`. Extra files in the folder go only with --force."""
import hashlib
from pathlib import Path

from .core import Construct, Ctx, Item, Refuse, StepFailed
from .files import write_atomic

SAMPLE = "knowledge/docs"
TARGET = "results/stack/knowledge/docs"


def _dirs(ctx: Ctx) -> tuple[Path, Path]:
    if src := ctx.env.get("KNOWLEDGE_CORPUS_SOURCE"):
        source = Path(src)
    elif (pack := ctx.pack_dir("sample-bank")) is not None:
        source = pack / SAMPLE
    else:
        raise Refuse("no corpus source: set KNOWLEDGE_CORPUS_SOURCE or select the sample-bank pack")
    target = Path(ctx.env.get("KNOWLEDGE_CORPUS_DIR") or ctx.root / TARGET)
    if not list(source.glob("*.md")):
        raise Refuse(f"no Markdown documents in the corpus source {source}")
    if source.resolve() == target.resolve():
        raise Refuse("the corpus source and the corpus folder are the same folder")
    return source, target


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def plan(ctx: Ctx) -> list[Item]:
    source, target = _dirs(ctx)
    items, wanted = [], {p.name: p for p in sorted(source.glob("*.md"))}
    for name, p in wanted.items():
        have = target / name
        if not have.is_file():
            items.append(Item(name, "create", data=(p, have)))
        elif _sha(have) != _sha(p):
            items.append(Item(name, "update", data=(p, have)))
        else:
            items.append(Item(name, "unchanged"))
    for have in sorted(target.glob("*.md")) if target.is_dir() else []:
        if have.name not in wanted:
            items.append(Item(have.name, "remove" if ctx.force else "extra", "not in the source", (None, have)))
    return items


def apply(ctx: Ctx, item: Item) -> None:
    src, dst = item.data
    try:
        if src is None:
            dst.unlink()
        else:
            write_atomic(dst, src.read_bytes())
    except OSError as e:
        raise StepFailed(f"{item.action} {dst.name}: {type(e).__name__}") from None


def after(ctx: Ctx) -> None:
    ctx.out("knowledge: the service indexes at start: scripts/stack.sh recreate knowledge")


CONSTRUCT = Construct("knowledge", "S", "the corpus folder, copied from the chosen source (before `up`)", plan, apply, after=after)
