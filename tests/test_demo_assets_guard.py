import pytest
"""Only small demo material is committed: no videos or audio under demos or e2e/demo, no big files anywhere in git."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from check_demo_assets import DEFAULT_CAP, MP4_CAP, encode_tag, media_problems, problems  # noqa: E402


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


def test_cap_table_is_sized_for_opus_64k():
    assert MP4_CAP == {"a-person-takes-over": 2_500_000, "build-and-publish-a-flow": 5_000_000, "chat-becomes-a-call": 4_000_000,
                       "supervisor-shift": 4_000_000, "transfer-and-coach": 4_000_000, "two-people-per-tool": 2_500_000}
    assert DEFAULT_CAP == 4_000_000


def test_each_named_demo_is_held_to_its_own_cap():
    for d, cap in MP4_CAP.items():
        mp4 = f"demos/{d}/{d}-demo.mp4"
        assert problems([(mp4, cap - 100_000)]) == [], d
        assert problems([(mp4, cap + 100_000)]), d


LOCK = json.loads((ROOT / "demos" / "narration.lock.json").read_text())
MP4 = "demos/x/x-demo.mp4"


TAG = "narration-lock encode libopus 64k audio 48000 1"  # what encodeTag (e2e/demo/narration-lock.mjs) writes for the lock's encode


def test_media_check_wants_the_lock_codec_encode_tag_and_loudness():
    have = lambda tool: "/usr/bin/" + tool  # noqa: E731
    assert encode_tag(LOCK["encode"]) == TAG
    ok, notes = media_problems([MP4, "demos/x/README.md"], LOCK, probe=lambda p: ("opus", 14_000, TAG), loud=lambda p: -16.3, peak=lambda p: -2.0, have=have)
    assert (ok, notes) == ([], [])  # a quiet demo averages far under 64k: fine, the tag names the target
    ps, _ = media_problems([MP4], LOCK, probe=lambda p: ("opus", 16_000, ""), loud=lambda p: -16, peak=lambda p: -2.0, have=have)
    assert len(ps) == 1 and "encode tag" in ps[0]  # the old voip 16k encode carries no tag
    ps, _ = media_problems([MP4], LOCK, probe=lambda p: ("opus", 90_000, TAG), loud=lambda p: -16, peak=lambda p: -2.0, have=have)
    assert len(ps) == 1 and "90 kb/s" in ps[0]
    ps, _ = media_problems([MP4], LOCK, probe=lambda p: ("aac", 128_000, encode_tag(LOCK["encode_fallback_aac"])), loud=lambda p: -16, peak=lambda p: -2.0, have=have)
    assert len(ps) == 1 and "audio aac" in ps[0]  # the AAC fallback is for sharing, not for a committed demo
    ps, _ = media_problems([MP4], LOCK, probe=lambda p: ("opus", 60_000, TAG), loud=lambda p: -18.6, peak=lambda p: -2.0, have=have)
    assert len(ps) == 1 and "-18.6 LUFS" in ps[0]


def test_media_check_fails_a_true_peak_over_the_lock_plus_slack():
    have = lambda tool: "/usr/bin/" + tool  # noqa: E731
    probe = lambda p: ("opus", 60_000, TAG)  # noqa: E731
    ps, _ = media_problems([MP4], LOCK, probe=probe, loud=lambda p: -16, peak=lambda p: -1.5, have=have)
    assert ps == []  # the promise: the lock's -2 plus 0.5 dB after the encode
    ps, _ = media_problems([MP4], LOCK, probe=probe, loud=lambda p: -16, peak=lambda p: -1.1, have=have)  # the pilot take
    assert len(ps) == 1 and "true peak -1.1 dBTP" in ps[0]


def test_true_peak_reads_a_real_file(tmp_path):
    import shutil
    import check_demo_assets as c
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    f = tmp_path / "t.wav"  # lavfi's sine is 1/8 amplitude (-18 dBFS), then -6 dB
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=1:r=48000", "-af", "volume=-6dB", str(f)], check=True)
    assert -24.5 < c.true_peak(f) < -23.5


def test_encode_tag_matches_the_node_side():
    r = subprocess.run(["node", "-e", "import('./e2e/demo/narration-lock.mjs').then((m) => console.log(m.encodeTag(m.loadLock().encode)))"],
                       cwd=ROOT, capture_output=True, text=True, check=True)
    assert r.stdout.strip() == TAG


def test_media_check_skips_cleanly_without_the_tools():
    def boom(p):
        raise AssertionError("must not run")
    ps, notes = media_problems([MP4], LOCK, probe=boom, loud=boom, peak=boom, have=lambda tool: None)
    assert ps == [] and len(notes) == 2 and "skipped" in notes[0]


def test_tracked_mp4s_carry_the_lock_audio():
    names = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout.decode().split("\0")
    ps, _ = media_problems(names, LOCK)  # none tracked today: nothing to check
    assert ps == []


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
