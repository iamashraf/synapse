# Test callers: reseed C2001 to C2003

Demo callers C2001 to C2003 start each take with an unfrozen card and no replacement order. A run freezes the card and orders a replacement, and the bank has no unfreeze. Reseed before every take.

## What it changes

- Only C2001 to C2003: customers, cards and card orders reset. C2004 to C2006 and their credentials are kept.
- New credentials go to `<repo>/.secrets/demo/seed-callers.env`. Never paste them into docs or chat.
- Other customers, calls and audit rows are untouched.
- Memory summaries, voice templates and voice consent from old calls stay until a superuser erases the callers on the console erasure page (step 0).

## Before you start

- The stack is up and call-state is healthy.
- The app image holds the card_orders fix (on `main`). Without it the old order row survives and the agent says the card was already ordered. Build with `STACK_DEMO=1 scripts/build_images.sh app` so `localhost/synapse-app:latest` holds it.

## Steps

Erase first, then reseed.

0. Erase C2001 to C2003 on the console erasure page. It needs a superuser login (`erasure.run`); demo caller credentials cannot do it. Each erasure must end `done`. It deletes memory, the voice template and voice consent.

Then run from `<repo>`. The script runs steps 1 to 5 below, plus the voice steps when the demo voiceprint store exists (see [Voice enrolment](#voice-enrolment)). It prints counts only. `APP_IMAGE` defaults to `localhost/synapse-app:latest`.

```sh
DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh
```

Backups go to `$BACKUP_DIR` (default `<repo>/results/demo-out`); set it outside the repo. They hold the erased callers' consent rows and tombstones, which are personal data. Keep only the last backup you need and delete older `state-backup-*.db` and `seed-callers-backup-*.env` files by hand (at most 7 days old). From a git worktree, also set `SECRETS_DIR=<main repo>/.secrets/demo` and `VOICE_WAV_DIR=<main repo>/results/demo-out/wav-voice`. The script then refuses to recreate call-state and prints the command to run from the main repo.

By hand, each step is a throwaway container: `podman run --rm --network none --read-only --tmpfs /tmp --user app`, with `<state volume>` at `/state`.

1. Back up `<repo>/.secrets/demo/seed-callers.env` with a timestamp, mode 0600.
2. Back up `state.db` with the sqlite backup API, in a one-shot with the volume mounted read-only. Write it outside the repo, mode 0600.
3. Reseed:
   ```sh
   podman run --rm --network none --read-only --tmpfs /tmp --user app \
     -e SYNAPSE_DEMO_SEED=1 -e DOB_PEPPER_FILE=/run/demo/dob_pepper \
     -v <state volume>:/state -v <repo>/.secrets/demo/dob_pepper:/run/demo/dob_pepper:ro \
     -v <private temp dir>:/out <app image> \
     python -m synapse.callstate seed-callers --db /state/state.db --out /out/seed.env --reset
   ```
   Mount a directory, not the single file: the seed file is replaced by rename, which fails on a mounted file. Put a copy of the old seed file in the temp dir first (dir 0700, file 0600).
4. Copy `seed.env` over the seed file with mode 0600 (temp file, then `mv`). Delete the temp dir.
5. Verify, read-only, counts only. Each of C2001 to C2003 has active cards and no `frozen` card, and `card_orders` has 0 rows for them. Check `podman ps` shows call-state healthy.

If the reseed fails, stop. It is one transaction, so the bank is unchanged. Restore from the backups only if a check shows damage.

## Start clean: wipe the old demo data

Each customer has an opaque ref (`cus_...`) in call-state's `customer_refs` table. Old data is not migrated: wipe it and seed fresh customers.

1. Stop call-state and memory. The script refuses while either runs and never stops anything itself.
2. `DEMO_WIPE_CONFIRM=1 scripts/demo_wipe.sh`. It backs up `state.db`, `memory.db` and `mem0` to `results/demo-out/wipe-<time>/`, then deletes them. It never touches Langfuse, other projects' volumes or the audit logs.
3. Start the stack (`STACK_DEMO=1`). With `SYNAPSE_DEMO_SEED=1`, call-state seeds C1001 and C1002 with fresh refs and random PINs and card endings. It writes them to `<repo>/.secrets/demo/bank-seed/bank.env` (mode 0600, section `bank`: `customer-id`, `pin`, `debit-last4`, `credit-last4`). Without the flag the bank starts empty. A bank seeded before this change keeps its old C1001 and C1002 rows (known PINs): wipe it and restart.
4. `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh all`, then `add-callers` if needed. Each caller gets a new ref.
5. To add more: `python -m synapse.callstate add-customer --name "Gus Demo" --out /tmp/seed.env` (ids C3001 up). Run it in a throwaway container on the state volume with `SYNAPSE_DEMO_SEED=1`, as `demo_reseed.sh` does for `seed-callers`.

## Fresh callers C2004 to C2006

Use these when a demo needs a caller nobody has used yet (unfrozen card, no memory facts) without an erase or reseed. Each is added once and stays as the demo left it.

| Id | Name | Cards |
|---|---|---|
| C2004 | Dee Demo | one debit |
| C2005 | Eli Demo | one debit |
| C2006 | Fay Demo | one debit, one credit |

Add the missing ones. No erase needed first:

```sh
DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh add-callers
```

- It backs up like a reseed, then runs `seed-callers --add`. It never deletes or rewrites an existing customer or card, and appends only the new callers to the seed file.
- It skips every voice step: the new ids are not voice-enrolled.
- A second run is a no-op.
- The app image must hold this change. Recreate console so `CONSOLE_SIM_CUSTOMERS` lists the new ids.

A fresh caller is used up once any demo has called as it. The verify step shows the bank side (a `frozen` card or a `card_orders` row) but not memory facts, so treat every called id as used. To get them back:

1. Erase them on the erasure page. This clears memory, the voice template and voice consent, not cards or card orders.
2. Run `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh all`. It resets all six (`seed-callers --reset --all`) with new credentials. A plain reset never touches C2004 to C2006.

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
- Never stop, restart, remove or prune anything that exists. Never remove a volume.
- Never print or log credentials, PINs, birth dates, one-time codes or tokens.

## Voice enrolment

Ana Demo (C2001) can pass the voice check on the demo stack. Only C2001 is enrolled, from a synthetic Kokoro voice (`am_echo`). Never enrol a real person's recording.

| Piece | Where |
|---|---|
| Sealed template store | `<repo>/.secrets/demo/voiceprint/voiceprints.sealed` (folder 0700, file 0600, git-ignored) |
| Its key | `<repo>/.secrets/demo/voiceprint-key/key` (folder 0700, file 0600, git-ignored) |
| Call-state settings | `deploy/compose.demo.yaml`: `VOICEPRINT_SEED`, `VOICEPRINT_KEY_FILE`, store folder writable, key folder read-only, call-state only |
| In-call enrolment | off: `SYNAPSE_VOICE_ENROL` is not set |

Make it once:

```sh
PKI_DIR=<repo>/.pki/live/agent-client scripts/demo_caller_wavs.sh results/demo-out/wav-voice
PKI_DIR=<repo>/.pki/live/agent-client VOICE=am_adam scripts/demo_caller_wavs.sh results/demo-out/wav-voice-stranger
scripts/demo_voice_enrol.sh enrol results/demo-out/wav-voice
scripts/demo_voice_enrol.sh check results/demo-out/wav-voice results/demo-out/wav-voice-stranger
```

- `enrol` refuses if a key or store exists: a new key would orphan the store call-state loaded. Move both folders aside to start over.
- `check` must print four `pass` lines: the same voice matches and the stranger does not, plain and after an Opus round trip. Measured 2026-12-04 (am_echo): same voice scores +0.286 and +0.213; strangers score -0.302 or lower (four voices tried, worst case am_adam).
- Call-state reads the store at start. Recreate it with `STACK_DEMO=1` after the first enrolment. Its log must not show `voiceprint seed refused`.

Know before you use it:

- `id.wav` speaks C2001's ID in the enrolled voice. With `SYNAPSE_VOICE_AS_STRONG=1` it authenticates as C2001, so the lost-card freeze runs without a PIN. Keep the WAVs under `results/` (git-ignored) and mute the ID in published audio.
- The threshold is `VOICEPRINT_THRESHOLD`, default 0.5. It is an untuned demo default, not measured on real callers or telephone audio. Call-state logs it at start. Tune it on your own recordings before real use.
- There is no anti-spoofing. A replay or voice clone passes. The same synthetic voice enrols and calls, so this proves the pipeline, not accuracy.
- An erasure (console or in-call forget) removes C2001's template and consent.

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
- Call-state rereads the store when the file changes. The recreate only covers a call-state that started with no store.
- The last line says `done; C2001 voice re-enrolled`, or names what was skipped.

### After the caller voice changes: replace

Make the WAVs in the new voice, then `scripts/demo_voice_enrol.sh replace <WAV folder>`. It replaces C2001's template, keeps the rest of the store and leaves consent alone. No recreate needed. Run `check` after it.

### One-time key move (stacks enrolled before the key had its own folder)

`scripts/stack.sh` moves the key from `voiceprint/` to `voiceprint-key/key` (mode 600) whenever it runs with `STACK_DEMO=1` (`up`, `recreate`), before any container starts. A copy in both places is removed. Two different keys stop the script with `two different voiceprint keys`: keep the one the store was sealed with.

To move it by hand before the first recreate (else call-state logs `voiceprint seed refused` and nobody is enrolled):

```sh
git check-ignore -q .secrets/demo/voiceprint-key/key && echo ignored   # must print "ignored"
mkdir -p -m 700 .secrets/demo/voiceprint-key
mv .secrets/demo/voiceprint/key .secrets/demo/voiceprint-key/key
chmod 600 .secrets/demo/voiceprint-key/key
```
