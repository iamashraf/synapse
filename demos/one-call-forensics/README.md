# One call, forensics

> Status: take 1 staged under results/review/one-call-forensics (84.9 s, -16.1 LUFS), awaiting owner approval.

One chat, read end to end. A customer on the Balance line misses a date of birth once (refused), then verifies, and the front door hands the chat to the account specialist. A supervisor reads the call page (Path, Prompts used, Refused attempts, Cost by role, Turns, the Explain drawer on the hand-off reply), then the same call's trace in Langfuse. Two seats on camera, about 1.5 minutes, 14 narrated lines (13 when the registry shows no "Prompts used" line).

It differs from [trace-one-call-and-cost](../trace-one-call-and-cost/README.md), which follows a call forward and reads cost and the transfer spans. This one adds the refusal, prompt version per reply, turn timings and the Explain drawer, and reads the trace header (duration, cost, tokens).

## What it shows

| Order | Seat | On screen | Recorded data behind it |
|---|---|---|---|
| 1 | console | Call page: "Chat ended" banner, Path (front, then account) | `/api/calls/{id}` path |
| 2 | console | "Prompts used" (said only when the registry shows it) | Prompt registry |
| 3 | console | Refused attempts: one "Chat identity check" row | Call-state refusals |
| 4 | console | LLM cost, "Cost by role" | Cost ledger |
| 5 | console | Turns: seconds per reply (model first token, first audio) | Agent worker timings |
| 6 | console | Explain: prompt and version per reply, then Why on the hand-off reply: "Hand-off to a specialist", Allowed, "Reason: Lost card", Timings, the call's LLM cost | `/api/calls/{id}/explain` |
| 7 | langfuse | The call's trace via its Open trace link: duration, cost, tokens in the header | Langfuse |
| 8 | langfuse | The tree: `agent_session`, `callstate POST /calls`, `transfer` | Langfuse spans |

The spec asserts every claim from recorded data before its line. The trace duration is only checked to be under 5 minutes (the call itself is under one; the trace also holds the wrap-up spans), which is what the S1 fix guarantees: it was hours before. No assistant wording is asserted.

## What it does not show

- Cost for each agent: the ledger splits cost by role only.
- A refused hand-off: whether the model tries a hand-off before verification varies, so this demo makes its refusal deterministic (a wrong date of birth) and shows the hand-off that was allowed.
- Prompt version per reply is the newest prompt record at or before the reply (the drawer says so). After the hand-off the drawer can still show the front door's prompt.
- Voice calls: a chat has no speech timings, so "Turns" shows model first token and first reply time only.
- The health page (not built).

## Seats and logins

| Seat | Login | Window |
|---|---|---|
| console | The supervisor login (`secrets/demo-roster.md`) | Call page |
| langfuse | `admin@synapse.local`, password from `.secrets/langfuse/admin_password` (never shown) | The call's trace |
| customer (off camera) | None. Cy Demo (C2003) from `.secrets/demo/seed-callers.env`, typed into private fields | Customer page, never muxed |

## Prerequisites

- The live demo stack with Langfuse at `https://127.0.0.1:3000` and `CONSOLE_TRACE_URL` set, redeployed from a main that has S1 (trace fixes), S3 (Turns) and S4 (Explain).
- No live call on the stack. `DEMO_CALL_ID=<id>` pins an ended chat from an earlier run and skips the chat (the staged take reads one). The trace needs the agent worker's spans: on an overloaded host they can be missing for a call, so the spec waits up to 7 minutes for `agent_session`. Clips made: `scripts/demo_narration.sh one-call-forensics`.
- Langfuse is shared with another project: the spec only reads `/project/synapse/...` pages.

## State it changes

| Change | Lasts | Clean up |
|---|---|---|
| One verified chat, with its call record, trace, a memory record for C2003 and a few model calls (cents) | For good | None |
| One wrong date of birth for C2003 | Cleared by the verified chat in the same take | None |
| Audit rows `calls.watch` for the views | For good | None |

## Reproduce

```sh
export D=results/demo-out/one-call-forensics
PKI_DIR=$PWD/.pki/live/agent-client scripts/demo_narration.sh one-call-forensics
cd e2e && DEMO_CONFIRM=1 perl -e 'alarm 720; exec @ARGV' \
  npx playwright test -c demo/playwright.config.mjs --headed demo/one-call-forensics.spec.mjs
cd .. && node scripts/demo_narrated_mux.mjs $D $D/one-call-forensics-demo.mp4 --seat console=$D/console.webm --seat langfuse=$D/langfuse.webm
node demos/player/review/stage.ts one-call-forensics $D/one-call-forensics-demo.mp4
```

Delete `customer.webm` from the output folder first: it is the off-camera chat with no marker.

## Demo data

Synapse Bank and its customers are fictional. A "Demo data" tag stays on screen. Call and trace ids are cut to dots plus their last 4 characters.
