# trace-one-call-and-cost: Trace one call and its cost

> Status: not recorded. The spec and `narration.json` are ready; nothing here has run against the live stack. Times are filled in after the first accepted take.

An operator places one test call and follows it. On the customer page they type a loan question that holds an amount. On the console the call's transcript shows that amount as "[number withheld]", next to its Trace id, its Open trace link and its LLM cost. The LLM cost page adds up all calls for the last day. In Langfuse the call's trace shows `agent_session` and an `llm_node` whose text holds the same "[number withheld]". Three seats in order. About 2 to 2.5 minutes (22 lines, 231 words).

## Seats

| Seat | Login | On camera |
|---|---|---|
| Customer page | none | yes: the operator plays the customer |
| Console | supervisor (`demo-sup-1`, roster) | yes |
| Langfuse | `admin@synapse.local`, password from `.secrets/langfuse/admin_password` | yes, signed in off camera |

## Why a chat, not a voice call

The test call is a chat on the customer page. A typed amount makes the masked value certain: ADR 0092 lets "I would like to borrow 15000 pounds" through, and ADR 0042 stores and traces it as "[number withheld]". A voice call would depend on what speech-to-text hears. The chat is a call record like any other: the wall, the call page, the cost ledger and the trace treat it the same. A chat has no `eou_detection` span, so the demo does not name one.

## Chapters

| Time | Chapter | Proof on screen | Function ids |
|---|---|---|---|
| tbd | Cold open | Title card | |
| tbd | 1 One test call | Customer page: the question with the amount, the assistant's answer, End chat | CU2 |
| tbd | 2 The call and its cost | Live wall, Ended, this chat's row. Call page: "[number withheld]" in the transcript, Trace id and Open trace, the LLM cost panel and its Total. LLM cost page: Last day, By role, Calls column | SV1, SV2, CO2, CO1 |
| tbd | 3 Its trace | Langfuse: the trace behind Open trace, `agent_session`, an `llm_node` opened, "[number withheld]" in its text | OB1 |
| tbd | Close | End card "What this does not show" | |

The spec asserts each narrated claim: the one new live call, the chat ended, the row on the Ended list is this chat, "[number withheld]" in the transcript and "15000" absent, Trace id and Open trace present, a cost record by role with a Total, Last day selected, the last day's call count above its count before the take, the trace link under `/project/synapse/traces/`, both span names on the trace, the selected `llm_node` showing "[number withheld]", and "15000" absent from the trace page.

## Observer scores (ADR 0022): left out

The observer service is meant to write sentiment and guard-risk scores to Langfuse. It runs only with the `observer` profile on, has no console screen, and is unverified live. No spec here can assert those scores on screen without guessing Langfuse's scores view, so the demo does not show or narrate them. The end card lists them as not shown.

## Prerequisites

- The live stack with `STACK_MTLS=1`, healthy, and `CONSOLE_TRACE_URL` set (Open trace shows).
- The local CA trusted by the browser (tutorial 03). The spec's browser contexts do not ignore certificate errors on Langfuse.
- No other caller during the take: the spec finds the chat as the one new live call.
- Narration clips: `scripts/demo_narration.sh trace-one-call-and-cost`.
- From a worktree: `DEMO_ROSTER` and `DEMO_LANGFUSE_PASSWORD_FILE` point at the main repo's `secrets/demo-roster.md` and `.secrets/langfuse/admin_password`. Neither is in a worktree. The spec reads the password file into the password field and never prints it.

## Owner steps

1. Confirm Langfuse loads at https://127.0.0.1:3000/ in Chromium without a certificate warning.
2. Nothing else. The take changes no setting.

## Run

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
scripts/demo_narration.sh trace-one-call-and-cost
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md DEMO_LANGFUSE_PASSWORD_FILE=$PWD/../.secrets/langfuse/admin_password \
  perl -e 'alarm 900; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/trace-one-call-and-cost.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/trace-one-call-and-cost
D=$DEMO_OUT/trace-one-call-and-cost
node scripts/demo_narrated_mux.mjs $D demos/trace-one-call-and-cost/trace-one-call-and-cost-demo.mp4 \
  --seat customer=$D/customer.webm --seat console=$D/console.webm --seat langfuse=$D/langfuse.webm
python3 scripts/check_demo_assets.py
```

No fixture dry run: Langfuse and the customer page are live only.

## State changed and cleanup

| Change | Lasts | Cleanup |
|---|---|---|
| One chat record, its trace and its cost rows | For good | None. Book the model calls in the demo spend ledger |
| An audit row for the call page read | For good | None |
| A Langfuse login session for the admin user | Until it expires | None |

Langfuse is shared with the sibling project tenant. The spec stays on `/project/synapse/...` and never opens the organization or project picker. Never reset Langfuse.

## What it does not show

- A voice call and its turn spans (`eou_detection`).
- The observer's sentiment and guard-risk scores (above).
- OpenTelemetry and Jaeger (profile `otel`, not approved).
- The other tenant on the shared Langfuse.

## Demo data and masking

Synapse Bank and its customers are fictional. A "Demo data" tag is on screen throughout. The customer is not verified: no customer id, birth date or code is typed. Call ids and trace ids are cut to dots plus their last 4 characters on every seat as they are drawn. On Langfuse that cut is this video's, not Langfuse's.

## Unverified until the first take

The whole live path, in particular:

- The browser trusting the local CA, and the Langfuse sign-in labels "Email", "Password", "Sign in" (from j8, never run).
- `agent_session` and `llm_node` showing as text on Langfuse's trace view (tutorial 09: "Trace listing for new calls is unverified").
- An `llm_node`'s text showing "[number withheld]" once selected. The spec finds which one off camera and fails the take if none does. If the trace page shows the token before any click, the lit token may not sit inside the opened node.
- The id mask running on Langfuse's pages without breaking them.
- The chat transcript showing "[number withheld]" (the masking is unit-tested; the screen is not).
- Whether the customer page offers more than the default line: the spec uses the default line only.

The docs rule's outline approval step was skipped: this package was prepared unattended.
