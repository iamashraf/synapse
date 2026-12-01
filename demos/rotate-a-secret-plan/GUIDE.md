# Rotate a secret: the plan: do it by hand

These steps repeat the demo without the spec. Everything runs in a terminal in the repo checkout (it needs `.venv`).

## Steps

1. `scripts/synapse rotate --list`. Expect a row `staff-token  roll-safe  ...`.
2. `STACK_DEMO=1 STACK_MTLS=1 scripts/synapse rotate staff-token` (no `--yes`). Expect the plan and "nothing changed; re-run with --yes to apply".
3. `find .secrets -type f -mmin -2 | wc -l`. Expect 0.

## Reset

Nothing: plan only.
