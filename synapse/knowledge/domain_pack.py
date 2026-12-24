"""The knowledge domain pack: the tag set and the search alias file a deploy may replace, read from one JSON file.

SYNAPSE_DOMAIN_PACK names the pack; SYNAPSE_ALIASES_PATH names an alias file and wins over the pack's aliases_path. Neither set:
the built-in values, exactly as before. The knowledge service loads strictly and does not start on a named file that is missing or
invalid (load). Every other reader takes active(), which logs an ERROR and keeps the built-in values, so a call never fails on it.
"""
import functools
import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from pydantic import AfterValidator

from synapse.knowledge.passages import DOMAIN_TAGS

log = logging.getLogger("synapse.knowledge")
PACK_ENV, ALIASES_ENV = "SYNAPSE_DOMAIN_PACK", "SYNAPSE_ALIASES_PATH"
SECTIONS = ("aliases_path", "tags")
MAX_TAGS = 32
TAG = re.compile(r"[a-z][a-z0-9_]{0,31}")   # tags are written into front matter split on ", ": no space, comma, colon or newline


class DomainPackError(ValueError):
    """Names the file and the key, never a value from the file."""


@dataclass(frozen=True)
class DomainPack:
    tags: frozenset[str] = DOMAIN_TAGS
    aliases_path: Path | None = None   # None: answers.ALIASES_PATH
    source: str = ""   # the pack file; "" for the built-in values
    sha256: str = ""   # of the effective tags and alias file content, canonical; "" for the built-in values


DEFAULT = DomainPack()


def _tags(where: Path, value) -> frozenset[str]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_TAGS:
        raise DomainPackError(f"{where}: tags: must be a list of 1 to {MAX_TAGS} tags")
    for i, t in enumerate(value):
        if not isinstance(t, str) or not TAG.fullmatch(t):
            raise DomainPackError(f"{where}: tags[{i}]: must be a lowercase slug matching {TAG.pattern}")
        if t in value[:i]:
            raise DomainPackError(f"{where}: tags[{i}]: repeats an earlier tag")
    return frozenset(value)


def load(env=os.environ) -> DomainPack:
    """The configured pack, strictly: a named pack or alias file that is missing or invalid raises DomainPackError."""
    pack_env, alias_env = env.get(PACK_ENV, ""), env.get(ALIASES_ENV, "")
    if not pack_env and not alias_env:
        return DEFAULT
    tags, aliases, source = DOMAIN_TAGS, None, ""
    key = ALIASES_ENV
    if pack_env:
        where = Path(pack_env)
        try:
            data = json.loads(where.read_text(encoding="utf-8"))
        except OSError as e:
            raise DomainPackError(f"{where}: cannot be read ({type(e).__name__})") from None
        except ValueError as e:
            raise DomainPackError(f"{where}: not valid JSON (line {getattr(e, 'lineno', '?')})") from None
        if not isinstance(data, dict):
            raise DomainPackError(f"{where}: must be a JSON object")
        if "version" in data and (type(data["version"]) is not int or data["version"] != 1):   # bool is an int: refused by type
            raise DomainPackError(f"{where}: version: must be 1")
        if unknown := [k for k in data if k not in (*SECTIONS, "version")]:   # version is the file format, not a section or hashed
            raise DomainPackError(f"{where}: {unknown[0][:40]!r}: unknown section; allowed: {', '.join(SECTIONS)}")
        if "tags" in data:
            tags = _tags(where, data["tags"])
        if "aliases_path" in data:
            if not isinstance(data["aliases_path"], str) or not data["aliases_path"].strip():
                raise DomainPackError(f"{where}: aliases_path: must be a non-empty path")
            aliases, key = where.parent / data["aliases_path"], f"{where}: aliases_path"   # relative to the pack file
        source = str(where)
    if alias_env:
        aliases, key = Path(alias_env), ALIASES_ENV
    from synapse.knowledge.answers import ALIASES_PATH, read_aliases   # answers reads this module for its path
    try:
        names, products = read_aliases(aliases or ALIASES_PATH)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise DomainPackError(f"{key}: {aliases or ALIASES_PATH}: not a readable alias file ({type(e).__name__})") from None
    # what is in effect, not where it came from: an edited alias file changes the hash, a moved one does not; tags are a set
    body = {"tags": sorted(tags), "aliases": names, "products": products}
    sha = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    return DomainPack(tags, aliases, source, sha)


@functools.cache
def active() -> DomainPack:
    """The pack every reader uses, read once per process. A bad one is logged and the built-in values are kept."""
    try:
        pack = load()
    except DomainPackError as e:
        log.error("domain pack refused, the built-in tags and aliases are used: %s", e)
        return DEFAULT
    log.info("domain pack source=%s aliases=%s sha256=%s tags=%d", pack.source or "built-in", pack.aliases_path or "built-in",
             pack.sha256 or "-", len(pack.tags))
    return pack


def tags() -> frozenset[str]:
    return active().tags


def _known(t: str) -> str:
    if t not in tags():
        raise ValueError("unknown tag")
    return t


def _bounded(v: list[str]) -> list[str]:
    if len(v) > len(tags()):
        raise ValueError("too many tags")
    return v


Tag = Annotated[str, AfterValidator(_known)]   # checked against the active set when a value is validated, not at import
TagSet = Annotated[list[Tag], AfterValidator(_bounded)]   # no more tags than the active set holds
