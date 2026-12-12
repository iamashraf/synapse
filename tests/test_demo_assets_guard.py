import pytest
"""The repo holds only the demo player and the approved demo videos: no production material, no other media, no big files anywhere in git."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from check_demo_assets import DEFAULT_CAP, LOCK, MP4_CAP, encode_tag, media_problems, problems  # noqa: E402


def test_flags_oversize_and_media_in_the_player():
    ps = problems([("demos/player/a.png", 400_000), ("demos/player/v.webm", 10), ("demos/player/b.png", 100), ("synapse/big.bin", 2_000_000)])
    assert len(ps) == 3


def test_flags_player_total():
    ps = problems([(f"demos/player/{i}.png", 200_000) for i in range(16)])
    assert any("total" in p for p in ps)


def test_production_material_is_not_committed():
    for path in ("demos/x/README.md", "demos/x/GUIDE.md", "demos/x/narration.json", "demos/demo.md", "demos/narration.lock.json",
                 "demos/x/x-demo.mp4", "demos/Bad_Name.mp4", "e2e/demo/lib.mjs", "e2e/demo/wav/caller-balance.wav"):
        assert problems([(path, 10)]), path
    assert problems([("demos/index.html", 500), ("demos/player/src/App.tsx", 2_000), ("e2e/tests/demo-1.spec.mjs", 2_000)]) == []


def test_tracked_files_are_small():
    names = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout.decode().split("\0")
    files = [(n, (ROOT / n).stat().st_size) for n in names if n and (ROOT / n).is_file()]
    assert problems(files) == []


def test_a_demo_video_is_capped():
    ok = "demos/build-a-tool.mp4"
    assert problems([(ok, 900_000), ("demos/voice-verification.mp4", 3_900_000)]) == []
    assert problems([(ok, 4_100_000)])


def test_mp4_cap_override_only_for_named_files(monkeypatch):
    import check_demo_assets
    monkeypatch.setitem(check_demo_assets.MP4_CAP, "big.mp4", 6_000_000)
    assert problems([("demos/big.mp4", 5_900_000)]) == []
    assert problems([("demos/big.mp4", 6_100_000)])
    assert problems([("demos/x.mp4", 5_000_000)])


def test_cap_table_is_sized_for_opus_64k():
    assert MP4_CAP == {}
    assert DEFAULT_CAP == 4_000_000


MP4 = "demos/x.mp4"
TAG = "narration-lock encode libopus 64k audio 48000 1"
AAC = {"codec": "aac", "bitrate": "128k", "rate": 48000, "channels": 1}


def test_media_check_wants_the_lock_codec_encode_tag_and_loudness():
    have = lambda tool: "/usr/bin/" + tool  # noqa: E731
    assert encode_tag(LOCK["encode"]) == TAG
    ok, notes = media_problems([MP4, "demos/index.html"], LOCK, probe=lambda p: ("opus", 14_000, TAG), loud=lambda p: -16.3, peak=lambda p: -2.0, have=have)
    assert (ok, notes) == ([], [])
    ps, _ = media_problems([MP4], LOCK, probe=lambda p: ("opus", 16_000, ""), loud=lambda p: -16, peak=lambda p: -2.0, have=have)
    assert len(ps) == 1 and "encode tag" in ps[0]
    ps, _ = media_problems([MP4], LOCK, probe=lambda p: ("opus", 90_000, TAG), loud=lambda p: -16, peak=lambda p: -2.0, have=have)
    assert len(ps) == 1 and "90 kb/s" in ps[0]
    ps, _ = media_problems([MP4], LOCK, probe=lambda p: ("aac", 128_000, encode_tag(AAC)), loud=lambda p: -16, peak=lambda p: -2.0, have=have)
    assert len(ps) == 1 and "audio aac" in ps[0]
    ps, _ = media_problems([MP4], LOCK, probe=lambda p: ("opus", 60_000, TAG), loud=lambda p: -18.6, peak=lambda p: -2.0, have=have)
    assert len(ps) == 1 and "-18.6 LUFS" in ps[0]


def test_media_check_fails_a_true_peak_over_the_lock_plus_slack():
    have = lambda tool: "/usr/bin/" + tool  # noqa: E731
    probe = lambda p: ("opus", 60_000, TAG)  # noqa: E731
    ps, _ = media_problems([MP4], LOCK, probe=probe, loud=lambda p: -16, peak=lambda p: -1.5, have=have)
    assert ps == []
    ps, _ = media_problems([MP4], LOCK, probe=probe, loud=lambda p: -16, peak=lambda p: -1.1, have=have)
    assert len(ps) == 1 and "true peak -1.1 dBTP" in ps[0]


def test_true_peak_reads_a_real_file(tmp_path):
    import shutil
    import check_demo_assets as c
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    f = tmp_path / "t.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=1:r=48000", "-af", "volume=-6dB", str(f)], check=True)
    assert -24.5 < c.true_peak(f) < -23.5


def test_media_check_skips_cleanly_without_the_tools():
    def boom(p):
        raise AssertionError("must not run")
    ps, notes = media_problems([MP4], LOCK, probe=boom, loud=boom, peak=boom, have=lambda tool: None)
    assert ps == [] and len(notes) == 2 and "skipped" in notes[0]


def test_tracked_mp4s_carry_the_lock_audio():
    names = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout.decode().split("\0")
    ps, _ = media_problems(names)
    assert ps == []


def test_committed_demo_player_is_up_to_date():
    from check_demo_assets import player_stale
    assert player_stale() == []


def test_demo_player_goes_stale_when_a_video_changes(tmp_path):
    import shutil
    from check_demo_assets import player_stale
    demos = tmp_path / "demos"
    (demos / "player").mkdir(parents=True)
    for part in ("src", "scripts", "assets"):
        shutil.copytree(ROOT / "demos/player" / part, demos / "player" / part)
    for name in ("vite.config.ts", "package-lock.json"):
        shutil.copy(ROOT / "demos/player" / name, demos / "player" / name)
    (demos / "build-a-tool.mp4").write_bytes(b"not really a video")
    subprocess.run(["node", str(ROOT / "demos/player/scripts/build-manifest.ts"), str(demos)], capture_output=True, check=True)
    assert player_stale(tmp_path) == []
    (demos / "build-a-tool.mp4").write_bytes(b"changed")
    assert any("video changed" in p for p in player_stale(tmp_path))
