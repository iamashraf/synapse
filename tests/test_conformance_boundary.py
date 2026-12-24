"""citelab consumer-neutral conformance fixtures (citelab feat/conformance-fixtures 58adc08) through synapse's boundary: trim_passage, then the format_passages prompt block must keep every expected figure."""
import json
import re
from pathlib import Path

import pytest

from synapse.knowledge.quote import format_passages
from synapse.knowledge.trim import PASSAGE_TOKEN_CAP, trim_passage
from synapse.memory.embed import TokenCounter, model_dir

DATA = json.loads((Path(__file__).parent / "fixtures" / "conformance_evidence_figures.json").read_text(encoding="utf-8"))


def _norm(s: str) -> str:
    return " ".join(s.casefold().split())


def _contains(text: str, figure: str) -> bool:
    return re.search(r"(?<![\d,])" + re.escape(_norm(figure)) + r"(?![\d,]*\d)", _norm(text)) is not None   # 12 is not inside 120


@pytest.fixture(scope="module")
def count_tokens():
    try:
        return TokenCounter(model_dir()).count_tokens
    except FileNotFoundError:
        pytest.skip("tokenizer.json missing; run scripts/fetch_models.py")


def test_fixture_file_format_and_unique_ids():
    ids = [f["id"] for f in DATA["fixtures"]]
    assert DATA["format"] == 1 and ids and len(ids) == len(set(ids))


@pytest.mark.parametrize("fx", DATA["fixtures"], ids=lambda f: f["id"])
def test_prompt_block_keeps_every_expected_figure(fx, count_tokens):
    text = trim_passage(fx["evidence_text"], fx["question"], PASSAGE_TOKEN_CAP, count_tokens)
    block = format_passages([{"passage_id": fx.get("document_id", fx["id"]), "heading_path": fx["id"], "text": text}]).text
    missing = [e for e in fx["expect"] if not _contains(block, e)]
    assert not missing, missing
