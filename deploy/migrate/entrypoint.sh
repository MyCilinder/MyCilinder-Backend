#!/bin/sh
# Entry point of the migration image. Usage: entrypoint.sh [all|roles|up|version]
#
#   all      (default) roles, then up
#   roles    create or update the four service roles (roles.sql)
#   up       apply every schema's migrations, in dependency order
#   version  print each schema's current migration version
#
# Connection settings are libpq environment variables, read by both psql and migrate
# (lib/pq), so the admin password never appears in a URL, a command line or the logs:
#   PGHOST, PGUSER, PGPASSWORD   required
#   PGPORT (5432), PGDATABASE (mycilinder), PGSSLMODE (require)
# The role bootstrap also needs AUTH_SVC_PASSWORD, CATALOG_SVC_PASSWORD,
# INTERACTIONS_SVC_PASSWORD and UPLOAD_SVC_PASSWORD.
set -eu

# Each schema has its own version table, so schemas migrate independently (MAINT-09).
# The order follows the cross-schema views: auth and catalog grant views that later
# schemas read, and every grant only names roles, which exist after the bootstrap.
SCHEMAS="${SCHEMAS:-audit auth catalog interactions upload}"

export PGPORT="${PGPORT:-5432}"
export PGDATABASE="${PGDATABASE:-mycilinder}"
export PGSSLMODE="${PGSSLMODE:-require}"
export PGCONNECT_TIMEOUT="${PGCONNECT_TIMEOUT:-10}"
export PGAPPNAME="mycilinder-migrate"

log() { printf '%s migrate: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >&2; }
die() { log "error: $*"; exit 1; }

require() {
    for name in "$@"; do
        eval "value=\${$name:-}"
        [ -n "$value" ] || die "$name is not set"
    done
}

# The URL carries only non-secret parts; user and password come from PGUSER/PGPASSWORD.
database_url() {
    printf 'postgres://%s:%s/%s?sslmode=%s&connect_timeout=%s&x-migrations-table=schema_migrations_%s' \
        "$PGHOST" "$PGPORT" "$PGDATABASE" "$PGSSLMODE" "$PGCONNECT_TIMEOUT" "$1"
}

bootstrap_roles() {
    require AUTH_SVC_PASSWORD CATALOG_SVC_PASSWORD INTERACTIONS_SVC_PASSWORD UPLOAD_SVC_PASSWORD
    log "bootstrapping roles on $PGHOST/$PGDATABASE"
    psql -X -q -v ON_ERROR_STOP=1 -f /bootstrap/roles.sql
}

migrate_up() {
    for schema in $SCHEMAS; do
        [ -d "/migrations/$schema" ] || die "no migrations for schema $schema"
        log "applying $schema"
        if ! migrate -path "/migrations/$schema" -database "$(database_url "$schema")" up; then
            die "$schema failed. If it is now dirty, fix the cause, then 'migrate force <last good version>' for schema_migrations_$schema and rerun"
        fi
    done
}

print_versions() {
    for schema in $SCHEMAS; do
        # migrate prints the version on stderr; "error: no migration" means none applied.
        printf '%s: ' "$schema" >&2
        migrate -path "/migrations/$schema" -database "$(database_url "$schema")" version || true
    done
}

require PGHOST PGUSER PGPASSWORD

case "${1:-all}" in
    all) bootstrap_roles; migrate_up ;;
    roles) bootstrap_roles ;;
    up) migrate_up ;;
    version) print_versions ;;
    *) die "unknown command '$1' (expected all, roles, up or version)" ;;
esac
log "done"
