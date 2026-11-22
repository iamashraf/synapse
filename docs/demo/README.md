# Synapse demos

These demos are the source of truth for open-source users. Each one shows a real Synapse flow on a live local stack, from the caller's first message to the audit row and the Langfuse trace. Each demo folder has a use-case definition first, then a recording once the owner has validated it.

## Rules

- Each demo's Playwright spec reproduces it. If the spec and the README disagree, fix the README.
- Videos are linked from the demo README. They are not committed to the repo.
- Demos use fictional personas. No demo contains credentials, one-time codes, tokens or real caller data.
- Where a fact was not checked on a live stack, the README says "unverified".

## Planned demos

| # | Demo | Status |
|---|---|---|
| 1 | [Lost card in chat](01-lost-card-chat/README.md): verify, freeze, order a replacement | spec written, awaiting first run |

Audio capture notes for voice demos are in [capture-notes.md](capture-notes.md).
