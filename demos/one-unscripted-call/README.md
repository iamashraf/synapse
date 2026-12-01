# One unscripted call

> Status: not recorded. This package is a protocol plus two narration cards. There is no Playwright spec on purpose (see below). Plan id OS01.

One live call that nobody scripted, shown as it happened. The caller is a person at a real microphone. Nothing is cut inside the call. About 3 to 5 minutes, 4 narration lines, all on cards before and after the call.

## Why there is no spec

The demo harness feeds WAVs through its mixer and launches Chromium with a fake microphone (`playwright.config.mjs`). A real voice needs a headed browser with a real microphone and an OS screen recorder. A spec that drove it would script the call, which defeats the point. Open question Q4 in the coverage plan (who is the caller, which recorder) is still the owner's.

## Fixed and not fixed

| Fixed (setup) | Not fixed |
|---|---|
| Line (Main line), caller C2006 with its PIN on the keypad, `demo-agent-1` Ready, supervisor on `/wall`, stack state, one take window | The caller's words, order, pauses and interruptions, what they ask for, whether they ask for a person |

## Rules

- The caller knows only the persona name and that they may ask anything. No task list. They say no real personal data.
- Verify by keypad or chat, not by voiceprint: C2001's print is synthetic, so a real voice will not match.
- No cuts inside the call. Trim only before the greeting and after the hang-up.
- Publish the number of takes tried, and publish the first complete take, failures included. Record the count in Takes below.
- Review the take, then check the `close` line. It may claim only what the call page and transcript show. Edit it before making clips if it claims more.
- C2006 is also CX18's persona: run CX18 first, then this, or reseed.

## Seats

| Seat | Login | Capture |
|---|---|---|
| caller | None. C2006 on the keypad | Real microphone, the customer page, OS screen recorder |
| desk | `demo-agent-1`, Ready | Only if the caller asks for a person |
| supervisor | `demo-sup-1` on `/wall` | The call page afterwards |

## Takes

| Take | Result |
|---|---|
| none yet | |

## Reproduce

1. Owner: seed state as in the plan's batch B3. Clips: `scripts/demo_narration.sh one-unscripted-call`.
2. Start the OS recorder, show the title card (`title`, `setup`), run the call, show the supervisor's call page, then the `close` card.
3. `python3 scripts/check_demo_assets.py`.

## Before recording: UNVERIFIED

- Who the caller is and which recorder (Q4).
- That `close` says no more than the call shows, once reviewed.
