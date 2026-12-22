#!/bin/sh
set -eu
umask 077

# This is a dedicated synthetic test value. No account or device credential is needed.
if [ "${CEO_PREFLIGHT_CANARY:-}" != 'ceo-preflight-synthetic-v1' ]; then
    echo 'CEO_PREFLIGHT sealed_canary=unavailable'
    exit 3
fi
echo 'CEO_PREFLIGHT sealed_canary=matched'

work=$(mktemp -d)
cluster=$work/database
persistence=container
deployment=${RAILWAY_DEPLOYMENT_ID:-local-validation}
if [ -n "${RAILWAY_VOLUME_MOUNT_PATH:-}" ]; then
    test "$RAILWAY_VOLUME_MOUNT_PATH" = '/var/lib/ceo-validation'
    test -n "${RAILWAY_DEPLOYMENT_ID:-}"
    cluster=$RAILWAY_VOLUME_MOUNT_PATH/preflight-db
    persistence=volume
fi
if [ ! -f "$cluster/PG_VERSION" ]; then
    initdb -D "$cluster" --auth-local=peer --auth-host=scram-sha-256 >"$work/init.log"
fi
start_db() {
    pg_ctl -D "$cluster" -l "$work/postgres.log" -o "-c listen_addresses=127.0.0.1 -c unix_socket_directories=$work" -w start >/dev/null
}
stop_db() {
    pg_ctl -D "$cluster" -m fast -w stop >/dev/null
}
sql() {
    psql -X -qAt -v ON_ERROR_STOP=1 -h "$work" -d postgres "$@"
}
start_db
trap 'pg_ctl -D "$cluster" -m fast -w stop >/dev/null 2>&1 || true' EXIT
test "$(sql -c 'SHOW listen_addresses')" = '127.0.0.1'
sql -v deployment="$deployment" <<'SQL'
BEGIN;
CREATE TABLE IF NOT EXISTS preflight(id integer PRIMARY KEY, payload text NOT NULL, first_writer text NOT NULL);
INSERT INTO preflight VALUES (1,'ceo-validation',:'deployment') ON CONFLICT DO NOTHING;
INSERT INTO preflight VALUES (1,'ceo-validation',:'deployment') ON CONFLICT DO NOTHING;
COMMIT;
SQL
stop_db
start_db
test "$(sql -c "SELECT count(*) FROM preflight WHERE id=1 AND payload='ceo-validation'")" = '1'
version=$(sql -c 'SHOW server_version_num')
first_writer=$(sql -c 'SELECT first_writer FROM preflight WHERE id=1')
echo "CEO_PREFLIGHT postgres_server_version_num=$version commit_replay_restart_read=passed listen=loopback persistence=$persistence"
echo "CEO_PREFLIGHT first_writer=$first_writer current_deployment=$deployment"
