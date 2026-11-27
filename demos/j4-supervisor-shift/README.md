# j4: A supervisor's shift

> Status: recording pending. The spec and `narration.json` are ready; no take has run. Times, the video link and the timing notes are filled in after the first accepted take.

A supervisor works through one shift on the console. They see an agent turn Not ready, watch a chat wait for a person until it raises a Long wait alert, see a phone call arrive on the Live wall, listen in and whisper to the agent, then score that call. About 5 minutes, narrated, one screen: the supervisor's. The agent desk and the customers are driven offscreen by the spec and not shown.

## Who it is for

- Supervisors: who can take calls, who is waiting, how to listen in and whisper, and how a call is scored.
- Operations leads: a wait past the queue's target raises an alert that opens the waiting chat.

## What it shows

| Chapter | Seat | Proof on screen |
|---|---|---|
| Who is ready | Supervisor | Team: the "Not ready" count goes up by one, and that agent's row reads Not ready |
| Someone is waiting too long | Supervisor | Queue and agents: a row "Queued, Asked for a person" with its Waited time, "Ready agents 0" and the agent "Not ready". Alerts: "Long wait, The caller has waited a long time for a person.", then Open call lands on that chat's page, State Live |
| The wall | Supervisor | Live wall: a new row whose channel says Call |
| Listen in and whisper | Supervisor | "You are listening. Nobody can hear you.", the agent and the caller heard, then Whisper: "You are talking to the agent only." and the supervisor's whisper heard, then "Call ended" |
| Score a call | Supervisor | Quality: "No AI verdict exists yet. Your score is the record.", the call just ended at the top, five items scored, Save score, "Scored by" |
| Close | Supervisor | The end card |

The spec asserts each claim the narration makes: the counts, the queued row, the alert for this take's chat, the call row, each monitor status line, that the supervisor heard the call, Call ended, and that the review opened is this take's call. It also asserts, without narrating, that the desk showed the whisper banner, the agent heard the whisper and the caller did not.

## What it does not show

- The agent's and the customers' screens. The mux plays each recorded seat once, so the supervisor is the only seat.
- A person taking the waiting chat. The customer ends it offscreen after the alert, so that the phone call is the next offer on the desk.
- Routing settings. They need an admin, and this seat is a plain supervisor.
- The Team page's metrics tiles, and a guard lock alert.
- An AI quality verdict. None exists yet; the page says so.

## Chapters

Filled in after the take (first full frame of each chapter card).

| Time | Chapter |
|---|---|
| tbd | Who is ready |
| tbd | Someone is waiting too long |
| tbd | The wall |
| tbd | Listen in and whisper |
| tbd | Score a call |

## Voices

- Narrator: Orpheus-3B (Canopy Labs, Apache 2.0, built on Llama 3.2), AI-generated. Lines are in [narration.json](narration.json).
- Caller: Kokoro `am_michael`. Agent: Kokoro `am_adam`. Supervisor's whisper: Kokoro `bf_emma`. All synthetic, played in as each side's microphone (`DEMO_SET=person` in `scripts/demo_caller_wavs.sh`).
- The audio is what the supervisor hears: silence until Listen in, then the call, then the supervisor's own whisper.
- During the call, a narrator line starts only after the supervisor has heard nothing for 1.5 s, and one line comes before each turn.
- The monitor panel's caption and status line are 12 px; the spec zooms them 1.25 with a constructed stylesheet.

## Demo data

Synapse Bank, its customers and its staff are fictional. A "Demo data" tag is on screen for the whole video. No customer ID, PIN, code or card number is typed, shown or spoken: no one is verified, so there is no mute range. Call ids are cut to dots plus 4 characters as they reach the page, and the spec fails if a full or short call id is on screen at a lit beat.

## Timing notes

Filled in after the take. Known waits:

- The chat takes model time to reach the queue. The narrator covers it with one line on the empty queue. If nothing is queued after 45 s, the customer asks once more.
- The Long wait alert comes 30 s after the chat is queued (the queue's target). Six beats on the Queue page cover about 30 s; the spec stays on that page until the alert exists, so the Alerts list holds it when it opens.
- The phone call takes model time to reach the agent. The narrator covers it with one wait line on the wall and one on the call page.
- Any wait that outlasts its line by 5 to 6 s clears the caption, so no caption stays up over 10 s. `scripts/check_demo_gaps.mjs` lists each narration-free stretch over 3 s; copy them here.

## Reproduce

Needs the live stack with human handoff on (`ESCALATION_HUMANS=1`, set in `deploy/compose.demo.yaml`) and queue `general` open with its default target (30 s) and maximum wait (180 s). Before each take:

- `demo-agent-1` signed out of the desk elsewhere, and no other agent Ready.
- No live call and no open alert. The spec checks this and refuses otherwise.
- No reseed and no memory clearing: nobody is verified. `scripts/demo_caller_wavs.sh` still needs a readable callers file.
- Make the person WAVs again if `sup-whisper.wav` is missing (it is new for j4).

The take spends model calls for two handoffs. It leaves one ended chat, one ended phone call with a wrap-up, audit rows for listen in, whisper and the review, and `demo-agent-1` Offline. It also saves one quality score on the phone call, which cannot be deleted.

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
scripts/demo_narration.sh j4-supervisor-shift
DEMO_SET=person PKI_DIR=$PWD/.pki/live/agent-client scripts/demo_caller_wavs.sh $DEMO_OUT/wav-person
cd e2e && DEMO_CONFIRM=1 perl -e 'alarm 1500; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/j4-supervisor-shift.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/j4-supervisor-shift
node scripts/demo_narrated_mux.mjs $DEMO_OUT/j4-supervisor-shift $DEMO_OUT/j4-supervisor-shift/supervisor.webm \
  demos/j4-supervisor-shift/j4-supervisor-shift-demo.mp4 --call $DEMO_OUT/j4-supervisor-shift/call-audio-sup.webm
```

Unverified until the first take: the queue, alert and quality chapters (their old per-feature demos were never recorded), recording the supervisor's audio with the mixer, and the Call ended banner appearing on an open call page. The Team counts, the wall and listen in with whisper passed live as old demos 32, 26 and 30.
