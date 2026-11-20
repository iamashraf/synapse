# 4. Accounts and roles

The console has four roles. Each role creates the one below it, and nobody resets another user's password. This section covers the first login, the hierarchy and password recovery.

## Where credentials live

Read credentials from these files. They never appear in docs, logs or chat.

| Secret | File |
|---|---|
| Staff demo accounts | `secrets/demo-roster.md` (mode 600, written by `scripts/stack.sh seed`) |
| Demo caller accounts C2001 to C2003 | the demo accounts file written by `python -m synapse.callstate seed-callers` |
| Langfuse admin password | `LANGFUSE_ADMIN_PASSWORD` in the stack `.env` |

On the author's machine the caller file is `.claude/worktrees/integration-3/.secrets/demo/seed-callers.env`. On yours, it is wherever you pointed `--out` (see `synapse/callstate/demo_seed.py`).

## First user

Load the staff roster, then add a first admin at a terminal. The command asks for a password twice and never prints it.

```sh
STACK_DEMO=1 STACK_MTLS=1 scripts/stack.sh seed
podman exec -it synapse-console-1 python -m synapse.console users add NAME --role admin
```

## Hierarchy

| Role | Creates | Can disable |
|---|---|---|
| superuser | admin | admin |
| admin | supervisor | supervisor |
| supervisor | agent | agent |
| agent | nobody | nobody |

- Create a user on the Users page. The creator receives a one-time invite code to hand over.
- The new user activates with the code and sets their own password.
- A change of your own password goes through the page (`POST /api/me/password`). The route that reset another user's password was removed.

## Recover a lost password

The only recovery is the operator command, run on the machine. It writes a one-time password to a file (mode 600), forces a change at next sign-in, ends sessions and writes an audit row.

```sh
podman exec synapse-console-1 python -m synapse.console users reset-password NAME --out /tmp/NAME.txt
```

Read the file, then delete it. See ADR 0050.

Verified: row 21 (reset route gone). Rows 20 and 22 are unverified.
