# Reseed the demo callers: do it by hand

These steps reset C2001 to C2003 and check that nothing secret was printed. The full runbook is [reseed-demo-callers.md](../reseed-demo-callers.md). Run from the main checkout with the stack up.

## Before you start

- Erase C2001 to C2003 on `/admin/privacy` as the superuser. Each erasure must end `done`.
- `localhost/synapse-app:latest` holds the card_orders fix.
- `export BACKUP_DIR=$HOME/synapse-run/reseed-backup`, outside the repo.

## Steps

1. Run `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh`. Expect `1/6 backup` to `6/6 verify (counts only)`, then `cards [...]`, `card_orders [...]` and a `done; ...` line. Expect no pin, date of birth or card ending in the output.
2. Run `awk -F'\t' 'NF==3 {print $1}' .secrets/demo/seed-callers.env | sort | uniq -c`. Expect counts per kind: `customer-id`, `pin`, `dob`, `card-last4`.
3. Run `stat -f '%Sp  modified %Sm' -t '%Y-%m-%d %H:%M' .secrets/demo/seed-callers.env`. Expect `-rw-------` and a time from the last minutes.

## Reset

Delete `$BACKUP_DIR`: it holds the old seed file in clear. Callers C2004 to C2006 need no reset.
