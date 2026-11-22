# Setup and secrets

`scripts/synapse` creates, checks and rotates the secrets and certificates the stack needs. It exists so a fresh clone has one command to run before `up`, and so a rotation is a named step with a stated blast radius. It never prints a secret value, only class names, paths and dates.

Exit codes are the same for every command:

| Code | Meaning |
|---|---|
| 0 | ok |
| 1 | a step failed |
| 2 | usage error |
| 3 | refused, or nothing changed because `--yes` was missing |

## First run

`init` creates what is missing and never overwrites. Run it, then check the result.

```sh
scripts/synapse init --dry-run   # list what would be created
scripts/synapse init
scripts/synapse doctor
```

Options:

| Flag | Effect |
|---|---|
| `--dry-run` | List what would be created. Run nothing. |
| `--leaf-hours N` | Certificate lifetime in hours (9 to 720). See [Leaf lifetime](#leaf-lifetime). |

`init` needs podman running. If it is not, `init` says so and stops.

## Check

`doctor` is read-only. It prints one line per check as ok, warn, fail or skip, and exits 1 if any check fails.

```sh
scripts/synapse doctor
scripts/synapse doctor --json    # machine-readable
scripts/synapse doctor --brief   # presence checks only
```

`--brief` runs `env.file`, `env.keys`, `secret.files` and `audit.keys`. It adds `pki.ca` when `STACK_MTLS=1`.

| Id | Checks |
|---|---|
| `env.file` | `.env` exists, mode 600 |
| `env.keys` | every generated key in `.env` is set |
| `secret.files` | token files exist, mode 600, in 700 directories |
| `tokens.distinct` | no two tokens share a value |
| `audit.keys` | each audit key ring has a key |
| `pki.ca` | CA exists, warns within 30 days of expiry |
| `pki.phase2` | fails if the next CA is ready, not yet the issuer, and the CA expires within 7 days |
| `pki.leaves` | all leaves exist, warns within 72 hours of expiry |
| `pki.leaf_hours` | the `leaf_hours` file is valid |
| `pki.modes` | `tls.key` files 600, directories 700 |
| `ant.login` | the `ant` credentials file is mode 600 |
| `keychain.trust` | the macOS keychain trusts the CA (skip off macOS) |
| `watcher.alive` | the certificate renewer is running |
| `services.certs` | running services serve the certificate on disk |

`dob-pepper` is checked only when `STACK_DEMO=1`.

## Rotate

`rotate CLASS` shows a plan. Nothing changes until you add `--yes`. Without `--yes` it exits 3.

```sh
scripts/synapse rotate --list
scripts/synapse rotate staff-token          # plan only
scripts/synapse rotate staff-token --yes
```

| Class kind | Classes | What `--yes` does |
|---|---|---|
| Roll-safe | `staff-token`, `knowledge-read`, `knowledge-write`, `studio-gateway`, `studio-token`, `test-reset-token`, `livekit`, `nextauth`, `redis-auth`, `viewer-password`, `ca`, `leaf` | Writes a new value. For secrets, recreates the services that read it. |
| Add-only | `audit-callstate`, `audit-studio` | Adds a new key id. Old ids stay so old records still verify. |
| Refused (exit 3) | `dob-pepper`, `langfuse-salt`, `langfuse-encryption-key`, `langfuse-store-passwords`, `langfuse-admin-password`, `langfuse-project-keys` | Nothing. |

The refused classes are tied to stored data. A new value makes that data unreadable, and Langfuse applies its login and store values only on first start. The refusal text names the safe path.

`rotate leaf` and `rotate ca` do not recreate services. Python services, tts and Whisper pick up new leaves within `TLS_RELOAD_SECONDS` (30 s). The command prints the fallback `scripts/stack.sh recreate <services>`. Then run `synapse doctor` and look at `services.certs`.

Langfuse and the agent's trust bundle are read at start. When `STACK_MTLS=1`, the command restarts Langfuse for you.

## Trust the CA

`trust-ca` adds the local CA to your macOS login keychain. Without `--yes` it prints the command and stops.

```sh
scripts/synapse trust-ca         # print the command
scripts/synapse trust-ca --yes   # run it
```

The command never uses `sudo`. macOS may ask for your password. Off macOS the command exits 3 and prints the macOS command for reference.

## Leaf lifetime

Leaves are the short-lived server and client certificates. Set their lifetime once and renewals keep it.

```sh
scripts/synapse init --leaf-hours 336
scripts/synapse rotate leaf --leaf-hours 336 --yes
```

Both write `<pki dir>/leaf_hours`. `init` writes it after the secrets step and before the certificate steps.

The lifetime comes from the first of these:

1. The environment variable `SYNAPSE_PKI_LEAF_HOURS`
2. The `leaf_hours` file
3. 24 hours

## CA roll

The CA lasts 90 days. The roll window opens 30 days before expiry. Before then `rotate ca` exits 3 and prints the open date.

```sh
scripts/synapse rotate ca          # plan only
scripts/synapse rotate ca --yes    # switch the issuer
scripts/synapse trust-ca --yes     # trust the new CA
```

`rotate ca` runs the second phase of the roll (`pki.py renew --switch-issuer`). The current CA's window opens 2027-01-17 and it expires 2027-02-16. After the switch, recreate the agent before the old CA expires.

`doctor` fails `pki.phase2` if the switch is still pending within 7 days of expiry.

## Seed and users

```sh
scripts/synapse seed demo              # needs STACK_DEMO=1
scripts/synapse seed demo --rotate     # rotate the demo passwords
scripts/synapse user add NAME --role ROLE
scripts/synapse user add NAME --roles admin,supervisor
scripts/synapse status
```

`user add` makes the console prompt for the password. There is no `seed callers` command.

## Interactive prompt

Run `scripts/synapse` with no command in a terminal. It prints a check summary and the next step, then opens `synapse> `.

```text
synapse> doctor --brief
synapse> help rotate
synapse> exit
```

Every line runs the same command as on the command line. A nonzero exit prints `rc N`.

## When `up` complains

`scripts/stack.sh up` runs `doctor --brief` first. If secrets are missing it warns and carries on, because `up` creates most of them itself.

Set `SYNAPSE_REQUIRE_INIT=1` to make it stop with exit 1 instead.

```sh
SYNAPSE_REQUIRE_INIT=1 scripts/stack.sh up
```
