#!/bin/sh
set -eu

runtime_password_file=${AGENTOPS_RUNTIME_PASSWORD_FILE:-/run/secrets/postgres_runtime_password}
if [ ! -s "$runtime_password_file" ]; then
    echo "control-plane runtime credential is missing or empty" >&2
    exit 1
fi

runtime_password="$(cat "$runtime_password_file")"
psql --set ON_ERROR_STOP=1 \
    --username "$POSTGRES_USER" \
    --dbname "$POSTGRES_DB" \
    --set runtime_password="$runtime_password" <<'SQL'
SELECT format(
    'CREATE ROLE agentops_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS PASSWORD %L',
    :'runtime_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agentops_runtime') \gexec

ALTER ROLE agentops_runtime
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS
    PASSWORD :'runtime_password';
SQL

unset runtime_password
