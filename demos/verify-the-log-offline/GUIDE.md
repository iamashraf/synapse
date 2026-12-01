# Verify a signed log offline: do it by hand

These steps repeat the demo without the spec. Everything runs in a terminal in the repo checkout (it needs `.venv`).

## Steps

1. Make a scratch log: `.venv/bin/python e2e/demo/pl_scratch.py audit /tmp/pl/machine-a`, then `cp -R /tmp/pl/machine-a /tmp/pl/machine-b` and again to `machine-c`.
2. Run `.venv/bin/python scripts/audit_verify.py verify --log-dir /tmp/pl/machine-b/log --key-dir /tmp/pl/machine-b/keys; echo "exit $?"`. Expect `ok rows=9 segments=1` and `exit 0`.
3. On the copy: `perl -pi -e 's/"decision":"deny"/"decision":"allow"/ if $. == 2' /tmp/pl/machine-c/log/audit-000001.jsonl`.
4. Verify `machine-c` the same way. Expect `broken mac audit-000001.jsonl:2 seq=1` and `exit 1`.

## Reset

Only `$DEMO_OUT/verify-the-log-offline/scratch/`. No container, no stack file.
