# It remembers you

> Status: not recorded. The spec and `narration.json` are ready; nothing has run against the live stack. Times are filled in after the first accepted take.

A verified customer asks, in one chat, for letters in large print. In a later chat, verified again, they ask whether the bank has a note of how to send their letters, and the reply says large print. A supervisor then reads both chats on the call page.

Three seats in turn, narrated, about 2.5 to 3 minutes: 27 lines (about 130 s with their pauses), three chapter cards, and about 30 s of assistant replies. It reuses the memory chapters of the removed j9 (`git show c2e7aafb^:e2e/demo/j9-everyday-requests.spec.mjs`).

## Seats

| Seat | Who | Video |
|---|---|---|
| customer | Caller page, Fay Demo (C2006), chat 1 | `customer.webm` |
| customer2 | A fresh browser, the same customer, chat 2 | `customer2.webm` |
| supervisor | Console call page, the supervisor role | `supervisor.webm` |

The chats are typed, so there is no call audio. The customer seat ends on a still "Later" card: the mux does not trim a seat's tail, and `mpdecimate` drops the frames of a still one, so the off-camera wait is not in the video.

## Chapters

| Time | Chapter | Seat | On screen | Function ids |
|---|---|---|---|---|
| tbd | Open | customer | Title cards | |
| tbd | 1 Say it once | customer | Line "Balance and recent activity", the question, Customer ID and date of birth as dots, the demo phone (code blurred), "We have confirmed it is you", the balance, the large-print request, Chat ended, a "Later" card | CU1, CU2, CU3, CU4, CU8 |
| tbd | 2 The next chat | customer2 | The same line, verified again in one beat, the letters question, a reply with "large print" | CU13, ME1 |
| tbd | 3 On the record | supervisor | Chat 1's call page with the request; chat 2's call page: Verification strong_verified, the question, the reply naming large print, the values withheld | SV2, PG2 |

The spec asserts every narrated claim: the withheld placeholders and the blurred, never echoed code in both chats, "We have confirmed it is you", a balance reply, "large print" in chat 2's reply while the question does not say it, chat 1's transcript holding the request, chat 2's strong_verified, the reply turn after the question, both "withheld" turns, and no customer ID or date of birth in either transcript.

## Off camera: the memory gate

No product screen shows memory, so the video narrates none of it. Between chat 1 and chat 2 the spec waits, not filmed, until the memory audit log on the host (`results/stack/memory/audit.jsonl`, read only) holds a `fact_add` or `fact_update` row for chat 1. The wait is about 30 to 90 s and is not in the video: the customer seat ends on its still "Later" card. If no fact is written the take stops before chat 2, so a failed recall is never filmed.

| Message | Meaning | Action |
|---|---|---|
| "still queued: the extractor is not running" | The job exists, nobody claims it | Check the agent log for `memory extraction off`; fix the token or the `memory.extract` role |
| "no fact was written ... and no job is queued" | The transcript was not saved, the fence was up, or the model proposed no fact | Check the fence time, then the memory log |
| "already holds this fact" | A `memory.dup` row | Erase C2006, wait an hour, retake |

## What it does not show

- What memory holds, or the memory job: no screen shows either.
- That an unverified chat saves nothing, or that a voice match alone recalls nothing (needs strong_verified).
- Erasing memory (`/admin/privacy`, superuser).

## Prerequisites

- The live demo stack (`STACK_DEMO=1`) with `SYNAPSE_CHAT_VERIFY=1` and the customer bundle built with the demo phone (`VITE_DEMO_PHONE=1`).
- The memory extractor running: the agent log must not say `memory extraction off` (`MEMORY_JOB_TOKEN_FILE`, the `memory.extract` role in `deploy/providers.toml`).
- `sqlite3` on the host and read access to `results/stack/memory/` (or `DEMO_STACK_DIR`).
- Narration clips: `scripts/demo_narration.sh it-remembers-you`.

## Owner steps and take order

The persona is Fay Demo (C2006), a fresh caller: one debit and one credit card, no voiceprint, no memory. This demo uses it first and `one-unscripted-call` next (plan, caller-id budget). `DEMO_PERSONA` picks another seeded caller.

1. C2006 must exist on the live bank: `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh add-callers` once (a second run is a no-op), then recreate console ([reseed](../reseed-demo-callers.md#fresh-callers-c2004-to-c2006)).
2. No wait is needed if C2006 was never erased. After an erase (the cycle start, or a retake), the take must start 60 minutes later: an erase fences that customer's memory writes for one hour. The spec reads the fence and refuses with the time to come back.
3. C2006 must hold no memory facts (the spec counts them, never reads them). Any earlier verified chat or call as C2006 may have left one, and then the spec refuses.
4. After the take is accepted: C2006 is used up (it now holds "large print"). Do not reset it before `one-unscripted-call` (OS01), which uses C2006 next. To reset it: erase C2006 on `/admin/privacy`, then `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh all` (it resets all six callers with new credentials; a plain reseed never touches C2004 to C2006). C2006 has no voiceprint, so nothing is re-enrolled.

A retake costs an erase and an hour.

## State it changes and cleanup

| Change | Lasts | Cleanup |
|---|---|---|
| Two chat records and their transcripts | For good | None |
| Memory for C2006: two episodes, one or more facts | 90 days | Owner step 4 |
| Call page views (audit rows) | For good | None |
| Model calls: about 6 replies, one extraction | | Book them in the demo spend ledger |

No bank write: the balance is read only.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/it-remembers-you
scripts/demo_narration.sh it-remembers-you
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md perl -e 'alarm 1500; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/it-remembers-you.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/it-remembers-you/it-remembers-you-demo.mp4 \
  --seat customer=$D/customer.webm --seat customer2=$D/customer2.webm --seat supervisor=$D/supervisor.webm
python3 scripts/check_demo_assets.py
```

From a git worktree, set `DEMO_CALLERS`, `DEMO_ROSTER` and `DEMO_STACK_DIR` to the main checkout's files.

## Unverified until the first take

- A chat on the balance line asking for verification by itself after a balance question.
- A pure chat saving its transcript to memory at close, and the extractor turning "large print" into a fact.
- Recall reaching the specialist in time (fetched in the background once verified) and the reply naming it.
- The console transcript showing "[customer ID withheld]" and "[date of birth withheld]" as the customer page does.
- The mux dropping the customer seat's still tail on "Chat ended".
- C2006 present on the live bank (`add-callers` run) and listed in the console's `CONSOLE_SIM_CUSTOMERS`.
- The balance reply naming a figure. The bank seeds customers and cards only, so a reply may read "zero pounds"; the spec's `BALANCE` check accepts the sentence "your balance is/of" (as everyday-requests), so a spoken zero does not stop the take, and the narration claims no figure.
