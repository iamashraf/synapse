# j2: Lost card by phone

A customer phones the help page about a lost debit card. The assistant recognises them by voice, reads the freeze back, freezes the card on a yes, and a supervisor checks the record. About 3.3 minutes (3:17), narrated, two screens (the customer's, then the supervisor's). It is the same story as the previous demo (Lost card in chat), on a voice call.

[Watch the video](j2-lost-card-call-demo.mp4) (`j2-lost-card-call-demo.mp4`).

## Who it is for

- Buyers and operations leads: a voice call that ends with a changed account and a record of it.
- Risk reviewers: the card is frozen only after a read-back and a yes, and the record says how the caller was verified (voice_verified).

## What it shows

| Chapter | Seat | Proof on screen and in the audio |
|---|---|---|
| Start the call | Customer | The customer picks "Lost or stolen card" and presses Call us. The page says "On a call" and the greeting is heard |
| Prove who you are | Customer | The assistant asks for the customer ID by voice. The customer says it (muted in the video). The same audio is matched to the voice enrolled for this customer, and the assistant says "We have confirmed it is you". No keypad opens |
| Freeze the card | Customer | The assistant hands the call to the lost-card specialist, which reads the freeze back and asks (heard, digits muted). The status reads "Partly verified", and the spotlight lands on "we also need your date of birth" while the narrator says a demo setting lets the voice match freeze the card. The customer says yes within about 14 s and the assistant says the card is frozen |
| Supervisor view | Supervisor | Live wall filtered to Ended, the call page (Verification: voice_verified, the Path with handoff_lost_card, freeze_confirm and freeze yes, the transcript from its first turn with the card number withheld) and Account actions: "Freeze read back", "Caller confirmed the freeze" and "Card frozen", each "Done" |

## What it does not show

- A stranger refused, or a voice that does not match (then the assistant falls back to the keypad PIN). A later demo covers the refusal.
- A recorded or cloned voice. There is no check for one: a recording of the enrolled voice would pass.
- Real-world voice accuracy. The caller's voice is synthetic (Kokoro `am_michael`), and the same synthetic voice was enrolled beforehand (`scripts/demo_voice_enrol.sh`). This proves the pipeline, not accuracy on real phone lines.
- Ordering a replacement card. The previous demo (Lost card in chat) shows it.
- The LLM cost of the call and the console audit log entry. The record shown is the call page.
- A real bank. The bank is a sample service with no unfreeze.

## Product observation

After the voice match the customer page says "Partly verified: Your voice matches. For changes to your account we also need your date of birth." The assistant then freezes the card without a date of birth. This demo stack sets `SYNAPSE_VOICE_AS_STRONG=1`, which lets a voice match stand in for the PIN on the freeze. The narration says so. The page text does not know about the setting.

## Chapters

Times are from `chapters.txt` written by the mux (seat start plus card time, about 1 s early against the first full frame).

| Time | Chapter |
|---|---|
| 0:32 | Start the call |
| 0:52 | Prove who you are |
| 1:26 | Freeze the card |
| 2:11 | Supervisor view |

## Voices

- Narrator: Orpheus-3B (Canopy Labs, Apache 2.0, built on Llama 3.2), AI-generated. Lines are in [narration.json](narration.json). Some words there are respelled for the narrator only ("kard", "the button Call us"): Orpheus said "cart" and "call less". Two supervisor lines were re-rendered after the take and swapped into the same cue slots (shorter than the slots, gap check re-run) because "voice verified" and "opens that row" were heard as "voice verify" and "opens that room"; they now read "the tier is voice verified" and "clicks that row", checked by whisper-large-v3-turbo on the final mix. Captions keep the normal spelling.
- Customer: a synthetic voice (Kokoro `am_michael`) played into the call as the microphone, through the real call path. Lines are in `scripts/demo_caller_wavs.sh`.
- Assistant: the product's own text-to-speech.
- The narrator speaks only while the call is quiet: every line waits until the assistant has been silent for 1.5 s.

## Demo data and muted audio

Synapse Bank, the customer ("Ana Demo") and the account are fictional. A "Demo data" tag is on screen for the whole video. Three stretches of the call audio are muted in the published video:

| Call recording clock (s), about 0.5 s later than the MP4 | MP4 time | What is muted |
|---|---|---|
| 78.9 to 81.4 | 1:17.5 to 1:21.6 | The customer saying the demo customer ID |
| 94.6 to 96.57 | 1:34.05 to 1:36.05 | The assistant saying the card's last 4 digits in the read-back |
| 117.1 to 119.25 | 1:56.6 to 1:58.7 | The same digits in "is now frozen" |

The ranges come from the caller's tagged line (`--mute-tag id`) and from local speech-to-text word times on the call recording (whisper-small and whisper-large-v3-turbo). Each edge sits in the quiet between words, read from the source level in 50 ms steps: the read-back mute ends after the last digit fades (96.55 s) and before "Shall" (96.60 s), and the frozen-reply mute ends before "is" (119.35 s), so "Shall I go ahead?" and "is now frozen" stay audible. Checked on the final MP4: speech-to-text in 0.3 s and 0.6 s windows across every mute edge hears no digit or fragment of one, and speech-to-text of the whole audio (both models) hears neither the ID, the last 4 digits, the PIN nor a date of birth, and each range is silent. No PIN is used. The transcript and screens show "[number withheld]". Call ids and trace ids on the supervisor screen are cut to dots plus their last 4 characters. The call panel's virtual test devices are relabelled "Test microphone" and "Test speaker" (page text edited, audio real).

## Timing notes

Nothing is trimmed. Two clocks are on screen and differ on purpose: the customer page shows "Call length 01:27" at End call, while the call page's "Call length" for an ended call runs from the start to the last step change, here the freeze (01:13).

The narrator speaks in the order things happen: the muted ID, the match reply, "The voice matched", then the chapter card while the hand-off and the read-back play. The longest stretch without narration is about 13 s, 1:25.5 to 1:38.5 on the MP4 (the card plus those two assistant lines). Other waits on the assistant are 3 to 7 s, and no caption stays up over 10 s. The caller answers the read-back about 14 s after it ends: the confirmation lapses after 20 s of silence (`synapse/workers/confirm.py`), so the narration in that window is two lines.

## Reproduce

Needs the live stack with the demo voiceprint seed (C2001 enrolled, see [../reseed-demo-callers.md](../reseed-demo-callers.md)). The run changes live state: the card ends up frozen. Erase the callers on the console, then reseed, then make the narrator clips, then record from `e2e/` (about 4 minutes). The take spends model calls.

```sh
export DEMO_OUT=$PWD/results/demo-out D=$PWD/results/demo-out/j2-lost-card-call
DEMO_RESEED_CONFIRM=1 BACKUP_DIR=$HOME/synapse-run/demo-out scripts/demo_reseed.sh   # after step 0: erase C2001..C2003 on the Privacy page
scripts/demo_narration.sh j2-lost-card-call
# caller WAVs in the enrolled voice: $DEMO_OUT/wav-voice (scripts/demo_caller_wavs.sh, enrolled by scripts/demo_voice_enrol.sh)
cd e2e && DEMO_CONFIRM=1 perl -e 'alarm 1200; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/j2-lost-card-call.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
# find where the assistant says the card digits (speech-to-text word times on $D/call-audio.webm), then one --mute per spot
node scripts/demo_narrated_mux.mjs $D demos/j2-lost-card-call/j2-lost-card-call-demo.mp4 \
  --seat caller=$D/caller.webm,$D/call-audio.webm --seat supervisor=$D/supervisor.webm --mute-tag id --mute A-B --mute C-D
```

The spec asserts each proof moment: the voice match ("We have confirmed it is you", no keypad), the caller page never shows the spoken ID, "Partly verified" on the caller page, the read-back before the caller's yes, the call's path records `freeze: yes` (read from the path, not the assistant's wording), Verification voice_verified on the call page and the wall, the transcript holds no customer ID, PIN or last 4 digits, and the three Account actions rows are "Done". It reads the persona from the seeded callers file and prints no secret.
