"""Only small demo material is committed: no videos or audio under demos or e2e/demo, no big files anywhere in git."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from check_demo_assets import problems  # noqa: E402


def test_flags_oversize_and_media():
    ps = problems([("demos/x/a.png", 400_000), ("demos/x/v.webm", 10), ("e2e/demo/a.mp3", 10),
                   ("demos/x/b.png", 100), ("synapse/big.bin", 2_000_000)])
    assert len(ps) == 4


def test_flags_docs_demo_total():
    ps = problems([(f"demos/x/{i}.png", 200_000) for i in range(16)])
    assert any("total" in p for p in ps)


def test_allows_small_curated_set_and_caller_wav_fixtures():
    assert problems([("demos/x/verified.png", 90_000), ("e2e/demo/wav/caller-lost_card.wav", 38_000)]) == []
    assert problems([("demos/x/a.wav", 10)])  # wav is only allowed as an e2e fixture


def test_tracked_files_are_small():
    names = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout.decode().split("\0")
    files = [(n, (ROOT / n).stat().st_size) for n in names if n and (ROOT / n).is_file()]
    assert problems(files) == []


def test_one_small_combined_demo_video_is_allowed():
    ok = "demos/j1-lost-card-chat/j1-lost-card-chat-demo.mp4"
    assert problems([(ok, 900_000)]) == []
    assert problems([(ok, 4_100_000)])  # over 4 MB
    assert problems([(ok, 3_900_000)]) == []
    assert problems([(ok, 10), ("demos/j1-lost-card-chat/other-demo.mp4", 10)])  # two for one demo
    assert problems([("demos/j1-lost-card-chat/caller.mp4", 10), ("demos/x/a-demo.webm", 10)])  # only *-demo.mp4


def test_j7_may_reach_6_mb():
    j7 = "demos/j7-build-and-publish-a-flow/j7-build-and-publish-a-flow-demo.mp4"
    assert problems([(j7, 5_900_000)]) == []
    assert problems([(j7, 6_100_000)])
    assert problems([("demos/j1-lost-card-chat/j1-lost-card-chat-demo.mp4", 5_000_000)])  # the 6 MB cap is j4's, j5's and j7's only


def test_j5_may_reach_6_mb():
    j5 = "demos/j5-answers-from-documents/j5-answers-from-documents-demo.mp4"
    assert problems([(j5, 5_900_000)]) == []
    assert problems([(j5, 6_100_000)])


def test_j4_may_reach_6_mb():
    j4 = "demos/j4-supervisor-shift/j4-supervisor-shift-demo.mp4"
    assert problems([(j4, 5_900_000)]) == []
    assert problems([(j4, 6_100_000)])


def test_narration_json_and_readme_are_allowed_narrator_audio_is_not():
    assert problems([("demos/x/narration.json", 5_000), ("demos/x/README.md", 5_000)]) == []
    assert problems([("demos/h0-synapse-in-90-seconds/edl.json", 5_000)]) == []
    assert problems([("demos/x/narration.wav", 10)])
    assert problems([("demos/x/narration.webm", 10)])
