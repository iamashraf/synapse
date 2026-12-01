# withdraw-and-replace: a new edition retires the old one, a withdrawn document is gone

> Status: not recorded. Authored 2026-11-30 and never run: no live take, no fixture dry run. The spec and the narration are written against the current product. Times are filled in after the first accepted take.

An admin uploads the second edition of a guide and approves it as a replacement for the first, in one step. The first edition reads Withdrawn and "Replaced by" the second. A customer's answer names only the new edition. Then the admin withdraws the second edition too, and the same question finds nothing. Four seats, one video each: admin, customer, closer (the admin again), customer2. About 3 minutes, 27 narrated lines (246 words).

## Current product

Written against the current product (ADR 0112 editions, ADR 0078 withdraw). The plan's 1:30 is too short for four seats; the estimate here is about 3 minutes. Edition one is uploaded and approved off camera through the console API as the story's starting state.

## What it shows

| Chapter | On screen | Function ids |
|---|---|---|
| 1 A new edition | Edition one reads Approved; edition two uploaded for Everyone as a draft | KN4, KN5 |
| 2 Replaces | Open the draft, Approve, pick edition one in Replaces; the dialog says edition one "is withdrawn for good"; type the name; "Approved. ... is withdrawn and the knowledge agent now finds this edition." | KN5 |
| 3 The old edition | Edition one: "The agent cannot find this document. It was withdrawn." and the "Replaced by" fact | KN4, KN5 |
| 4 The customer asks | Customer: "Which branch has safe deposit boxes?" The reply names Riverside, not Harbour, with Sources | KN5 |
| 5 Withdraw | Admin: Withdraw, the dialog says it cannot be undone here, type the name, "Withdrawn. The knowledge agent can no longer find it." | KN4 |
| 6 Asked again | A new customer, the same question: "Not in my sources" | KN4 |

The spec asserts before the marker that no approved document about safe deposit boxes exists and no draft of the series is left. During the take it asserts edition two is a draft, then approved, with edition one withdrawn; the customer reply lists Sources, names Riverside and not Harbour; edition two is withdrawn; and the last reply has no sources.

## What it does not show

- Approving a first document: see [approved-documents-only](../approved-documents-only/README.md).
- The Answers page for the replaced answers.
- Reviving a withdrawn document. It cannot be: upload it again under a new name.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| Edition one approved, then withdrawn; edition two approved, then withdrawn. Names are never reused | For good | None. The next take uses the next free word (`safe-deposit-<word>-first` and `-second`) |
| Two chat answers (model calls) and two chat records | For good | None |

## Seats and logins

| Seat | Login (from `secrets/demo-roster.md`) | Window |
|---|---|---|
| Admin | The admin login | Console `/knowledge/documents` |
| Customer | None (anonymous chat) | Customer page |
| Closer | The admin login again (a second session) | Console |
| Customer2 | None | Customer page, a new browser |

## Prerequisites

- The live demo stack with the demo customer page and the knowledge service up.
- No approved document with "safe deposit" in its title, and no draft named `safe-deposit-*`. The spec refuses before any write otherwise.
- The admin login in `secrets/demo-roster.md`. The customer needs none.
- Narration clips: `scripts/demo_narration.sh withdraw-and-replace`.
- Nobody else runs a chat on General help during the take.

## Owner steps

1. Approve a permanent take: it leaves two Withdrawn documents and their answer records. A rehearsal without `DEMO_PERMANENT=1` stops after edition two is a draft and deletes both drafts.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/withdraw-and-replace
scripts/demo_narration.sh withdraw-and-replace
cd e2e && DEMO_CONFIRM=1 DEMO_PERMANENT=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md npx playwright test -c demo/playwright.config.mjs --headed demo/withdraw-and-replace.spec.mjs
cd .. && node scripts/demo_narrated_mux.mjs $D demos/withdraw-and-replace/withdraw-and-replace-demo.mp4 --seat admin=$D/admin.webm --seat customer=$D/customer.webm --seat closer=$D/closer.webm --seat customer2=$D/customer2.webm
python3 scripts/check_demo_assets.py
```

## Demo data

Synapse Bank and its customers are fictional. A "Demo data" tag stays on screen. The two editions are made-up notes with no digits in their text. Call and trace ids on the console are cut to dots plus their last 4 characters.
