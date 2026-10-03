#!/bin/sh
set -eu

# Provision an isolated integration test database so destructive migration tests never touch
# the shared local development database (travel_partner).
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'EOSQL'
SELECT 'CREATE DATABASE travel_partner_test'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'travel_partner_test')\gexec
EOSQL

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname travel_partner_test \
  -f /docker-entrypoint-initdb.d/01-roles.sql
