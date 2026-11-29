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
    ok = "demos/x/x-demo.mp4"
    assert problems([(ok, 900_000)]) == []
    assert problems([(ok, 4_100_000)])  # over 4 MB
    assert problems([(ok, 3_900_000)]) == []
    assert problems([(ok, 10), ("demos/x/other-demo.mp4", 10)])  # two for one demo
    assert problems([("demos/x/caller.mp4", 10), ("demos/x/a-demo.webm", 10)])  # only *-demo.mp4


def test_mp4_cap_override_only_for_named_folders(monkeypatch):
    import check_demo_assets
    monkeypatch.setitem(check_demo_assets.MP4_CAP, "big", 6_000_000)
    assert problems([("demos/big/big-demo.mp4", 5_900_000)]) == []
    assert problems([("demos/big/big-demo.mp4", 6_100_000)])
    assert problems([("demos/x/x-demo.mp4", 5_000_000)])  # the default stays 4 MB


def test_build_and_publish_a_flow_capped_at_4_mb():
    mp4 = "demos/build-and-publish-a-flow/build-and-publish-a-flow-demo.mp4"
    assert problems([(mp4, 3_900_000)]) == []
    assert problems([(mp4, 4_100_000)])


def test_two_people_per_tool_capped_at_2_mb():
    mp4 = "demos/two-people-per-tool/two-people-per-tool-demo.mp4"
    assert problems([(mp4, 1_900_000)]) == []
    assert problems([(mp4, 2_100_000)])


def test_supervisor_shift_capped_at_3_mb():
    mp4 = "demos/supervisor-shift/supervisor-shift-demo.mp4"
    assert problems([(mp4, 2_900_000)]) == []
    assert problems([(mp4, 3_100_000)])


def test_a_person_takes_over_capped_at_2_mb():
    mp4 = "demos/a-person-takes-over/a-person-takes-over-demo.mp4"
    assert problems([(mp4, 1_900_000)]) == []
    assert problems([(mp4, 2_100_000)])


def test_chat_becomes_a_call_capped_at_3_mb():
    mp4 = "demos/chat-becomes-a-call/chat-becomes-a-call-demo.mp4"
    assert problems([(mp4, 2_900_000)]) == []
    assert problems([(mp4, 3_100_000)])


def test_transfer_and_coach_capped_at_3_mb():
    mp4 = "demos/transfer-and-coach/transfer-and-coach-demo.mp4"
    assert problems([(mp4, 2_900_000)]) == []
    assert problems([(mp4, 3_100_000)])


def test_narration_json_readme_and_guide_are_allowed_narrator_audio_is_not():
    assert problems([("demos/x/narration.json", 5_000), ("demos/x/README.md", 5_000), ("demos/x/GUIDE.md", 5_000)]) == []
    assert problems([("demos/x/narration.wav", 10)])
    assert problems([("demos/x/narration.webm", 10)])


def test_committed_demo_player_is_up_to_date():
    from check_demo_assets import player_stale
    assert player_stale() == []


def test_demo_player_goes_stale_when_a_guide_changes(tmp_path):
    import shutil
    from check_demo_assets import player_stale
    demos = tmp_path / "demos"
    shutil.copytree(ROOT / "demos", demos, ignore=shutil.ignore_patterns("node_modules", "dist", "*.mp4"))
    for mp4 in (ROOT / "demos").glob("*/*-demo.mp4"):  # same names and bytes, without a big copy each run
        (demos / mp4.parent.name / mp4.name).symlink_to(mp4)
    assert player_stale(tmp_path) == []
    (demos / "transfer-and-coach" / "GUIDE.md").write_text("changed\n")
    assert any("stale" in p for p in player_stale(tmp_path))
