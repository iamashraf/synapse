# approved-documents-only

> Status: not accepted (2026-11-28). Take 1 passed every assertion and every frame matches its line, but it has 6.7 s of quiet while the second reply arrives (`wait-reply` to `reply-2`, chapter 4). Accepted takes have no stretch over 3 s outside cards. The take is kept outside the repo for the owner to judge: `~/synapse-run/demo-out/approved-documents-only/take1-not-accepted.mp4` (2:27, 2,665,977 bytes). Its document `braille-statements-amber` stays approved and its answer review (Correct) stays. A retake needs the Reset first. Times are tbd.

An admin uploads a short document about statements in braille, as a draft. A customer asks about it in chat, and the reply does not use the draft. The admin approves it. The customer asks the same question in a new chat, and Sources now names the document. A supervisor opens that answer, sees its citation check and passage, and marks it Correct.

## Seats

The mux plays one video per seat, in this order.

| Seat | Login | Video |
|---|---|---|
| Admin | `demo-admin-1` (admin) | `admin.webm` |
| Customer | None (customer page) | `customer.webm` |
| Approver (the admin again) | `demo-admin-1`, a second session | `approver.webm` |
| Customer, new chat | None | `customer2.webm` |
| Supervisor | `demo-sup-1` (supervisor) | `supervisor.webm` |

## Chapters

| Chapter | Seat | Proof on screen (each asserted by the spec) | Function ids | Time |
|---|---|---|---|---|
| Open | Admin | Title cards | | tbd |
| 1 Upload a draft | Admin | "Policy documents the knowledge agent may quote.", audience changed from "Verified callers only" to "Everyone", "is waiting for approval", the row "Draft", "The agent cannot find this draft." | KN1 | tbd |
| 2 Ask before approval | Customer | The question, then one of: the tag "Not in my sources", a Sources list without the draft's title, or no Sources list. The narrator says only the one on screen | KN1, KN6 | tbd |
| 3 Approve it | Approver | Approve, "becomes searchable now for Everyone", the typed name, "Approved. The knowledge agent can now find it." | KN1 | tbd |
| 4 Ask again | Customer, new chat | The same question, a reply whose Sources names the document's title | KN6 | tbd |
| 5 Check and review | Supervisor | Answers page; the first answer "Refused" (said only when it is); the second "Grounded"; "Citation: Pass"; the document's passage "Cited"; verdict Correct, "Review saved", "Latest review" Correct | KN7, KN8 | tbd |

Off camera, the spec checks by API that the stored draft has this take's title and audience, that the document is approved after the click, that no answer of the first chat cites the document, and that the second chat's answer has status `cited` and cites it.

## What it does not show

- Withdraw, editions, upload topics and search settings (KN4, KN5, KN3, KN9).
- A document for verified callers only, a rejected draft, the audit rows.
- A voice call.

## Prerequisites

- The live demo stack (`STACK_DEMO=1`) with the knowledge service up. The customer page's Main line reaches General help for this question (j5's recorded take).
- Roster file `secrets/demo-roster.md` (or `DEMO_ROSTER`) with the admin and supervisor logins.
- Narration clips: `scripts/demo_narration.sh approved-documents-only`.
- No other chat starting on the stack during the take. The spec reads each chat's id from the live call list and stops if two new calls appear.
- No approved document whose title mentions braille, and no draft left from an earlier take. The spec checks both before any write and refuses with the step to take.

## Owner steps

Before a retake, do the Reset below: take 1's document `braille-statements-amber` is approved and would answer the question asked before approval. The spec refuses until it is withdrawn. The next take then uses `braille-statements-birch` (a withdrawn name is never reused).

## State changed and clean up

| Change | Lasts | Clean up |
|---|---|---|
| One approved document `braille-statements-<word>` (take 1: `amber`) | **For good, searchable.** The spec never withdraws it | Optional: withdraw it (permanent, see Reset). Its name is never reused |
| One answer review (Correct) | For good | None. The review panel has no undo |
| Two chats (call records, model calls, answer records) | For good | Book them in the demo spend ledger. Each rehearsal adds two more; their pre-approval answers list as Refused (four braille rows after rehearsals 1 and 2 and take 1) |
| A rehearsal (no `DEMO_APPROVE`) | One upload, deleted again in `finally`; no approve, no review | None |
| A draft, if the take stops before the approve | Removed | The spec's `finally` deletes this take's draft. It never deletes or withdraws anything else |

Each take uses a new name and title: `braille-statements-amber` with the title "Statements in braille or audio, Amber guide", then `birch`, `cedar` and so on. The spec takes the first word whose name is unused. Words, not digits: document titles pass the display masker and the loader's heading rule.

## Takes

| Run | Result |
|---|---|
| Rehearsal 1 (no `DEMO_APPROVE`) | Passed to the cancelled approve. The mux stopped: the customer2 and supervisor seats had no narration cue. Rehearsal mode now asks again in customer2 and says `sv-list` on the supervisor seat |
| Rehearsal 2 (no `DEMO_APPROVE`) | Passed. All five seats muxed in order: admin, customer, approver, customer2, supervisor. Both replies "Not in my sources"; the draft was deleted again |
| Take 1 (`DEMO_APPROVE=1`) | Passed, not accepted: 6.7 s quiet before `reply-2` while the sourced answer came (a rehearsal's second chat is a fast refusal, so it never showed this wait). Before approval: "Not in my sources"; after: Sources "Statements in braille or audio, Amber guide, effective 28 November 2026", Citation: Pass, passage Cited, review Correct. Chats ..f65d (before) and ..0fd0 (after) |

Fix for the retake (not written: the spec refuses while amber is approved, so it cannot be rehearsed): j5's pattern, a second wait line said only when no reply has come 2 s after `wait-reply`, for example one naming the on-screen hand-off "Sure, I'll put you through to the team for general questions about the bank."

## Reset (before a retake)

1. Sign in as the admin. Open http://127.0.0.1:8900/knowledge/documents.
2. Open the approved row `braille-statements-<word>`. Press Withdraw, type its name, press Withdraw document.
3. Expect "Withdrawn. The knowledge agent can no longer find it." This cannot be undone.
4. If a `braille-statements-<word>` row reads Draft, open it and delete it.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/approved-documents-only
scripts/demo_narration.sh approved-documents-only
# rehearsal first: no approve, no review, the draft is deleted again
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md perl -e 'alarm 1200; exec @ARGV' \
  npx playwright test -c demo/playwright.config.mjs --headed demo/approved-documents-only.spec.mjs
# the take: the same with DEMO_APPROVE=1 (approves the document and saves the review for good)
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/approved-documents-only/approved-documents-only-demo.mp4 \
  --seat admin=$D/admin.webm --seat customer=$D/customer.webm --seat approver=$D/approver.webm \
  --seat customer2=$D/customer2.webm --seat supervisor=$D/supervisor.webm
python3 scripts/check_demo_assets.py
```

The take log `$D/writes.json` lists the upload, the approve and the review.

## Demo data

Synapse Bank and its customers are fictional. A "Demo data" tag stays on screen. Nobody is verified, so no customer ID, date of birth or code is typed. The document body has no digits. On the staff pages, ids longer than 12 hex characters are cut to dots and their last 4.

## Proven live by take 1

- Before approval the reply was tagged "Not in my sources" (all three runs).
- The first chat's answer is listed as Refused, so `sv-before` is said.
- The whole flow and the five-seat order. Only the length of the sourced reply's wait is still open (see Takes).
