# Demo runbook

This runbook lists the demo cases captured so far, where the evidence lives, and what is still missing. Each case has an artifact folder under `docs/demo/artifacts/`. Open the README in a folder first; it names the file to look at first.

## URLs

| Service | URL | Use |
|---|---|---|
| Console | http://127.0.0.1:8900 | Admin, supervisor, agent sign-in |
| Caller page | http://127.0.0.1:8901 | Chat and voice as a caller (line key via `/customer/session`) |
| Call-state | http://127.0.0.1:8800 | `/healthz`; direct call start when :8901 gives 403 |
| Langfuse | http://127.0.0.1:3000 | Traces and cost |

Roster: `demo-admin-1`, `demo-sup-1`, `demo-agent-1`.

## Rules

- Never run `down`, `stop`, `rm` or `prune` on the shared podman machine.
- Book every LLM call in `notes/sdd/reports/demo-spend.md`. The cap is $20.
- One WAV call is one LLM turn. Real cost was about $0.001 per call (see the spend reconciliation report), far under the $0.40 estimate.

## Captured cases

| Case | What it shows | Result | Artifacts |
|---|---|---|---|
| D0 | Health URLs and three sign-ins | Pass | [D0](demo/artifacts/D0/) |
| D3 | Supervisor review list and masking | Read-only part passes. Scoring not run | [D3](demo/artifacts/D3/) |
| D4 | Supervisor monitoring APIs and wall | Pass with an empty wall. No live call | [D4](demo/artifacts/D4/) |
| D6, D6r | Policies and RBAC | D6: 5 of 9. Rerun: 8 of 9 | [D6](demo/artifacts/D6/), [D6r](demo/artifacts/D6r/) |
| D8a | Flow list, validate, draft, publish | Pass | [D8a](demo/artifacts/D8a/) |
| D8b, D8b-ui | Bind a line to a flow | API pass. UI pass on rerun | [D8b](demo/artifacts/D8b/), [D8b-ui](demo/artifacts/D8b-ui/) |
| D8c | Users and teams | Pass. /agents is a stub | [D8c](demo/artifacts/D8c/) |
| D8d | Tool lifecycle: draft to active | Pass. Call that uses the tool deferred | [D8d](demo/artifacts/D8d/) |
| WAV callers | Voice calls on balance, lost_card, loans | Agent replied on every call | [WAV-caller](demo/artifacts/WAV-caller/), [rerun](demo/artifacts/WAV-rerun/), [rerun2](demo/artifacts/WAV-rerun2/), [rerun3](demo/artifacts/WAV-rerun3/) |

## D3 Supervisor review

The review list returns 10 reviews. Detail shows no card-like digit run. The agent role gets 403. The check is a regex, not proof that every PIN form is masked.

## D4 Monitoring

All four monitor APIs return 200 for the supervisor. The wall shows "No live calls" because no call ran. Listen-in is not built. The agent role gets 200 with an empty list on `/api/calls`, where the plan expected 403.

## D6 and D6r Policies

The first run found a 503 on retrieval settings. The rerun fixed that and 8 of 9 steps pass. The refused `citation_required=false` update returns 503 `audit_unavailable`, not the expected 422. The cause is an audit reason missing from `synapse/audit/reasons.py`.

## D8 Studio

- D8a: the draft `demo_d8a_flow` v001 was created and published. No delete route exists, so it stays.
- D8b: the admin API bound and restored line `balance`. The first UI run failed. The rerun (D8b-ui) passed.
- D8c: user `demo-d8c-throwaway` was created and disabled.
- D8d: tool `demo_d8d_hours` went draft, approved, canary, active. It stays active.

## WAV callers

`e2e/demo/wav_caller.py` plays a WAV into a voice call and records the reply. See `docs/demo/capture-notes.md` for the command. Each folder holds `agent.wav`, `result.json` and `transcript.json`. Read the transcript from the console `/api/calls/{id}` as supervisor.

## Not yet captured

- D1a: chat on a line.
- D5: guardrails (masking, guard lock, refusals).
- D7: grounded answer with citation, and the below-floor refusal.
- D2: agent desk takes an escalated call.
- D10: chat upgrades to voice with a verify code.
- Chat RAG scenario: citation and refusal side by side, with the Langfuse retrieval span.
- Dial-plan calls: line to flow binding, caller picks the line, supervisor watches the wall.
- D9 is blocked: the console has no studio client, so it returns 503 `not_configured`.

## Known gaps

- The studio hop uses plain http, not mTLS.
- `/admin/privacy` is a stub page.
- Live overrides are not captured.
- The agent Desk, /agents, /knowledge and /audit pages are stubs. Listen-in is not built.
