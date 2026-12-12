"""Strict loader for a flow document. A flow is untrusted input: size and depth are bounded before the model sees it,
and YAML's expanding or code-bearing constructs (anchors, aliases, tags, merges, duplicate keys) are refused.

Every refusal is a FlowFormatError that starts with the rule's name. Messages never echo a long value."""
import hashlib
import json
import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import ValidationError

from synapse.flow.model import MAX_BYTES, MAX_DEPTH, FlowDoc
from synapse.versioned import no_duplicate_keys

_ALLOWED_TAGS = frozenset(f"tag:yaml.org,2002:{t}" for t in ("str", "int", "map", "seq", "null"))
_LONG = re.compile(r"\S{25,}")


class FlowFormatError(ValueError):
    """The document is not a valid flow. The message names the rule that refused it."""


def _clip(text: str) -> str:
    return _LONG.sub(lambda m: m.group()[:20] + "...", text)


def _refuse(rule: str, detail: str = "") -> FlowFormatError:
    return FlowFormatError(_clip(f"{rule}: {detail}" if detail else rule))


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader that refuses anchors, aliases, explicit tags outside plain data, duplicate and non-string keys,
    and nesting past MAX_DEPTH. `yes`, `no`, `on` and `off` stay strings; only `true` and `false` are booleans."""

    _depth = 0

    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise _refuse("alias_refused", "aliases are not allowed")
        event = self.peek_event()
        if event.anchor is not None:
            raise _refuse("anchor_refused", "anchors are not allowed")
        tag = getattr(event, "tag", None)
        if tag is not None and tag not in _ALLOWED_TAGS:
            raise _refuse("tag_refused", f"tag {tag}")
        container = isinstance(event, (yaml.MappingStartEvent, yaml.SequenceStartEvent))
        if container:
            self._depth += 1
            if self._depth > MAX_DEPTH:
                raise _refuse("depth_exceeded", f"nesting deeper than {MAX_DEPTH}")
        try:
            return super().compose_node(parent, index)
        finally:
            if container:
                self._depth -= 1

    def construct_mapping(self, node, deep=False):
        out = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=True)
            if not isinstance(key, str):
                raise _refuse("non_string_key", f"key of type {type(key).__name__}")
            if key in out:
                raise _refuse("duplicate_key", f"key {key}")
            out[key] = self.construct_object(value_node, deep=True)
        return out


def _bool_or_text(loader: _StrictLoader, node: yaml.Node):
    text = loader.construct_scalar(node)
    return {"true": True, "false": False}.get(text, text)


_PLAIN_INT = re.compile(r"[-+]?(0|[1-9][0-9]*)")


def _int_or_text(loader: _StrictLoader, node: yaml.Node):
    """Only plain decimal digits are an int: YAML 1.1's octal, hex, binary, `1_000` and `1:30` (sexagesimal) stay text."""
    text = loader.construct_scalar(node)
    return int(text) if _PLAIN_INT.fullmatch(text) else text


def _refuse_other(loader: _StrictLoader, node: yaml.Node):
    raise _refuse("tag_refused", f"cannot build {node.tag}")


_StrictLoader.add_constructor("tag:yaml.org,2002:bool", _bool_or_text)
_StrictLoader.add_constructor("tag:yaml.org,2002:int", _int_or_text)
_StrictLoader.add_constructor("tag:yaml.org,2002:timestamp", _StrictLoader.construct_yaml_str)
_StrictLoader.add_constructor(None, _refuse_other)


def _parse(text: str, fmt: str) -> object:
    if fmt == "yaml":
        try:
            return yaml.load(text, Loader=_StrictLoader)  # noqa: S506 - the loader is a restricted SafeLoader
        except FlowFormatError:
            raise
        except yaml.YAMLError as e:
            mark = getattr(e, "problem_mark", None)
            where = f" at line {mark.line + 1}" if mark else ""
            raise _refuse("yaml_syntax", f"{getattr(e, 'problem', None) or 'invalid YAML'}{where}") from None
        except RecursionError:
            raise _refuse("depth_exceeded", f"nesting deeper than {MAX_DEPTH}") from None
    if fmt == "json":
        def no_constant(name: str):
            raise _refuse("json_constant", name)
        try:
            return json.loads(text, object_pairs_hook=no_duplicate_keys, parse_constant=no_constant)
        except FlowFormatError:
            raise
        except RecursionError:
            raise _refuse("depth_exceeded", f"nesting deeper than {MAX_DEPTH}") from None
        except ValueError as e:
            rule = "duplicate_key" if str(e).startswith("duplicate key") else "json_syntax"
            raise _refuse(rule, str(e)) from None
    raise _refuse("format_unknown", f"fmt must be yaml or json, not {fmt}")


def _depth(data: object) -> int:
    deepest, stack = 0, [(data, 1)]
    while stack:
        item, d = stack.pop()
        if isinstance(item, dict):
            deepest = max(deepest, d)
            stack.extend((v, d + 1) for v in item.values())
        elif isinstance(item, list):
            deepest = max(deepest, d)
            stack.extend((v, d + 1) for v in item)
    return deepest


def load_text(text: str, *, fmt: Literal["yaml", "json"]) -> FlowDoc:
    if len(text.encode("utf-8", errors="surrogatepass")) > MAX_BYTES:
        raise _refuse("file_too_large", f"more than {MAX_BYTES} bytes")
    data = _parse(text, fmt)
    if _depth(data) > MAX_DEPTH:
        raise _refuse("depth_exceeded", f"nesting deeper than {MAX_DEPTH}")
    if not isinstance(data, dict):
        raise _refuse("not_a_mapping", "the document must be a mapping")
    try:
        return FlowDoc.model_validate(data)
    except ValidationError as e:
        problems = "; ".join(f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors()[:5])
        raise _refuse("schema", f"{problems} ({e.error_count()} problem(s))") from None


def load_file(path: Path) -> tuple[FlowDoc, bytes]:
    """The parsed document and the exact bytes read, so a caller that hashes the file and uses the document
    takes both from one read."""
    try:
        with path.open("rb") as f:
            data = f.read(MAX_BYTES + 1)
    except OSError as e:
        raise _refuse("unreadable", e.strerror or "cannot read") from None
    if len(data) > MAX_BYTES:
        raise _refuse("file_too_large", f"more than {MAX_BYTES} bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise _refuse("not_utf8", "the file is not UTF-8") from None
    fmt = {".yaml": "yaml", ".yml": "yaml", ".json": "json"}.get(path.suffix)
    if fmt is None:
        raise _refuse("format_unknown", f"suffix {path.suffix[:10]}")
    return load_text(text, fmt=fmt), data


def canonical(doc: FlowDoc) -> bytes:
    """The one form that is hashed. Every default is materialised, so a default changed later needs a `schema` bump."""
    return json.dumps(doc.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def sha256(doc: FlowDoc) -> str:
    return hashlib.sha256(canonical(doc)).hexdigest()
