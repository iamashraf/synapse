"""Shared by the scripts/seed tests: a scratch repo root, an environment, and main() with its output collected."""
import os
from pathlib import Path

import pytest

from synapse.seeding.__main__ import main

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "seed" / "sample-bank" / "connectors.template.json"
URL = "https://console.localhost:8900"


class Seed:
    """A scratch repo root, an environment, and main() with its output collected."""

    def __init__(self, tmp_path, **env):
        self.root = tmp_path / "root"
        (self.root / "seed").mkdir(parents=True)
        for pack in ("platform", "sample-bank"):
            os.symlink(ROOT / "seed" / pack, self.root / "seed" / pack)
        self.env = {"SEED_WAIT_SECS": "0", **{k: str(v) for k, v in env.items()}}
        self.out, self.http = [], None

    def __call__(self, *argv, **kw):
        self.out.clear()
        return main(list(argv), env=self.env, root=self.root, http=self.http, out=self.out.append, **kw)

    @property
    def text(self):
        return "\n".join(self.out)


@pytest.fixture
def seed(tmp_path):
    return Seed(tmp_path, SEED_CONNECTORS_FILE=tmp_path / "conn" / "connectors.json", KNOWLEDGE_CORPUS_DIR=tmp_path / "corpus")
