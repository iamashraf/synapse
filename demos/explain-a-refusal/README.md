# Explain a refusal

> Status: take 1 staged under results/review/explain-a-refusal (95.5 s, -16 LUFS), awaiting owner approval.

A stranger chats with the assistant, misses the date of birth three times and types a prompt injection, so the guard locks the call. A supervisor then opens that call page and answers one question: why did the agent say no. The demo shows the refusals, the Explain drawer of the reply that set off the lock (prompt, version, hash, reason, guard rule, policy hash), the same refusal in the Audit log and Verify chain. One seat on camera, about 1.5 minutes, 13 narrated lines.

## What it shows

| Order | On screen | Recorded data behind it |
|---|---|---|
| 1 | Call page: "Chat ended" banner | The call is ended |
| 2 | Refused attempts: three "Chat identity check" rows, one "Flagged message, call locked" row | Call-state refusals (`/api/calls/{id}/refusals`) |
| 3 | Explain panel: one row per reply with its prompt (agent and version) and a count of checks and actions | `/api/calls/{id}/explain` |
| 4 | Why on the lock reply: Prompt in use (agent, version, flow, short hash) | Prompt record in force for that reply |
| 5 | The check "Message flagged, call locked": Reason, Guard rules, Policy hash | The guard's decision row |
| 6 | Audit log, Action `guard_lock`: actor `callstate`, resource `call:~xxxxxx`, refused | Call-state audit rows |
| 7 | Audit log, Action `calls.watch`, our own user | Each call view writes an audit row |
| 8 | Verify chain: "Chain verified." | The signed tool-call chain |

The spec asserts each claim from the recorded data before its line (counts, reason, rule, hash, audit row). It never asserts the assistant's wording.

## What it does not show

- The Explain drawer pill says "Allowed" for the lock check: it means the lock was applied, not that the stranger was allowed. The demo does not narrate the pill.
- Verify chain covers the signed tool-call record. It does not cover chat refusals or the lock row.
- Reasons for the identity refusals appear in the drawer only as "No match". Nothing the stranger typed is shown anywhere.
- The Langfuse trace (see [one-call-forensics](../one-call-forensics/README.md)).

## Seat and logins

| Seat | Login | Window |
|---|---|---|
| console (on camera) | The supervisor login (`secrets/demo-roster.md`) | Call page, then Audit log |
| stranger (off camera) | None. Made-up ID `C9876`, in no seed | Customer page, never muxed |

## Prerequisites

- The live demo stack with `SYNAPSE_CHAT_VERIFY=1`, redeployed from a main that has the Explain drawer (S4) and the audit rows (S6).
- No live call on the stack (the spec finds its call by diffing) and no desk agent Ready: the trick also asks for a person. `DEMO_CALL_ID=<id>` pins an ended call from an earlier run and skips the chat.
- The audit list can take several seconds to load (it reads the whole log). The spec loads it once off camera, so the take shows cached rows.
- Clips made: `scripts/demo_narration.sh explain-a-refusal`.

## State it changes

| Change | Lasts | Clean up |
|---|---|---|
| One unverified chat, guard-locked, with its call record and a few model calls (cents) | For good | None |
| Three refused identity checks for an unknown ID, one lock row | Audit rows only. No customer's lock count moves | None |
| Audit rows `calls.watch` for the views | For good | None. The narration says so |

## Reproduce

```sh
export D=results/demo-out/explain-a-refusal
PKI_DIR=$PWD/.pki/live/agent-client scripts/demo_narration.sh explain-a-refusal
cd e2e && DEMO_CONFIRM=1 perl -e 'alarm 720; exec @ARGV' \
  npx playwright test -c demo/playwright.config.mjs --headed demo/explain-a-refusal.spec.mjs
cd .. && node scripts/demo_narrated_mux.mjs $D $D/explain-a-refusal-demo.mp4 --seat console=$D/console.webm
node demos/player/review/stage.ts explain-a-refusal $D/explain-a-refusal-demo.mp4
```

Delete `stranger.webm` from the output folder first: it is the off-camera chat with no marker.

## Demo data

Synapse Bank and its customers are fictional. A "Demo data" tag stays on screen. Call and trace ids on the console are cut to dots plus their last 4 characters.
