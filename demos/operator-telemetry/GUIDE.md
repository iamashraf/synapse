# Operator telemetry: do it by hand

These steps read spans and metrics once telemetry is on. They change nothing. See [the runbook](../../docs/runbooks/observability.md) to turn it on, which needs the owner's approval of two images first.

## Before you start

- `.venv/bin/python scripts/verify_manifest.py approved --all` exits 0.
- `scripts/stack.sh otel` has run, and the stack has served a chat or call since.

## Steps

1. Run `.venv/bin/python scripts/verify_manifest.py approved --all; echo "exit $?"`. Expect `exit 0`.
2. Run `curl -s http://127.0.0.1:16687/api/services`. Expect a JSON list with `callstate`, `console` and `agent` among the names.
3. Run `curl -s 'http://127.0.0.1:16687/api/traces?service=callstate&limit=20'` and read each span's `operationName` and `tags[].key`. Expect names such as HTTP routes, and keys such as `http.route` and `http.response.status_code`. Expect no key that names a customer, call, room, participant, prompt or transcript.
4. Run `curl -s http://127.0.0.1:8889/metrics | grep -v '^#' | sed 's/[{ ].*//' | sort -u | head -12`. Expect a name starting `http_server_request_duration`.
5. Run `curl -s http://127.0.0.1:8889/metrics | grep -o 'job="[a-z-]*"' | sort | uniq -c`. Expect one job per service.

## Reset

Nothing changed. To turn telemetry off, run `scripts/stack.sh up` without `STACK_OTEL=1` (runbook).
