-- Local development and integration test bootstrap for separate migrator and runtime roles.
-- Database-agnostic: applies PostGIS and role privileges to whichever database it executes on.
-- Never reuse these local-only passwords in staging or production environments.

CREATE EXTENSION IF NOT EXISTS postgis;

DO $$
DECLARE
    target_db text := current_database();
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tp_migrator') THEN
        CREATE ROLE tp_migrator
            LOGIN
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOINHERIT
            NOBYPASSRLS
            PASSWORD 'tp_migrator_local_dev';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tp_app') THEN
        CREATE ROLE tp_app
            LOGIN
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOINHERIT
            NOBYPASSRLS
            PASSWORD 'tp_app_local_dev';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tp_worker') THEN
        CREATE ROLE tp_worker
            LOGIN
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOINHERIT
            NOBYPASSRLS
            PASSWORD 'tp_worker_local_dev';
    END IF;

    EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC', target_db);
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO tp_migrator', target_db);
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO tp_app', target_db);
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO tp_worker', target_db);
END
$$;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;

-- Migrator may create/alter schema objects in public; runtime roles only use allowlisted objects.
GRANT USAGE, CREATE ON SCHEMA public TO tp_migrator;
GRANT USAGE ON SCHEMA public TO tp_app;
GRANT USAGE ON SCHEMA public TO tp_worker;

-- Default DML privileges on future tables/sequences created by tp_migrator apply ONLY to tp_app.
-- tp_worker receives strictly explicit allowlist grants in migrations and zero default privileges.
ALTER DEFAULT PRIVILEGES FOR ROLE tp_migrator IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO tp_app;
ALTER DEFAULT PRIVILEGES FOR ROLE tp_migrator IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO tp_app;
