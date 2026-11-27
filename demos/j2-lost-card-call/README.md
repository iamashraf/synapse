# j2: Lost card by phone

> Status: not recorded yet. The spec and `narration.json` are ready. The spec has no fixture branch: chapters 1 to 6 need the live caller page, the voice pipeline and a microphone stand-in, and chapter 7 needs their three call ids. Chapter 7's selectors were checked against the fixture console with a one-off script (not committed). Times and the video link are filled in after the first accepted take. Expect the first take to be a rehearsal: chapters 5 and 6 come after the freeze and have never run.

A customer phones the help page about a lost debit card. The assistant recognises them by voice, reads the freeze back and freezes the card on a yes. The customer rates the call. A second call says the same customer ID in a voice that is not enrolled: after three misses the assistant opens the PIN keypad. A third call starts in chat and moves to a call. A supervisor then checks the records. About 6.5 minutes (68 lines, about 250 s of narration plus the calls), narrated, two seats.

That is over the 4 minute target with every j2 feature in it. It stays one demo; splitting it is an owner decision below.

## Who it is for

- Buyers and operations leads: a voice call that ends with a changed account and a record of it.
- Risk reviewers: a voice match replaces the PIN only, a voice that does not match gets the keypad, and the record says how each caller was verified.

## What it shows

| Chapter | Seat | Proof on screen and in the audio | demo.md features |
|---|---|---|---|
| Open | Customer | Status "Not yet verified" | |
| 1 Start the call | Customer | Line "Lost or stolen card", Call us, "On a call", the greeting heard | A4 |
| 2 Prove who you are | Customer | The assistant asks for the customer ID by voice; the customer says it (muted); "We have confirmed it is you" heard; no keypad | A5 |
| 3 Freeze the card | Customer | "Partly verified" and "we also need your date of birth" lit while the narrator names the demo setting; the hand-off; the read-back (digits muted); the yes; "frozen" (digits muted) | A3, A5 |
| 4 End the call and rate it | Customer | End call, "How was this call?", 5 Excellent, Send feedback, "Thank you. Your feedback is sent." | A10 |
| 5 When the voice does not match | Customer | Start a new call; a second synthetic voice says the same ID (muted) three times; "That didn't match" twice, then the keypad; Customer ID and last 4 digits as dots, the PIN as a digit count; Send PIN; "We have confirmed it is you"; the caller's thanks | A6 |
| 6 Start in chat, then call | Customer | Skip the rating; line "Chat to call"; a typed question and the typed answer; Call instead; "Your chat is kept. You will not need to repeat yourself." beside the kept chat; the caller's spoken thanks | A7 |
| 7 Supervisor view | Supervisor | Live wall, Ended: three rows with their tiers (call 3's Type reads "Other", see Defects found); call 1: Verification voice_verified, LLM cost, Account actions (freeze read back, confirmed, frozen, each Done), the Path (`handoff_lost_card`, `freeze_confirm`), the transcript from its first turn, the frozen reply with the card number withheld; a cut to call 2's page: Verification strong_verified, Refused attempts listing each failed Voice match | D2, D3, A5, A6 |

The spec asserts: the voice match with no keypad, the "Partly verified" pill, the read-back before the yes and "frozen" after it (by turn order), `freeze:yes` on the path, the feedback thanks, "didn't match" after the first two voice tries, the keypad open after the third, strong_verified after the PIN, the chat-to-call record as `chat+voice` (soft), the three calls on the wall by call id (their tiers soft), the three freeze rows Done, at least one refused Voice match on call 2, and no customer ID, PIN or last 4 digits in either transcript.

## What it does not show

- A lost-card chat moved to a call. Read from code, that path cannot pass the voice check today (see Defects found), so chapter 6 uses the line Chat to call, which asks for no identity check.
- A stranger without the PIN. The keypad is shown passing with the right PIN; `j6` covers refusals.
- A recorded or cloned voice. There is no check for one: a recording of the enrolled voice would pass.
- Real-world voice accuracy. Both voices are synthetic (Kokoro `am_michael`, enrolled beforehand with `scripts/demo_voice_enrol.sh`, and `am_adam`, never enrolled). This proves the pipeline, not accuracy on real phone lines.
- A replacement card. `j1` shows it.
- Memory from an earlier call (A12). The take runs within an hour of the erasure, when memory is fenced for the caller. Planned for `j9`.
- Forget my voice (A11): the "Your voice" panel may show on the page after the match and is never lit. `j6` covers it.
- The console audit log entry, and a real bank (a sample service with no unfreeze).

## Demo setting said on screen

After the voice match the page says "Partly verified: Your voice matches. For changes to your account we also need your date of birth." The assistant then freezes the card without a date of birth. The demo stack sets `SYNAPSE_VOICE_AS_STRONG=1`, which lets a voice match stand in for the PIN on the freeze. The narration says so while that text is lit.

## Voices and muted audio

- Narrator: Orpheus-3B (Canopy Labs, Apache 2.0, built on Llama 3.2), AI-generated. Lines are in [narration.json](narration.json). Some words are respelled for the narrator only ("kard", "the button Call us"): Orpheus said "cart" and "call less". Captions keep the normal spelling.
- Customer, call 1 and call 3: Kokoro `am_michael`, enrolled. Call 2: Kokoro `am_adam`, not enrolled. Both played into the call as the microphone through the page-side mixer (`e2e/demo/audio-mixer.mjs`), from `scripts/demo_caller_wavs.sh`.
- Assistant: the product's own text-to-speech.
- The narrator speaks only while the call is quiet: every call line waits until the assistant has been silent for 1.5 s.

Mute in the published audio, all on the call recording's clock:

| What | How to find it |
|---|---|
| Every spoken customer ID (once in call 1, three times in call 2) | `--mute-tag id`: the caller lines tagged `id` in `call-audio.json` |
| The card's last 4 digits in the read-back and in "is now frozen" (call 1) | Speech-to-text word times on `call-audio.webm`; one `--mute A-B` each |
| Any card digits the assistant says in calls 2 and 3 | The same check over the whole recording |

Put each mute edge in the quiet between words, and check the final MP4 by speech-to-text in short windows across every edge: no ID, PIN, date of birth or card digits may be heard. The PIN is typed, never spoken.

## Demo data

Synapse Bank, the customer (Ana Demo, C2001) and the account are fictional. A "Demo data" tag is on screen for the whole video. The persona's ID, PIN and last 4 digits are read at run time from the seeded callers file and never printed. On the keypad they show as dots and a digit count. Call ids and trace ids on the supervisor page are cut to dots plus their last 4 characters. The call panel's virtual test devices are relabelled "Test microphone" and "Test speaker" (page text edited, audio real).

## Prerequisites

- The live demo stack (`STACK_DEMO=1`) with the demo voiceprint store: C2001 enrolled, call-state started with `VOICEPRINT_SEED` and `VOICEPRINT_KEY_FILE`, `SYNAPSE_VOICE_AS_STRONG=1`. See [Voice enrolment](../reseed-demo-callers.md#voice-enrolment).
- The Lost or stolen card line on a `lost_card_line` version with `freeze_confirm`, and the Chat to call line on `chat_to_call_line` (v005 and v002 on the live stack, uncommitted in `flows/entrypoints.json`).
- Two caller WAV sets, made once per reseed (the ID line holds the reseeded ID):
  - `PKI_DIR=<main repo>/.pki/live/agent-client scripts/demo_caller_wavs.sh $DEMO_OUT/wav-voice` (needs `lost`, `id`, `freeze`, `yes-freeze`, `bye`)
  - `PKI_DIR=<main repo>/.pki/live/agent-client VOICE=am_adam scripts/demo_caller_wavs.sh $DEMO_OUT/wav-voice-stranger` (needs `lost`, `id`, `done`, `bye`)
- `scripts/demo_voice_enrol.sh check $DEMO_OUT/wav-voice $DEMO_OUT/wav-voice-stranger` prints four `pass` lines.
- The roster user `demo-sup-1` (supervisor); narration clips from `scripts/demo_narration.sh j2-lost-card-call`.
- Nobody else calling while the wall is open: the spec reads new live ids and the Ended rows by tier.

## Reset before each take

The card ends up frozen. Before every take, in this order:

1. The owner erases C2001 to C2003 on `/admin/privacy` (a superuser login; each erasure must end `done`). This removes C2001's memory, voice template and consent.
2. `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh` from the main checkout. It re-enrols C2001 and recreates call-state when needed. See [../reseed-demo-callers.md](../reseed-demo-callers.md).
3. Make the two WAV sets again (the reseed issues a new ID).

A take that stops between the voice misses and the keypad leaves three voice failures on C2001 (five lock the voice check for a while). A PIN on the keypad or the reseed clears them. Never paste credentials or one-time codes anywhere: they live in `.secrets/demo/seed-callers.env` and `secrets/demo-roster.md`.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/j2-lost-card-call
scripts/demo_narration.sh j2-lost-card-call
cd e2e && DEMO_CONFIRM=1 perl -e 'alarm 1500; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/j2-lost-card-call.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
# find where the assistant says card digits (speech-to-text word times on $D/call-audio.webm), then one --mute per spot
node scripts/demo_narrated_mux.mjs $D demos/j2-lost-card-call/j2-lost-card-call-demo.mp4 \
  --seat caller=$D/caller.webm,$D/call-audio.webm --seat supervisor=$D/supervisor.webm --mute-tag id --mute A-B --mute C-D
python3 scripts/check_demo_assets.py
```

From a git worktree, set `DEMO_CALLERS` and `DEMO_ROSTER` to the main checkout's files. The take spends model calls: book it in the demo spend ledger.

## Timing notes

The confirm step waits 120 s for the yes (`lost_card_line` v005 `freeze_confirm`). After the voice match the assistant goes on by itself about 6 s later; the spec reads what it said and picks the matching lines (`readback-early` or `handoff`, `ask-card`, `ask-freeze`). Each wait on the assistant is covered by a short wait line that clears as soon as the assistant speaks. The longest stretch without the narrator is the assistant's keypad instructions after the third miss, about 15 s of its own speech. After the PIN, the assistant may go on by itself (a hand-off, a word about the frozen card, possibly card digits) before the caller's thanks: that stretch is not narrated, and any digits in it are muted. Nothing is trimmed; trims, if any, are listed here after the take.

## Chapters

Filled in after the take.

| Time | Chapter |
|---|---|
| tbd | Start the call |
| tbd | Prove who you are |
| tbd | Freeze the card |
| tbd | End the call and rate it |
| tbd | When the voice does not match |
| tbd | Start in chat, then call |
| tbd | Supervisor view |

## Defects found

Both read from code, not reproduced on the live stack.

- A chat call that moves to a call cannot pass the voice check. The worker makes the chat gate for every chat call (`synapse/workers/agent.py`, `deps.chat_gate = chat_verify_gate(...)`), and `switch_to_voice` leaves it set. So after Call instead, the verify tool still runs the typed chat check (`synapse/workers/verify.py`), while the page hides the private field during a call. The gate's docstring says chat+voice keeps the voice steps, and no test covers the switch. Not fixed here: it is in the verification path. Chapter 6 avoids it with the line Chat to call, whose flow has no verify tool.
- The call page and the wall show Type "Other" for a chat that became a call: `ChannelPill` knows `voice` and `chat`, not `chat+voice`. Call 3's wall row is lit with the others in chapter 7 ("Each row shows how the caller was verified"); the narration does not name the type.

## Unverified until the first take

Everything: no part of this spec has run against the current product. Read from code only: the voice-leg switch on Chat to call and whether the assistant speaks on it, the keypad opening by itself after the third miss (the spec presses Enter PIN in a narrated beat if not), "Start a new call" and Skip starting a clean session, the feedback group's name, the wall row's `data-call-id` matching the ids the spec reads from the live list, the LLM cost total on an ended call (the line is skipped if none), Refused attempts rows for the failed voice matches, and the page at its own size with no zoom.
