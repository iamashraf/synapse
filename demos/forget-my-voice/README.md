# Forget my voice

> Status: authored 2026-11-28, not recorded yet. No live dry run. OWNER-DEPENDENT: needs `SYNAPSE_VOICE_ENROL=1` on call-state for the take, then off. See Owner steps.

A customer proves who they are in chat, with the full check. Then they press Forget my voice on the help page, confirm, and their voiceprint and consent are deleted.

Plan row CX21. Function id CU12. Estimated length 1:30 (the plan's 1:15 is tight with the three chat checks).

## Seats

| Seat | Who | Video |
|---|---|---|
| customer | Caller page, chat, Ana Demo (C2001) | `customer.webm` |

No supervisor seat, unlike the plan row: no console screen shows a voiceprint deletion. The call page's Account actions list only freeze and order rows (`synapse/callstate/actions.py`), and the privacy screen is the superuser's erase.

## Chapters (planned)

| Chapter | Seat | On screen |
|---|---|---|
| Open | customer | Title cards |
| 1 Prove who you are | customer | Line "Balance and recent activity", the question, the private field, the Demo phone (code blurred), "We have confirmed it is you" |
| 2 Forget my voice | customer | Section "Your voice", "Forget my voice...", dialog "Delete your voice?" with "This cannot be undone.", "Delete my voice", "Your voice has been deleted. Next time we will ask the usual questions instead.", End chat |

The spec asserts: no voice section before the caller is known, the blurred code, the pill, no ID or date of birth in the chat, the section present and not "Voice recognition is off.", the button enabled, the dialog, the dialog closing only after the server's answer, the done status, and the button gone.

## Why it needs a chat and the full check

- The section renders only when the chat stream carries `voice_status` (`web/App.tsx`, `callstate/chat_routes.py`). That needs `SYNAPSE_VOICE_ENROL=1`. A pure voice call has no stream, so it never shows there.
- Deleting the voice factor needs a real strong_verified tier (`specialists.py` `MIN_TIER`: `forget_voiceprint` is not satisfied by `SYNAPSE_VOICE_AS_STRONG`). A voice match alone is not enough.

## What it does not show

- That memory is erased. The page button deletes the voiceprint and consent only. The spoken "forget me" and the console erase delete memory.
- The spoken path ("forget my voice" to the Main line). It exists (`front_door.py` `forget_me`) but is not shown here.
- Proof on another screen. Only the page's confirmation shows it, and it appears only after call-state answered.
- The disabled button before verification. Whether the section shows it during the check is UNVERIFIED, so it is not narrated.

## State needed

- The live demo stack (`STACK_DEMO=1`, `SYNAPSE_CHAT_VERIFY=1`, the demo phone bundle).
- Call-state started with `SYNAPSE_VOICE_ENROL=1` for this take only.
- C2001 enrolled (her voiceprint loaded) and her date of birth valid.

## Caller lines

None. This is a chat demo: the values are typed into the private field from the seed file at run time.

## Owner steps

1. Run this LAST in the cycle (plan batch B8), after every voice take that needs C2001's print (`chat-becomes-a-call`, `lost-card-by-voice`).
2. Set `SYNAPSE_VOICE_ENROL=1` on call-state and recreate it. Warning: while it is on, any strong-verified, unenrolled caller on a voice call is offered enrolment (`workers/verify.py` `offer_enrolment`), and a voice match reaches the block step. Run no other voice take meanwhile.
3. Run the take.
4. Unset `SYNAPSE_VOICE_ENROL` and recreate call-state. Note both recreates in the stack log.
5. Erase C2001 on `/admin/privacy` and run `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh`: the reseed re-enrols her voice ([reseed](../reseed-demo-callers.md)).

## State it changes and cleanup

| Change | Lasts | Cleanup |
|---|---|---|
| C2001's voiceprint and consent deleted | For good | Owner step 5 (reseed re-enrols) |
| `SYNAPSE_VOICE_ENROL` on | During the take | Owner step 4 |
| One chat record, audit rows (`forget_voiceprint` allowed) | For good | None |
| Memory for C2001, if no erase fence is up | 90 days | Owner step 5 |
| Model calls (about 2 to 4) | | Book them in the demo spend ledger |

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/forget-my-voice
scripts/demo_narration.sh forget-my-voice
cd e2e && DEMO_CONFIRM=1 perl -e 'alarm 600; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/forget-my-voice.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/customer.webm demos/forget-my-voice/forget-my-voice-demo.mp4
python3 scripts/check_demo_assets.py
```

From a git worktree, set `DEMO_CALLERS` to the main checkout's file. There is no fixture run: the spec drives the live caller page.

## Before recording

UNVERIFIED from source, never run live:

- The whole section path (`demos/demo.md` says so too).
- That the balance line's front door opens the private Customer ID field for this question in chat (rehearsed on C2003 in `everyday-requests`, not on C2001).
- When the section first appears. From source, the stream reads `voice_status` on every poll once the call has a customer id (`callstate/chat_routes.py` `stream`), so it may appear during the check, disabled, before strong_verified.
- The confirmation's wording on screen: `priv_done` in `web/messages.ts`.

## Takes

| Run | Result |
|---|---|
| none | not recorded yet |
