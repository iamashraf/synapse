# Talk like a person

> Status: not recorded. The spec and `narration.json` are written; nothing has run against the live stack, and no WAVs or clips are made.

A caller pauses mid-sentence, talks over a long answer, asks two things at once and changes topic. The supervisor's call page then shows the cut-off answer marked "interrupted" and the paused sentence as one turn. About 2.5 minutes, 18 lines, two seats. Plan id TT01, chapters 1 to 4. The caller's voice is synthetic and timed (the narration says so).

## Seats

| Seat | Login | On camera |
|---|---|---|
| customer | None. Nobody is verified, so no persona is used | Caller page, Main line, Call us |
| supervisor | `demo-sup-1` | The ended call page |

## Chapters

| Chapter | Proof | Function ids |
|---|---|---|
| Open | Cards, "synthetic and timed" | |
| 1 Pause | Caller turn count for the sentence is 1 (soft assert), one answer about the hours | |
| 2 Talk over | The assistant was still speaking when the cut began (hard assert), then answers | |
| 3 Two questions | The reply matches the hours and the loan rate (soft) | |
| 4 Change of topic | The reply mentions the card (soft) | |
| 5 On the record | "… interrupted" on the cut turn, one caller turn holding "ask about" and "opening hours" (soft) | |

## Not shown

- Chapter 5 of the plan (a verified caller says "freeze my card, and also put me through to a person": `FINISH_FIRST`, "yes ... actually no" freezes nothing). It needs a PIN-verified persona on the keypad plus the freeze confirm. Not authored: no persona may be consumed, and the keypad flow is a separate demo (pin-on-the-keypad). Smallest build: none in product; add a keypad step and a verified persona (spare Cy Demo, C2003) to this spec.
- Whether the reply was grounded in documents, and the handoff and transfer lines of the plan's chapter 4. The spec checks only that the reply mentions the card.
- The end-of-turn model's accuracy, any latency figure, or "it never cuts in".

## Owner steps before each take

1. No live call. Nothing else may use the stack: the supervisor seat and the one call share the CPU with Whisper and Kokoro.
2. Caller WAVs: `DEMO_SET=turns scripts/demo_caller_wavs.sh $DEMO_OUT/wav-turns` (pause-a, pause-b, long, cut, two, topic).
3. Clips made: `scripts/demo_narration.sh talk-like-a-person`.
4. Headed browser, a quiet machine.

## What a take changes

One call record. No card, lock or persona.

## Takes

| Run | Result |
|---|---|
| not recorded yet | |

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/talk-like-a-person
DEMO_SET=turns scripts/demo_caller_wavs.sh $DEMO_OUT/wav-turns
scripts/demo_narration.sh talk-like-a-person
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md \
  perl -e 'alarm 900; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/talk-like-a-person.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
# mux as lost-card-by-voice: customer audio and video, supervisor video
python3 scripts/check_demo_assets.py
```

## Before recording: UNVERIFIED

- The whole spec. No fixture path exists for a voice call.
- That 0.6 s between the two clips does not end the caller's turn (`PAUSE_MS`; the plan says 0.5 s). If the turn splits, raise the end-of-turn wait or shorten the gap, and re-check.
- That "Please explain in detail how your personal loans work." gives an answer longer than 2.5 s (`BARGE_AFTER_MS`); the spec fails if it does not.
- That the transcript marks the cut turn (`call.transcript_cut` to "… interrupted"), and that the Main line answers hours and a loan rate.
- The narration claims "answered once" and "both answered, in order": the soft asserts guard them. Re-read the take before approving.
