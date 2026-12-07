"""Call-state's Postgres (service callstate-postgres): compose wiring, pg_hba, settings, secrets, certificate name, scripts.
Parses files and runs scripts against a fake podman only; nothing is started. The live check is tests/test_callstate_pg_live.py."""
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from check_compose_secrets import _Loader  # noqa: E402  safe YAML plus compose's !override tag

DEPLOY = ROOT / "deploy"
BASE, MTLS, PG = DEPLOY / "compose.yaml", DEPLOY / "compose.mtls.yaml", DEPLOY / "compose.callstate-pg.yaml"
CONF = DEPLOY / "callstate-postgres.conf"
HBA, HBA_TLS = DEPLOY / "callstate-pg_hba.conf", DEPLOY / "callstate-pg_hba.mtls.conf"
BOOT = DEPLOY / "callstate-pg-bootstrap.sh"
OPS = ROOT / "scripts" / "callstate_pg.sh"
STACK = (ROOT / "scripts" / "stack.sh").read_text()
SVC = "callstate-postgres"


def doc(path):
    return yaml.load(path.read_text(), Loader=_Loader)


def svc(path=BASE):
    return doc(path)["services"][SVC]


def conf() -> dict[str, str]:
    out = {}
    for line in CONF.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            k, v = (p.strip() for p in line.split("=", 1))
            out[k] = v.strip("'")
    return out


def hba_rules(path) -> list[list[str]]:
    return [line.split() for line in path.read_text().splitlines() if line.strip() and not line.lstrip().startswith("#")]


# the service: off by default, private, hardened, its own everything

def test_service_is_behind_its_profile_so_up_and_redeploys_leave_it_off():
    assert svc()["profiles"] == ["callstate-pg"]


def test_service_is_not_published_and_sits_on_its_own_internal_network_only():
    s, d = svc(), doc(BASE)
    assert "ports" not in s and "expose" not in s and "network_mode" not in s
    assert list(s["networks"]) == ["csdb"] and s["networks"]["csdb"]["aliases"] == ["db.callstate"]
    assert d["networks"]["csdb"] == {"internal": True}
    for name, other in d["services"].items():  # in the base file nothing else joins csdb; call-state joins only with compose.callstate-pg.yaml
        assert name == SVC or "csdb" not in (other.get("networks") or []), name
    for path in DEPLOY.glob("compose*.yaml"):
        for name, other in (doc(path).get("services") or {}).items():
            assert name in (SVC, "callstate") or "csdb" not in (other.get("networks") or []), (path.name, name)
    assert "csdb" in doc(PG)["services"]["callstate"]["networks"]


def test_service_shares_nothing_with_langfuse():
    s, lf = svc(), doc(BASE)["services"]["langfuse-postgres"]
    assert s["volumes"][0] == "callstate_pg_data:/var/lib/postgresql" and "callstate_pg_data" in doc(BASE)["volumes"]
    users = [n for n, d in doc(BASE)["services"].items() if any(str(v).startswith("callstate_pg_data:") for v in d.get("volumes", []))]
    assert users == [SVC]
    assert not set(s["secrets"]) & set(lf["secrets"]) and set(s["secrets"]) == {"callstate_pg_admin_password", "callstate_pg_password"}
    assert not set(s["networks"]) & set(lf["networks"])
    assert "langfuse" not in yaml.safe_dump(s)


def test_service_is_hardened_limited_and_health_checked_like_the_other_stores():
    s, lf = svc(), doc(BASE)["services"]["langfuse-postgres"]
    for k in ("read_only", "cap_drop", "security_opt", "restart", "pull_policy", "tmpfs"):
        assert s[k] == lf[k], k
    assert s["image"] == lf["image"] and "@sha256:" in s["image"]  # the pinned image already deployed; data never shared
    assert s["user"] == "70:70" and s["cpus"] and s["mem_limit"] == s["memswap_limit"]
    hc = s["healthcheck"]
    assert hc["test"][:2] == ["CMD", "pg_isready"] and "-h" in hc["test"] and hc["retries"] and hc["interval"]


def test_settings_file_and_hba_are_mounted_read_only_and_the_command_points_at_them():
    s = svc()
    assert s["command"] == ["-c", "config_file=/etc/synapse/postgresql.conf"]
    vols = s["volumes"]
    assert "./callstate-postgres.conf:/etc/synapse/postgresql.conf:ro" in vols
    assert "./callstate-pg_hba.conf:/etc/synapse/pg_hba.conf:ro" in vols
    assert "./callstate-pg-bootstrap.sh:/var/lib/postgres/initdb/10-callstate-bootstrap.sh:ro" in vols
    assert conf()["hba_file"] == "/etc/synapse/pg_hba.conf"


# settings the store needs

def test_connection_budget_keeps_the_pool_below_max_connections():
    from synapse.callstate import pgconn
    c, env = conf(), doc(PG)["services"]["callstate"]["environment"]
    limit = int(re.search(r"CONNECTION LIMIT (\d+)", BOOT.read_text()).group(1))
    usable = int(c["max_connections"]) - int(c["superuser_reserved_connections"])
    assert 2 * pgconn.CONNECTIONS < limit <= usable  # two call-state processes side by side during a restart, plus the tools
    assert env["STORE_BACKEND"] == "postgres" and "CALLSTATE_PG_POOL_MAX" not in env  # no key the store does not read


def test_timeouts_and_isolation_are_set_and_explained():
    c, text = conf(), CONF.read_text()
    assert c["idle_in_transaction_session_timeout"] == "15s" and c["lock_timeout"] == "5s"
    assert c["default_transaction_isolation"] == "read committed"
    assert c["password_encryption"] == "scram-sha-256" and c["listen_addresses"] == "*" and c["unix_socket_directories"] == "/tmp"
    for key in ("idle_in_transaction_session_timeout", "lock_timeout", "default_transaction_isolation", "max_connections"):
        before = text[:text.index(f"\n{key}")]
        assert before.rstrip().splitlines()[-1].startswith("#"), f"{key} has no comment saying why"


def test_callstate_gets_dsn_keys_and_a_password_file_never_a_password():
    cs = doc(PG)["services"]["callstate"]
    env = cs["environment"]
    assert (env["CALLSTATE_PG_HOST"], env["CALLSTATE_PG_PORT"], env["CALLSTATE_PG_DBNAME"], env["CALLSTATE_PG_USER"]) == ("db.callstate", "5432", "callstate", "callstate")
    assert env["CALLSTATE_PG_PASSWORD_FILE"] == "/run/secrets/callstate_pg_password" and "callstate_pg_password" in cs["secrets"]
    assert not [k for k in env if "PASSWORD" in k and not k.endswith("_FILE")] and "DSN" not in " ".join(env)
    assert cs["depends_on"][SVC] == {"condition": "service_healthy"}
    assert "callstate_pg_admin_password" not in cs["secrets"]  # the superuser's never leaves the database container
    assert set(doc(PG)["services"]) <= set(doc(BASE)["services"])  # the overlay adds no service; the database is in the base file


def test_callstate_keeps_its_base_secrets_when_the_overlay_adds_one():
    assert set(doc(BASE)["services"]["callstate"]["secrets"]) < set(doc(PG)["services"]["callstate"]["secrets"])


# pg_hba: who may connect, and how

def test_base_hba_lets_only_the_callstate_role_in_by_scram_from_its_network():
    rules = hba_rules(HBA)
    assert rules[0] == ["local", "all", "postgres", "peer"]
    tcp = [r for r in rules if r[0].startswith("host")]
    assert tcp == [["host", "callstate", "callstate", "samenet", "scram-sha-256"]]
    assert not [r for r in rules if "trust" in r or "password" in r or "md5" in r]


def test_mtls_hba_is_tls_only_with_a_ca_verified_client_certificate_and_scram():
    rules = hba_rules(HBA_TLS)
    assert rules[0] == ["local", "all", "postgres", "peer"]
    assert [r[0] for r in rules if r[0].startswith("host")] == ["hostssl"]  # no host or hostnossl line: plain TCP is refused
    assert [r for r in rules if r[0] == "hostssl"] == [["hostssl", "callstate", "callstate", "samenet", "scram-sha-256", "clientcert=verify-ca"]]
    assert "postgres" not in [r[2] for r in rules if r[0] != "local"]  # no superuser over TCP


def test_mtls_overlay_serves_tls_with_its_own_certificate_and_keeps_the_base_settings():
    s = svc(MTLS)
    cmd = s["command"]
    assert cmd[:len(svc()["command"])] == svc()["command"]  # compose replaces a list: the overlay restates the base command
    joined = " ".join(cmd)
    for want in ("ssl=on", "ssl_cert_file=/run/synapse/tls/server/tls.crt", "ssl_key_file=/run/synapse/tls/server/tls.key",
                 "ssl_ca_file=/run/synapse/tls/server/ca.crt", "hba_file=/etc/synapse/pg_hba.mtls.conf", "ssl_min_protocol_version=TLSv1.3"):
        assert want in joined, want
    assert s["volumes"] == ["${SYNAPSE_PKI_DIR:-../.pki}/live/callstate-postgres-server:/run/synapse/tls/server:ro",
                            "./callstate-pg_hba.mtls.conf:/etc/synapse/pg_hba.mtls.conf:ro"]
    assert "ports" not in s


def test_mtls_overlay_makes_callstate_verify_the_server_name_and_present_its_certificate():
    env = svc(MTLS) and doc(MTLS)["services"]["callstate"]["environment"]
    assert env["CALLSTATE_PG_SSLMODE"] == "verify-full"
    assert env["CALLSTATE_PG_SSLROOTCERT"] == "/run/synapse/tls/client/ca.crt"
    assert env["CALLSTATE_PG_SSLCERT"] == "/run/synapse/tls/client/tls.crt" and env["CALLSTATE_PG_SSLKEY"] == "/run/synapse/tls/client/tls.key"


# the server certificate: a name the live CA can already sign

def test_server_identity_name_sits_under_a_subtree_the_live_ca_already_permits(tmp_path, monkeypatch):
    """The live CA (created 2026-11-18) permits callstate but no new top-level name; issuing one would fail every renew."""
    from synapse.pki import local_ca
    from synapse.pki.spec import IDENTITIES
    from tests.tlsutil import NOW
    spec = IDENTITIES[SVC]
    assert (spec.dns, spec.server, spec.client) == (("db.callstate",), True, False)
    live = [n for n in local_ca.permitted_subtrees() if getattr(n, "value", None) != "db.callstate"]
    monkeypatch.setattr(local_ca, "permitted_subtrees", lambda: live)
    ca = local_ca.LocalCA.create(tmp_path / "ca", NOW)
    ca.issue(spec, "server", NOW)  # raises if the name were outside the constraints


# secrets: files only, made by stack.sh, never a value in git

def test_both_passwords_are_secret_files_stack_sh_makes():
    pairs = re.search(r'^SECRET_FILES="([^"]*)"', STACK, re.M).group(1).split()
    assert "CALLSTATE_PG_PASSWORD=callstate/pg_password" in pairs and "CALLSTATE_PG_ADMIN_PASSWORD=callstate/pg_admin_password" in pairs
    sec = doc(BASE)["secrets"]
    assert sec["callstate_pg_password"] == {"file": "${SECRETS_DIR:-../.secrets}/callstate/pg_password"}
    assert sec["callstate_pg_admin_password"] == {"file": "${SECRETS_DIR:-../.secrets}/callstate/pg_admin_password"}
    assert svc()["environment"]["POSTGRES_PASSWORD_FILE"] == "/run/secrets/callstate_pg_admin_password"


def test_the_app_password_cannot_be_rotated_blind():
    from synapse.setup.registry import by_name
    c = by_name("callstate-pg")
    assert c.safety == "data-tied" and "callstate_pg.sh bootstrap" in c.refusal
    assert by_name("callstate-pg-admin").consumers == ()


def test_no_secret_value_is_in_a_committed_file():
    tracked = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split("\0")
    assert not [f for f in tracked if f.startswith((".secrets/", ".pki/", "results/")) or f == ".env" or f.endswith(".dump")]  # test fixtures may hold made-up keys
    mine = [CONF, HBA, HBA_TLS, BOOT, OPS, PG, BASE, MTLS]
    for f in mine:
        t = f.read_text()
        assert not re.search(r"PASSWORD\s*[:=]\s*['\"]?[A-Za-z0-9]{8,}", t.replace("_FILE", "")), f.name
        assert not re.search(r"postgres(ql)?://[^/\s:@]*:[^/\s@]+@", t), f.name
        assert "PRIVATE KEY" not in t and "PGPASSWORD" not in t, f.name


# bootstrap: role and database only, the password read inside psql, nothing logged

def test_bootstrap_reads_the_password_inside_psql_and_logs_no_statement():
    t = BOOT.read_text()
    assert "\\set pw `cat :'pw_file'`" in t and "PASSWORD :'pw'" in t and "\\unset pw" in t
    assert t.index("SET log_min_error_statement = 'panic'") < t.index("\\set pw") and "SET log_statement = 'none'" in t
    assert "<<'SQL'" in t  # quoted heredoc: the shell expands nothing in the SQL
    assert not re.search(r"^\s*set -[a-z]*x", t, re.M) and "echo \"$pw" not in t


def test_bootstrap_creates_only_a_role_and_a_database_and_is_idempotent():
    t = BOOT.read_text()
    assert "WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'callstate') \\gexec" in t
    assert "WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'callstate') \\gexec" in t
    assert "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS" in t
    assert not re.search(r"CREATE (TABLE|SCHEMA|INDEX|EXTENSION)", t)


# the host script, against a fake podman

def run_ops(tmp_path, *args, podman_rc=0):
    log = tmp_path / "podman.calls"
    fake = tmp_path / "podman"
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> {log}\nprintf "PGDMP-fake"\nexit {podman_rc}\n')
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "CALLSTATE_PG_CONTAINER": "c1"}
    r = subprocess.run(["sh", str(OPS), *args], env=env, capture_output=True, text=True)
    return r, (log.read_text().splitlines() if log.exists() else [])


def test_bootstrap_runs_the_mounted_script_in_the_container(tmp_path):
    r, calls = run_ops(tmp_path, "bootstrap")
    assert r.returncode == 0 and calls == ["exec c1 sh /var/lib/postgres/initdb/10-callstate-bootstrap.sh"]


def test_dump_writes_a_600_file_into_a_700_folder_and_names_no_password(tmp_path):
    out = tmp_path / "b"
    r, calls = run_ops(tmp_path, "dump", str(out))
    assert r.returncode == 0, r.stderr
    files = list(out.iterdir())
    assert len(files) == 1 and files[0].suffix == ".dump" and files[0].read_bytes() == b"PGDMP-fake"
    assert files[0].stat().st_mode & 0o777 == 0o600 and out.stat().st_mode & 0o777 == 0o700
    assert calls == ["exec c1 pg_dump -h /tmp -U postgres --format=custom callstate"]


def test_a_failed_dump_leaves_no_file(tmp_path):
    out = tmp_path / "b"
    r, _ = run_ops(tmp_path, "dump", str(out), podman_rc=1)
    assert r.returncode != 0 and list(out.iterdir()) == []


def test_restore_goes_only_into_a_new_database(tmp_path):
    f = tmp_path / "x.dump"
    f.write_bytes(b"PGDMP")
    for bad in ("callstate", "postgres", "template1", "Bad-Name", "x;drop", ""):
        r, calls = run_ops(tmp_path, "restore", str(f), bad)
        assert r.returncode == 2 and calls == [], bad
    r, calls = run_ops(tmp_path, "restore", str(tmp_path / "missing.dump"), "callstate_restore")
    assert r.returncode == 2 and calls == []
    r, calls = run_ops(tmp_path, "restore", str(f), "callstate_restore")
    assert r.returncode == 0, r.stderr
    assert calls == ["exec c1 createdb -h /tmp -U postgres -O callstate callstate_restore",
                     "exec -i c1 pg_restore -h /tmp -U postgres --no-owner --role=callstate --exit-on-error -d callstate_restore"]


def test_a_failed_restore_drops_the_database_it_made(tmp_path):
    f = tmp_path / "x.dump"
    f.write_bytes(b"PGDMP")
    fake = tmp_path / "podman"
    log = tmp_path / "podman.calls"
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> {log}\ncase "$*" in *pg_restore*) exit 1 ;; esac\nexit 0\n')
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "CALLSTATE_PG_CONTAINER": "c1"}
    r = subprocess.run(["sh", str(OPS), "restore", str(f), "callstate_restore"], env=env, capture_output=True, text=True)
    assert r.returncode == 1 and log.read_text().splitlines()[-1] == "exec c1 dropdb -h /tmp -U postgres callstate_restore"


# stack.sh: start it on purpose, reload certificates on renewal, reset deletes it with the other call data

def test_stack_sh_starts_it_only_on_its_own_command_and_bootstraps_it():
    body = re.search(r"^callstate_pg\(\) \{.*?^\}", STACK, re.S | re.M).group(0)
    assert "compose --profile callstate-pg up -d --no-deps --wait callstate-postgres" in body
    assert 'scripts/callstate_pg.sh" bootstrap' in body
    assert "callstate-pg) callstate_pg ;;" in STACK


def test_reset_removes_the_volume_with_the_other_synapse_volumes():
    vols = re.search(r'^SYNAPSE_VOLUMES="([^"]*)"', STACK, re.M).group(1).split()
    assert "callstate_pg_data" in vols


def test_certificate_renewal_reloads_the_database_without_a_restart():
    hook = (ROOT / "scripts" / "restart_langfuse.sh").read_text()
    assert "podman container exists synapse-callstate-postgres-1" in hook
    assert "podman kill --signal HUP synapse-callstate-postgres-1" in hook


def test_the_deadline_watchdog_cuts_a_late_statement_while_its_guard_cannot_end(monkeypatch):
    """Cut outside the lock, a statement ending at its deadline frees the connection first and the next statement is cut."""
    import threading
    import time

    from synapse.callstate import pgconn
    wd, seen, done = pgconn._Watchdog(), [], threading.Event()

    def sever(conn):
        seen.append(wd._mu.locked())
        done.set()
    monkeypatch.setattr(pgconn, "_sever", sever)
    with wd.guard(object(), 0):
        assert done.wait(2)
    assert seen == [True]


def test_a_reconnected_store_connection_refuses_statements_until_the_singleton_is_held_again():
    """A blip drops W and the singleton; another process takes K_SINGLETON; W's reconnect must not write for this one."""
    import threading
    from types import SimpleNamespace

    import psycopg
    import pytest
    from psycopg import pq

    from synapse.callstate import pgconn

    class Conn:
        closed = False
        info = SimpleNamespace(transaction_status=pq.TransactionStatus.IDLE)

        def execute(self, sql, params=()):
            ran.append(sql)
            return SimpleNamespace(description=None, rowcount=1, statusmessage="SELECT 1")

        def close(self):
            self.closed = True
    ran, opened, held = [], [], [True]

    def connect():
        opened.append(Conn())
        return opened[-1]

    def alive():
        if held[0] is None:
            raise pgconn.SecondProcess("taken")
        return held[0]
    w = pgconn.PgConn(connect, threading.RLock())
    w.held = alive
    w.execute("SELECT 1")
    for lost in (False, None):  # the singleton is down, then another process holds it
        opened[-1].closed, held[0] = True, lost
        with pytest.raises(psycopg.OperationalError):
            w.execute("UPDATE customers SET pin_fails = 0")
        assert opened[-1].closed and ran == ["SELECT 1"]
    held[0] = True
    opened[-1].closed = True
    w.execute("SELECT 2")
    assert ran == ["SELECT 1", "SELECT 2"]


def test_restore_reapplies_later_erasures_and_refuses_a_backup_folder_itself(tmp_path):
    f = tmp_path / "x.dump"
    f.write_bytes(b"PGDMP")
    (tmp_path / "voice.json").write_text("{}")
    r, calls = run_ops(tmp_path, "restore", str(f), "callstate_restore")
    assert r.returncode == 2 and calls == [] and "backup_store.py restore" in r.stderr
    (tmp_path / "reapply.sql").write_text("DELETE FROM voice_consent;\n")
    r, calls = run_ops(tmp_path, "restore", str(f), "callstate_restore")
    assert r.returncode == 0, r.stderr
    assert calls[-1] == "exec -i c1 psql -h /tmp -U postgres -d callstate_restore -v ON_ERROR_STOP=1 -1 -q"


def test_the_graph_engine_is_the_env_choice_and_the_publish_gates_agree():
    """FLOW_EXEC is the .env line stack.sh keeps (it refuses graph without Postgres): no file forces it, and call-state and
    both publish gates (console, studio) read the same one."""
    base = doc(BASE)["services"]
    for name in ("callstate", "console", "studio"):
        assert base[name]["environment"]["FLOW_EXEC"] == "${FLOW_EXEC:-}", name
    over = doc(PG)["services"]
    assert over["callstate"]["environment"]["STORE_BACKEND"] == "postgres"
    assert not [n for n, s in over.items() if "FLOW_EXEC" in (s.get("environment") or {})]


def test_the_deployed_review_rules_hold_a_replacement_order_for_a_person_and_never_a_freeze():
    from synapse.callstate import review_rules
    cs = doc(BASE)["services"]["callstate"]
    assert cs["environment"]["REVIEW_RULES_FILE"] == "/run/review-rules.json"
    assert "./review-rules.json:/run/review-rules.json:ro" in cs["volumes"]
    rules = review_rules.parse((DEPLOY / "review-rules.json").read_text())
    assert rules.need("order_replacement_card", None) is not None
    assert rules.need("request_freeze", None) is None  # an urgent protective action stays immediate
