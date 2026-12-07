# prove-the-record: erase a customer, then prove it on record

> Status: not recorded yet. No live take or fixture dry run has run. Times and the video link are filled in after the first accepted take.

The owner erases a demo customer, finds the erase in the Audit log and presses Verify chain. A staff account is refused the same page first, so the viewer sees who may erase. Two screens in order: a staff console, then the owner's console. About 2.5 minutes (20 lines).

## Seats

| Seat | Account | What it does |
|---|---|---|
| staff | `demo-admin-sup` (supervisor and admin, not superuser) | Opens `/admin/privacy` by address and gets "Not available" |
| superuser | the owner, signed in by hand | Erases the customer, reads the Audit log, Verify chain, filters `tools.call` |
| author, setup | `demo-admin-1`, a customer chat | Off camera, not muxed. Only when the chain is empty (Chain setup) |

## What it shows

| Chapter | Seat | Proof on screen | Function ids |
|---|---|---|---|
| 1 Only the owner erases | staff | The Privacy address: "Not available", the page needs a superuser | PV1 (role gate) |
| 2 Erase a customer | superuser | The id typed as dots, Erase customer, "This cannot be undone.", Erase for good locked until the id is typed again, "Erased." with `C**NN` | PV1 |
| 3 The record | superuser | Audit log: `erasure.run` for `C**NN`; Verify chain "Chain verified."; Action filter `tools.call`, a row with `tool_ok` | PV2, PV3 |

The spec asserts each narrated claim: "Not available" naming superuser, the warning text, the locked button, "Erased." with the masked id and no full id on screen, the `erasure.run` row with `C**NN`, "Chain verified." with at least the rows seen before the take, and a `tools.call` row with `tool_ok`.

## What it does not show

- What an erase removes. Deleted or purged data is removed at once: no query, connection or later backup returns it. Earlier backups, database logs and disk blocks are not scrubbed. Host tests check the removal: `tests/test_memory_erasure.py`, `tests/test_forget_me.py`.
- Forget my voice on the customer page (A11): off on the demo stack.
- The offline verify command, `scripts/audit_verify.py` (PV4), and re-masking stored text (PV5).
- How the chain row was made. The chain setup runs off camera.

## Prerequisites

- The live demo stack rebuilt from main. Roster users `demo-admin-sup` and `demo-admin-1` in `secrets/demo-roster.md` (or `DEMO_ROSTER`).
- Demo callers reseeded, so `C2002` (default `DEMO_ERASE_CUSTOMER`) exists.
- The owner's connector file installed (`deploy/demo-connectors.json` copied to `results/stack/connectors/connectors.json`) with `demo-crm` and egress up. Needed only if the chain is empty.
- The owner at the machine for about five minutes, chapters 2 and 3.
- Narration clips made first: `scripts/demo_narration.sh prove-the-record`.
- Record this demo LAST in the set: it erases a customer, and other demos use the demo callers.

## Chain setup (off camera, before any marker)

Verify chain needs a chain with rows, and chapter 3 needs a `tools.call` row with `tool_ok`. Both are checked before the erase, which cannot be undone. Only registered connector tools write it. The spec reads `/api/audit/verify` as the staff seat first:

| Reads | Then |
|---|---|
| `verified` with rows, and `/api/audit?action=tools.call` has a `tool_ok` row | Uses the chain as it is. No setup, no model calls |
| `empty`, or verified without such a row | Runs the j6 setup: a `demo_crm` tool in canary, share 100 for one setup chat, put back in `finally`. Then checks the `tool_ok` row exists |
| anything else | Refuses. Nothing changed |

The setup checks that no call is live before it raises the share and again before the chat. If the model does not call the tool within 2 minutes, the take stops before any marker. Each step is a line in `writes.json`.

### Chain setup recovery

A take killed between raising and restoring the share leaves the tool at 100 percent, offered to every new call.

1. In `writes.json`, find `canary share 100 (was N)` with no "back to" line after it.
2. On Tools, open that tool's Details. Set "Share of calls (percent)" back to N, keep the call ids, save. Or `PUT /api/tools/<name>/canary` with `{"share": N, "calls": [...]}` as an admin who did not author it.
3. Read it back on the same page.

## Owner steps

The superuser role is the owner's alone. The spec never types or reads the password.

1. Before the take, tell the recording agent you are free for about five minutes. Check `C2002` is seeded.
2. About one minute in, the terminal prints `[prove-the-record] OWNER: sign in as the superuser ...`. The second window shows the console sign-in page. You have 5 minutes (`DEMO_OWNER_WAIT_S`).
3. Sign in there by hand, with no password-manager pop-up that shows the name. Then take your hands off.
4. Do not click in any window until the end card shows.
5. After the mux, delete the raw `superuser.webm` from `$DEMO_OUT/prove-the-record`. It holds the sign-in screen before the marker.
6. Reseed the demo callers: step 0 erase, then `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh` ([reseed-demo-callers.md](../reseed-demo-callers.md)). An erase blocks new memory for that caller for one hour.

## State changed, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| `C2002` erased: memory, voiceprint, consent, call tries | For good | Reseed (owner step 6) |
| Audit row `erasure.run` | For good | None |
| Only with an empty chain: tool `branch_lookup` on `demo_crm` in canary, share back to its old value | For good (no delete) | None. Never active |
| Only with an empty chain: one setup chat and its chain row | For good | Book the chat in the demo spend ledger |

## Chapters

| Time | Chapter |
|---|---|
| tbd | Only the owner erases |
| tbd | Erase a customer |
| tbd | The record |

## Voices and demo data

Narrator only, local TTS (Kokoro `af_heart`, the locked narrator voice; `demos/narration-voice.md`). No call audio. Synapse Bank and its customers are fictional; a "Demo data" tag stays on screen. The id is typed into inputs shown as dots, and the product shows it as `C**NN`. Hex ids and staff ids are cut to dots. The Audit log's Actor column is blurred.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/prove-the-record
scripts/demo_narration.sh prove-the-record
cd e2e && DEMO_CONFIRM=1 DEMO_ERASE_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md \
  perl -e 'alarm 1200; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/prove-the-record.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/prove-the-record/prove-the-record-demo.mp4 \
  --seat staff=$D/staff.webm --seat superuser=$D/superuser.webm
python3 scripts/check_demo_assets.py
```

Dry run offline (no stack, no writes): start the fixture console (`cd synapse/console/web && VITE_FIXTURES=1 npx vite --host 127.0.0.1 --port 5174`), then from `e2e/` run the spec with `DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174`. The fixture superuser stands in for the owner and the audit log's first row stands in for each row.

## Unverified until the first take

The whole live path: "Not available" for `/admin/privacy` as `demo-admin-sup`, the owner wait and sign-in, the erase on the live stack, the `erasure.run` row text, "Chain verified." and a `tools.call` row with `tool_ok`, the chain setup if it runs, the pre-check reading `tool_ok` from `/api/audit?action=tools.call` (outcome or reason field), the two-seat mux and the MP4 size. Not run even as a fixture dry run. The docs rule's outline approval step was skipped because this was prepared unattended.
