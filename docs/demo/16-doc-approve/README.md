# Demo 16: upload and approve a document

An admin uploads a short Markdown file, reads the draft, and approves it. The knowledge agent can quote the document only after approval. About 1.5 minutes, narrated.

Status: spec and narration written. Not yet recorded.

## What it shows

1. The Documents page and its upload form.
2. Upload of `demo-holiday-hours.md`, audience "Everyone", as a draft.
3. The draft: untrusted preview, facts, "The agent cannot find this draft."
4. Approve: the dialog, the typed document name, the success banner.
5. After approval, no Approve, Reject or withdraw button is left. The list shows Approved.

## What it needs

- Live stack up, signed in as the demo admin (`demo-admin-1` from the roster).
- The knowledge service wired to the console (the page says so if not).
- `demo-holiday-hours` not yet approved. A leftover draft of that name is deleted by the spec first (a draft is never searchable). If it is already approved the spec stops and changes nothing.

## What it leaves behind

- One approved document, `demo-holiday-hours`, audience Everyone. The console cannot withdraw an approved document, so this stays. Demo 18 uses it.
- Audit rows for `document.upload` and `document.approve`.
- `$DEMO_OUT/16-doc-approve/writes.json`: every write the take made. No `flows/` backup is needed, the demo never touches `flows/`.

## How to run

```sh
scripts/demo_narration.sh 16-doc-approve             # from the repo root: the clips (tts only)
cd e2e
DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/16-doc-approve.spec.mjs
```

## How to record

From the repo root, after the run:

```sh
node scripts/demo_narrated_mux.mjs results/demo-out/16-doc-approve results/demo-out/16-doc-approve/admin.webm docs/demo/16-doc-approve/16-doc-approve-demo.mp4
```

Check the MP4 is under 2 MB, then check frames for anything private. Nothing secret appears: the document is plain text and the typed name is a file name.

## Not checked offline

The live upload, the knowledge service's draft rules and the approval were not run. Rate limit: 10 uploads and approvals a minute per session.
