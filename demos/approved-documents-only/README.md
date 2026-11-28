# approved-documents-only

> Status: not recorded. The spec and `narration.json` are ready. No live take has run. Times are tbd.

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

None before the first take. Before a retake, do the Reset below: the first take's document stays approved and would answer the question asked before approval.

## State changed and clean up

| Change | Lasts | Clean up |
|---|---|---|
| One approved document `braille-statements-<word>` | **For good, searchable.** The spec never withdraws it | Optional: withdraw it (permanent, see Reset). Its name is never reused |
| One answer review (Correct) | For good | None. The review panel has no undo |
| Two chats (call records, model calls, answer records) | For good | Book them in the demo spend ledger |
| A draft, if the take stops before the approve | Removed | The spec's `finally` deletes this take's draft. It never deletes or withdraws anything else |

Each take uses a new name and title: `braille-statements-amber` with the title "Statements in braille or audio, Amber guide", then `birch`, `cedar` and so on. The spec takes the first word whose name is unused. Words, not digits: document titles pass the display masker and the loader's heading rule.

## Reset (before a retake)

1. Sign in as the admin. Open http://127.0.0.1:8900/knowledge/documents.
2. Open the approved row `braille-statements-<word>`. Press Withdraw, type its name, press Withdraw document.
3. Expect "Withdrawn. The knowledge agent can no longer find it." This cannot be undone.
4. If a `braille-statements-<word>` row reads Draft, open it and delete it.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/approved-documents-only
scripts/demo_narration.sh approved-documents-only
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md perl -e 'alarm 1200; exec @ARGV' \
  npx playwright test -c demo/playwright.config.mjs --headed demo/approved-documents-only.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/approved-documents-only/approved-documents-only-demo.mp4 \
  --seat admin=$D/admin.webm --seat customer=$D/customer.webm --seat approver=$D/approver.webm \
  --seat customer2=$D/customer2.webm --seat supervisor=$D/supervisor.webm
python3 scripts/check_demo_assets.py
```

The take log `$D/writes.json` lists the upload, the approve and the review.

## Demo data

Synapse Bank and its customers are fictional. A "Demo data" tag stays on screen. Nobody is verified, so no customer ID, date of birth or code is typed. The document body has no digits. On the staff pages, ids longer than 12 hex characters are cut to dots and their last 4.

## Not yet proven live

- What the reply says before approval. The code shows "Not in my sources" when the search falls below the gate floor (`synapse/workers/knowledge.py`). A bank document above the floor would give a Sources list without the draft instead. The spec handles all three outcomes and narrates the one on screen.
- Whether the first chat's answer is on the list as Refused. The `sv-before` line is said only when it is.
- The whole flow on this stack. The document and answer selectors come from j5's recorded take; the five-seat order is new.
