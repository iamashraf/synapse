# j5: Answers from approved documents

> Status: not recorded yet. The spec and `narration.json` are ready and pass a fixture dry run (no customer chat offline). No live take has run. Times, the video link and the timing notes are filled in after the first accepted take.

An admin uploads a short document with a topic, as a draft, and approves it. A customer who is not verified asks about it in chat, and the reply lists the document under Sources. A supervisor opens that answer, checks its citation and marks it Correct. The admin then sees search settings refuse a bad value, approves a new edition that replaces the first, and withdraws it. Four parts in order: the admin, the customer, the supervisor, the admin again. About 6 minutes (60 lines).

That is over the 3.5 minute target, with every E feature covered; it stays one demo. Size plan (owner ruling): the commit that adds the MP4 raises the cap to 6 MB for j5 and j6 only, in `scripts/check_demo_assets.py` and its guard test.

## Who it is for

- Risk reviewers: the assistant quotes only approved documents, each answer keeps the passage it relied on, and a person can review it.
- Admins: how a document goes from upload to searchable, how a new edition replaces an old one, and how to take one out of search.

## What it shows

| Chapter | Seat | Proof on screen | demo.md features |
|---|---|---|---|
| 1 Upload a draft | Admin (`demo-admin-1`) | Audience changed from "Verified callers only" to "Everyone", topic "Service" ticked, "is waiting for approval", the new row "Draft" with its topic | E1, E8 (topics, ADR 0111) |
| 2 Approve it | Admin | Preview marked "Document text, untrusted", "The agent cannot find this draft.", the typed name, "Approved. The knowledge agent can now find it." | E1 |
| 3 A customer asks | Customer | "Not yet verified", the question, a reply whose Sources names "Statements in large print, braille or audio" | E4 |
| 4 Check the answer | Supervisor (`demo-sup-1`) | The question's row with Outcome "Grounded", "What the agent said", "Citation: Pass", the document's passage marked "Cited" | E5 |
| 5 Review the answer | Supervisor | Verdict "Correct", Save review, "Review saved", the panel's "Latest review" reading Correct | E6 |
| 6 How many passages an answer reads | Admin | Policies, "Passages per answer (top-k)" set to 9, Save settings, "Passages per answer must be a whole number from 1 to 6.", the old value typed back | E3 |
| 7 A new edition | Admin | Second upload whose Preview says "five working days", Approve with "Replaces" set to the first, the dialog "... is withdrawn for good", "Approve and withdraw the old one", "Approved. <old> is withdrawn and the knowledge agent now finds this edition.", the old row "Withdrawn", its "Replaced by" link | E7 (editions, ADR 0112), E2 |
| 8 Withdraw a document | Admin | The new edition's Withdraw dialog ("The agent stops finding it at once. Answers already given keep their record."), "Withdraw document", "Withdrawn. The knowledge agent can no longer find it." | E2 |

The spec asserts each claim. Through the API it also checks that the top-k setting is unchanged after the refusal and that both editions end Withdrawn. It refuses the take if another document with the same title is approved, so Sources can only name this take's upload. No bank document covers this topic (`knowledge/docs/`).

Every click is inside a narrated beat (`n.show` or `n.point`). Bare lines are the cold open, the title, the close and the wait lines (approve, then the chat reply), each spoken only if the wait passes 3 s or 6 s. Two beats run more than one click: the second upload (file, Everyone, Service, Upload) and the old row (Documents, then the row). Each seat has its own narrator (`na`, `nc`, `ns`, `ne`).

## What it does not show

- A question asked before approval, or after the withdraw. The draft and withdrawn notes say the agent cannot find it; no take asks.
- The new edition quoted in a chat. The take checks the edition in the console only.
- A refused answer ("Not in my sources"), a rejected draft, and a document for verified callers only.
- A topic that limits a specialist. "Service" is ticked; General help, which answers here, searches every approved document, tagged or not (`synapse/workers/knowledge.py`). Only Products and loans is limited to its four topics.
- The audit rows for the approve, the withdraw and the review (`j6` shows the Audit log). A phone call.

## Chapters

Filled in after the take (first full frame of each chapter card).

| Time | Chapter |
|---|---|
| tbd | Upload a draft |
| tbd | Approve it |
| tbd | A customer asks |
| tbd | Check the answer |
| tbd | Review the answer |
| tbd | How many passages an answer reads |
| tbd | A new edition |
| tbd | Withdraw a document |

## Voices

Narrator only: Orpheus-3B (Canopy Labs, Apache 2.0, built on Llama 3.2), AI-generated. Lines are in [narration.json](narration.json). No caller audio.

## Demo data

Synapse Bank and its customers are fictional. A "Demo data" tag is on screen for the whole video. The documents and the question are public text with no digits in the body. Nobody is verified, so no customer ID, date of birth, code or card number is typed, shown or spoken, and there is no mute range. On the staff screens, call ids, trace ids and the document hash are cut to dots plus their last 4 characters as they enter the page. The Ids panel is never lit. Sources and the answer pills are 12 px; the spec zooms them (1.4 and 1.25).

## Prerequisites

- The live demo stack rebuilt from main with K1 and K2 (`deac4a8a`, ADR 0111 and 0112) and the answer review panel.
- Roster users `demo-admin-1` (admin) and `demo-sup-1` (supervisor) in `secrets/demo-roster.md` (or `DEMO_ROSTER`). The admin has no Answers page and the supervisor no Documents page, so the take changes seat on camera with a card.
- The customer page's Main line reaching General help for this question, with the knowledge service up.
- Narration clips made first (`scripts/demo_narration.sh j5-answers-from-documents`).

## What the take changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| Two documents, `large-print-<k>` and `large-print-<k+1>` | For good, both Withdrawn at the end | None. A withdrawn name is never reused, so each take picks the next free `k` itself |
| One answer record and its review ("Correct") | For good | None. The review panel has no undo |
| One chat | A call record and model calls | Book it in the demo spend ledger |

The spec touches only documents it uploaded in this take. Its `finally` block deletes their drafts and withdraws their approved copies by API, and logs both in `writes.json`. A take killed before `finally` can leave an approved copy with this title; the next take then refuses and names it. Withdraw it on its Documents page (or delete a leftover draft there), then retake. The top-k setting is never saved, so it needs no restore.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/j5-answers-from-documents
scripts/demo_narration.sh j5-answers-from-documents
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md perl -e 'alarm 1200; exec @ARGV' \
  npx playwright test -c demo/playwright.config.mjs --headed demo/j5-answers-from-documents.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/j5-answers-from-documents/j5-answers-from-documents-demo.mp4 \
  --seat admin=$D/admin.webm --seat customer=$D/customer.webm --seat supervisor=$D/supervisor.webm --seat editor=$D/editor.webm
python3 scripts/check_demo_assets.py
```

The `editor` seat is the admin's second part, recorded in its own browser window so each part is one video.

Dry run offline (no stack, no writes): start the fixture console (`cd synapse/console/web && npm run dev:shots`), then from `e2e/` run the spec with `DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174`. The customer chapter is skipped, the fixture answer "how much is a swift payment" stands in, and the fixture's `loan-rates-2025` is the edition replaced.

## Specs this replaces

Old specs 16 (upload and approve), 17 (search settings) and 18 (answers) were written but never recorded. They stay as source material.

## Take notes

| Take | Stack | Result |
|---|---|---|
| 1 (rehearsal, 2026-11-28) | b7ea2045b4b5 | Failed at chapter 2. The approve took about 20 s in the knowledge service (full index rebuild, 1 CPU). The page gives up after 10 s and shows "The result is not known. Check the document list before trying again." The document was approved anyway. `finally` withdrew `large-print-1` (checked by API); that withdraw also took about 19 s |

Blocked until approve and withdraw answer inside the page's 10 s limit (`DEFAULT_TIMEOUT_MS` in `synapse/console/web/src/api/client.ts`). Chapters 7 and 8 hit the same limit. Fixed in the spec: the document list is read from `documents`, not `items` (the start check and the clean up in `finally` would have thrown). The take also logs the chat's reply bubbles and shoots the Checks panel before it asserts "Citation: Pass".

## Unverified until the first take

The whole live path. The fixture dry run cannot check: Main line handing this question to General help on the first message, the reply's Sources and the Grounded outcome, the answer row appearing within a minute, the review panel on a live answer, the Replaces list naming the first edition (it lists approved uploads only), the "Replaced by" link, the edition banner text with a live id, and whether the chat panel and Sources read well at full zoom. The docs rule's outline approval step was skipped because this was prepared unattended.
