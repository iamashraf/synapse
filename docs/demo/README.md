# Synapse demos

These demos are the source of truth for open-source users. Each one shows a real Synapse flow on a live local stack, from the caller's first message to the audit row and the Langfuse trace. Each demo folder has a use-case definition first, then a recording once the owner has validated it.

## Rules

- Each demo's Playwright spec reproduces it. If the spec and the README disagree, fix the README.
- Each demo commits one combined video, `docs/demo/<id>/<name>-demo.mp4` (caller, then supervisor), at most 2 MB. The README embeds a link to it.
- Demos use fictional personas. No demo contains credentials, one-time codes, tokens or real caller data.
- Where a fact was not checked on a live stack, the README says "unverified".

## What gets committed

- Raw recordings and audio stay out of git. Runs record them locally under `results/demo-out` or `$DEMO_OUT`, and `.gitignore` blocks them.
- The one exception is the combined `docs/demo/<id>/*-demo.mp4`: at most one per demo, at most 2 MB. Make it with `scripts/demo_join.sh caller.webm supervisor.webm docs/demo/<id>/<name>-demo.mp4`.
- Commit only each demo's README plus up to 6 small screenshots (under 300 KB each) that show the steps, for example verified, frozen, replacement, wall and audit.
- Copy shots with `python3 scripts/demo_publish_shots.py demo-01 verified.png frozen.png`. It shrinks them and refuses videos.
- Make the MP4 with `scripts/demo_encode.sh results/demo-out/demo-01/caller.webm`. It writes H.264 (crf 30, at most 1280 wide, 15 fps, faststart) next to the input, with no audio unless you pass an audio file as the third argument. Expect 1 to 3 MB per 2.5 minute demo (estimate, check the first one).
- The spec already blurs the one-time code on screen, so the encoder does not mask it. Look at the MP4 before you upload it.
- `tests/test_demo_assets_guard.py` fails on any tracked file over 300 KB here, over 3 MB total, or any video, audio or archive other than the one small combined demo MP4. Run it by hand with `python3 scripts/check_demo_assets.py`.

## Planned demos

| # | Demo | Status |
|---|---|---|
| 1 | [Lost card in chat](01-lost-card-chat/README.md): verify, freeze, order a replacement | spec written, awaiting first run |
| 2 | [Lost card by voice](02-call/README.md): chat to Call us, keypad verify, freeze, replacement, recorded audio | spec and tooling written, awaiting dry run |
| 3 | [Talk to a person](03-talk-to-person/README.md): the assistant hands a voice call to staff on the agent desk | spec written, awaiting dry run |

Before each take, reseed the demo callers: [reseed-demo-callers.md](reseed-demo-callers.md).

Audio capture notes for voice demos are in [capture-notes.md](capture-notes.md).

## Voice demos: audio and mux

- `e2e/demo/audio-mixer.mjs` records the caller and the agent in one Opus file per browser context, with a black-frame sync marker. It replaces the older `agent-audio.webm` recorder for voice demos.
- `scripts/demo_mux.sh video.webm call-audio.webm out.mp4 [--meta call-audio.json --mute-tag id] [--mute A-B]` muxes them, aligns by the marker, and can mute ranges. `--dry-run` prints the ffmpeg command. Tests: `node --test e2e/tests/demo-mux.test.mjs`.
- `scripts/demo_caller_wavs.sh OUT_DIR` makes the caller's WAVs without `podman exec`.
- `scripts/demo_narration.sh <id>` and `scripts/demo_narrated_mux.mjs` add a spoken narrator: [narration-kit.md](narration-kit.md). A demo may also commit `narration.json` next to its README.
