# Failed check and unlock

> Status: not recorded. The spec and `narration.json` are ready; nothing has run against the live stack. Times are filled in after the first accepted take.

Wrong dates of birth lock a customer's date check, and the customer is never told. Even the right date then gets the same "That didn't match" line. A supervisor checks the customer on Customer locks, lifts the lock after typing the ID twice, and in a new chat the customer gets the one-time code and is verified.

Three seats in turn, narrated, about 2 minutes: 26 lines, three chapter cards, and a few assistant replies.

## The rule it shows

| Limit | Value | Source |
|---|---|---|
| Wrong dates per chat | 3, then "I couldn't confirm who you are, so I can't continue with that request." | `callstate/app.py` `MAX_DOB_FAILURES`, `workers/chat_verify.py` |
| Wrong dates per customer | 5 in a rolling day, then locked | `callstate/app.py` `MAX_DOB_FAILURES_PER_CUSTOMER, DOB_WINDOW` |
| How the lock ends | Only a staff unlock. It never lapses (only a PIN lock ends after 24 hours) | `callstate/app.py` `admin_dob_unlock`; Customer locks footer |
| What the customer sees | The same retry line as a wrong date: the lock is silent | `callstate/app.py` `dob_miss` |

Every failed check counts toward the 5 a day, from any chat, call or take. A lock needs the staff unlock.

## Seats

| Seat | Who | Video |
|---|---|---|
| customer | Caller page, Bo Demo (C2002), chat 1 | `customer.webm` |
| supervisor | Console, `demo-sup-1`, Customer locks | `supervisor.webm` |
| customer2 | A fresh browser, the same customer, chat 2 | `customer2.webm` |

Off camera before seat 1, the spec makes the lock: up to three chats on the same line, each typing a fixed wrong date up to three times, until the lock API says `dob_locked: true` (old `j4-lock-prep`). It skips this when the lock is already on. Their videos (`prep-*.webm`) are not used. The chapter 1 card and its line say so.

## Chapters

| Time | Chapter | Seat | On screen | Function ids |
|---|---|---|---|---|
| tbd | Open | customer | Title card, the rule card | |
| tbd | 1 Locked out | customer | Line "Balance and recent activity", the question, the Customer ID as dots, a wrong date, "That didn't match. Please type your date of birth once more.", the date on file, the same line, "Not yet verified", Chat ended | CU3 |
| tbd | 2 Lift the lock | supervisor | "Customer locks", the ID (blurred) and Check, "Date of birth" with "Locked", Unlock, "Type the customer ID again", "This is recorded in the audit log.", Unlock, "Unlocked." | SV12 |
| tbd | 3 Through | customer2 | A new chat, the same ID and date, the demo phone (code blurred), "We have confirmed it is you", the end card | CU3, CU4 |

The spec asserts every narrated claim: the lock before chat 1 (lock API), the exact retry line for both dates, no demo phone and no verification after the date on file, no "lock" in the chat, the lock still on after chat 1, "Locked" and not "Not locked", the audit sentence, "Unlocked." and `dob_locked: false`, then the code, "We have confirmed it is you" and no typed value echoed.

## The date on file

C2002's seed file date never matches: the seed stores the hash of a decoy date instead (`synapse/callstate/demo_seed.py` `DECOY_DOB`, `tests/test_chat_verify.py` `test_decoy_c2002_still_misses_with_a_contact`). That decoy is the date the bank holds, so the spec reads it from `demo_seed.py` at run time and types it as "the date on file". It is never printed, captioned or spoken, and the field shows dots.

## What it does not show

- The five wrong dates that make the lock: they run off camera, before chapter 1.
- A PIN lock, or the 24-hour PIN lapse.
- A refused unlock (a supervisor who handled this customer's call). Nobody handles C2002's chats here.
- The balance: chat 2 ends at "We have confirmed it is you".
- Who may unlock beyond the supervisor role, or the audit rows themselves.

## Prerequisites

- The live demo stack (`STACK_DEMO=1`) with `SYNAPSE_CHAT_VERIFY=1` and the customer bundle built with the demo phone (`VITE_DEMO_PHONE=1`).
- C2002 seeded with a DOB pepper (`DOB_PEPPER_FILE`), else no hash is stored and every date misses, the right one too.
- Narration clips: `scripts/demo_narration.sh failed-check-and-unlock`.

## Owner steps and take order

1. Record after `pin-on-the-keypad` (CX04, the plan's order), which also uses C2002 but never its date check.
2. No erase or reseed is needed. A full take leaves C2002 unlocked with an empty failure log: the unlock clears it, and the verified chat clears it again.
3. A failed take may leave C2002 locked. The next take then skips the prep. To lift it by hand: Customer locks as `demo-sup-1`.
4. Sign `demo-sup-1` out elsewhere if the console limits sessions. The spec signs it in twice (API and page).

## State it changes and cleanup

| Change | Lasts | Cleanup |
|---|---|---|
| Wrong-date rows and one lock for C2002 | Until the unlock in chapter 2 | The take lifts it |
| One unlock, audited (`dob_unlock`) | For good | None |
| Up to five chat records (prep and the two chats) | For good | None |
| Model calls: about one per chat, plus the replies after chat 2 verifies | | Book them in the demo spend ledger |

No bank write: the balance line is read only, and the spec ends chat 2 once it is verified.

## Takes

| Run | Result |
|---|---|
| not recorded yet | |

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/failed-check-and-unlock
scripts/demo_narration.sh failed-check-and-unlock
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md perl -e 'alarm 1500; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/failed-check-and-unlock.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/failed-check-and-unlock/failed-check-and-unlock-demo.mp4 \
  --seat customer=$D/customer.webm --seat supervisor=$D/supervisor.webm --seat customer2=$D/customer2.webm
python3 scripts/check_demo_assets.py
```

From a git worktree, set `DEMO_CALLERS` and `DEMO_ROSTER` to the main checkout's files. There is no fixture dry run: the spec opens the live caller page.

## Before recording: UNVERIFIED

- The chat path accepting `DECOY_DOB` for C2002 once unlocked. Source says yes (`do_chat_verify_start` compares the typed date's hash with the stored one), and no test or take has done it.
- The Balance line asking for verification by itself after the balance question (as in `it-remembers-you`, also unverified live).
- The bot text equal to the retry line exactly (`.msg.bot .b` inner text), for both dates.
- The "Unlocked." banner as a `status` role (`ui/Banner.tsx`: tone verified gives `status`).
- The Customer locks screen live: its selectors come from source and old j4 chapter 7, which never ran as a take.
- Whether the separation-of-duties check (`not_own_customer`) refuses `demo-sup-1` for C2002 (it should not: nobody handled C2002's chats).
- That no chat text contains "lock" (the spec asserts it; a model reply could trip it).
