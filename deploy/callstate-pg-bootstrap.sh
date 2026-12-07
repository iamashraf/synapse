#!/bin/sh
# Create call-state's role and database, or bring them back in line. Idempotent. Runs at the first start (this image's entrypoint
# runs /var/lib/postgres/initdb/*, its form of docker-entrypoint-initdb.d) and on demand (scripts/callstate_pg.sh bootstrap), which also re-applies the role password after its
# file changed. Role and database only: the schema belongs to the store.
# The password is read from its file by psql itself (never an argument or a shell variable), and this session writes no statement
# text to the server log, not even for an error. No `set -x` here, ever.
set -eu
pw_file="${CALLSTATE_PG_PASSWORD_FILE:-/run/secrets/callstate_pg_password}"
[ -s "$pw_file" ] || { echo "callstate-pg bootstrap: $pw_file is missing or empty" >&2; exit 1; }
psql -X -q -v ON_ERROR_STOP=1 -v pw_file="$pw_file" -h /tmp -U postgres -d postgres <<'SQL'
SET log_statement = 'none';
SET log_min_error_statement = 'panic';
SET log_min_duration_statement = -1;
\set pw `cat :'pw_file'`
SELECT 'CREATE ROLE callstate' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'callstate') \gexec
ALTER ROLE callstate WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 30 PASSWORD :'pw';
\unset pw
-- byte-order text comparison, as SQLite's: ORDER BY and < on ids and times behave the same after the cutover
SELECT 'CREATE DATABASE callstate OWNER callstate TEMPLATE template0 ENCODING ''UTF8'' LOCALE_PROVIDER builtin BUILTIN_LOCALE ''C.UTF-8''' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'callstate') \gexec
ALTER DATABASE callstate OWNER TO callstate;
REVOKE ALL ON DATABASE callstate FROM PUBLIC;
SQL
echo "callstate-pg bootstrap: role and database callstate ready"
