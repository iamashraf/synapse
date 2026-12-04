# pdf-word-and-topics: PDF, Word and text uploads, and topics that limit the lines

> Status: not recorded. Authored 2026-11-30 and never run: no live take, no fixture dry run. The spec and the narration are written against the current product. Times are filled in after the first accepted take.

An admin uploads a PDF, a Word file and a text file as drafts, ticking the topics that decide which lines may find each one. The parser keeps their text. A customer then asks the same question on two lines, and only the line whose topics fit finds the answer. Two seats: admin, customer. About 1.75 minutes, 25 narrated lines (233 words).

## Current product

Written against the current product (ADR 0073 drafts, ADR 0111 topics, `docparse.py`). Topics are ticked at upload and only limit the Products and loans line (lending, mortgages, savings, cards); General help finds every approved document. Showing a topic's effect on a new upload needs an approval, and an approval is permanent. So this demo leaves every upload as a draft, deletes them again, and shows the effect with a guide the stack already has (`guide-opening-hours-contact`, topic Service). That guide's topic is the proof, not the uploads'. The plan's seats "admin, customer" are kept.

## What it shows

| Chapter | On screen | Function ids |
|---|---|---|
| 1 Upload three files | The File field hint (PDF, Word, Markdown or text); the PDF with Lending, the Word file with Mortgages, the text file with no topic; each "is waiting for approval" | KN2, KN3 |
| 2 The list | Three Draft rows; the Topics column | KN2 |
| 3 Read one | The Word file page: Sections, Characters, the preview with numbers hidden; Reject, "Rejected. The draft is deleted." | KN2 |
| 4 Topics at work | Customer: line Loans and rates, "When is a branch open on Saturday?" gives the refusal; line Branch hours and fees gives an answer with the Saturday hours | KN3 |

The spec asserts before the marker that the guide is approved for Everyone with no lending topic and that no draft of an earlier take is left. During the take it asserts every stored draft is a draft with its topic and has text, the Loans and rates reply is the refusal, and the Branch hours and fees reply gives the hours. The office files are built in the spec (`e2e/demo/kb-files.mjs`): no binary is committed, and a test (`e2e/tests/demo-kb-files.test.mjs`) reads them back through the product's own parser.

## What it does not show

- Approving an upload: see [approved-documents-only](../approved-documents-only/README.md).
- An upload with a topic answered on the Loans and rates line. It needs a permanent approval; the seeded `personal-loan` document (topic Lending) already does this in [everyday-requests](../everyday-requests/README.md).
- A refused file (encrypted, empty, over 2 MB, a name that breaks the rule).

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| Three drafts (`rate-sheet-<word>`, `mortgage-note-<word>`, `branch-note-<word>`), each deleted: one on camera, two by `finally` | Minutes | None. A take stopped early is cleaned by `finally`; a draft left by a crash is deleted on its Documents page and the next take refuses until then |
| Two chat answers (model calls) and two chat records | For good | None |

## Seats and logins

| Seat | Login (from `secrets/demo-roster.md`) | Window |
|---|---|---|
| Admin | The admin login | Console `/knowledge/documents` |
| Customer | None (anonymous chat) | Customer page |

## Prerequisites

- The live demo stack with the demo customer page and the knowledge service up.
- `guide-opening-hours-contact` is approved for Everyone and has no lending, mortgages, savings or cards topic (the same prerequisite as [everyday-requests](../everyday-requests/README.md)). The spec refuses before any write otherwise.
- The admin login in `secrets/demo-roster.md`. The customer needs none.
- Narration clips: `scripts/demo_narration.sh pdf-word-and-topics`.
- No other take runs a chat while this one does.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/pdf-word-and-topics
scripts/demo_narration.sh pdf-word-and-topics
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md npx playwright test -c demo/playwright.config.mjs --headed demo/pdf-word-and-topics.spec.mjs
cd .. && node scripts/demo_narrated_mux.mjs $D demos/pdf-word-and-topics/pdf-word-and-topics-demo.mp4 --seat admin=$D/admin.webm --seat customer=$D/customer.webm
python3 scripts/check_demo_assets.py
```

## Demo data

Synapse Bank and its customers are fictional. A "Demo data" tag stays on screen. Call and trace ids on the console are cut to dots plus their last 4 characters. The three uploads are made-up notes with no digits in their text.
