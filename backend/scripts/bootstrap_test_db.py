from __future__ import annotations

import argparse
import os
import re
from pathlib import Path

import psycopg
from psycopg import sql

DEFAULT_SUPERUSER_DSN = "postgresql://postgres:postgres_local_dev_only@127.0.0.1:5432/postgres"
ROLES_SQL_PATH = (
    Path(__file__).resolve().parents[2] / "infra" / "postgres" / "init" / "01-roles.sql"
)
_SAFE_DB_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,63}$")


def parse_database_names(raw: str) -> tuple[str, ...]:
    """Parse and validate a comma-separated list of PostgreSQL database names."""
    names = tuple(part.strip() for part in raw.split(",") if part.strip())
    if not names:
        raise ValueError("At least one target database name must be specified.")
    for db_name in names:
        if not _SAFE_DB_NAME_RE.fullmatch(db_name):
            raise ValueError(f"Unsupported database name {db_name!r}.")
    return names


def bootstrap_databases(
    *,
    superuser_dsn: str,
    databases: tuple[str, ...] = ("travel_partner", "travel_partner_test"),
    create_missing: bool = True,
) -> tuple[str, ...]:
    """Idempotently bootstrap PostGIS and least-privilege roles on fresh or existing databases."""
    if not databases:
        raise ValueError("At least one target database name must be specified.")
    for db_name in databases:
        if not _SAFE_DB_NAME_RE.fullmatch(db_name):
            raise ValueError(f"Unsupported database name {db_name!r}.")

    roles_sql = ROLES_SQL_PATH.read_text(encoding="utf-8")
    with psycopg.connect(superuser_dsn, autocommit=True) as admin_conn:
        for db_name in databases:
            exists = admin_conn.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s",
                (db_name,),
            ).fetchone()
            if exists is None:
                if not create_missing:
                    raise RuntimeError(
                        f"Database {db_name!r} does not exist and --roles-only was specified."
                    )
                admin_conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))

    for db_name in databases:
        with psycopg.connect(superuser_dsn, dbname=db_name, autocommit=True) as target_conn:
            target_conn.execute(roles_sql)

    return databases


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Idempotently bootstrap fresh or existing PostgreSQL databases with PostGIS and "
            "least-privilege roles (tp_migrator, tp_app, tp_worker)."
        )
    )
    parser.add_argument(
        "--superuser-dsn",
        default=os.environ.get("TP_BOOTSTRAP_SUPERUSER_DSN", DEFAULT_SUPERUSER_DSN),
        help="Superuser PostgreSQL DSN used strictly for local/CI database initialization.",
    )
    parser.add_argument(
        "--databases",
        default="travel_partner,travel_partner_test",
        help=(
            "Comma-separated database names to bootstrap "
            "(default: travel_partner,travel_partner_test)."
        ),
    )
    parser.add_argument(
        "--roles-only",
        action="store_true",
        help=(
            "Apply 01-roles.sql idempotently to existing database(s) only without creating "
            "missing databases."
        ),
    )
    args = parser.parse_args(argv)
    target_dbs = parse_database_names(args.databases)
    bootstrapped = bootstrap_databases(
        superuser_dsn=args.superuser_dsn,
        databases=target_dbs,
        create_missing=not args.roles_only,
    )
    print(f"Bootstrapped PostGIS and roles on: {', '.join(bootstrapped)}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
