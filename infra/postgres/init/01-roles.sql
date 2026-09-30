-- Local development and integration test bootstrap for separate migrator and runtime roles.
-- Never reuse these local-only passwords in staging or production environments.

CREATE EXTENSION IF NOT EXISTS postgis;

DO $$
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
END
$$;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON DATABASE travel_partner FROM PUBLIC;

GRANT CONNECT ON DATABASE travel_partner TO tp_migrator;
GRANT CONNECT ON DATABASE travel_partner TO tp_app;

-- Migrator may create/alter schema objects in public; runtime app role may only use existing objects.
GRANT USAGE, CREATE ON SCHEMA public TO tp_migrator;
GRANT USAGE ON SCHEMA public TO tp_app;

-- Default DML privileges on future tables/sequences created by tp_migrator.
ALTER DEFAULT PRIVILEGES FOR ROLE tp_migrator IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO tp_app;
ALTER DEFAULT PRIVILEGES FOR ROLE tp_migrator IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO tp_app;
