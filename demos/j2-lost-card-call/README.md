# j2: Lost card by phone

> Status: not recorded yet. The spec and `narration.json` are ready. The spec has no fixture branch: chapters 1 to 5 need the live caller page, the voice pipeline and a microphone stand-in, and chapter 6 needs their two call ids. Chapter 6's selectors were checked against the fixture console with a one-off script (not committed). Times and the video link are filled in after the first accepted take. Expect the first take to be a rehearsal: chapter 5 comes after the freeze and has never run.

A customer starts in chat about a lost debit card, then presses Call instead. On the call the assistant recognises them by voice, reads the freeze back and freezes the card on a yes. The customer rates the call. A second call says the same customer ID in a voice that is not enrolled: after three misses the assistant opens the PIN keypad. A supervisor then checks both records. About 6 minutes (65 lines, about 245 s of narration plus the calls), narrated, two seats. It stays one demo (owner rule).

## Who it is for

- Buyers and operations leads: a voice call that ends with a changed account and a record of it.
- Risk reviewers: a voice match replaces the PIN only, a voice that does not match gets the keypad, and the record says how each caller was verified.

## What it shows

| Chapter | Seat | Proof on screen and in the audio | demo.md features |
|---|---|---|---|
| Open | Customer | Status "Not yet verified" | |
| 1 Start in chat, then call | Customer | Line "Lost or stolen card"; the chat topic sends "I lost my debit card."; the assistant answers (its Customer ID field, if it has begun the check); Call instead; "On a call" and "Your chat is kept. You will not need to repeat yourself."; the private field gone | A1, A4, A7 |
| 2 Prove who you are | Customer | The assistant asks for the customer ID by voice, not in the chat; the customer says it (muted); "We have confirmed it is you" heard; no keypad | A5 |
| 3 Freeze the card | Customer | "Partly verified" and "we also need your date of birth" lit while the narrator names the demo setting; the hand-off; the read-back (digits muted); the yes; "frozen" (digits muted) | A3, A5 |
| 4 End the call and rate it | Customer | End call, "How was this call?", 5 Excellent, Send feedback, "Thank you. Your feedback is sent." | A10 |
| 5 When the voice does not match | Customer | Start a new call; a second synthetic voice says the same ID (muted) three times; "That didn't match" twice, then the keypad; Customer ID and last 4 digits as dots, the PIN as a digit count; Send PIN; "We have confirmed it is you"; the caller's thanks | A6 |
| 6 Supervisor view | Supervisor | Live wall, Ended: both rows with their tiers; call 1: Verification voice_verified, Type "Chat and call", LLM cost, Account actions (freeze read back, confirmed, frozen, each Done), the Path (`handoff_lost_card`, `freeze_confirm`), the transcript starting with the typed chat, the frozen reply with the card number withheld; a cut to call 2's page: Verification strong_verified, Refused attempts listing each failed Voice match | D2, D3, A5, A6, A7 |

The spec asserts: the voice match with no keypad, the "Partly verified" pill, the read-back before the yes and "frozen" after it (by turn order), `freeze:yes` on the path, the feedback thanks, "didn't match" after the first two voice tries, the keypad open after the third, strong_verified after the PIN, the chat-to-call record as `chat+voice` (soft) with no private chat field during the call and the voice question after the switch, Type "Chat and call", both calls on the wall by call id (their tiers soft), the transcript's first turn the typed "I lost my debit card", the three freeze rows Done, at least one refused Voice match on call 2, and no customer ID, PIN or last 4 digits in either transcript.

## What it does not show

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
- Customer, call 1: Kokoro `am_michael`, enrolled. Call 2: Kokoro `am_adam`, not enrolled. Both played into the call as the microphone through the page-side mixer (`e2e/demo/audio-mixer.mjs`), from `scripts/demo_caller_wavs.sh`.
- Assistant: the product's own text-to-speech.
- The narrator speaks only while the call is quiet: every call line waits until the assistant has been silent for 1.5 s.

Mute in the published audio, all on the call recording's clock:

| What | How to find it |
|---|---|
| Every spoken customer ID (once in call 1, three times in call 2) | `--mute-tag id`: the caller lines tagged `id` in `call-audio.json` |
| The card's last 4 digits in the read-back and in "is now frozen" (call 1) | Speech-to-text word times on `call-audio.webm`; one `--mute A-B` each |
| Any card digits the assistant says in call 2 | The same check over the whole recording |

Put each mute edge in the quiet between words, and check the final MP4 by speech-to-text in short windows across every edge: no ID, PIN, date of birth or card digits may be heard. The PIN is typed, never spoken.

## Demo data

Synapse Bank, the customer (Ana Demo, C2001) and the account are fictional. A "Demo data" tag is on screen for the whole video. The persona's ID, PIN and last 4 digits are read at run time from the seeded callers file and never printed. On the keypad they show as dots and a digit count. Call ids and trace ids on the supervisor page are cut to dots plus their last 4 characters. The call panel's virtual test devices are relabelled "Test microphone" and "Test speaker" (page text edited, audio real).

## Prerequisites

- The live demo stack (`STACK_DEMO=1`) with the demo voiceprint store: C2001 enrolled, call-state started with `VOICEPRINT_SEED` and `VOICEPRINT_KEY_FILE`, `SYNAPSE_VOICE_AS_STRONG=1`. See [Voice enrolment](../reseed-demo-callers.md#voice-enrolment).
- The Lost or stolen card line on a `lost_card_line` version with `freeze_confirm` (v005 on the live stack, uncommitted in `flows/entrypoints.json`), and `SYNAPSE_CHAT_VERIFY=1`.
- An app image built from this branch: the agent with the chat-to-call verification fix (a chat that moves to a call is verified by voice) and the console with the "Chat and call" type.
- Two caller WAV sets, made once per reseed (the ID line holds the reseeded ID):
  - `PKI_DIR=<main repo>/.pki/live/agent-client scripts/demo_caller_wavs.sh $DEMO_OUT/wav-voice` (needs `id`, `freeze`, `yes-freeze`, and `lost` for one fallback)
  - `PKI_DIR=<main repo>/.pki/live/agent-client VOICE=am_adam scripts/demo_caller_wavs.sh $DEMO_OUT/wav-voice-stranger` (needs `lost`, `id`, `done`, `bye`)
- `scripts/demo_voice_enrol.sh check $DEMO_OUT/wav-voice $DEMO_OUT/wav-voice-stranger` prints four `pass` lines.
- The roster user `demo-sup-1` (supervisor); narration clips from `scripts/demo_narration.sh j2-lost-card-call`.
- Nobody else calling while the wall is open: the spec reads new live ids and finds the Ended rows by call id.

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

After Call instead, a chat check that had begun goes on by voice at once ("say your customer ID"). If the check had not begun, the assistant waits; the caller then says the problem once by voice (`say-lost`), and the spec logs that it did. The confirm step waits 120 s for the yes (`lost_card_line` v005 `freeze_confirm`). After the voice match the assistant goes on by itself about 6 s later; the spec reads what it said and picks the matching lines (`readback-early` or `handoff`, `ask-card`, `ask-freeze`). Each wait on the assistant is covered by a short wait line that clears as soon as the assistant speaks. The longest stretch without the narrator is the assistant's keypad instructions after the third miss, about 15 s of its own speech. After the PIN, the assistant may go on by itself (a hand-off, a word about the frozen card, possibly card digits) before the caller's thanks: that stretch is not narrated, and any digits in it are muted. Nothing is trimmed; trims, if any, are listed here after the take.

## Chapters

Filled in after the take.

| Time | Chapter |
|---|---|
| tbd | Start in chat, then call |
| tbd | Prove who you are |
| tbd | Freeze the card |
| tbd | End the call and rate it |
| tbd | When the voice does not match |
| tbd | Supervisor view |

## Defects fixed on this branch

- A chat that moved to a call could not pass the voice check: the typed chat check kept running after the switch, while the page hides its field during a call. Fixed in `switch_to_voice` (`synapse/workers/agent.py`), `ChatVerifyGate.stop` and `run_verification` (`synapse/workers/verify.py`). A stopped gate never asks again, posts a line or opens the private field, even when a call-state request was on its way at the switch; a typed secret that lands after the switch reaches no gate and no model (`synapse/workers/chat_inbound.py`); and the voice leg withdraws a code sent in the chat (`synapse/callstate/app.py`), so no route can use it. See `tests/test_chat_to_voice_verify.py`.
- The wall and the call page showed Type "Other" for a chat that became a call. `ChannelPill` now reads "Chat and call".

## Unverified until the first take

Everything: no part of this spec has run against the current product. Read from code and unit tests only: the voice question right after Call instead, the keypad opening by itself after the third miss (the spec presses Enter PIN in a narrated beat if not), "Start a new call" starting a clean session, the feedback group's name, the wall row's `data-call-id` matching the ids the spec reads from the live list, the LLM cost total on an ended call (the line is skipped if none), Refused attempts rows for the failed voice matches, and the page at its own size with no zoom.

## Size

At about 10 KB per second the MP4 should land near 3.6 MB, under the 4 MB cap in `scripts/check_demo_assets.py`. If the take passes 4 MB, raise the cap for j2 only, to 6 MB (`scripts/check_demo_assets.py` and its test), in the same commit that adds the MP4.
