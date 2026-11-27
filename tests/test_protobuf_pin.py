"""The protobuf 6.33.6 pin (ADR 0101): every generated *_pb2 module installed in the app environment imports on it.
Gencode newer than the runtime fails at import, so this sweep is the first check after any livekit, OTel or googleapis bump."""
import importlib
import sysconfig
from pathlib import Path

import google.protobuf


def _pb2_modules() -> list[str]:
    root = Path(sysconfig.get_paths()["purelib"])
    return sorted(".".join(p.relative_to(root).with_suffix("").parts) for p in root.rglob("*_pb2.py"))


def test_runtime_is_the_pinned_line():
    assert google.protobuf.__version__ == "6.33.6"


def test_every_installed_pb2_module_imports():
    mods = _pb2_modules()
    for family in ("livekit", "opentelemetry", "google"):
        assert any(m.startswith(family + ".") for m in mods), family  # the sweep reaches each stack that ships gencode
    failed = {}
    for m in mods:
        try:
            importlib.import_module(m)
        except Exception as e:  # noqa: BLE001: collect every failure, not the first
            failed[m] = f"{type(e).__name__}: {e}"[:200]
    assert not failed, failed
