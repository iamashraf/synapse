# j5: Answers from approved documents

> Status: recorded 2026-11-28 on the live demo stack (app image 7d2c2d36817c, main ec2a3e54), take 9, reviewed frame by frame at every cue (+1.5 s and +3.5 s). Video: [j5-answers-from-documents-demo.mp4](j5-answers-from-documents-demo.mp4), 5 min 21 s, 5.2 MB (5,162,452 bytes). Narration is AI-generated and nobody has listened to it yet; the owner should listen once.

An admin uploads a short document with a topic, as a draft, and approves it. A customer who is not verified asks about it in chat, and the reply lists the document under Sources. A supervisor opens that answer, checks its citation and marks it Correct. The admin then sees search settings refuse a bad value, approves a new edition that replaces the first, and withdraws it. Four parts in order: the admin, the customer, the supervisor, the admin again. 5 min 21 s (59 lines, 606 words).

That is over the 3.5 minute target, with every E feature covered; it stays one demo. The MP4 is 5.2 MB, so `scripts/check_demo_assets.py` allows 6 MB for j5 (and j4 and j7); every other demo keeps 4 MB.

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
| 7 A new edition | Admin | Second upload whose Preview says "five working days", Approve with "Replaces" set to the first, the dialog "... is withdrawn for good", "Approve and withdraw the old one", "Approved. <old> is withdrawn and the knowledge agent now finds this edition.", the old edition reading "Withdrawn", its "Replaced by" link | E7 (editions, ADR 0112), E2 |
| 8 Withdraw a document | Admin | The new edition's Withdraw dialog ("The agent stops finding it at once. Answers already given keep their record."), "Withdraw document", "Withdrawn. The knowledge agent can no longer find it." | E2 |

The spec asserts each claim. Through the API it also checks that the top-k setting is unchanged after the refusal and that both editions end Withdrawn. It refuses the take if another document with the same title is approved, so Sources can only name this take's upload. No bank document covers this topic (`knowledge/docs/`).

Every click is inside a narrated beat (`n.show` or `n.point`). Bare lines are the cold open, the title, the close and the wait lines for the chat reply (the second only if no reply is in 2 s after the first). Two beats run more than one click: the second upload (file, Everyone, Service, Upload) and the old edition (Documents, then its row). The approve answers at once, so no line waits for it. Each seat has its own narrator (`na`, `nc`, `ns`, `ne`).

## What it does not show

- A question asked before approval, or after the withdraw. The draft and withdrawn notes say the agent cannot find it; no take asks.
- The new edition quoted in a chat. The take checks the edition in the console only.
- A refused answer ("Not in my sources"), a rejected draft, and a document for verified callers only.
- A topic that limits a specialist. "Service" is ticked; General help, which answers here, searches every approved document, tagged or not (`synapse/workers/knowledge.py`). Only Products and loans is limited to its four topics.
- The audit rows for the approve, the withdraw and the review (`j6` shows the Audit log). A phone call.

## Chapters

First frame of each chapter card in the accepted take.

| Time | Chapter |
|---|---|
| 0:27 | Upload a draft |
| 1:08 | Approve it |
| 1:42 | A customer asks |
| 2:19 | Check the answer |
| 2:51 | Review the answer |
| 3:08 | How many passages an answer reads |
| 3:38 | A new edition |
| 4:38 | Withdraw a document |

## Voices

Narrator only: Orpheus-3B (Canopy Labs, Apache 2.0, built on Llama 3.2), AI-generated. Lines are in [narration.json](narration.json). No caller audio.

## Demo data

Synapse Bank and its customers are fictional. A "Demo data" tag is on screen for the whole video. The documents and the question are public text with no digits in the body. Nobody is verified, so no customer ID, date of birth, code or card number is typed, shown or spoken, and there is no mute range. On the staff screens, call ids, trace ids and the document hash are cut to dots plus their last 4 characters as they enter the page. The Ids panel is never lit. Sources and the answer pills are 12 px; the spec zooms them (1.4 and 1.25).

## Prerequisites

- The live demo stack rebuilt from main `ec2a3e54` or later: K1 and K2 (ADR 0111 and 0112), the answer review panel, an approve and withdraw that answer in under a second, and the answer row written when the chat ends.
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
node scripts/demo_narrated_mux.mjs $D $D/take.mp4 \
  --seat admin=$D/admin.webm --seat customer=$D/customer.webm --seat supervisor=$D/supervisor.webm --seat editor=$D/editor.webm
# cut the silent end card 2 s after the last line ends (take 9: 320.5 s)
ffmpeg -i $D/take.mp4 -t 320.5 -c copy -movflags +faststart demos/j5-answers-from-documents/j5-answers-from-documents-demo.mp4
python3 scripts/check_demo_assets.py
```

The `editor` seat is the admin's second part, recorded in its own browser window so each part is one video.

Dry run offline (no stack, no writes): start the fixture console (`cd synapse/console/web && npm run dev:shots`), then from `e2e/` run the spec with `DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174`. The customer chapter is skipped, the fixture answer "how much is a swift payment" stands in, and the fixture's `loan-rates-2025` is the edition replaced.

## Specs this replaces

Old specs 16 (upload and approve), 17 (search settings) and 18 (answers) were written but never recorded. They stay as source material.

## Screen checks at 1280 by 720

Read from frames at each cue plus 1.5 s and plus 3.5 s of the accepted take.

- The Documents table is wider than the page at 1280 (1279 px in a 1032 px frame), so its Status column is cut ("Withdra...") and a lit row's ring runs off the right edge. The take lights a cell or a pill instead: the new row's Draft pill, the new edition's name cell, and for the old edition its own header, where the name and the Withdrawn pill read in full.
- The supervisor's chapters and the edition dialogs read in full. Dialogs are native modals above the spotlight: they show undimmed with no ring.
- Quiet over 3 s comes only at chapter cards (the 2.4 s card included): 3.6 s at 0:27, 4.0 s at 1:08, 3.7 s at 1:42, 4.0 s at 2:51, 3.5 s at 3:08, 4.3 s at 3:38, 4.0 s at 4:38 (`silencedetect`, -45 dB). j7's cards run 3.2 to 3.9 s. Elsewhere no stretch passes 3 s (the longest is 3.0 s, before the reply); the smallest gap between lines is 1.1 s.
- The video ends 2 s after the last line, on the end card. The mux output runs about 7 s longer on the silent end card, so the committed file is cut with `ffmpeg -t 320.5 -c copy` (see Reproduce).

## Take notes

Nine live takes on 2026-11-28, one at a time. Every take ended with both of its documents Withdrawn (checked by API), so `large-print-1` to `large-print-16` are used. No owner document was touched.

| Take | Stack | Result |
|---|---|---|
| 1 to 3 | b7ea2045b4b5 | Rehearsals. Approve and Withdraw took about 20 s (a full index rebuild) and the page gave up at 10 s with "The result is not known"; the answer row appeared 4 to 5 min after End chat. Take 3 passed every chapter with the approve wait bypassed off camera |
| 4 | 7d2c2d36817c | Rehearsal on the fixed stack: passed, no gap over 3 s. Frames: the banner light cut its second line, the top-k light drifted when the refusal cleared |
| 5 | 7d2c2d36817c | Passed; 4.0 s quiet in the old-row beat, 3.0 s after the old value, a light left on the old link's place after the click |
| 6 | 7d2c2d36817c | Passed; the old row's Status was cut to "Withdra" (the table is wider than 1280) |
| 7 | 7d2c2d36817c | Passed; scrolling the table to show Status cut the names instead, and the Save settings light drifted when the refusal pushed the button down |
| 8 | 7d2c2d36817c | Passed and read well, but the new row and the new edition's row were lit whole, so their rings ran off the right edge; the cards at 3:38 and 4:38 were quiet 4.4 and 4.6 s |
| 9 | 7d2c2d36817c | Accepted. Every cue frame reads, no ring leaves the screen, quiet over 3 s only at chapter cards |

On the fixed stack the approve, edition approve and withdraw showed their banners at once in every take (18 of 18 clicks, none "The result is not known"), and the answer row was there before the supervisor's part began (the spec reloads for up to 60 s off camera). The customer's reply opened without an uncited sentence in every take, so "Citation: Pass" held and two passages of the document were Cited. Sources shows one entry for the document although two of its passages were cited, so the grouping by document is exercised. The first reply of one chat in eight (take 2, before the fix) was "Sorry, I'm having trouble getting an answer" (Main line first token 4.502 s against a 4.5 s deadline); takes 3 to 9 had none. Take 9's reply: "Yes, any customer can ask for statements in braille, and there is no charge for it. ... arrives within ten working days. ... That's from our Statements in large print, braille or audio document, effective 28 November 2026."

Fixed in the spec while recording: the document list is read from `documents`, not `items` (the start check and the clean up in `finally` threw); the whole banner is lit, not its bold title; the top-k field is lit with a 4 px ring and lit again after it moves; lights are released before a click that changes the page or the layout; the topic's label is lit, not its 13 px box; table rows are never lit whole; the reply and Sources are scrolled clear of the fold; the second chat wait line comes after 2 s; the approve wait line is gone. Narration changed for one line (`ed-old`); `wait-approve` was removed.
