# Narration kit

A small kit for demos with a spoken narrator. The spec logs when each line begins and waits the clip's length. Afterwards one script lays the clips on those times and muxes one small MP4 (at most 2 MB).

The narrator is not played in the page. The mixer's `say` also feeds the microphone, so a call would hear it.

## Steps for one demo

1. Write `docs/demo/<id>/narration.json`.
2. `scripts/demo_narration.sh <id>` makes the clips.
3. Run the spec. It writes `cues.json` and the screen video.
4. `node scripts/demo_narrated_mux.mjs $DEMO_OUT/<id> $DEMO_OUT/<id>/<label>.webm docs/demo/<id>/<id>-demo.mp4`

## narration.json

```json
[{ "id": "intro", "text": "This is the overview page.", "caption": "The overview" }]
```

- `id`: lowercase letters, digits and `-`; unique. It is the clip's file name.
- `text`: what the narrator says.
- `caption`: optional. A short burned-in caption shown while the line plays.

## Spec helper: `e2e/demo/narrate.mjs`

| Call | What it does |
|---|---|
| `loadLines(id)` | Reads and checks `docs/demo/<id>/narration.json`. |
| `narrator(kase, lines, { page })` | Returns `n`. `page` defaults to the first argument, so a page works too. Options: `dir`, `durations`, `wavDir`, `captions: false`. |
| `n.marker()` | Flashes the 600 ms black sync marker. Call it once, after the first page load. A page with the audio mixer reuses the mixer's marker. |
| `n.say(id)` | Logs the cue, shows the caption, waits the clip length plus 0.4 s. |
| `n.say(id, { wait: false })` | Returns at once with `.done()`. Use it to run an action while the voice talks. |
| `n.write()` | Writes `$DEMO_OUT/<case>/cues.json`. Call it in `finally`. |

Clip length comes from `durations.json`. Without it (an offline dry run) a line takes 65 ms per character. Do not start a cue before the last one ended: clips would overlap.

Cue log:

```json
{ "marker": 1732000000000, "cues": [{ "id": "intro", "start": 1732000002500 }] }
```

Times are epoch ms. A cue's time on the video is its start minus `marker`.

## Clips: `scripts/demo_narration.sh`

- `scripts/demo_narration.sh <id>` writes `$DEMO_OUT/<id>/narration/<line id>.wav` and `durations.json` (`{ "<line id>": seconds }`). `DEMO_OUT` defaults to `results/demo-out`.
- The narrator voice alternates between demos by the demo's leading number: 04 `af_nicole`, 05 `bf_emma`, 06 `am_eric`, 07 `af_nicole`, and so on. `NARRATOR_VOICE` overrides it. Ids without a leading number use `af_nicole`.
- `scripts/demo_narration.sh --sample` writes one clip each for `af_nicole`, `bf_emma` and `am_eric` into `$DEMO_OUT/narrator-sample/`, to choose from.
- It runs one throwaway `podman run --rm` per line, like `demo_caller_wavs.sh`. `PKI_DIR`, `TTS_URL`, `TTS_NET` and `APP_IMAGE` work the same.

## Mux: `scripts/demo_narrated_mux.mjs`

```
node scripts/demo_narrated_mux.mjs DIR video.webm out.mp4 [--call call-audio.webm] [--cues cues.json] [--wavs DIR] [--dry-run]
```

- It delays each clip to its cue (`adelay`) and sums them (`amix`) into `DIR/narration-mix.wav`.
- With `--call`, the call audio is turned down to half volume (-6 dB) under each clip. The call recording and the cue log must share the marker, which they do when the spec uses the mixer.
- It then calls `e2e/demo/mux.mjs`: sync by the black marker, `--fps 10 --crf 30 --abr 16k`, Opus. `mux.mjs` also takes these flags itself. Its defaults are unchanged.
- Hiding a secret on screen (blur) stays in the spec.
- Check the size. Over 2 MB means the demo is too long: split it.

## Dry run offline (fixture console)

```
cd synapse/console/web && VITE_FIXTURES=1 npx vite --host 127.0.0.1 --port 5174
DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test -c demo/playwright.config.mjs demo/<id>.spec.mjs
```

- `signIn()` does nothing and needs no roster.
- Call `useRole(page, role)` after the first `goto`. It picks the fixture user in the page. It does nothing on a live run.
- Fixtures answer in the browser, so a page may show other data than the live console. Whether each page renders is unverified.
- Playwright and the dev server run without a backend. Do not run live takes this way.

## Starter spec

`e2e/demo/_template.spec.mjs` shows the pattern. Copy it to `e2e/demo/<id>.spec.mjs`. The config ignores files that start with `_`. Its sample narration is `docs/demo/xx-template/narration.json`.

## Tests

`node --test e2e/tests/demo-narrate.test.mjs e2e/tests/demo-narrated-mux.test.mjs e2e/tests/demo-mux.test.mjs`
