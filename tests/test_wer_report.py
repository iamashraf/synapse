import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import wer_report as wr  # noqa: E402

REFS = {"n": {"id": "n", "kind": "yes_no", "ref_words": ["no"], "critical": [0], "trap": False}}


def hyp(clip, text):
    return {"item": "n", "clip": clip, "tier": "call-cut", "text": text, "ms": 1}


def test_a_flip_on_one_clip_is_judged_against_whisper_on_that_clip_not_its_sibling():
    cand = wr.score_all("parakeet", REFS, [hyp("n.wav", "no"), hyp("n-sil.wav", "yeah")])
    whisper = wr.score_all("whisper", REFS, [hyp("n.wav", "no"), hyp("n-sil.wav", "yeah")])
    assert dict(wr.verdict(cand + whisper))["zero flips Whisper gets right"]  # both flip on n-sil: not a flip Whisper gets right
    whisper = wr.score_all("whisper", REFS, [hyp("n.wav", "yeah"), hyp("n-sil.wav", "no")])
    assert not dict(wr.verdict(cand + whisper))["zero flips Whisper gets right"]  # Whisper reads n-sil right, candidate flips it
