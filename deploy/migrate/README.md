# Migration image

One-off ECS Fargate task that prepares the Aurora database: it creates or updates the
four service roles, then applies every schema's migrations. It is a task definition only,
never an ECS service. Published to ECR as `mycilinder/migrate` by
`.github/workflows/publish-images.yml`.

Local development does not use this image. Compose keeps its own `bootstrap-roles` and
`migrate-*` containers (`deploy/local/`).

## Contents

| Path in image | Source |
|---------------|--------|
| `/usr/local/bin/migrate` | `migrate/migrate:v4.18.3` (golang-migrate) |
| `psql` | Alpine `postgresql16-client` |
| `/migrations/<schema>/` | `migrations/` |
| `/bootstrap/roles.sql` | `deploy/migrate/roles.sql`, the AWS counterpart of `deploy/local/bootstrap/roles.sql` |
| `/usr/local/bin/entrypoint.sh` | `deploy/migrate/entrypoint.sh` |

It runs as uid 10001.

## Commands

The container command is the first argument of the entrypoint:

| Command | Does |
|---------|------|
| `all` (default) | `roles`, then `up` |
| `roles` | Create missing roles, and reset the password, `search_path`, `statement_timeout` (5s) and `TimeZone` (UTC) of all four. Rerun after rotating a role password. |
| `up` | `migrate up` for `audit`, `auth`, `catalog`, `interactions`, `upload`, in that order, each with its own version table `schema_migrations_<schema>` |
| `version` | Print each schema's current version |

There is no `down` command on purpose. Every command is idempotent, so rerunning
`all` on every deploy is safe.

## Environment

The connection uses the standard libpq variables, which both `psql` and `migrate` read.
The admin password is never put in a URL or on a command line, so it cannot show up in
the task's logs.

| Variable | Kind | Value |
|----------|------|-------|
| `PGHOST` | environment | Aurora **cluster (writer) endpoint**, not RDS Proxy. Migrations run DDL and use session state. |
| `PGUSER` | secret | Aurora master user name: `<master secret ARN>:username::` |
| `PGPASSWORD` | secret | Aurora master password: `<master secret ARN>:password::` |
| `PGPORT` | environment, optional | Default `5432` |
| `PGDATABASE` | environment, optional | Default `mycilinder` |
| `PGSSLMODE` | environment, optional | Default `require`. Use `disable` only against a local Postgres. |
| `AUTH_SVC_PASSWORD` | secret | `<db/auth_svc ARN>:password::` |
| `CATALOG_SVC_PASSWORD` | secret | `<db/catalog_svc ARN>:password::` |
| `INTERACTIONS_SVC_PASSWORD` | secret | `<db/interactions_svc ARN>:password::` |
| `UPLOAD_SVC_PASSWORD` | secret | `<db/upload_svc ARN>:password::` |
| `SCHEMAS` | environment, optional | Space-separated subset for `up`/`version`. Default all five, in order. |

The four role passwords are needed only by `roles` and `all`, and each must be at least
16 characters. They are the same secrets RDS Proxy uses (JSON `username`/`password`), so
the database and the proxy cannot drift apart.

## ECS task definition

The task needs no task role, because it does not call AWS APIs. The execution role
needs `secretsmanager:GetSecretValue` on the five secrets, plus `kms:Decrypt` on the key
of the Aurora managed master secret if that key is customer-managed. Its security group
needs egress to Aurora on 5432, and Aurora's security group must accept it.

```hcl
resource "aws_ecs_task_definition" "migrate" {
  family                   = "mycilinder-migrate"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.migrate_execution.arn

  container_definitions = jsonencode([{
    name      = "migrate"
    image     = "${aws_ecr_repository.migrate.repository_url}:${var.migrate_image_tag}"
    essential = true
    command   = ["all"]
    environment = [
      { name = "PGHOST", value = aws_rds_cluster.main.endpoint },
    ]
    secrets = [
      { name = "PGUSER", valueFrom = "${aws_rds_cluster.main.master_user_secret[0].secret_arn}:username::" },
      { name = "PGPASSWORD", valueFrom = "${aws_rds_cluster.main.master_user_secret[0].secret_arn}:password::" },
      { name = "AUTH_SVC_PASSWORD", valueFrom = "${aws_secretsmanager_secret.db["auth_svc"].arn}:password::" },
      { name = "CATALOG_SVC_PASSWORD", valueFrom = "${aws_secretsmanager_secret.db["catalog_svc"].arn}:password::" },
      { name = "INTERACTIONS_SVC_PASSWORD", valueFrom = "${aws_secretsmanager_secret.db["interactions_svc"].arn}:password::" },
      { name = "UPLOAD_SVC_PASSWORD", valueFrom = "${aws_secretsmanager_secret.db["upload_svc"].arn}:password::" },
    ]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.migrate.name
        awslogs-region        = var.region
        awslogs-stream-prefix = "migrate"
      }
    }
  }])
}
```

Pin `migrate_image_tag` to a commit SHA rather than `latest`, so a run applies exactly
the migrations that were reviewed.

## Running it

After the data layer exists and before the services start (and on every deploy that
adds migrations, before the new service images):

```bash
aws ecs run-task \
  --cluster mycilinder \
  --task-definition mycilinder-migrate \
  --launch-type FARGATE \
  --network-configuration 'awsvpcConfiguration={subnets=[<private-app subnet>],securityGroups=[<migrate sg>],assignPublicIp=DISABLED}'

aws ecs wait tasks-stopped --cluster mycilinder --tasks <task ARN>
aws ecs describe-tasks --cluster mycilinder --tasks <task ARN> \
  --query 'tasks[0].containers[0].exitCode'   # 0 = success
```

Output goes to the CloudWatch log group. To run another command, override it:
`--overrides '{"containerOverrides":[{"name":"migrate","command":["version"]}]}'`.

## Failures

- A non-zero exit code means the run failed. The log names the schema.
- If a migration fails halfway, golang-migrate marks that schema **dirty** and refuses
  to continue. Fix the cause, then mark the last version that succeeded and rerun:
  `migrate -path /migrations/<schema> -database 'postgres://<host>:5432/mycilinder?sslmode=require&x-migrations-table=schema_migrations_<schema>' force <version>`
  (with `PGUSER`/`PGPASSWORD` set), for example from a task with a command override.
- Migrations must stay backward compatible with the running service images, because
  they run before the new images are deployed.

## Testing locally

Against a throwaway Postgres (not the Compose volume):

```bash
docker build -f deploy/migrate/Dockerfile -t mycilinder-migrate .
docker network create mig-test
docker run -d --rm --name mig-pg --network mig-test \
  -e POSTGRES_PASSWORD=root -e POSTGRES_DB=mycilinder postgres:16-alpine
docker run --rm --network mig-test \
  -e PGHOST=mig-pg -e PGUSER=postgres -e PGPASSWORD=root -e PGSSLMODE=disable \
  -e AUTH_SVC_PASSWORD=auth-local-password -e CATALOG_SVC_PASSWORD=catalog-local-password \
  -e INTERACTIONS_SVC_PASSWORD=interactions-local-pw -e UPLOAD_SVC_PASSWORD=upload-local-password \
  mycilinder-migrate
docker exec -i mig-pg psql -U postgres -d mycilinder < deploy/local/checks/grants.sql
docker rm -f mig-pg && docker network rm mig-test
```
