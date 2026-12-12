# Setup and secrets

`scripts/synapse` creates, checks and rotates the secrets and certificates the stack needs. A fresh clone runs it once after `scripts/setup.sh` and before `up`, and each rotation is a named step with a stated effect. It prints class names, paths and dates, never a secret value.

Exit codes: 0 ok, 1 a step failed, 2 usage error, 3 refused, or a plan printed because `--yes` is missing (`trust-ca` without `--yes` prints its command and exits 0).

## First run

The order is `scripts/setup.sh` (tools, models, images), then `scripts/synapse init` (every secret and certificate), then `scripts/stack.sh up`. `up` also creates most secrets and only warns when `init` has not run; with `SYNAPSE_REQUIRE_INIT=1` it refuses until it has.

`init` creates what is missing and never overwrites. `--dry-run` lists what it would create and runs nothing. `--leaf-hours N` sets the certificate lifetime (see [Leaf lifetime](#leaf-lifetime)).

```sh
scripts/synapse init --dry-run
scripts/synapse init
scripts/synapse doctor
```

Without `--dry-run`, `init` needs podman running only when keys in `.env` are missing (the Langfuse values are checked against its volumes). If podman is not answering then, `init` exits 1 with a hint.

## Check

`doctor` is read-only. It prints ok, warn, fail or skip for each check and exits 1 if any check fails. `--json` prints machine-readable output. `--brief` runs only `env.file`, `env.keys`, `secret.files` and `audit.keys`, plus `pki.ca` when `STACK_MTLS=1`.

| Id | Fails or warns when |
|---|---|
| `env.file` | `.env` is missing or not mode 600 |
| `env.keys` | a generated key in `.env` is empty |
| `secret.files` | a token file is missing, not mode 600, or in a directory that is not 700. `dob-pepper` counts only when `STACK_DEMO=1` |
| `tokens.distinct` | two tokens share a value |
| `audit.keys` | an audit key ring has no key |
| `pki.ca` | fails if the CA is missing or expired. Warns within 30 days of expiry |
| `pki.phase2` | fails if the next CA is ready, not yet the issuer, and the CA expires within 7 days |
| `pki.leaves` | fails if a leaf is missing or expires within 1 hour. Warns within 8 hours, the point where the renewer should already have renewed it |
| `pki.leaf_hours` | fails if the `leaf_hours` file or `SYNAPSE_PKI_LEAF_HOURS` is invalid. Warns if leaves live longer than 25 hours but neither is set. Reports the variable as the source when it is set |
| `pki.modes` | a `tls.key` is not 600 or a directory is not 700 |
| `pki.webtransport` | QUIC only (`STACK_QUIC=1`, the default under `STACK_MTLS=1`; see `docs/quic.md`). Fails if the WebTransport certificate is missing or expired. Warns within 3 days of expiry. Skips when QUIC is off |
| `ant.login` | warns if the `ant` credentials file is missing. Fails on a bad mode |
| `keychain.trust` | fails if the macOS keychain does not trust the CA. Skips off macOS |
| `watcher.alive` | the certificate renewer is not running |
| `services.certs` | a running service serves an old certificate |

A leaf is a short-lived certificate for one service. The CA is the local certificate authority that signs them.

## Rotate

`rotate CLASS` prints a plan and changes nothing until you add `--yes`. `rotate --list` shows every class and its safety.

On a demo or mTLS stack, set the same `STACK_*` variables you used for `up` (`STACK_DEMO=1`, `STACK_MTLS=1`, `STUDIO_USE_ANT_LOGIN=1`). `rotate` asks podman which stack is running. If that stack has an overlay your shell lacks, it exits 3, changes nothing and prints the prefix to use. The examples below use the demo and mTLS prefix; drop it on a plain stack.

```sh
scripts/synapse rotate --list
STACK_DEMO=1 STACK_MTLS=1 scripts/synapse rotate staff-token          # plan only
STACK_DEMO=1 STACK_MTLS=1 scripts/synapse rotate staff-token --yes
```

| Kind | Classes | With `--yes` |
|---|---|---|
| Roll-safe (can rotate while the stack runs) | `staff-token`, `knowledge-read`, `knowledge-write`, `studio-gateway`, `studio-token`, `livekit`, `nextauth`, `redis-auth` | Writes a new value and recreates the services that read it. Missing secrets the recreate needs are created first and listed as `created: ...` |
| Roll-safe, no service to recreate | `test-reset-token`, `viewer-password` | Writes a new value. `test-reset-token` takes effect at the next `up --test`. `viewer-password` needs `scripts/stack.sh up` to re-seed the login. Neither restarts Langfuse |
| Roll-safe, certificates | `ca`, `leaf` | Re-issues certificates. See below |
| Add-only | `audit-callstate`, `audit-studio` | Adds a key id. Old ids stay, so old records still verify |
| Refused (exit 3) | `dob-pepper`, `langfuse-salt`, `langfuse-encryption-key`, `langfuse-store-passwords`, `langfuse-admin-password`, `langfuse-project-keys` | Nothing. A new value makes stored data unreadable |
| Refused (exit 3) | `ant-login`, `console-users` | Nothing. They are managed outside this tool |

The refusal text names the safe path.

`rotate leaf` and `rotate ca` do not recreate services (after a CA switch you recreate the agent yourself, see [CA roll](#ca-roll)). Python services, tts and Whisper pick up new leaves within `TLS_RELOAD_SECONDS` (30 s). Langfuse reads its certificates at start, so the command restarts it when `STACK_MTLS=1`.

The command prints the fallback `scripts/stack.sh recreate <services>`. Run `synapse doctor` and read `services.certs` to confirm.

## Trust the CA

`trust-ca` adds the CA to your macOS login keychain. It prints the command and runs it only with `--yes`. It never uses `sudo`, and macOS may ask for your password. Off macOS it exits 3 and prints the macOS command.

```sh
scripts/synapse trust-ca --yes
```

## Leaf lifetime

Set the lifetime once and later renewals keep it. The range is 9 to 720 hours.

```sh
scripts/synapse init --leaf-hours 336
STACK_DEMO=1 STACK_MTLS=1 scripts/synapse rotate leaf --leaf-hours 336 --yes
```

Both write `<pki dir>/leaf_hours` and pass the value to the certificate steps, so it wins over an exported `SYNAPSE_PKI_LEAF_HOURS`. `pki.py new-ca`, `renew` and `watch` also record an exported value when no file exists yet, and never replace one. A running `pki.py watch` renewer reads the lifetime at start: restart it to pick the file up. A renewer started with `SYNAPSE_PKI_LEAF_HOURS` exported keeps that value because the variable wins over the file, so restart it without the variable to use the file. `init` writes it after the secrets step and before the certificate steps. The lifetime comes from the first of these:

1. The environment variable `SYNAPSE_PKI_LEAF_HOURS`
2. The `leaf_hours` file
3. 24 hours

## CA roll

`doctor` shows the CA expiry in `pki.ca`. The CA lasts 90 days, and the roll window opens 30 days before expiry. Once the window opens, the renewer prepares the next CA.

Until then `rotate ca` exits 3. If the window is open but no next CA exists (no renewer is running), it exits 3 and tells you to run `rotate leaf --yes` first, which prepares it. After that it runs the second phase, `pki.py renew --switch-issuer`, which makes the next CA the issuer (the CA that signs new leaves).

```sh
STACK_DEMO=1 STACK_MTLS=1 scripts/synapse rotate ca --yes
scripts/synapse trust-ca --yes
```

Right after the switch, recreate the agent (and `customer` under demo plus mTLS) with the printed `scripts/stack.sh recreate agent` line. From the switch on, `livekit-tls` serves a leaf from the new CA within 30 seconds, and an agent started earlier trusts only the old CA, so waiting breaks calls.

## Seed and users

```sh
scripts/synapse seed demo [--rotate]
scripts/synapse user add NAME --role ROLE
scripts/synapse user add NAME --roles admin,supervisor
scripts/synapse status
```

`seed demo` seeds the demo accounts. The stack must be up: `stack.sh seed` waits up to 60 s and exits 2 if a service is not ready. `--rotate` rotates the demo passwords. `user add` makes the console prompt for the password.

## Interactive prompt

Run `scripts/synapse` with no command in a terminal. It prints a check summary and the next step, then opens `synapse> `.

```text
synapse> doctor --brief
synapse> help rotate
synapse> exit
```

Each line runs the same command as on the command line. A nonzero exit prints `rc N`.

## When `up` complains

`scripts/stack.sh up` runs `doctor --brief` first. If secrets are missing it warns and carries on, because `up` creates most of them itself. With `SYNAPSE_REQUIRE_INIT=1` it exits 1 instead.

```sh
SYNAPSE_REQUIRE_INIT=1 scripts/stack.sh up
```
