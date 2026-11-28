# h0: Synapse in 90 seconds

> Status: not recorded. The narration, the edit decision list (`edl.json`) and the cut script are ready. h0 is an edit of the other demos' accepted takes, so it cannot be cut until they exist; `node scripts/demo_h0_cut.mjs check` fails until then. Narration will be AI-generated (Orpheus) and nobody has listened to it yet; the owner should listen once.

An overview for anyone: one short clip per feature area, A to H in [demo.md](../demo.md), each taken from the demo that shows it in full. Nothing is filmed for h0. Its own parts are the narrator, the captions, a title card and an end card. 17 lines, 175 words.

## Who it is for

- Anyone with two minutes: what Synapse is, and one proof per area.
- Viewers picking a full demo: each clip names the demo it comes from (table below).

## Prerequisites

Every source demo accepted by the owner, with its MP4 committed as `demos/<id>/<id>-demo.mp4`:

| Source | Status | Clips in h0 |
|---|---|---|
| j1 Lost card in chat | Not recorded | 4 |
| j2 Lost card by phone | Not recorded | 1 |
| j3 A person takes over | Not recorded | 1 |
| j4 A supervisor's shift | Not recorded | 1 |
| j5 Answers from approved documents | Not recorded | 1 |
| j6 What the AI may do, and the record | Not recorded | 3 |
| j7 Build and publish a flow | Recorded 2026-11-28 | 1 (times set: 137.0 to 144.0 s) |
| j8 Run it and trace one call | Not recorded (its Overview beat added for h0) | 2 |
| j9 Everyday requests and memory | Not recorded | 1 |

Tools: ffmpeg and ffprobe, Node, `e2e/node_modules` with Playwright's Chromium (cards and captions are drawn by `e2e/demo/cards.mjs` in a headless page).

## Owner steps

None beyond accepting the sources, then listening to h0 once.

## What it shows

Times are filled in after the cut (`render` prints them). Each clip starts at the source line named in `edl.json` (`at_line`), so the thing the h0 line names is the thing that source beat lights.

| Time | h0 line | Source clip | Features (demo.md) |
|---|---|---|---|
| tbd | `cold`: the record, read back, confirmed, done | j1 `sup-freeze`: Account actions | A3, D3 |
| tbd | `title` | Title card, "Demo data" | |
| tbd | `overview`: one card per area | j8 `o-overview`: the Overview page | G8 |
| tbd | `verified`: We have confirmed it is you | j1 `verified`: the status line | A1, A2 |
| tbd | `frozen`: Done. The card is now frozen | j1 `done-1`: the reply | A3 |
| tbd | `keypad`: PIN on the keypad | j2 `keypad` | A4, A6 |
| tbd | `recall`: the reply says large print | j9 `recall-reply`: the next chat's reply | A12 |
| tbd | `path`: each step the chat took | j1 `sup-path`: the Path card | B2, D2 |
| tbd | `offer`: an offer with a summary | j3 `offer-why`: the desk offer | A8, B3, C2 |
| tbd | `listen`: You are listening | j4 `listening` | D4 |
| tbd | `sources`: Sources under the reply | j5 `sources` | E4 |
| tbd | `refused`: Flagged message, call locked | j6 `r-lock`: Refused attempts | B4, D3 |
| tbd | `roles`: Not available | j6 `p-denied`: the Privacy page refused | F10 (the gate only) |
| tbd | `chain`: Chain verified | j6 `l-chain`: the Audit log | F9 |
| tbd | `publish`: each gate check reads Passed | j7 `gate`: the publish result | G4 |
| tbd | `trace`: the call's trace | j8 `l-open`: Langfuse | H1 |
| tbd | `next` | End card, "What this does not show" | |

## How it is cut

`scripts/demo_h0_cut.mjs` reads `edl.json` and `narration.json`, then writes one MP4: 1280 by 720, 10 fps, Opus 16k mono, the same settings as `scripts/demo_narrated_mux.mjs`.

- Clips: the source's picture only. Its narrator and call audio are dropped.
- Captions: each h0 caption is an opaque band 560 px wide, drawn over the source's own caption. `band` says where that caption sits (top or bottom). Cards get a caption too, at the top. The check fails if a source has a caption over 44 characters, which would show past the band, or if an item's `caption` differs from its line's caption in `narration.json`.
- Cards: drawn by `e2e/demo/cards.mjs` in the console's IBM Plex Sans, the same look as the other demos.
- Narration: each h0 line starts 0.3 s into its item. The check fails unless 0.3 s + the clip + 1.0 s of quiet fits the item.
- Hard cuts between items, no cross-fades. The sources are variable frame rate, so each clip is set to 10 fps before it is trimmed; `render` fails if the output's frame count is not its length times 10.
- "Demo data": the title card names the data fictional. The story specs put the Demo data tag on every page they film (j7's frames show it); confirm it in each new source.

## Fill in the times

For each clip with `null` times, once its source is accepted:

1. Find the `at_line` cue on the source MP4. One seat: `(cue start - marker) / 1000 - 0.6` s from the take's `cues.json`. Two or more seats: add the earlier seats' lengths, minus 0.5 s per fade (`chapterTimes` in `scripts/demo_narrated_mux.mjs`).
2. Set `start` at that cue, or up to 0.5 s before it if the proof appears earlier.
3. Set `end` before the next chapter card. The item must hold the h0 line, so make it at least 0.3 s + the clip + 1.0 s long.
4. Read frames at the start, middle and end. Check the named thing is lit, the source caption stays in `band`, and the h0 band covers no lit target.

## Render

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
scripts/demo_narration.sh h0-synapse-in-90-seconds
node scripts/demo_h0_cut.mjs check
node scripts/demo_h0_cut.mjs render demos/h0-synapse-in-90-seconds/edl.json demos/h0-synapse-in-90-seconds/h0-synapse-in-90-seconds-demo.mp4
python3 scripts/check_demo_assets.py
```

`check` lists every placeholder time, missing source and line that does not fit. `render` runs the same check and refuses on any problem.

Verified 2026-11-28, offline, with no stack. A sample EDL was rendered from the committed j7 MP4: a title card, three j7 clips and the end card, 27.9 s. Stand-in audio was j7's own narrator clips; the h0 lines have not been synthesised.

- Output: 1280 by 720, 10 fps, 279 frames (27.9 s times 10), one mono Opus track. About 12 KB a second, so 90 s is about 1.1 MB.
- Top band: the source captions "Gate checks: Passed" and "Changed, tested, published, rolled back" (39 characters) were fully covered.
- Bottom band: rendered and drawn in place. That j7 range has its caption at the top, so the bottom band was not tested against a source caption.
- Cuts: the first and last frame of each clip matched the source frame at the same time (PSNR 41 to 51 dB), so no clip is a frame long or short. An earlier build seeked the input and came out long (35 frames for a 2.5 s range); setting the frame rate before the trim fixed it.
- Audio: silence before each line and voice from 0.3 s into each item (`volumedetect`). Source audio dropped.
- Cards: Plex, matched by eye against j7's own cold-open card.

## Length

175 words, cut from 220 by owner ruling so the cut lands near 90 s. j7's Orpheus clips run 61 ms a character (214 s for 660 words), so h0's lines are about 62 s of voice. With 1.3 s around each of 17 lines that is about 84 s, and about 90 s with short holds on the proofs. That is about 117 words a minute, a little over the strategy's 110; `render` prints the real length.

## What it does not show

- Any sound from the calls: the caller, the staff member, a whisper. Source audio is dropped, so no line speaks of hearing.
- Anything past these clips. Each story demo shows the steps around its clip and lists its own limits.
- Everyday requests (A9): j9 shows them; h0 takes only its memory beat.
- How memory is saved: the job between chats and the verified-only rule are j9's, not shown here.
- Roles beyond one refused page. F10's nav by role is not shown, only "Not available" on Privacy.
- Most features of each area. h0 gives each area one proof; the table above lists the features each clip shows. Not in any clip, for example: the voice match itself (A5), the stranger's failed checks (F1), erasing a customer (F8), Builder chat (G7) and the operator commands (H2 to H6).

## Voices

Narrator only: the same Orpheus voice as the other demos, AI-generated. Lines are in [narration.json](narration.json).

## Demo data

Synapse Bank and its customers are fictional. The title card says so, and the source frames carry the Demo data tag. Every masked or blurred value stays as the source showed it.

## Departures from the demo strategy

| Strategy | h0 | Why |
|---|---|---|
| Cut from j1 to j4 | Cut from j1 to j9 | The owner rule: name every feature area, and only from footage that shows it |
| A 2 s card at each chapter and seat change | The seat leads each caption ("Supervisor: ...") | The seat changes at almost every clip; cards would take a quarter of the 90 s |
| 110 words a minute | About 117 | 175 words, owner ruling |

## Owner rulings (2026-11-28)

1. Narration cut to about 175 words for a cut near 90 s.
2. A memory clip from j9 (`recall-reply`) in the customer beats.
3. G8: j8 now shows the Overview page for one beat (`o-overview`, an admin with supervisor rights), and h0 cuts it.
