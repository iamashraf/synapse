# everyday-requests

> Status: not recorded. Take 1 (rec-b4, 2026-11-28) failed on a spec check, not the product: the balance reply read "Your balance is zero pounds." and the spec waited for a digit or "[number withheld]". The check now matches the sentence ("Your balance is ..."); that fix is unrun. The Balance line blocker is fixed (front door v007, lost_card v007): rehearsal 1 ran all four chapters. Cy Demo (C2003) has no bank accounts, so the true balance is 0.00; it shows as "zero" or "[number withheld]" (see Takes). Times are tbd.

A customer asks three everyday things in chat, each on its own line: Saturday opening hours, a personal loan rate and a balance. The hours and the rate come from approved documents, with Sources under each reply. The balance comes only after the customer proves who they are. A supervisor then opens the rate answer on the Answers page and sees its citation check and the passage it used.

## Seats

| Seat | Login | Video |
|---|---|---|
| Customer | None (customer page) | `customer.webm` |
| Supervisor | `demo-sup-1` (supervisor) | `supervisor.webm` |

An admin login (`demo-admin-1`) is also used, off camera, for one read of the Documents list before the take.

## Chapters

| Chapter | Seat | Proof on screen (each asserted by the spec) | Function ids | Time |
|---|---|---|---|---|
| Open | Customer | Title cards | | tbd |
| 1 Opening hours | Customer | The line chooser, line "Branch hours and fees", the question, a reply with a 9 (or "nine") and a Sources list | CU1, CU2, CU9, KN6 | tbd |
| 2 A loan rate | Customer | "Start a new chat", line "Loans and rates", "What is the lowest interest rate on a personal loan?", a reply with one rate as a percentage (6.4%) and a Sources list | CU9, KN6 | tbd |
| 3 A balance | Customer | Line "Balance and recent activity", "[customer ID withheld]", "[date of birth withheld]", the Demo phone (code blurred), "We have confirmed it is you", no balance before that, then "Your balance is ..." (the amount as written or withheld; it is never narrated) | CU3, CU4, CU8 | tbd |
| 4 Check the answers | Supervisor | Answers page, the hours and rate rows "Grounded", "Citation: Pass", a passage marked "Cited" | KN7 | tbd |

Off camera, the spec also checks by API that the hours chat and the rate chat each have an answer record with status `cited`. It checks that no typed secret or code is echoed in the chat.

## Takes

| Run | Result |
|---|---|
| Rehearsal 1 | Stopped at chapter 3: the Balance line's front door said it can't look up balances. The plain rate question listed all four bands, every amount masked (`£[number withheld]`), so the question now asks for the lowest rate |
| Rehearsal 2 | Stopped at chapter 2: "a ten thousand pound personal loan" got "Not in my sources" |
| Rehearsal 3 | Chapters 1 and 2 clean ("9am to 1pm", "6.4%", Sources). Stopped at chapter 3 again: "I can't check balances from here", even with "I can confirm who I am" |
| rec-b4 probe | After front door v007 and lost_card v007: ID, date of birth and code on the front door, then "I'll put you through to the team for cards, balances and recent transactions", then "Your balance is [number withheld] pounds." |
| rec-b4 rehearsal 1 | Passed, all four chapters. 9.0 s with no narration while the front door wrote its ID question: the line `wait-id` now fills it |
| rec-b4 take 1 | Failed in chapter 3 on the spec's balance check: the reply read "Your balance is zero pounds." (true: Cy Demo has no accounts). Not accepted. The check and `balance-reply` no longer depend on how the amount is written |

## What it does not show

- A dispute or a person taking a chat (a-person-takes-over).
- Memory across chats (it-remembers-you).
- Reviewing an answer (approved-documents-only).
- The recent-activity list, a voice call, a real bank.

## Prerequisites

- The live demo stack (`STACK_DEMO=1`) with chat verification and the demo phone (`deploy/compose.demo.yaml`).
- Roster file `secrets/demo-roster.md` (or `DEMO_ROSTER`) with the admin and supervisor logins.
- Seeded callers file `.secrets/demo/seed-callers.env` with Cy Demo (C2003). Change with `DEMO_PERSONA`.
- Narration clips: `scripts/demo_narration.sh everyday-requests`.
- No other chat starting on the stack during the take. The spec reads each chat's id from the live call list and stops if two new calls appear.
- Two documents approved for Everyone. See Owner steps.

## Owner steps

The answers need two bank documents in the knowledge base. The spec refuses before the first frame, and names what is missing, when either is not approved for Everyone or `personal-loan` lacks the topic Lending.

| Document id | Source file | Topic to tick |
|---|---|---|
| `guide-opening-hours-contact` | `knowledge/docs/guide-opening-hours-contact.md` | Service |
| `personal-loan` | `knowledge/docs/personal-loan.md` | Lending (needed: the Loans and rates line searches only tagged lending, mortgage, savings and card documents) |

Check first. Sign in as the admin and open http://127.0.0.1:8900/knowledge/documents. If both rows read Approved, nothing is needed.

Otherwise, per document:

1. Make an upload copy without the front matter. The upload adds its own front matter, and a second block is refused ("needs exactly one '# ' title"). Both files have six front matter lines:
   ```sh
   mkdir -p /tmp/kb-upload
   tail -n +7 knowledge/docs/personal-loan.md > /tmp/kb-upload/personal-loan.md
   tail -n +7 knowledge/docs/guide-opening-hours-contact.md > /tmp/kb-upload/guide-opening-hours-contact.md
   ```
   Keep the file name: it becomes the document id.
2. On the Documents page, choose the file, set "Who may hear it" to Everyone, tick the topic from the table, press Upload as draft.
3. Open the new Draft row, press Approve, type the document id, press Approve.
4. Expect "Approved. The knowledge agent can now find it."

An upload of a name that already exists is refused ("already exists"). That means the document is already in the store; check its status and audience on its page instead.

Approval is permanent in practice. Withdraw takes a document out of search for good, and its name is never reused.

## State changed and clean up

| Change | Lasts | Clean up |
|---|---|---|
| Three chats (call records, model calls, answer records) | For good | Book them in the demo spend ledger |
| One verified chat as Cy Demo | A memory job may save an episode or facts for Cy Demo | None needed for this demo. The owner's usual erase and reseed of C2001 to C2003 clears it |
| Documents, settings, bank data | Unchanged | None. The balance is read only |

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/everyday-requests
scripts/demo_narration.sh everyday-requests
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md perl -e 'alarm 1200; exec @ARGV' \
  npx playwright test -c demo/playwright.config.mjs --headed demo/everyday-requests.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/everyday-requests/everyday-requests-demo.mp4 \
  --seat customer=$D/customer.webm --seat supervisor=$D/supervisor.webm
python3 scripts/check_demo_assets.py
```

## Demo data

Synapse Bank and its customers are fictional. A "Demo data" tag stays on screen. Cy Demo's ID and date of birth are read from the seeded callers file at run time, typed into the private field (dots) and never printed. The one-time code is blurred as it is drawn. On the staff page, ids longer than 12 hex characters are cut to dots and their last 4.

## Not yet proven live

- The line radios, the end-and-new-chat beat and the Sources wait come from the old j9 spec, which was never recorded. The verification steps come from j1, the Answers page steps from j5 (both recorded).
- The stored question on the Loans and rates line. The spec finds each row by the stored question of that chat's answer record, so a rephrased question still matches.
- Whether the Loans and rates reply cites `personal-loan` or another lending document. The spec asserts only that a passage is Cited.
