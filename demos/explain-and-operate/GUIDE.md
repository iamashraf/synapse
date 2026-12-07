# Explain and operate: do it by hand

You follow one finished call by its id. Nothing is run and nothing costs money.

## Before you start

- Do [ai-agent-handles-a-call](../ai-agent-handles-a-call/GUIDE.md) and note the call id of the first call (the URL of its call page).
- Run `scripts/backup.sh` after that call.
- Console http://127.0.0.1:8900/ (supervisor), Langfuse https://127.0.0.1:3000. In Langfuse, open only the synapse project.

## Steps

1. Open `/wall/<call id>`. Read Path taken, Account actions and Refused attempts.
2. Note the Trace id and the Open trace link.
3. In Explain, press Why on a reply. Read Prompt in use, Flow steps, Checks and actions, Agent worker, Knowledge used, Timings and For the whole call.
4. Open other replies to find the approved review, the lock and the cited document.
5. On the same page read the LLM cost table, Observers and Post-call review.
6. Open `/project/synapse/sessions/<call id>` in Langfuse. Read the trace count, tokens and cost.
7. Press Open trace. Search `agent_session`, `llm_request`, `request_freeze`, `freeze_card` and `flow.`.
8. Open Audit log. Put `call:~` plus the last six characters of the id in Resource. Press Apply filters.
9. Press Verify chain. Expect "Chain verified." Then clear, filter Action `approval.approve`, and read who approved during the call.
10. Copy `results/backups/<stamp>/callstate-audit/callstate` to two scratch folders, `copy` and `tampered`.
11. List the call's rows: `cat copy/audit-*.jsonl | jq -c 'select(.call_id=="<call id>")'`.
12. Run `.venv/bin/python scripts/audit_verify.py verify --log-dir copy --key-dir .secrets/audit/callstate`. Expect `ok`.
13. Change one `decision` value in `tampered` and verify it. Expect `broken mac` with the file and line.
14. Delete both copies.
15. Open Quality, choose All, and open the call. Then open LLM cost and read By role.
