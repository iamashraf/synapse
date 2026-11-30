# who-froze-the-card: from a frozen card back to the agent and the record

> Status: not recorded yet. No live take and no fixture dry run has run (the narration clips pass their loudness and ASR gates). About 3 minutes, 22 lines. Times and the video link are filled in after the first accepted take.

Start from a frozen card and trace it back to the agent that did it and the records that prove it. The demo takes an ended call that froze a card and works backwards: the act and its time, the caller's yes, the path through the flow, the agent that handled the call, the audit rows, and the call's trace in Langfuse. It answers "who did it, and can we prove it" using only what the console and Langfuse show. One continuous take, two screens in order: the console, then Langfuse. No title cards.

It differs from the neighbours. [trace-one-call-and-cost](../trace-one-call-and-cost/README.md) places a call and reads its masked trace and cost, forward. [prove-the-record](../prove-the-record/README.md) erases a customer and verifies the chain. This one makes no call and writes nothing: it reads an existing outcome.

## Seats

| Seat | Login | What it does |
|---|---|---|
| console | The supervisor login (`secrets/demo-roster.md`) | Call page, then Audit log |
| langfuse | `admin@synapse.local`, password from `.secrets/langfuse/admin_password` | The call's trace |
| pick, off camera | `demo-admin-sup` | Finds the call by API. Not muxed |

## What it shows

| Order | Seat | On screen | What it proves |
|---|---|---|---|
| 1 | console | Call page: Account actions, "Card frozen" Done, with the read-back and the confirmation | The act and its time, recorded by call-state |
| 2 | console | The transcript line with the caller's yes; the Path list (front, lost_card, freeze_confirm) | The approval, and the route the call took |
| 3 | console | Details: flow `main_line@vNNN`, Handled by `lost_card`, Open trace | Flow version and the handling agent |
| 4 | console | Refused attempts: "Hand-off to a specialist", Refused | An outcome nobody approved |
| 5 | console | Audit log, Action `handoff`: actor `callstate`, resource `call:~xxxxxx`, refused | The refusal on the audit record, made by call-state and not the model |
| 6 | console | Audit log, Action `calls.watch`, our own user | Who opened the evidence is recorded |
| 7 | langfuse | Search `request_freeze`: Input `card: card-N`; metadata `agent = lost_card`; the tool's description | Which agent called the tool, and with what argument |
| 8 | langfuse | Span `callstate POST /calls/{call_id}/action/freeze_card`: service `callstate`, outcome `allowed` | The freeze itself ran in call-state |
| 9 | langfuse | An `llm_request` whose agent is `lost_card`: metadata `model` | The model used |
| 10 | langfuse | The `transfer` span by `front_door` within a second of the refused hand-off | Who made the refused hand-off |

The spec asserts each claim before its line. It fails off camera, before any marker, if the call or a span is missing.

## What it does not show (gaps found)

Nothing here is narrated as present. These are things a viewer may expect.

| Gap | What the code does | Effect |
|---|---|---|
| The freeze has no row on the Audit log | The Audit log reads the console's rows, the connector tool chain (actor fixed to `worker`) and call-state refusals. `freeze_card` is written to call-state's own `audit.jsonl`, which no console screen reads. `/api/audit?action=tools.call` has 0 rows for it | The "audit row that proves it" is shown for the refusal and the viewing only. The freeze is proven by Account actions and the trace |
| Account actions names no agent | The panel's own comment: "Never ids, reasons or agents" | The agent comes from Details (Handled by), the Path and Langfuse |
| The call-state audit row names the worker identity, not the specialist | The row's `agent` is the certificate identity (`agent`), not `lost_card`. It carries `trace_id`, which leads to the trace | Not on screen anywhere in the product |
| No per-call prompt version | The Agents page shows the prompt version now in force. The call page and the trace do not stamp one | Prompt version is not claimed. Flow version and model are |
| Tool arguments are shown only in Langfuse | `card-N` is an internal slot, not a card number | Claimed as that |
| Handled by on the wall can differ from the call page | See below | Not shown: the wall lists only calls that ended while it was open, so the call page is opened by address |

### Wall "Handled by" vs call page (front_door vs lost_card)

Cause, read in code: the wall row is built from `GET /api/calls?state=live` at load. A `call.step` live event carries only `{id, at, step, event}` (`console/events.py`, `web/src/live/cache.ts`), and `call.ended` copies back only the verification tier from the call detail. So the row keeps the `agent` it had when the call started (`front_door`) while the call page reads a fresh detail (`lost_card`). It is a bug in the console cache, not in call-state: `staff.py` builds both from the same `_item`. Fix before a demo that shows the wall column: on `call.step` and `call.ended`, copy `agent` and `step_type` from the refetched detail, as the tier already is. This demo does not depend on it.

## Prerequisites

- The live demo stack, with Langfuse reachable at `https://127.0.0.1:3000` and the local CA trusted.
- At least one ended call on the main line that froze a card, with a caller yes, a trace link and a refused hand-off. Run [freeze-a-card-in-chat](../freeze-a-card-in-chat/README.md) or [lost-card-by-voice](../lost-card-by-voice/README.md) first. The spec takes the newest match of the last 15 ended calls. `DEMO_CALL_ID` pins one. A refused hand-off appears when the front door tries to transfer before the caller is verified, which a normal run does.
- The take must stay inside what the stack remembers: the console lists ended calls only while call-state keeps them.
- Clips made first: `scripts/demo_narration.sh who-froze-the-card`.
- The demo makes no call, so it spends no model requests and uses no card.

## State changed

| Change | Lasts | Clean up |
|---|---|---|
| A login row for the supervisor and for `demo-admin-sup`, and one `calls.watch` audit row for the call shown (and one per call the off-camera pick had to open) | For good | None |
| A Langfuse login session for the admin user | Until it expires | None |

Langfuse is shared with the sibling project tenant. The spec stays on `/project/synapse/...`. Never reset it.

## Demo data and masking

Synapse Bank and its customers are fictional. A "Demo data" tag is on screen throughout. Ids of 8 or more hex characters and "Call xxxx" references are cut to dots plus their last 4 characters as they are drawn, on both seats (Langfuse prints the full call id as session id). The audit resource `call:~xxxxxx` is the console's own 6-character reference. No card number, customer id, birth date or password is shown. The spec asserts no 12-digit run is on the Langfuse page. The Langfuse password goes into a type=password field before the marker.

## Run it

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
PKI_DIR=$PWD/.pki/live/agent-client scripts/demo_narration.sh who-froze-the-card
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md \
  perl -e 'alarm 600; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/who-froze-the-card.spec.mjs
cd .. && D=$DEMO_OUT/who-froze-the-card && node scripts/demo_narrated_mux.mjs $D $D/who-froze-the-card-demo.mp4 --seat console=$D/console.webm --seat langfuse=$D/langfuse.webm
```

Mux, stage and check as in [narration-kit.md](../narration-kit.md). Delete `pick.webm` from the output folder: it is an off-camera API session with no marker. The spec logs no chapter cues, so `chapters.txt` is empty.

## Unverified until the first take

- The whole spec has not run live. Its console locators and Langfuse search, tab and metadata-row locators were checked against the live stack with read-only probes. The spotlight and caption layout were not.
- The Langfuse tree search filtering to one `request_freeze` span, and the selection by index surviving the reload, are checked off camera and fail the take if wrong.
- Console clocks show local time on the call page and UTC in the Audit log. The narration makes no time-equality claim between them. The spec checks the Langfuse transfer against the refusal in code.
- The docs rule's outline approval step was skipped: this package was prepared unattended.
