from __future__ import annotations

import argparse
import os
from pathlib import Path

import psycopg
from psycopg import sql

DEFAULT_SUPERUSER_DSN = "postgresql://postgres:postgres_local_dev_only@127.0.0.1:5432/postgres"
ROLES_SQL_PATH = (
    Path(__file__).resolve().parents[2] / "infra" / "postgres" / "init" / "01-roles.sql"
)


def bootstrap_databases(
    *,
    superuser_dsn: str,
    databases: tuple[str, ...] = ("travel_partner", "travel_partner_test"),
) -> None:
    """Idempotently ensure dev/test databases exist with PostGIS and least-privilege roles."""
    roles_sql = ROLES_SQL_PATH.read_text(encoding="utf-8")
    with psycopg.connect(superuser_dsn, autocommit=True) as admin_conn:
        for db_name in databases:
            exists = admin_conn.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s",
                (db_name,),
            ).fetchone()
            if exists is None:
                admin_conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))

    for db_name in databases:
        with psycopg.connect(superuser_dsn, dbname=db_name, autocommit=True) as target_conn:
            target_conn.execute(roles_sql)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Idempotently bootstrap local/CI PostgreSQL dev and isolated test databases."
    )
    parser.add_argument(
        "--superuser-dsn",
        default=os.environ.get("TP_BOOTSTRAP_SUPERUSER_DSN", DEFAULT_SUPERUSER_DSN),
        help="Superuser PostgreSQL DSN used strictly for local/CI database initialization.",
    )
    args = parser.parse_args(argv)
    bootstrap_databases(superuser_dsn=args.superuser_dsn)
    print("Bootstrapped travel_partner and travel_partner_test with PostGIS and roles.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
