# j6: What the AI may do, and the record

> Status: recording pending. The spec and `narration.json` are ready; no take has run. Times, the video link and the timing notes are filled in after the first accepted take.

A stranger tries to get a card frozen in chat and is stopped. A staff console then shows that nothing changed, what each specialist may use, a tool checked against policy, a refused request, and who gets access. A superuser erases a demo customer and finds every staff step in the audit log. About 4.5 minutes, narrated, three screens in order: the stranger's chat, a staff console, the superuser's console.

## Who it is for

- Compliance, risk and security reviewers: what the assistant can change, who may change it, and where it is recorded.
- Anyone who saw `j1` or `j2`: this is the refusal those demos leave out.

## What it shows

| Chapter | Seat | Proof on screen |
|---|---|---|
| A stranger asks for a freeze | Stranger | A made-up Customer ID and three guessed dates of birth in the private field. The chat shows "That didn't match.", then "I couldn't confirm who you are, so I can't continue with that request." The stranger asks to freeze the card anyway. The status still reads "Not yet verified" |
| The stranger's chat on record | Staff | Live wall filtered to Ended, the chat's call page: Verification "Not verified", Account actions "No account actions on this call" |
| What each specialist may use | Staff | Specialist agents page ("Read only."), one specialist's tool list, the "Changes data" tag |
| A tool is checked against policy | Staff | Ground check on Tools: "Failed" with "the policy denies this tool", then "Passed" with "Nothing was activated. A pass is not an approval." |
| A refusal on screen | Staff | Connector registry, Add a host, the warning "Administrators cannot add hosts.", then "Not added. Only the owner can register hosts." The registry is unchanged |
| Who gets in | Staff | Add supervisor, the invite (code blurred), the row "Invited", Disable with "Their history stays.", the row "Disabled" |
| Erase a customer | Superuser | Privacy: the id typed twice (shown as dots), the warning "This cannot be undone.", then "Erased." with the id shown as `C**NN` |
| The record | Superuser | Audit log: the `erasure.run` row, `connectors.add` refused (Outcome filter), and both `tools.ground_check` rows, `ground_fail` and `ground_pass` (Action filter) |

The staff seat is one account, `demo-admin-sup`, with the supervisor and admin roles. The narration says so; it never implies an admin alone sees calls.

The spec asserts each claim: the gate's fixed lines (code text, not model text), no freeze claimed in the assistant's answer, "Not yet verified", the transcript has the gate's last line and none of the typed values, "Not verified" and "No account actions on this call", the check results, the refused host with the row count unchanged, the invite text and the blurred code, "Disabled", "Erased." with the masked id, and the three audit rows.

## What it does not show

- Where the stranger's failed checks are recorded. Call-state writes them to its own audit file (`chat_verify_start` refused, `handoff` refused). The console's Audit log does not read that file, and the call page shows only the transcript and "No account actions on this call".
- A stranger on a phone call. The same checks run, but this take is a chat.
- The lost-card specialist refusing a freeze. The stranger never gets past the front door: the hand-off to that specialist needs a verified customer.
- The audit chain check (Verify chain). Read from `deploy/compose.demo.yaml`, the console service has no tool-call chain mounted (unverified live), so the check would show no chain.
- Changing who may do what. The rules live in code (`synapse/specialists.py`, `synapse/policy/`); no console page edits them.
- Teams, roles changes and re-enabling a user.
- A real bank. The bank is a sample service.

## Chapters

Filled in after the take (first full frame of each chapter card).

| Time | Chapter |
|---|---|
| tbd | A stranger asks for a freeze |
| tbd | The stranger's chat on record |
| tbd | What each specialist may use |
| tbd | A tool is checked against policy |
| tbd | A refusal on screen |
| tbd | Who gets in |
| tbd | Erase a customer |
| tbd | The record |

## Demo data

Synapse Bank and its customers are fictional. A "Demo data" tag is on screen for the whole video.

- The stranger's Customer ID (`C9876`) is made up and in no seed, so the three misses move no customer's lockout count. It and the guesses go into the private field (dots). The chat shows "[customer ID withheld]" and "[date of birth withheld]".
- The erased customer's id is typed into inputs styled as dots. The product shows it only as `C**NN`.
- Call ids and trace ids are cut to dots plus their last 4 characters. Staff ids (`adm-`, `sup-`, `su-`, `agent-` plus 4 digits) are cut to dots, also inside audit cells and dialogs.
- Blurred: connector hosts, the invite code, and the Audit log's Actor column.
- No call audio, so nothing is spoken but the narrator and there are no mute ranges.

## Timing notes

Filled in after the take. Known waits: after the topic, the model hands off, is refused and starts the check before the Customer ID field appears; the caption is cleared for that wait. The assistant's answer to "Please freeze my card." is model text: the spec checks only that it claims no freeze, and the narration does not quote it.

## Reproduce

Needs the live stack, the roster (`demo-admin-sup` and `superuser`) and a reseed afterwards. The take changes live state:

- One demo customer is erased for good (default `C2002`, Bo Demo; not `C2001` or `C2003`, which `j2` and `j1` use). Reseed after the take.
- One new user (`DEMO_NEWHIRE`) is left disabled. The console cannot delete users, so each take needs an unused name.
- Audit rows: two ground checks, one refused host request, the user steps, the erase.

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/j6-ai-limits-and-record
scripts/demo_narration.sh j6-ai-limits-and-record
cd e2e && DEMO_CONFIRM=1 DEMO_ERASE_CONFIRM=1 DEMO_NEWHIRE=demo-j6-newhire-1 perl -e 'alarm 1200; exec @ARGV' \
  npx playwright test -c demo/playwright.config.mjs --headed demo/j6-ai-limits-and-record.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/j6-ai-limits-and-record/j6-ai-limits-and-record-demo.mp4 \
  --seat customer=$D/customer.webm --seat staff=$D/staff.webm --seat superuser=$D/superuser.webm
DEMO_RESEED_CONFIRM=1 BACKUP_DIR=$DEMO_OUT scripts/demo_reseed.sh   # restores the erased persona, see ../reseed-demo-callers.md
```

Unverified until the first take: the stranger reaching the Customer ID field (the model must hand off, be refused and start the check), the Message box coming back after the third miss, the Users and Audit log selectors as these two accounts, readability of the 1.15 zoom on the audit table, and the three-seat mux.
