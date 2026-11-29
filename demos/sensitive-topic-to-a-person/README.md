# Sensitive topic to a person

> Status: written 2026-11-28, not recorded yet. No live run. Plan id CX13 (functions AG6, with CU9 and DK2).

A bereaved customer asks a question in chat. The assistant answers from an approved document, then offers to pass the question to the team. The customer says yes, and the staff member's offer shows why: `bereavement`, a regulated topic. About 1:30, narrated, two screens in turn, one chat.

## Seats

| Seat | Login | On camera |
|---|---|---|
| Customer | none (help page, line "Branch hours and fees") | Chapter 1 |
| Desk | agent `demo-agent-1` | Chapter 2 |

One chat only. The desk page is open from the start and Away, so the chat queues. Its sync marker is taken after chapter 1, so the mux plays the customer first, then the desk taking that same chat. Its page is open from the start; its marker is taken late on purpose, and the mux cuts each seat's video before its marker (as `transfer-and-coach`'s first seat).

## How the offer is made (from code)

1. `regulated_topic` (`synapse/knowledge/escalation.py`) matches the customer's words against fixed word lists. "passed away" is in the `bereavement` list.
2. The knowledge agent (`general_help`) answers from approved documents and adds the fixed line "Our team can help with this directly. Would you like me to pass your question to them?" (`REGULATED_OFFER`).
3. A plain yes from a closed list ("Yes please." is in it) sends the escalation with trigger `regulated_topic` and reason `bereavement`.
4. The desk offer shows Why `bereavement` and Trigger `regulated_topic`.

An answer the knowledge check refuses gets the plain offer instead, with trigger `knowledge_refused`. So the take needs a cited answer, from `policy-account-closure-dormant` ("You, or your estate, can always reclaim the money in full").

## Chapters (planned)

| Chapter | Proof on screen | Function ids |
|---|---|---|
| Title | Cold card, title card | |
| 1 A hard question | The radio "Branch hours and fees", the typed question, an answer with a Sources list ending in the offer line, "Yes please.", the alert "Waiting for a person" with "A person will join this chat soon." | CU9, AG6 |
| 2 The desk sees why | Ready, a "Chat offer" with Why `bereavement` and Trigger `regulated_topic`, Accept, the transcript with the question and "Sensitive values are hidden", a reply and Send, Hand back to AI, "How did it end: Resolved", Save wrap-up | DK1, DK2, DK3, DK6 |
| Close | End card "Try it" | |

Asserted off camera, never narrated: the empty Summary, the reply reaching the customer.

## Caveats

- **This offer has no Summary sentence.** The fixed Summary of other demos ("The caller asked for a person.") comes from `person_note` (`synapse/callstate/staff_escalation.py`). Call-state uses it only when the worker sends no attachment. The knowledge worker sends a `KnowledgeAttachment` (the masked question and passage ids), which has no `summary` and no `verification` field. So the Summary row is empty and no verification pill shows. The narration does not mention the Summary.
- **No queue place.** Call-state never sends `queue_position`, so the alert shows "A person will join this chat soon.", never "You are number N in the queue."
- **The match is on words, not meaning.** English word lists only (`shortcut` noted in the code). "My mum died" matches; a paraphrase with none of the listed words does not.

## Not shown

- The other regulated topics (complaint, fraud, financial difficulty, vulnerability, legal, investment). One topic is shown.
- The attached question and passages on the desk: no desk screen shows the knowledge attachment.
- A voice call, a verified caller, a refused answer.

## Owner steps before each take

1. The stack runs with `ESCALATION_HUMANS=1` (`deploy/compose.demo.yaml`).
2. Document `policy-account-closure-dormant` approved for Everyone (upload `knowledge/docs/policy-account-closure-dormant.md` without its front matter on `/knowledge/documents`, then approve). The spec checks it with an admin login before any page opens, and refuses otherwise.
3. Sign `demo-agent-1` out of the console everywhere else. No other agent signed in or Ready on any team.
4. Queue `general` open (seeded `always`), ring time 20 s or more (`DEMO_RING_S` if you raised it).
5. No live call on the stack and nobody waiting.
6. Clips made (see Reproduce). No reseed.

## Before recording (UNVERIFIED)

1. UNVERIFIED: the regulated offer arms on a chat. `_arm_offer` and `_answer_offer` (`synapse/workers/knowledge.py`) need the reply's speech handle. Offline tests cover voice and evals; no chat take has run it.
2. UNVERIFIED: the front door on `general_line` hands this question to `general_help`, and the knowledge agent keeps the customer's words as the question (so the topic matches).
3. UNVERIFIED: the offer line is in the same chat bubble as the answer, with the Sources list.
4. UNVERIFIED: the answer is cited, not refused. The held-out eval row `a226` asks the same thing; its live result is unknown.
5. UNVERIFIED: an empty Summary renders as an empty row, with no "Untrusted text:" label left after `offerField` strips it.
6. UNVERIFIED: the narration fits the 20 s ring with real clip lengths. The spec checks it from `durations.json` before any contact.

## Demo data

Synapse Bank, its customers and its staff are fictional. A "Demo data" tag is on screen for the whole video. No customer ID, PIN, code or card number is typed, shown or spoken.

## What a take changes

| Change | Lasts | Reset |
|---|---|---|
| One customer chat with model replies | Call records | None. Book the model calls in the demo spend ledger |
| One answer record (with its citation) | Answers list | None. It shows on the supervisor's Answers page |
| One escalation and one wrap-up by `demo-agent-1` | For good | None needed |
| Presence of `demo-agent-1` | Until changed | The spec ends it Offline and asserts it, also after a failure |

## Reproduce

From a worktree, point `DEMO_ROSTER` at the main repo's `secrets/demo-roster.md`.

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
scripts/demo_narration.sh sensitive-topic-to-a-person
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md \
  perl -e 'alarm 900; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/sensitive-topic-to-a-person.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/sensitive-topic-to-a-person
node scripts/demo_narrated_mux.mjs $DEMO_OUT/sensitive-topic-to-a-person demos/sensitive-topic-to-a-person/sensitive-topic-to-a-person-demo.mp4 \
  --seat customer=$DEMO_OUT/sensitive-topic-to-a-person/customer.webm --seat agent=$DEMO_OUT/sensitive-topic-to-a-person/agent.webm
python3 scripts/check_demo_assets.py
```

There is no fixture dry run: the spec opens the live caller page. To do it by hand, see [GUIDE.md](GUIDE.md).

## Takes

| Run | Result |
|---|---|
| none | Not recorded yet |

## Source

Built from `a-person-takes-over` (desk beats, live-proven selectors) and `everyday-requests` (line radio, Sources list, document precheck). Facts from `synapse/knowledge/escalation.py`, `synapse/workers/knowledge.py`, `synapse/workers/lines.py` and `synapse/callstate/staff_escalation.py`.
