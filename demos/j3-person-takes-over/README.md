# j3: A person takes over

> Status: recording pending. The spec and `narration.json` are ready; no take has run. Times, the video link and the timing notes are filled in after the first accepted take.

A staff member works the agent desk. They go Ready, turn down one chat offer, take the next chat (reply, end, wrap-up), then take a phone call and talk to the caller. About 4 minutes, narrated, one screen: the staff member's desk. The customers' own screens are driven offscreen by the spec and not shown.

## Who it is for

- Human agents: what lands on the desk, what each button does, and the wrap-up.
- Operations leads: the offer says why the customer asked and how well they are verified, and the desk goes back to Ready after each wrap-up.

## What it shows

| Chapter | Seat | Proof on screen |
|---|---|---|
| Go Ready | Staff | "You are offline", then Ready pressed and "No one is waiting for you" |
| Turn down an offer | Staff | A chat offer with the summary "The caller asked for a person.". Decline, then no offer on the desk and Ready still pressed |
| Take a chat | Staff | The "not verified" badge, Accept, the transcript ("Sensitive values are hidden"), a typed reply, Send and "Sent.", End call, the wrap-up "How did it end: Resolved", then "No one is waiting for you" |
| A phone call arrives | Staff | A voice call offer, Accept, Join audio, "You are on the call.", the staff member greets, the caller says what it is about, the staff member answers (heard), End call and the wrap-up |
| Close | Staff | Offline, then the end card |

The spec asserts each claim the narration makes: the summary text, the trigger `caller_request`, the badge, no offer left after Decline, Ready after each wrap-up, and that the chat customer received the reply as a person (asserted on the offscreen customer page, not narrated).

## What it does not show

- The customers' screens. The mux plays each recorded seat once, so the desk is the only seat.
- Away with a reason, and a supervisor listening in or whispering (`j4`).
- A verified caller. Both lines used here have no bank tools, so every offer reads "not verified".
- Hand-back to the assistant, and a missed offer (the ring running out).
- Where a declined offer goes. Nobody else is Ready in the take.

## Chapters

Filled in after the take (first full frame of each chapter card).

| Time | Chapter |
|---|---|
| tbd | Go Ready |
| tbd | Turn down an offer |
| tbd | Take a chat |
| tbd | A phone call arrives |

## Voices

- Narrator: Orpheus-3B (Canopy Labs, Apache 2.0, built on Llama 3.2), AI-generated. Lines are in [narration.json](narration.json).
- Caller: Kokoro `am_michael`. Staff member: Kokoro `am_adam`. Both synthetic, played in as each side's microphone (`DEMO_SET=person` in `scripts/demo_caller_wavs.sh`).
- During the phone call, a narrator line starts only after the caller has been quiet for 1.5 s, and one line comes before each turn. The WAV set also has "thanks" and "staff-bye"; the spec leaves them out so no caption stays up over 10 s.
- The offer badges and the desk status notes are 12 px; the spec zooms them 1.25 with a constructed stylesheet.

## Demo data

Synapse Bank and its customers are fictional. A "Demo data" tag is on screen for the whole video. No customer ID, PIN, code or card number is typed, shown or spoken: no one is verified, so there is nothing to mask and no mute range.

## Timing notes

Filled in after the take. Known waits: each offer takes model time to arrive, and the narrator covers it with one or two wait lines. An offer has a ring time (20 s on the seeded `general` queue). The spec refuses to start if the lines on an offer card would not fit in it.

## Reproduce

Needs the live stack with human handoff on (`ESCALATION_HUMANS=1`, set in `deploy/compose.demo.yaml`) and queue `general` open. Before each take, `demo-agent-1` must be signed out of the desk elsewhere and no other agent may be Ready. No reseed and no memory clearing are needed (nobody is verified, and memory is kept only for verified customers), but `scripts/demo_caller_wavs.sh` needs a readable callers file even for `DEMO_SET=person`. The take spends model calls for three handoffs and leaves `demo-agent-1` Offline.

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
scripts/demo_narration.sh j3-person-takes-over
DEMO_SET=person PKI_DIR=$PWD/.pki/live/agent-client scripts/demo_caller_wavs.sh $DEMO_OUT/wav-person
cd e2e && DEMO_CONFIRM=1 perl -e 'alarm 1200; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/j3-person-takes-over.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/j3-person-takes-over
node scripts/demo_narrated_mux.mjs $DEMO_OUT/j3-person-takes-over $DEMO_OUT/j3-person-takes-over/agent.webm \
  demos/j3-person-takes-over/j3-person-takes-over-demo.mp4 --call $DEMO_OUT/j3-person-takes-over/call-audio-staff.webm
```

Unverified until the first take: the chat accept, reply and wrap-up path (the old per-feature demo for it was never recorded). The voice handoff to the desk and the decline passed live as old demos 03 and 39.
