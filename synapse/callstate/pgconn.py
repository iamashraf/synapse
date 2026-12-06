"""Call-state's Postgres connection settings (STORE_BACKEND=postgres): where the server is, and the limits every session runs with.

The keys are the ones deploy/compose.callstate-pg.yaml and compose.mtls.yaml set. There is no DSN string: the password is read from
its file, never from the environment. Every session gets the timeouts as startup options, so no transaction can forget them."""
import os
from pathlib import Path

# The two-integer advisory key space. 1398361665 is ASCII "SYNA"; call-state has its own database, so nothing else shares it.
KEY_CLASS = 1398361665
K_WRITE = 1  # transaction scope: every write transaction takes it first (the port of SQLite's BEGIN IMMEDIATE)
K_SINGLETON = 2  # session scope: the one call-state process
K_MIGRATE = 3  # session scope: startup DDL and seed

# Server-side limits (lock-design 2.3). lock_timeout and idle_in_transaction_session_timeout equal callstate-postgres.conf's.
SESSION_LIMITS = {
    "lock_timeout": "5s",  # the K_WRITE wait behind an outside tool, as SQLite's busy_timeout=5000 was
    "statement_timeout": "10s",  # no route statement is slow; the purge raises it with SET LOCAL
    "idle_in_transaction_session_timeout": "15s",  # longest legal pause in a transaction: the 5 s voiceprint flock plus scrypt
    "transaction_timeout": "30s",  # the hard cap (Postgres 17 and later)
    "synchronous_commit": "on",
}
# Client-side limits: a server that stops answering must not hang the thread that holds the app lock.
SOCKET_LIMITS = {"connect_timeout": 3, "keepalives": 1, "keepalives_idle": 5, "keepalives_interval": 2, "keepalives_count": 3,
                 "tcp_user_timeout": 10000}
_TLS_KEYS = {"sslmode": "CALLSTATE_PG_SSLMODE", "sslrootcert": "CALLSTATE_PG_SSLROOTCERT", "sslcert": "CALLSTATE_PG_SSLCERT",
             "sslkey": "CALLSTATE_PG_SSLKEY"}


def settings(env=os.environ, limits: dict | None = None) -> dict:
    """psycopg.connect keyword arguments from the CALLSTATE_PG_* keys. KeyError names a missing key; the password file must exist."""
    kw = {"host": env["CALLSTATE_PG_HOST"], "port": int(env.get("CALLSTATE_PG_PORT", "5432")), "dbname": env["CALLSTATE_PG_DBNAME"],
          "user": env["CALLSTATE_PG_USER"], "password": Path(env["CALLSTATE_PG_PASSWORD_FILE"]).read_text().strip(),
          "application_name": "synapse-callstate", **SOCKET_LIMITS}
    kw.update({k: env[v] for k, v in _TLS_KEYS.items() if env.get(v)})
    opts = {**SESSION_LIMITS, **(limits or {})}
    kw["options"] = " ".join(f"-c {k}={v}" for k, v in opts.items())
    return kw


def connect(env=os.environ, limits: dict | None = None):
    """A new autocommit connection: with autocommit off a bare read opens a transaction and the next BEGIN becomes a savepoint."""
    import psycopg
    return psycopg.connect(autocommit=True, **settings(env, limits))
