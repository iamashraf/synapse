# Narration kit

A small kit for demos with a spoken narrator. The spec logs when each line begins and waits the clip's length. Afterwards one script lays the clips on those times and muxes one small MP4 (each demo's size cap is in `scripts/check_demo_assets.py`).

The narrator is not played in the page. The mixer's `say` also feeds the microphone, so a call would hear it.

## Steps for one demo

1. Write `demos/<id>/narration.json`.
2. `scripts/demo_narration.sh <id>` makes the clips.
3. Run the spec. It writes `cues.json` and the screen video.
4. `node scripts/demo_narrated_mux.mjs $DEMO_OUT/<id> $DEMO_OUT/<id>/<label>.webm $DEMO_OUT/<id>/<id>-demo.mp4`
5. `node demos/player/review/stage.ts <id> $DEMO_OUT/<id>/<id>-demo.mp4` stages it as `results/review/<id>/take-<n>.mp4`.

A recorder stages takes under `results/review/` for the owner's approval. It never muxes straight into `demos/<id>/` and never commits an MP4: the owner approves it in the review page, and `scripts/demos_commit.sh` then copies and commits it (see `demos/player/README.md`).

## Video size and browser frame

Every `kase.open()` video is 1920x1080 and shows a browser frame: a tab strip and an address bar with the real current URL (route changes included). A spec does nothing for this.

- Playwright films only the page, so the page is recorded at 1920x984 (the viewport) and teardown draws the 96 px frame on top (`e2e/demo/frame.mjs`). The URL log comes from main-frame navigations.
- Lay out for 1920x984, not 1080. The sync marker is detected below the bar.
- The frame is a drawn bar, not the OS window: it has no real tabs or bookmarks.
- Check: `node --test e2e/tests/demo-frame.test.mjs` films the live console login page and asserts the size and the bar.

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
| `loadLines(id)` | Reads and checks `demos/<id>/narration.json`. |
| `narrator(kase, lines, { page })` | Returns `n`. `page` defaults to the first argument, so a page works too. Options: `dir`, `durations`, `wavDir` (default `<case dir>/narration`), `captions: false`. |
| `n.marker()` | Flashes the 600 ms black sync marker. Call it once, after the first page load. A page with the audio mixer reuses the mixer's marker, so call it after the mixer's recorder started. Either way it returns 0.7 s after the marker began (1.3 s for a seat after the first, past the cross-fade into it), so a first line said right after it is never trimmed. |
| `n.say(id)` | Waits for the previous line to finish, logs the cue, shows the caption (a line without one clears the previous caption), waits the clip length plus 0.4 s. |
| `n.say(id, { wait: false })` | Returns at once with `.done()`. Use it to run an action while the voice talks. Await its `.done()` before the next `say`. |
| `n.whileWaiting(id, ready)` | For a "still writing" line. Says it only if the `ready` promise (the reply is on screen) is not resolved after 800 ms, then waits for `ready` and the clip. |
| `n.write()` | Writes `$DEMO_OUT/<case>/cues.json`. Call it in `finally`. |

### Pacing: one narration line per on-screen action

| Call | What it does |
|---|---|
| `n.show(id, target, action, { hold = 1200, glide = 700, gap = 700, actAt = 0, pad })` | Starts the line, scrolls to `target` (a locator), fades in a spotlight and glides an arrow cursor to it, waits until `actAt` ms after the line began (`pad`: px of cut-out around the target, default 8, or 16 for a small one; a small `pad` keeps the box off neighbouring rows) (so the name is spoken before the click), shows a click ripple and runs `action` (async, may be `null`), holds the result for `hold` ms, waits for the line to end, fades the spotlight out (0.4 s), waits `gap` ms (the narrator option `gap` sets the default). |
| `n.point(id, target)` | Same with no action: the line only names something, which is highlighted while it is spoken. |

The spotlight dims the rest of the page (black at 45%) around a rounded cut-out with 8 px padding and a 2 px ring in the console's accent colour (`--accent`, else blue; never orange). The arrow cursor lands on the cut-out's bottom-right corner, so it never covers the text. Targets under 160 px wide or 40 px high get 16 px padding (no zoom).

Before it draws, `pointAt` centres a target that sits within 60 px of the top or 120 px of the bottom of the page (a sticky save bar or the caption would cover it). After the glide it compares the target's box with the cut-out and redraws if they differ by more than 2 px. Each beat's cue in `cues.json` gets `align: { target, cut, off, pad, redraws }`: check `off <= 2` and that `target` lies inside the page (a target taller than the page, such as a whole form group, cannot be lit: point at a field in it).

The spotlight slides and fades over 0.4 s, and the helper waits for that before the action. It is injected with `element.style` and SVG attributes (no stylesheet, so a strict CSP is fine), has `pointer-events: none` and the top z-index (the caption stays above it). It fades out after each beat; `clearPointer(page, { remove: true })` removes it. At the muxer's 10 fps with mpdecimate the glide and fade keep every frame (about 50 KB per 10 s), so no encoder change is needed.

Rules:

- One narration line per on-screen action. Never act before the sentence that introduces it.
- Every visible change of the customer chat needs a line while it is new. Log and check it with beats (below).
- Never say a waiting line with a bare `n.say`: a fast reply is already on screen when it plays. Use `n.whileWaiting`.
- After `n.say(id, { wait: false })`, await `.done()` before the next `say`, so the spec's pacing matches the clip and the mux never has to hold the picture for an overrun.
- The first line of each seat starts at least 0.7 s after its marker (and, for a seat after the first, at least the cross-fade plus 0.1 s into its part). The mux fails otherwise.
- A line is at most about 8 s (about 20 words). Split longer ones.
- The thing named is highlighted when the words name it.
- At least 1 s of quiet between lines. Default: the 0.4 s tail plus the 0.7 s gap. A demo that sets `tailMs: 1100, gap: 0` gets about 1.5 s after a beat and 1.1 s after a bare line, also in the cold open.
- The caption covers no lit target: when the caption band would overlap the spotlight, it moves to the other edge for that beat.
- `demoTag(page)` (`ui.mjs`) puts a small "Demo data" tag in the bottom-left corner for the whole video; call it once per page.
- Captions keep working: `show` and `point` call `say`.

Beats check (customer chat):

1. Add `BEATS_INIT` from `e2e/demo/beats.mjs` to the customer page's init script. The page then logs each reply, own message, form, status, phone and checklist, and anything clipped.
2. Give each line that speaks of a change `"shows": ["<kind>:<regex>"]` in `narration.json`.
3. Before the chat page is left, put `window.__beats` and `window.__clips` in `log.beats.customer` and `log.clips.customer`.
4. `scripts/check_demo_gaps.mjs <case dir>` then fails on an unnarrated change, a line more than 4.5 s late (8 s for the customer's own actions) or anything clipped.

For a chat-only demo, `callerView(page)` (`ui.mjs`) records the chat as one large column that fits the frame. It hides the call panel.

Clip length comes from `<case dir>/narration/durations.json`. If it is missing, or was made under another `demos/narration.lock.json`, a live run throws. Only an offline fixture run (`DEMO_FIXTURES=1`) falls back to 65 ms per character. Lines never overlap: `say` waits for a pending `{ wait: false }` line first.

Cue log:

```json
{ "marker": 1732000000000, "cues": [{ "id": "intro", "start": 1732000002500 }] }
```

Times are epoch ms. A cue's time on the video is its start minus `marker`.

## Clips: `scripts/demo_narration.sh`

- `scripts/demo_narration.sh <id>` writes `$DEMO_OUT/<id>/narration/<line id>.wav` and `durations.json` (`{ "<line id>": seconds, "_lock": "<lock sha256>" }`). `DEMO_OUT` defaults to `results/demo-out`.
- Voice, speed, polish and loudness come from `demos/narration.lock.json` only; see `demos/narration-voice.md`. Any `NARRATOR_*` variable is refused.
- `scripts/demo_narration.sh --sample` writes one clip of the locked voice into `$DEMO_OUT/narrator-sample/`.
- The demo id and every line id must match `^[a-z0-9][a-z0-9-]*$`. It exits non-zero if a clip fails, misses the lock's loudness or fails the ASR gate.
- It runs one throwaway `podman run --rm` per sentence, like `demo_caller_wavs.sh`. `PKI_DIR`, `TTS_URL`, `TTS_NET` and `APP_IMAGE` work the same.

## Mux: `scripts/demo_narrated_mux.mjs`

```
node scripts/demo_narrated_mux.mjs DIR video.webm out.mp4 [--call call-audio.webm] [--cues cues.json] [--wavs DIR] [--aac] [--dry-run]
```

- It refuses `durations.json` made under another lock.
- Schedule: a line starts at the later of its cue, 250 ms after the previous line ends, and 250 ms after the call speech it would cover. Call speech is found on the muted call track (`silencedetect`, a turn ends after 1 s of quiet).
- A late line holds the seat's video on the frame at its cue for the delay. The call audio gets the same delay right after the covered turn, so that turn plays whole and is not pushed under the line. Later frames, call audio and chapters all move by the delay. A wait over 15 s fails.
- The call track is set to -16 LUFS (boost capped at 12 dB) and ducked 15 dB under each line.
- The final mix gets one linear gain to -16 LUFS, then a 4x oversampled limiter at -2 dBTP (the Opus encode adds up to 0.5 dB: the file stays at or under -1.5 dBTP).
- It then calls `e2e/demo/mux.mjs`: sync by the black marker, `--fps 10 --crf 30`, the holds as `--hold H:D`, audio as the lock's `encode` (Opus 64k, `application audio`, 48 kHz mono). `--aac` picks the lock's AAC 128k fallback, for sharing only: the asset guard wants Opus. The MP4's `comment` tag names the encode profile, since an Opus file's average bitrate (14 to 60 kb/s at 64k, by how much is quiet) cannot show its target.
- It writes `DIR/schedule.json`: per seat the holds, and each line's start and end on the final video plus the call turns' times. Check a take against it.
- With `--call`, the mux reads `call-audio.json` next to the call file and fails if its `t0` differs from the cue log's `marker` by more than 150 ms.
- Hiding a secret on screen (blur) stays in the spec.
- Check the size against the demo's cap. Over it means the demo is too long: split it.

Measured on a synthetic two-seat take (real chat-becomes-a-call clips, caller WAVs as the call): -16.1 LUFS, -1.0 dBTP after Opus, Opus at 59.7 kb/s, every line at least 0.28 s from the next, no line over a call turn, whisper heard every line's first word.

## Two seats and cards (stories like j1)

One browser page per seat. Make one narrator per page, share one cue log, and take one marker per seat:

```js
const log = { marker: 0, cues: [] };
const cust = narrator(custPage, lines, { dir, seat: 'customer', log });
const sup = narrator(supPage, lines, { dir, seat: 'supervisor', log });
await cust.marker();  // ... customer part ...
await sup.marker();   // ... supervisor part ...
writeCueLog(dir, log);
```

`cues.json` then has `markers: { customer, supervisor }`, a `seat` on every cue and `chapters: [{ title, start, seat }]`.

```
node scripts/demo_narrated_mux.mjs DIR out.mp4 --seat customer=customer.webm[,call.webm] --seat supervisor=supervisor.webm [--fade 0.5] [--cut seat=FROM..TO]
```

- Each seat is muxed with its own cues, marker and holds, then the seats play in the order of their markers with a 0.5 s cross-fade (full size, 1920x1080, not side by side). The join's audio gets the same final gain and limiter. Start the supervisor part with a card ("Supervisor view") so the change of seat is named.
- A non-final seat ends 0.4 s plus the fade after its last line, so it needs no still end card.
- `--cut seat=FROM..TO` shows only part of a seat: from the cue FROM (less the fade and 0.1 s) to the cue TO. Cue ids may be any seat's; either side may be empty. Use it for a page that must stay open after its part, such as a second desk that keeps a call live.
- It writes `DIR/chapters.txt` (`m:ss title`) and prints it: paste it into the demo README.
- The single-video form (`DIR video.webm out.mp4`) is unchanged.

Check the gaps after a take: `node scripts/check_demo_gaps.mjs $DEMO_OUT/<id>` fails on a quiet under 0.5 s, or under 1.0 s between cold-open lines, and prints every narration-free stretch over 3 s (a chapter shows no card, so nothing is discounted).

Cards: `e2e/demo/cards.mjs`, console light look, `element.style` only (CSP-safe).

- `card(page, { title, subtitle?, tag?, diagram? }, { n, say, ms, keep })`: full-viewport card. With `{ n, say: '<line id>' }` (or a list of ids) it stays while those lines play (narrated, each with its caption); otherwise it shows alone for `ms` (default 2 s) with the caption cleared. `keep: true` leaves the card up (the end card). `tag` is a pill such as "Demo data". `diagram` is a left-to-right chain `[{ label, beside?: [label] }]` drawn as boxes and arrows, with the `beside` labels as chips under that step (a concept card).
- `chapterCard(page, n, spec, { say })`: a chapter shows NO card (no "Chapter N" title). It logs the chapter in `cues.json` (timestamps, `chapters.txt`, the player's chapter ticks) and removes any leftover cover; with `say` the lines play over the live screen, without it the previous caption is cleared. A silent chapter adds no dead air. `num` in `spec` is ignored.
- `chip(page, text)`: small chip top-left; `chip(page, '')` removes it. No demo uses it; do not write "Chapter N" in it.

## Dry run offline (fixture console)

```
cd synapse/console/web && VITE_FIXTURES=1 npx vite --host 127.0.0.1 --port 5174
DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test -c demo/playwright.config.mjs demo/<id>.spec.mjs
```

- `signIn()` does nothing and needs no roster. The template skips its `DEMO_CONFIRM` guard only when `DEMO_FIXTURES=1` and `DEMO_CONSOLE` is a local dev server (`127.0.0.1` or `localhost` with a port other than 8900). Keep that guard in every spec.
- Call `useRole(page, role)` after the first `goto`. It picks the fixture user in the page through the role switcher's "Fixture user" select. `demo-admin-sup` maps to the `admin+supervisor` fixture user. It does nothing on a live run.
- Fixtures answer in the browser, so a page may show other data than the live console. Whether each page renders is unverified.
- Playwright and the dev server run without a backend. Do not run live takes this way.

## Case id and output folder

The test title's first word is the demo id (`${ID} what this shows`). It names the case folder `$DEMO_OUT/<id>/`, so it must equal the folder `demos/<id>`. `$DEMO_OUT` may be unset: it defaults to `results/demo-out` in the repo (gitignored).

## Starter spec

`e2e/demo/_template.spec.mjs` shows the pattern. Copy it to `e2e/demo/<id>.spec.mjs`. The config ignores files that start with `_`. Its sample narration is `demos/xx-template/narration.json`.

## Tests

`node --test e2e/tests/demo-narrate.test.mjs e2e/tests/demo-narrated-mux.test.mjs e2e/tests/demo-mux.test.mjs e2e/tests/demo-cards.test.mjs`

## Recording a narrated demo (live)

Run one live take at a time. From the repo root, with `<id>` the demo folder name:

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
# 1. clips (throwaway podman run --rm per line)
PKI_DIR=$PWD/.pki/live/agent-client scripts/demo_narration.sh <id>
# 2. the take, headed (10 minute cap); check the demo's README for extra env
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md DEMO_FLOWS_DIR=$PWD/../flows \
  perl -e 'alarm 600; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/<id>.spec.mjs
cd ..
# 3. mix and mux into $DEMO_OUT, then stage under results/review/ for the owner's approval (within its cap)
node scripts/demo_narrated_mux.mjs $DEMO_OUT/<id> $DEMO_OUT/<id>/admin.webm $DEMO_OUT/<id>/<id>-demo.mp4
node demos/player/review/stage.ts <id> $DEMO_OUT/<id>/<id>-demo.mp4
python3 scripts/check_demo_assets.py
```

Checks before committing:

- `python3 scripts/check_demo_assets.py`: size cap, Opus 64k, -16 +/- 0.5 LUFS.
- `ffprobe`: h264 video and opus audio, container length equal to the last clip's end.
- Frames: `ffmpeg -ss T -i x.mp4 -frames:v 1 f.png` at four times. Use fresh file names. Look for legible captions, no red banner, nothing cut off, nothing secret.
- Timing: each line's start is in `schedule.json` (`final`; without holds it is `(start - marker)/1000 - 0.6` s, the mux trims the 0.6 s marker). With `volumedetect` on a slice just before and after that time, the voice starts there and is quiet just before.
- The video is variable frame rate (`mpdecimate`): a static page gives few frames, and the last frame is held while the audio plays.
- A recorder never commits the MP4. After the owner approves, `scripts/demos_commit.sh <id>` commits it. Never `git add -A`: `flows/` may hold live edits.
