# j5: Answers from approved documents

> Status: recording pending. The spec and `narration.json` are ready; no take has run. Times, the video link and the timing notes are filled in after the first accepted take.

An admin uploads a short document as a draft and approves it. A customer who is not verified asks about it in chat, and the reply lists the document under Sources. A supervisor then opens that answer and sees the cited passage. About 3.5 minutes, narrated, three screens in order: the admin's, the customer's, the supervisor's.

## Who it is for

- Risk reviewers: the assistant quotes only approved documents, and each answer keeps the passage it relied on.
- Admins: how a new document goes from upload to searchable.

## What it shows

| Chapter | Seat | Proof on screen |
|---|---|---|
| Upload a draft | Admin | Audience changed from "Verified callers only" to "Everyone", "is waiting for approval", the new row marked "Draft" |
| Approve it | Admin | The Preview marked "Document text, untrusted", "The agent cannot find this draft.", the typed name in the confirm dialog, "Approved. The knowledge agent can now find it." |
| A customer asks | Customer | "Not yet verified", the question, a reply whose Sources names "Statements in large print, braille or audio" |
| Check the answer | Supervisor | The question's row on Answers with outcome "Grounded", "What the agent said", "Citation: Pass", the document's passage marked "Cited" |
| Close | Supervisor | Recap, then the end card |

The spec asserts each claim the narration makes. It refuses the take if a document with the same title is already approved, so Sources can only name this take's upload. No bank document covers this topic (`knowledge/docs/`).

## What it does not show

- Search settings (how many passages an answer reads). Old demo 17 covered them; they belong in the docs.
- A question asked before approval. The draft panel says the assistant cannot find a draft; the take does not test it.
- A refused answer ("Not in my sources"), a rejected draft, and a document for verified callers only.
- Marking an answer Correct or Incorrect. The row stays "Unreviewed"; the console has no review action yet.
- The audit log entry for the approval (`j6`), and a phone call.

## Chapters

Filled in after the take (first full frame of each chapter card).

| Time | Chapter |
|---|---|
| tbd | Upload a draft |
| tbd | Approve it |
| tbd | A customer asks |
| tbd | Check the answer |

## Voices

Narrator only: Orpheus-3B (Canopy Labs, Apache 2.0, built on Llama 3.2), AI-generated. Lines are in [narration.json](narration.json). No caller audio.

## Demo data

Synapse Bank and its customers are fictional. A "Demo data" tag is on screen for the whole video. The document and the question are public text with no digits. Nobody is verified, so no customer ID, date of birth, code or card number is typed, shown or spoken, and there is no mute range. On both staff screens, call ids, trace ids and the document hash are cut to dots plus their last 4 characters as they enter the page. The Ids panel is never lit.

Sources and the answer pills are 12 px; the spec zooms them (1.4 and 1.25) with a constructed stylesheet.

## Timing notes

Filled in after the take. Known waits: approving rebuilds the search index, and the reply to the question takes model time. Wait lines cover each, then the caption clears so none stays up over 10 s. The spec does not ask again on camera: a reply without sources fails the take.

## Reproduce

Needs the live stack with the knowledge service, the documents API, and the main line reaching General help (it searches every approved document). The take changes live state for good: the console cannot withdraw an approved document, so each take leaves `demo-accessible-statements` approved in the knowledge volume. It spends model calls for one chat and leaves one answer record.

Before a re-take, the owner deletes `demo-accessible-statements.md` from the knowledge service's approved folder (`/data/approved` in the container) and restarts that service, which rebuilds its index at start. Otherwise the spec refuses and changes nothing. A leftover draft from a failed take is deleted by the spec.

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
scripts/demo_narration.sh j5-answers-from-documents
cd e2e && DEMO_CONFIRM=1 perl -e 'alarm 900; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/j5-answers-from-documents.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/j5-answers-from-documents
node scripts/demo_narrated_mux.mjs $DEMO_OUT/j5-answers-from-documents demos/j5-answers-from-documents/j5-answers-from-documents-demo.mp4 \
  --seat admin=$DEMO_OUT/j5-answers-from-documents/admin.webm --seat customer=$DEMO_OUT/j5-answers-from-documents/customer.webm \
  --seat supervisor=$DEMO_OUT/j5-answers-from-documents/supervisor.webm
```

Unverified until the first take: the whole path. Old demos 16 (upload and approve) and 18 (Answers page) were written but never recorded. Also unverified: whether the main line hands this question to General help on the first message, and whether the chat panel and Sources read well at full zoom.
