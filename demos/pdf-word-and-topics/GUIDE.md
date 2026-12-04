# Pdf word and topics: do it by hand

These steps repeat the demo by hand with three small files and two browser windows. Addresses are from [demo.md](../demo.md#addresses).

## Before you start

- The demo stack is up with the demo customer page.
- Make three files with no digits in their text: a PDF `rate-sheet-amber.pdf` (print a one-paragraph note to PDF), a Word file `mortgage-note-amber.docx` with a Title and one paragraph, and `branch-note-amber.txt`. Names are lowercase letters, digits and dashes.
- Sign in as the admin (`secrets/demo-roster.md`).

## Steps

1. Open http://127.0.0.1:8900/knowledge/documents. Expect the Upload form with the hint "PDF, Word, Markdown or text, up to 2 MB".
2. Choose `rate-sheet-amber.pdf` in File. Under Topics tick Lending. Press Upload as draft. Expect "rate-sheet-amber is waiting for approval."
3. Choose `mortgage-note-amber.docx`, tick Mortgages, upload. Expect the same message.
4. Choose `branch-note-amber.txt`, tick nothing, upload.
5. In the table expect three rows with status Draft. Topics read Lending, Mortgages and None.
6. Open `mortgage-note-amber`. Expect Sections and Characters under Facts, "The agent cannot find this draft." and a preview with numbers hidden.
7. Press Reject, then Delete draft. Expect "Rejected. The draft is deleted." Delete the other two drafts the same way.
8. In the customer window open http://help.localhost:8901/. Pick the line Loans and rates and ask "When is a branch open on Saturday?". Expect "Sorry, I don't have that in our bank's information": the guide's topic is Service.
9. End the chat, start a new one, pick Branch hours and fees and ask the same question. Expect an answer with the Saturday hours.

## Reset

Delete any draft left on the Documents page. Nothing else changed.
