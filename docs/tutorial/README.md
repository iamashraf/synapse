# Synapse tutorial

Synapse is a multi-agent voice and chat platform on LangGraph and LiveKit. This tutorial takes a new engineer from a fresh clone to a working demo. The checklist at the end says what was proven on a live stack and what was not.

## Sections

| Section | What it covers |
|---|---|
| [1. What Synapse is](01-what-synapse-is.md) | The parts and one call end to end |
| [2. Prerequisites and first run](02-prerequisites-and-first-run.md) | Tools, setup script, start the stack |
| [3. Trust the CA and find the URLs](03-trust-the-ca-and-urls.md) | Import the CA, URLs and ports |
| [4. Accounts and roles](04-accounts-and-roles.md) | Credential files, hierarchy, password recovery |
| [5. Chat demo: lost card](05-chat-demo-lost-card.md) | Verify, freeze, replacement order |
| [6. Voice demo](06-voice-demo.md) | Browser call and the scripted WAV caller |
| [7. Simulator and console tour](07-simulator-and-console-tour.md) | What each role sees |
| [8. Flow Studio](08-flow-studio.md) | Validate, publish, bind, roll back (in progress) |
| [9. Security and tracing](09-security-and-tracing.md) | Langfuse, tenancy, identities (in progress) |
| [10. Operations](10-operations.md) | Rebuild, rollback, certificates, images |
| [11. Troubleshooting](11-troubleshooting.md) | Symptom, cause, fix |

## Recorded demo evidence

The older engineering case artifacts were removed. Every feature and its planned demo is in [demos/demo.md](../../demos/demo.md). `demos/capture-notes.md` has the WAV command. The checklist is the current status.

## Checklist

Status values: VERIFIED LIVE (a ledger report proved it on a live stack, named in brackets), UNVERIFIED, NOT BUILT. Basis: main `d40ac45a`.

Counts: VERIFIED LIVE 18, UNVERIFIED 20, NOT BUILT 2 (total 40).

| # | Step | Where | Expected | Status |
|---|---|---|---|---|
| 1 | Stack healthy after deploy | `stack.sh status`, console `/api/health` | All containers healthy, 0 restarts | VERIFIED LIVE (merge-deploy-round8) |
| 2 | Caller page loads | http://help.localhost:8901/ | 200 | VERIFIED LIVE (merge-deploy-round7) |
| 3 | Console loads, assets match image | http://localhost:8900/ | 200, 7 assets | VERIFIED LIVE (merge-deploy-round7) |
| 4 | Langfuse reachable, cert unchanged | https://127.0.0.1:3000/ | Health 200 | VERIFIED LIVE (merge-deploy-round7) |
| 5 | Model access (Anthropic limit lifted) | Chat reply | Replies, no 400 | VERIFIED LIVE (merge-deploy-round8) |
| 6 | Chat verify: ID, date of birth, code | Lost-card line | strong_verified | VERIFIED LIVE by API driver (merge-deploy-round8); browser UNVERIFIED |
| 7 | Wrong date of birth rejected | C2002 decoy | "Didn't match", no verify | VERIFIED LIVE (merge-deploy-round7) |
| 8 | Freeze with read-back | Lost-card line | Card frozen | VERIFIED LIVE (merge-deploy-round8) |
| 9 | Replacement card order | Lost-card line | order_card 200, no escalation | VERIFIED LIVE (merge-deploy-round8) |
| 10 | First line after handoff, no stray fallback | Main and lost-card lines | Only "Sure, I'll put you through" | VERIFIED LIVE (merge-deploy-round8) |
| 11 | Main-line transfer to general help | Main line chat | Handoff 200, hours with source | VERIFIED LIVE (merge-deploy-round8) |
| 12 | products_loans handoff | Main line chat | Handoff to products_loans | UNVERIFIED live; offline proof `tests/test_products_loans_handoff.py` (main_line v004, masked context) |
| 13 | Human escalation, agent desk accept | Console agent desk | Offer, accept, hand-back | UNVERIFIED (needs an agent sign-in in a browser; not re-run) |
| 14 | Voice call, scripted WAV caller | `e2e/demo/wav_caller.py` | greeted, agent_heard, end 200 | VERIFIED LIVE (tutorial-build: main line, identities on, d40ac45a) |
| 15 | Browser voice call with microphone | Caller page, "Call us" | Greeting, reply | UNVERIFIED |
| 16 | Simulator backend refuses anonymous | `POST /api/sim/calls` | 401 | VERIFIED LIVE (merge-deploy-round6) |
| 17 | Simulator chat in browser | Console `/simulator` | Chat runs | UNVERIFIED |
| 18 | Simulator voice in browser | Console `/simulator` | Voice leg joins | UNVERIFIED |
| 19 | Console screens per role in browser | Console as each role | Nav matches role | UNVERIFIED |
| 20 | Strict hierarchy: create users per role | Console Users page | Admin makes supervisors only | UNVERIFIED |
| 21 | Reset route removed | `POST /api/users/{id}/reset-password` | 404 | VERIFIED LIVE (merge-deploy-round6) |
| 22 | Own password change, activation | `/api/me/password`, `/api/activate` | Works | UNVERIFIED |
| 23 | Flow publish and bind v005 | `python -m synapse.flow` | lost_card_line@v005 active | VERIFIED LIVE (merge-deploy-round8) |
| 24 | Studio in browser: new flow, publish, bind | Console Flows and Lines | Version used on next call | UNVERIFIED |
| 25 | Studio assistant after limit lift | Builder chat (`stack.sh studio` starts it) | Answers | UNVERIFIED live; offline `tests/test_console_studio.py` with a fake model |
| 26 | Policies, tools, teams screens | Console admin | Edit and restore | UNVERIFIED |
| 27 | Langfuse traces of new calls | https://127.0.0.1:3000/ | Trace per call | UNVERIFIED |
| 28 | Identities on, log mode | Call-state audit | No mismatch rows, chain verifies | VERIFIED LIVE (identities-live-log-mode) |
| 29 | Identities strict flip | Recreate callstate | No refused rows | UNVERIFIED |
| 30 | mTLS on every hop | `scripts/prove_mtls_compose.py` | Plain http refused | UNVERIFIED (the script starts its own compose project, so it was not run on the shared machine) |
| 31 | Certificate renew (agent clients) | `scripts/pki.py renew` | 4 certs, CA unchanged | VERIFIED LIVE (merge-deploy-round5) |
| 32 | Leaf renew before 2026-12-06 | `STACK_DEMO=1 STACK_MTLS=1 scripts/synapse rotate leaf --yes` | New 14-day leaves | UNVERIFIED (due) |
| 33 | Rollback: image tag, flow bind | `podman tag`, `flow bind` | Previous version serves | UNVERIFIED |
| 34 | Image hygiene (rmi by tag, no prune) | `podman images` | Only keep-set remains | VERIFIED LIVE (merge-deploy-round8) |
| 35 | `stack.sh reset` and `down` guards | `stack.sh` | Langfuse volumes untouched | UNVERIFIED (tests only) |
| 36 | Langfuse tenant teardown, retention, disk alerts | `stack.sh` | n/a | NOT BUILT |
| 37 | Voiceprint auth | Voice call, `synapse/voiceprint` | Voice match gives `voice_verified` | UNVERIFIED (built: ADRs 0065, 0066, 0082) |
| 38 | Observer grader and GEPA loop | Observer: `python -m synapse.control`, compose profile `observer`. Loop: `python -m synapse.loop` | Signals written; a candidate prompt proposed | UNVERIFIED (built; neither is started by `stack.sh up`) |
| 39 | LangGraph parity run | `scripts/parity_live.sh` | Same steps | UNVERIFIED |
| 40 | MoQ transport | n/a | n/a | NOT BUILT (ADR 0011) |
