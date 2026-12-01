# Database migration image, run as a one-off ECS task (no service). Build from the
# repository root:
#
#   docker build -f deploy/migrate/Dockerfile -t mycilinder-migrate .
#
# It bootstraps the per-service roles and applies every schema's migrations. See
# deploy/migrate/README.md for the environment contract.

FROM migrate/migrate:v4.18.3 AS migrate

# psql 16 for the role bootstrap (\getenv needs psql 15 or later). The migrate binary is
# static, so it runs on any Alpine.
FROM alpine:3.21
RUN apk add --no-cache postgresql16-client
COPY --from=migrate /usr/local/bin/migrate /usr/local/bin/migrate
COPY migrations /migrations
COPY deploy/migrate/roles.sql /bootstrap/roles.sql
COPY --chmod=0755 deploy/migrate/entrypoint.sh /usr/local/bin/entrypoint.sh

# Unprivileged user; the image only reads its own files and talks to Postgres.
RUN adduser -D -H -u 10001 migrate
USER 10001

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["all"]
