# Reseed the demo callers

The demo callers C2001 to C2003 start each take with an unfrozen card and no replacement order. A run freezes the card and orders a replacement, and the bank has no unfreeze. Reseed before every take to get that start back.

## What it changes

- Only C2001 to C2003: their customers, cards and card orders are reset.
- New credentials go to `<repo>/.secrets/demo/seed-callers.env`. Read them from there; never paste them into docs or chat.
- It does not touch other customers, calls or audit rows.
- Memory summaries from old calls stay until a superuser clears them on the console erasure page.

## Before you start

- The stack is up and the call-state container is healthy.
- `<app image>` holds the card_orders fix. Without it, the old order row survives the reset and the agent says the card was already ordered.
- The card_orders fix is on `main`. Build with `STACK_DEMO=1 scripts/build_images.sh app` so `localhost/synapse-app:latest` holds it.

## Steps

The script `scripts/demo_reseed.sh` runs steps 1 to 5 (it prints counts only). `APP_IMAGE` defaults to `localhost/synapse-app:latest`. Run it from `<repo>`:

```sh
DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh
```

Backups go to `$BACKUP_DIR` (default `<repo>/results/demo-out`); set it to a directory outside the repo. From a git worktree, also set `SECRETS_DIR=<main repo>/.secrets/demo`; the secrets are not inside a worktree. The reseed prints a note to clear memory; that is step 6.

By hand, each step is a throwaway container: `podman run --rm --network none --read-only --tmpfs /tmp --user app`, with `<state volume>` mounted at `/state`.

1. Back up `<repo>/.secrets/demo/seed-callers.env` with a timestamp, mode 0600.
2. Back up `state.db` with the sqlite backup API, in a one-shot with the volume mounted read-only. Write it to a backup directory outside the repo, mode 0600.
3. Reseed in a one-shot:
   ```sh
   podman run --rm --network none --read-only --tmpfs /tmp --user app \
     -e SYNAPSE_DEMO_SEED=1 -e DOB_PEPPER_FILE=/run/demo/dob_pepper \
     -v <state volume>:/state -v <repo>/.secrets/demo/dob_pepper:/run/demo/dob_pepper:ro \
     -v <private temp dir>:/out <app image> \
     python -m synapse.callstate seed-callers --db /state/state.db --out /out/seed.env --reset
   ```
   Mount a directory, not the single file: the seed file is replaced by rename, which fails on a mounted file. Put a copy of the old seed file in the temp dir first (mode 0700 dir, 0600 file).
4. Copy `seed.env` over the seed file with mode 0600 (temp file, then `mv`). Delete the temp dir.
5. Verify, read-only, counts only. Each of C2001 to C2003 has active cards and no `frozen` card, and `card_orders` has 0 rows for them. Run `podman ps` and check call-state is healthy.
6. Clear the callers' memory on the console erasure page. It needs a superuser login (`erasure.run`), so the demo caller credentials cannot do it.

If the reseed fails, stop. It is one transaction, so the bank is unchanged. Restore from the backups only if a check shows damage.

## Safety rules

- Use `podman run --rm` throwaway containers with unique names, plus read-only checks.
- Never `exec` into an existing container. The machine is shared.
- Never stop, restart, remove or prune anything that already exists. Never remove a volume.
- Do not print or log credentials, PINs, birth dates, one-time codes or tokens.
