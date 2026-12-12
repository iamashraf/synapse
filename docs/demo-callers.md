# Reseed the demo callers

The demo callers C2001 to C2003 start each take with an unfrozen card and no replacement order. A run freezes the card and orders a replacement, and the bank has no unfreeze. Reseed before every take to get that start back.

## What it changes

- Only C2001 to C2003: their customers, cards and card orders are reset. The fresh callers C2004 to C2006 and their credentials are kept.
- New credentials go to `<repo>/.secrets/demo/seed-callers.env`. Read them from there; never paste them into docs or chat.
- It does not touch other customers, calls or audit rows.
- Memory summaries, voice templates and voice consent from old calls stay until a superuser erases the callers on the console erasure page (step 0).

## Before you start

- The stack is up and the call-state container is healthy.
- `<app image>` holds the card_orders fix. Without it, the old order row survives the reset and the agent says the card was already ordered.
- The card_orders fix is on `main`. Build with `STACK_DEMO=1 scripts/build_images.sh app` so `localhost/synapse-app:latest` holds it.

## Steps

The order is: erase first, then reseed.

0. Erase C2001 to C2003 on the console erasure page. It needs a superuser login (`erasure.run`), so the demo caller credentials cannot do it. Each erasure must end `done`. It deletes memory, the voice template and voice consent.

Then `scripts/demo_reseed.sh` runs steps 1 to 5 below, and the voice steps when the demo voiceprint store exists (see [Voice enrolment](#voice-enrolment)). It prints counts only. `APP_IMAGE` defaults to `localhost/synapse-app:latest`. Run it from `<repo>`:

```sh
DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh
```

Backups go to `$BACKUP_DIR` (default `<repo>/results/demo-out`); set it to a directory outside the repo. Backups hold the erased callers' consent rows and tombstones, so they are personal data: keep only the last backup you need to restore, and delete older `state-backup-*.db` and `seed-callers-backup-*.env` files by hand (at most 7 days old). From a git worktree, also set `SECRETS_DIR=<main repo>/.secrets/demo` and `VOICE_WAV_DIR=<main repo>/results/demo-out/wav-voice`; the secrets and WAVs are not inside a worktree. The script then refuses to recreate call-state and prints the command to run from the main repo.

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

If the reseed fails, stop. It is one transaction, so the bank is unchanged. Restore from the backups only if a check shows damage.

## Start clean: wipe the old demo data

Each customer now has an opaque ref (`cus_...`) in call-state's `customer_refs` table. Old data is not migrated: wipe it and seed fresh customers.

1. Stop call-state and memory. The script refuses while either runs, and never stops anything itself.
2. `DEMO_WIPE_CONFIRM=1 scripts/demo_wipe.sh`. It backs up `state.db`, `memory.db` and the `mem0` folder to `results/demo-out/wipe-<time>/`, then deletes them. It never touches Langfuse, other projects' volumes, or the audit logs.
3. Start the stack (`STACK_DEMO=1`). Call-state seeds C1001 and C1002 with fresh refs and random PINs and card endings, only because `SYNAPSE_DEMO_SEED=1` is set. It writes them to `<repo>/.secrets/demo/bank-seed/bank.env` (mode 0600, section `bank`: `customer-id`, `pin`, `debit-last4`, `credit-last4`). Without the flag the bank starts with no customers. A bank seeded before this change keeps its old C1001 and C1002 rows (known PINs): wipe it with `scripts/demo_wipe.sh` and restart to get random ones.
4. `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh all`, then `add-callers` if needed. Each caller gets a new ref.
5. To add more: `python -m synapse.callstate add-customer --name "Gus Demo" --out /tmp/seed.env` (same gates and insert as the seed; ids C3001 up). Run it in a throwaway container on the state volume with `SYNAPSE_DEMO_SEED=1`, as step 2 of `demo_reseed.sh` runs `seed-callers`.

## Fresh callers C2004 to C2006

Use these when a demo needs a caller nobody has used yet, such as an unfrozen card or no memory facts, without an erase or a reseed. Each is added once and then stays as the demo left it.

| Id | Name | Cards |
|---|---|---|
| C2004 | Dee Demo | one debit |
| C2005 | Eli Demo | one debit |
| C2006 | Fay Demo | one debit, one credit |

Add the ones that do not exist yet. No erase is needed first:

```sh
DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh add-callers
```

- It backs up like a reseed, then runs `seed-callers --add`. It never deletes or rewrites an existing customer or card. It appends only the new callers to the seed file's callers section.
- It skips every voice step. The new ids are not voice-enrolled.
- A second run is a no-op.
- The app image must hold this change, and console must be recreated so `CONSOLE_SIM_CUSTOMERS` lists the new ids.

When is a fresh caller used up, and how to get it back:

- **Consumed:** once any demo has called as it. The verify step shows the bank side: a `frozen` card status or a `card_orders` row for that id. It cannot show memory facts, so treat every called id as used.
- **Erase:** the erasure page clears memory, the voice template and voice consent for these ids too. It does not touch cards or card orders.
- **Reset them:** erase them, then `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh all`. That resets all six (`seed-callers --reset --all`) with new credentials. A plain reset never touches C2004 to C2006.

## Throwaway customers

Use one for a take that changes the bank, then remove it. No erase and no reseed.

```sh
DEMO_CUSTOMER_CONFIRM=1 scripts/demo_customer.sh add "Lena Demo"   # prints the new id (C3xxx)
# run the spec with DEMO_PERSONA='Lena Demo', check the take
DEMO_CUSTOMER_CONFIRM=1 scripts/demo_customer.sh remove C3005
```

| | Detail |
|---|---|
| Add | Random PIN and birth date, one debit card, a made-up number in Ofcom's drama range (07700 900300 to 900999), marked as removable |
| Remove takes | Memory, voiceprint, the customer's calls and their rows, bank rows, cards, seed-file credentials |
| Remove keeps | Audit logs and chains (opaque ref only) and traces |
| Remove refuses | C1001 to C2006, any customer without the mark (including ones added before it existed), a live call, an unwritable audit chain |
| Audit | Its own signed chain, `/audit/demo-admin` on the audit volume. `scripts/audit_verify.py verify` on the volume root checks it with the other chains |
| Exit 3 | Removed, but the audit outcome row is missing. Do not run it again |

- Operator only: there is no HTTP route.
- A removed id is not given out again.
- The app image must hold `remove-customer`, and call-state must have started on it once (it adds the mark's column).

## Safety rules

- Use `podman run --rm` throwaway containers with unique names, plus read-only checks.
- Never `exec` into an existing container. The machine is shared.
- Never stop, restart, remove or prune anything that already exists. Never remove a volume.
- Do not print or log credentials, PINs, birth dates, one-time codes or tokens.

## Voice enrolment

Ana Demo (C2001) can pass the voice check on the demo stack. Only C2001 is enrolled, from a synthetic Kokoro voice (`am_echo`). Never enrol a real person's recording.

| Piece | Where |
|---|---|
| Sealed template store | `<repo>/.secrets/demo/voiceprint/voiceprints.sealed` (folder 0700, file 0600, git-ignored) |
| Its key | `<repo>/.secrets/demo/voiceprint-key/key` (folder 0700, file 0600, git-ignored) |
| Call-state settings | `deploy/compose.demo.yaml`: `VOICEPRINT_SEED`, `VOICEPRINT_KEY_FILE`, the store folder mounted writable and the key folder read-only, on call-state only |
| In-call enrolment | stays off: `SYNAPSE_VOICE_ENROL` is not set |

Make it once:

```sh
PKI_DIR=<repo>/.pki/live/agent-client scripts/demo_caller_wavs.sh results/demo-out/wav-voice
PKI_DIR=<repo>/.pki/live/agent-client VOICE=am_adam scripts/demo_caller_wavs.sh results/demo-out/wav-voice-stranger
scripts/demo_voice_enrol.sh enrol results/demo-out/wav-voice
scripts/demo_voice_enrol.sh check results/demo-out/wav-voice results/demo-out/wav-voice-stranger
```

- `enrol` refuses if a key or store exists. A new key would orphan the store call-state loaded. Move both folders aside to start over.
- `check` must print four `pass` lines: the same voice matches and the stranger does not, plain and after an Opus round trip. Measured on 2026-12-04 (am_echo): same voice +0.286 and +0.213 over the 0.5 threshold; strangers am_adam -0.302 and -0.344, af_heart -0.529 and -0.499, am_michael -0.548 and -0.496, am_liam -0.413 and -0.364.
- Call-state reads the store at start only. Recreate it with `STACK_DEMO=1` after the first enrolment. Its log must not show `voiceprint seed refused`.

What to know:

- `id.wav` speaks C2001's ID in the enrolled voice. With `SYNAPSE_VOICE_AS_STRONG=1` it authenticates as C2001 on the demo stack, so the lost-card freeze runs without a PIN. Keep the WAVs under `results/` (git-ignored) and mute the ID in published audio.
- The match threshold is `VOICEPRINT_THRESHOLD`, default 0.5. 0.5 is an untuned demo default, not measured against real callers or telephone audio. Call-state logs the value at start. Tune it on your own recordings before real use.
- There is no anti-spoofing. A replay or a voice clone passes. The same synthetic voice enrols and calls, so this proves the pipeline, not real-world accuracy.
- The store folder is writable for call-state, so an erasure (console or in-call forget) removes C2001's template and consent. The key folder stays read-only.

### After an erasure: re-enrol

`demo_reseed.sh` runs these steps when the store exists:

| Step | What it does |
|---|---|
| Before any change | Stops with exit 1 if the key or an `enrol-1..3.wav` (`VOICE_WAV_DIR`, default `<repo>/results/demo-out/wav-voice`) is missing. A key still in `voiceprint/` points at the one-time key move |
| 4/6 voice re-enrol | `scripts/demo_voice_enrol.sh reenrol <WAV folder>`: prints `already enrolled`, or puts C2001 back and prints `re-enrolled`. It never makes a key. A failure stops the reseed with exit 1 |
| 5/6 voice consent | Grants consent again (call_id `seed`), as call-state does at start. A failure prints a warning; recreate call-state with `STACK_DEMO=1` to grant it |
| Last, only after `re-enrolled` | `STACK_DEMO=1 STACK_MTLS=<running> scripts/stack.sh recreate callstate`, so call-state loads the store. The stale-image guard still applies |

- Before any change, the script exits 1 and changes nothing when `podman ps` fails, when your shell's `STACK_MTLS` differs from the running stack, or when `SECRETS_DIR` is not this checkout's `.secrets/demo`.
- `DEMO_RESEED_NO_RECREATE=1` skips those checks and the recreate, and prints the command.
- Call-state rereads the store when the file changes, so an erasure always acts on what the file holds. The recreate covers a call-state that started with no store.
- The last line says `done; C2001 voice re-enrolled`, or names what was skipped.

### After the caller voice changes: replace

Make the WAVs in the new voice, then `scripts/demo_voice_enrol.sh replace <WAV folder>`. It replaces C2001's template even when one is there, keeps everything else in the store and leaves consent alone. Call-state rereads the changed file, so no recreate is needed. Run `check` after it.

### One-time key move (stacks enrolled before the key had its own folder)

The key used to sit in `voiceprint/` next to the store. `scripts/stack.sh` moves it to `voiceprint-key/key` (mode 600) whenever it runs with `STACK_DEMO=1` (`up`, `recreate`), before any container starts. A copy left in both places is removed. Two different keys stop the script with `two different voiceprint keys` and nothing started: keep the one the store was sealed with.

To move it by hand instead, before the first recreate (else call-state logs `voiceprint seed refused` and nobody is enrolled):

```sh
git check-ignore -q .secrets/demo/voiceprint-key/key && echo ignored   # must print "ignored"
mkdir -p -m 700 .secrets/demo/voiceprint-key
mv .secrets/demo/voiceprint/key .secrets/demo/voiceprint-key/key
chmod 600 .secrets/demo/voiceprint-key/key
```
