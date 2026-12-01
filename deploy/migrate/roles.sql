-- AWS role bootstrap (Architecture §4.4). The AWS counterpart of
-- deploy/local/bootstrap/roles.sql: same roles and per-role settings, but the passwords
-- come from the environment (Secrets Manager, injected by the task definition) instead
-- of being fixed.
--
-- Run by entrypoint.sh as the Aurora admin user, before any migration. Idempotent:
-- it creates missing roles and resets the password and settings of existing ones, so
-- rerunning it after a password rotation brings the database in line with the secrets.
--
-- Passwords are read with \getenv, so they never appear on a command line. psql does not
-- substitute variables inside dollar-quoted blocks, so they are handed to the DO block
-- through transaction-local settings (set_config(..., true)), which disappear at COMMIT.
--
-- Session settings are set per role (ALTER ROLE ... SET) instead of with SET in the
-- application, because session SET pins connections in RDS Proxy.

\getenv auth_svc_password AUTH_SVC_PASSWORD
\getenv catalog_svc_password CATALOG_SVC_PASSWORD
\getenv interactions_svc_password INTERACTIONS_SVC_PASSWORD
\getenv upload_svc_password UPLOAD_SVC_PASSWORD

BEGIN;

SELECT set_config('bootstrap.auth_svc', :'auth_svc_password', true),
       set_config('bootstrap.catalog_svc', :'catalog_svc_password', true),
       set_config('bootstrap.interactions_svc', :'interactions_svc_password', true),
       set_config('bootstrap.upload_svc', :'upload_svc_password', true)
\g /dev/null

DO $$
DECLARE
    r record;
    pw text;
BEGIN
    FOR r IN
        SELECT * FROM (VALUES
            ('auth_svc',         'auth'),
            ('catalog_svc',      'catalog'),
            ('interactions_svc', 'interactions'),
            ('upload_svc',       'upload')
        ) AS t(role_name, schema_name)
    LOOP
        pw := current_setting('bootstrap.' || r.role_name);
        IF length(pw) < 16 THEN
            RAISE EXCEPTION '% password is missing or shorter than 16 characters', r.role_name;
        END IF;
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r.role_name) THEN
            EXECUTE format('CREATE ROLE %I LOGIN PASSWORD %L', r.role_name, pw);
            RAISE NOTICE 'created role %', r.role_name;
        ELSE
            EXECUTE format('ALTER ROLE %I LOGIN PASSWORD %L', r.role_name, pw);
            RAISE NOTICE 'updated role %', r.role_name;
        END IF;
        EXECUTE format('ALTER ROLE %I SET search_path = %I', r.role_name, r.schema_name);
        EXECUTE format('ALTER ROLE %I SET statement_timeout = %L', r.role_name, '5s');
        EXECUTE format('ALTER ROLE %I SET "TimeZone" = %L', r.role_name, 'UTC');
    END LOOP;
END
$$;

COMMIT;
