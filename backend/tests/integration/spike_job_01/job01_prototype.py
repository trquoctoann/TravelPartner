"""Isolated JOB-01 spike prototypes extending FND-08 outbox/worker on PostgreSQL 17.

Strictly test-isolated under `backend/tests/integration/spike_job_01/`. Never modifies
production `alembic_version`, `schema_manifest.json`, or `backend/src/` before `R1.2-B0`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, cast
from urllib.parse import quote
from uuid import UUID, uuid4

import psycopg
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Gauge, generate_latest
from sqlalchemy import text
from sqlalchemy.engine import CursorResult, make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from tests.integration.conftest import assert_safe_test_database_url
from travel_partner.core.auth import (
    AuthorizationRequest,
    Authorizer,
    Principal,
    require_authorized,
)
from travel_partner.core.clock import Clock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.core.ports import (
    JobContext,
    PermanentJobError,
    RetryableJobError,
)
from travel_partner.platform.audit import AuditWriter, build_audit_event_for_principal
from travel_partner.platform.observability import log_event
from travel_partner.platform.outbox import (
    compute_retry_delay_seconds,
    sanitize_error_code,
    sanitize_error_summary,
)
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork

DEFAULT_LOCAL_SUPERUSER_DSN = (
    "postgresql://postgres:postgres_local_dev_only@127.0.0.1:5432/postgres"
)
SPIKE_WORKER_ROLE = "tp_worker_spike"
SPIKE_WORKER_PASSWORD = "tp_worker_spike_local_only"
SPIKE_WORKER_C2_ROLE = "tp_worker_spike_c2"
SPIKE_WORKER_C2_PASSWORD = "tp_worker_spike_c2_local_only"

SPIKE_FUNCTIONS: tuple[str, ...] = (
    "spike_job01_discover_due_trip_transitions(timestamptz, integer)",
    "spike_job01_apply_trip_lifecycle_transition(uuid, integer, text, text, timestamptz, text)",
    "spike_job01_compact_sync_changes(timestamptz)",
    "spike_job01_list_plans_for_tzdb_audit(text, integer)",
    "spike_job01_purge_expired_operational_records(timestamptz, integer, integer)",
)
SPIKE_TABLES: tuple[str, ...] = (
    "spike_job01_job_records",
    "spike_job01_outbox_messages",
    "spike_job01_schedules",
)


def build_notification_dedup_key(
    *,
    channel: str,
    recipient_account_id: UUID | str,
    source_entity_type: str,
    source_entity_id: UUID | str,
    milestone_kind: str,
    occurrence_utc: datetime,
    schedule_generation: int,
) -> str:
    """Build ADR-007 generation-aware notification deduplication key (safe across A->B->A)."""
    if schedule_generation < 1:
        raise ValueError("schedule_generation must be >= 1.")
    iso_utc = occurrence_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    return (
        f"notify:{channel}:{recipient_account_id}:{source_entity_type}:"
        f"{source_entity_id}:{milestone_kind}:{iso_utc}:gen{schedule_generation}"
    )


def build_lifecycle_dedup_key(
    *,
    trip_id: UUID | str,
    target_status: str,
    boundary_utc: datetime,
    schedule_generation: int,
) -> str:
    """Build generation-aware trip lifecycle boundary dedup key (safe across T1->T2->T1)."""
    if schedule_generation < 1:
        raise ValueError("schedule_generation must be >= 1.")
    iso_utc = boundary_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"trip.lifecycle:{trip_id}:{target_status}:{iso_utc}:gen{schedule_generation}"


def build_spike_worker_db_url(
    base_url: str,
    *,
    role: str = SPIKE_WORKER_ROLE,
    password: str = SPIKE_WORKER_PASSWORD,
) -> str:
    """Derive a validated local test DB URL authenticating as the isolated spike worker role."""
    assert_safe_test_database_url(base_url)
    parsed = make_url(base_url)
    host = parsed.host or "127.0.0.1"
    port = parsed.port or 5432
    db_name = parsed.database or "travel_partner_test"
    url = f"postgresql+psycopg://{quote(role)}:{quote(password)}@{host}:{port}/{db_name}"
    assert_safe_test_database_url(url)
    return url


def _superuser_dsn_for_test_db(migrator_db_url: str) -> str:
    assert_safe_test_database_url(migrator_db_url)
    parsed = make_url(migrator_db_url)
    raw_su = os.environ.get("TP_BOOTSTRAP_SUPERUSER_DSN", DEFAULT_LOCAL_SUPERUSER_DSN)
    su_parsed = make_url(raw_su)
    su_url = (
        f"postgresql://{quote(su_parsed.username or 'postgres')}:"
        f"{quote(su_parsed.password or '')}@{parsed.host or '127.0.0.1'}:"
        f"{parsed.port or 5432}/{parsed.database}"
    )
    assert_safe_test_database_url(su_url)
    return su_url


def setup_spike_job01_roles_and_schema(
    migrator_db_url: str,
    *,
    include_candidate_2: bool = False,
) -> None:
    """Provision isolated spike worker role(s), spike tables, and tp_migrator SECURITY DEFINER."""
    su_dsn = _superuser_dsn_for_test_db(migrator_db_url)
    mig_dsn = migrator_db_url.replace("postgresql+psycopg://", "postgresql://", 1)

    with psycopg.connect(su_dsn, autocommit=True) as su_conn:
        for role_name, role_pwd in (
            (SPIKE_WORKER_ROLE, SPIKE_WORKER_PASSWORD),
            *(([(SPIKE_WORKER_C2_ROLE, SPIKE_WORKER_C2_PASSWORD)]) if include_candidate_2 else []),
        ):
            exists = su_conn.execute(
                "SELECT 1 FROM pg_roles WHERE rolname = %s", (role_name,)
            ).fetchone()
            if exists is None:
                su_conn.execute(
                    f"CREATE ROLE {role_name} LOGIN NOSUPERUSER NOCREATEDB "
                    f"NOCREATEROLE NOINHERIT NOBYPASSRLS PASSWORD '{role_pwd}'"
                )
            su_conn.execute(f"GRANT CONNECT ON DATABASE travel_partner_test TO {role_name}")
            su_conn.execute(f"GRANT USAGE ON SCHEMA public TO {role_name}")

    with psycopg.connect(mig_dsn, autocommit=True) as mig_conn:
        # 1. Isolated spike outbox/job/schedule tables (testing CANCELLED, DISCARDED, schedules).
        mig_conn.execute(
            """
            CREATE TABLE IF NOT EXISTS public.spike_job01_outbox_messages (
                id uuid PRIMARY KEY,
                event_type varchar(128) NOT NULL,
                dedup_key varchar(255) NOT NULL UNIQUE,
                aggregate_type varchar(64) NOT NULL,
                aggregate_id varchar(128) NOT NULL,
                payload_json jsonb NOT NULL,
                status varchar(32) NOT NULL,
                available_at timestamptz NOT NULL,
                created_at timestamptz NOT NULL,
                dispatched_at timestamptz NULL,
                cancelled_at timestamptz NULL,
                CONSTRAINT ck_spike_job01_outbox_status
                    CHECK (status IN ('PENDING', 'DISPATCHED', 'CANCELLED')),
                CONSTRAINT ck_spike_job01_outbox_invariants CHECK (
                    (status = 'PENDING' AND dispatched_at IS NULL AND cancelled_at IS NULL) OR
                    (status = 'DISPATCHED' AND dispatched_at IS NOT NULL
                        AND cancelled_at IS NULL) OR
                    (status = 'CANCELLED' AND dispatched_at IS NULL AND cancelled_at IS NOT NULL)
                )
            );
            CREATE INDEX IF NOT EXISTS ix_spike_job01_outbox_due
                ON public.spike_job01_outbox_messages (available_at, created_at)
                WHERE status = 'PENDING';
            """
        )
        mig_conn.execute(
            """
            CREATE TABLE IF NOT EXISTS public.spike_job01_job_records (
                id uuid PRIMARY KEY,
                job_type varchar(128) NOT NULL,
                dedup_key varchar(255) NOT NULL UNIQUE,
                source_outbox_id uuid NULL
                    REFERENCES public.spike_job01_outbox_messages(id) ON DELETE SET NULL,
                payload_json jsonb NOT NULL,
                status varchar(32) NOT NULL,
                attempt_count integer NOT NULL DEFAULT 0,
                max_attempts integer NOT NULL DEFAULT 5,
                available_at timestamptz NOT NULL,
                lease_token uuid NULL,
                leased_by varchar(128) NULL,
                leased_at timestamptz NULL,
                lease_expires_at timestamptz NULL,
                last_error_code varchar(64) NULL,
                last_error_summary varchar(256) NULL,
                created_at timestamptz NOT NULL,
                updated_at timestamptz NOT NULL,
                completed_at timestamptz NULL,
                dead_lettered_at timestamptz NULL,
                cancelled_at timestamptz NULL,
                discarded_at timestamptz NULL,
                CONSTRAINT ck_spike_job01_jobs_status
                    CHECK (status IN (
                        'PENDING', 'LEASED', 'SUCCEEDED', 'DEAD_LETTER', 'CANCELLED', 'DISCARDED'
                    )),
                CONSTRAINT ck_spike_job01_jobs_invariants CHECK (
                    (status = 'LEASED' AND lease_token IS NOT NULL AND leased_by IS NOT NULL
                        AND leased_at IS NOT NULL AND lease_expires_at IS NOT NULL
                        AND completed_at IS NULL AND dead_lettered_at IS NULL
                        AND cancelled_at IS NULL AND discarded_at IS NULL) OR
                    (status = 'PENDING' AND lease_token IS NULL AND leased_by IS NULL
                        AND leased_at IS NULL AND lease_expires_at IS NULL
                        AND completed_at IS NULL AND dead_lettered_at IS NULL
                        AND cancelled_at IS NULL AND discarded_at IS NULL) OR
                    (status = 'SUCCEEDED' AND lease_token IS NULL AND leased_by IS NULL
                        AND completed_at IS NOT NULL AND dead_lettered_at IS NULL
                        AND cancelled_at IS NULL AND discarded_at IS NULL) OR
                    (status = 'DEAD_LETTER' AND lease_token IS NULL AND leased_by IS NULL
                        AND completed_at IS NULL AND dead_lettered_at IS NOT NULL
                        AND cancelled_at IS NULL AND discarded_at IS NULL) OR
                    (status = 'CANCELLED' AND lease_token IS NULL AND leased_by IS NULL
                        AND completed_at IS NULL AND dead_lettered_at IS NULL
                        AND cancelled_at IS NOT NULL AND discarded_at IS NULL) OR
                    (status = 'DISCARDED' AND lease_token IS NULL AND leased_by IS NULL
                        AND completed_at IS NULL AND dead_lettered_at IS NULL
                        AND cancelled_at IS NULL AND discarded_at IS NOT NULL)
                )
            );
            CREATE INDEX IF NOT EXISTS ix_spike_job01_jobs_due
                ON public.spike_job01_job_records (available_at, created_at)
                WHERE status = 'PENDING';
            CREATE INDEX IF NOT EXISTS ix_spike_job01_jobs_leases
                ON public.spike_job01_job_records (lease_expires_at)
                WHERE status = 'LEASED';
            """
        )
        mig_conn.execute(
            """
            CREATE TABLE IF NOT EXISTS public.spike_job01_schedules (
                schedule_key varchar(128) PRIMARY KEY,
                job_type varchar(128) NOT NULL,
                interval_seconds integer NOT NULL CHECK (interval_seconds >= 1),
                next_run_at timestamptz NOT NULL,
                last_run_at timestamptz NULL,
                lease_token uuid NULL,
                lease_expires_at timestamptz NULL,
                enabled boolean NOT NULL DEFAULT true
            );
            """
        )

        # 2. Five tp_migrator-owned SECURITY DEFINER SQL functions (Candidate 1).
        mig_conn.execute(
            """
            CREATE OR REPLACE FUNCTION public.spike_job01_discover_due_trip_transitions(
                p_now timestamptz,
                p_limit integer
            )
            RETURNS TABLE (
                trip_id uuid,
                owner_account_id uuid,
                scope_id varchar,
                status varchar,
                start_at_utc timestamptz,
                end_at_utc timestamptz,
                version integer
            )
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = pg_catalog, public
            AS $$
            BEGIN
                IF COALESCE(current_setting('app.actor_type', true), '') <> 'system'
                   OR COALESCE(current_setting('app.actor_id', true), '') NOT LIKE 'sys:%' THEN
                    RAISE EXCEPTION 'System actor context required' USING ERRCODE = '42501';
                END IF;
                RETURN QUERY
                SELECT t.id, t.owner_account_id, t.scope_id, t.status,
                       t.start_at_utc, t.end_at_utc, t.version
                FROM public.trips t
                JOIN public.trip_memberships m
                  ON m.trip_id = t.id
                 AND m.scope_id = t.scope_id
                 AND m.account_id = t.owner_account_id
                 AND m.status = 'ACTIVE'
                WHERE t.deleted_at IS NULL
                  AND (
                      (t.status = 'PLANNING' AND t.start_at_utc IS NOT NULL
                          AND t.start_at_utc <= p_now)
                      OR
                      (t.status = 'ACTIVE' AND t.end_at_utc IS NOT NULL
                          AND t.end_at_utc <= p_now)
                  )
                ORDER BY COALESCE(t.start_at_utc, t.end_at_utc) ASC, t.id ASC
                LIMIT LEAST(GREATEST(p_limit, 1), 500);
            END;
            $$;
            """
        )

        mig_conn.execute(
            """
            CREATE OR REPLACE FUNCTION public.spike_job01_apply_trip_lifecycle_transition(
                p_trip_id uuid,
                p_expected_version integer,
                p_new_status text,
                p_origin_op_id text,
                p_now timestamptz,
                p_actor_id text
            )
            RETURNS TABLE (
                applied boolean,
                previous_status varchar,
                new_status varchar,
                new_version integer,
                change_seq bigint
            )
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = pg_catalog, public
            AS $$
            DECLARE
                v_trip public.trips%ROWTYPE;
                v_next_version integer;
                v_seq bigint;
                v_payload jsonb;
            BEGIN
                IF COALESCE(current_setting('app.actor_type', true), '') <> 'system'
                   OR COALESCE(current_setting('app.actor_id', true), '') <> p_actor_id
                   OR p_actor_id NOT LIKE 'sys:%' THEN
                    RAISE EXCEPTION 'System actor context mismatch' USING ERRCODE = '42501';
                END IF;

                IF p_new_status NOT IN ('ACTIVE', 'COMPLETED') THEN
                    RAISE EXCEPTION 'Unsupported worker target status' USING ERRCODE = '22023';
                END IF;

                SELECT t.* INTO v_trip
                FROM public.trips t
                JOIN public.trip_memberships m
                  ON m.trip_id = t.id
                 AND m.scope_id = t.scope_id
                 AND m.account_id = t.owner_account_id
                 AND m.status = 'ACTIVE'
                WHERE t.id = p_trip_id
                  AND t.deleted_at IS NULL
                FOR UPDATE OF t;

                IF NOT FOUND OR v_trip.version <> p_expected_version THEN
                    RETURN QUERY SELECT false, NULL::varchar, NULL::varchar,
                                        NULL::integer, NULL::bigint;
                    RETURN;
                END IF;

                IF NOT (
                    (v_trip.status = 'PLANNING' AND p_new_status = 'ACTIVE'
                        AND v_trip.start_at_utc IS NOT NULL AND v_trip.start_at_utc <= p_now)
                    OR
                    (v_trip.status = 'PLANNING' AND p_new_status = 'COMPLETED'
                        AND v_trip.start_at_utc IS NOT NULL AND v_trip.start_at_utc <= p_now
                        AND v_trip.end_at_utc IS NOT NULL AND v_trip.end_at_utc <= p_now)
                    OR
                    (v_trip.status = 'ACTIVE' AND p_new_status = 'COMPLETED'
                        AND v_trip.end_at_utc IS NOT NULL AND v_trip.end_at_utc <= p_now)
                ) THEN
                    RETURN QUERY SELECT false, v_trip.status, v_trip.status,
                                        v_trip.version, NULL::bigint;
                    RETURN;
                END IF;

                v_next_version := v_trip.version + 1;
                UPDATE public.trips
                SET status = p_new_status,
                    version = v_next_version,
                    updated_at = p_now
                WHERE id = v_trip.id;

                v_payload := jsonb_build_object(
                    'id', v_trip.id::text,
                    'owner_account_id', v_trip.owner_account_id::text,
                    'scope_id', v_trip.scope_id,
                    'mode', v_trip.mode,
                    'status', p_new_status,
                    'title', v_trip.title,
                    'destination_summary', v_trip.destination_summary,
                    'notes', v_trip.notes,
                    'base_currency', btrim(v_trip.base_currency),
                    'currency_registry_version', v_trip.currency_registry_version,
                    'expected_travelers', v_trip.expected_travelers,
                    'start_timezone', v_trip.start_timezone,
                    'end_timezone', v_trip.end_timezone,
                    'start_at_utc', to_char(v_trip.start_at_utc AT TIME ZONE 'UTC',
                                            'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
                    'end_at_utc', to_char(v_trip.end_at_utc AT TIME ZONE 'UTC',
                                          'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
                    'version', v_next_version,
                    'deleted_at', NULL,
                    'created_at', to_char(v_trip.created_at AT TIME ZONE 'UTC',
                                          'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
                    'updated_at', to_char(p_now AT TIME ZONE 'UTC',
                                          'YYYY-MM-DD"T"HH24:MI:SS"Z"')
                );

                INSERT INTO public.sync_changes (
                    scope_id, entity_type, entity_id, change_type,
                    entity_version, origin_operation_id, payload_json, occurred_at
                )
                VALUES (
                    v_trip.scope_id, 'trip', v_trip.id, 'UPSERT',
                    v_next_version, p_origin_op_id, v_payload, p_now
                )
                RETURNING public.sync_changes.change_seq INTO v_seq;

                INSERT INTO public.audit_events (
                    id, occurred_at, actor_id, actor_type, action,
                    target_type, target_id, before_version, after_version,
                    operation_id, metadata_json
                )
                VALUES (
                    gen_random_uuid(), p_now, p_actor_id, 'system',
                    'trip.lifecycle.auto_transitioned',
                    'trip', v_trip.id::text, v_trip.version, v_next_version,
                    p_origin_op_id,
                    jsonb_build_object(
                        'previous_status', v_trip.status,
                        'new_status', p_new_status,
                        'source', 'job01_lifecycle_worker'
                    )
                );

                RETURN QUERY SELECT true, v_trip.status, p_new_status::varchar,
                                    v_next_version, v_seq;
            END;
            $$;
            """
        )

        mig_conn.execute(
            """
            CREATE OR REPLACE FUNCTION public.spike_job01_compact_sync_changes(
                p_retention_cutoff timestamptz
            )
            RETURNS TABLE (
                compacted_rows integer,
                new_min_xid text,
                new_min_seq bigint
            )
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = pg_catalog, public
            AS $$
            DECLARE
                v_safe_xmin xid8 := pg_snapshot_xmin(pg_current_snapshot());
                v_min_retained_live_xid xid8;
                v_upper_xid xid8;
                v_target_xid xid8;
                v_target_seq bigint;
                v_deleted integer := 0;
            BEGIN
                IF COALESCE(current_setting('app.actor_type', true), '') <> 'system'
                   OR COALESCE(current_setting('app.actor_id', true), '') NOT LIKE 'sys:%' THEN
                    RAISE EXCEPTION 'System actor context required' USING ERRCODE = '42501';
                END IF;

                -- Never advance min_retained_xid past either active snapshots or any live
                -- row still within the retention window (protects against clock skew).
                SELECT MIN(c.commit_xid)
                INTO v_min_retained_live_xid
                FROM public.sync_changes c
                WHERE c.occurred_at >= p_retention_cutoff;

                v_upper_xid := CASE
                    WHEN v_min_retained_live_xid IS NOT NULL
                         AND v_min_retained_live_xid < v_safe_xmin
                    THEN v_min_retained_live_xid
                    ELSE v_safe_xmin
                END;

                SELECT c.commit_xid, c.change_seq
                INTO v_target_xid, v_target_seq
                FROM public.sync_changes c
                WHERE c.occurred_at < p_retention_cutoff
                  AND c.commit_xid < v_upper_xid
                ORDER BY c.commit_xid DESC, c.change_seq DESC
                LIMIT 1;

                IF v_target_seq IS NULL THEN
                    RETURN QUERY
                    SELECT 0, w.min_retained_xid::text, w.min_retained_seq
                    FROM public.sync_watermarks w WHERE w.id = 1;
                    RETURN;
                END IF;

                UPDATE public.sync_watermarks
                SET min_retained_xid = v_target_xid,
                    min_retained_seq = v_target_seq,
                    updated_at = NOW()
                WHERE id = 1
                  AND (min_retained_xid, min_retained_seq) < (v_target_xid, v_target_seq);

                -- Preserve TOMBSTONE rows >= retained horizon; only delete superseded UPSERTs.
                DELETE FROM public.sync_changes
                WHERE change_type = 'UPSERT'
                  AND occurred_at < p_retention_cutoff
                  AND commit_xid < v_upper_xid
                  AND (commit_xid, change_seq) <= (v_target_xid, v_target_seq);
                GET DIAGNOSTICS v_deleted = ROW_COUNT;

                RETURN QUERY
                SELECT v_deleted, w.min_retained_xid::text, w.min_retained_seq
                FROM public.sync_watermarks w WHERE w.id = 1;
            END;
            $$;
            """
        )

        mig_conn.execute(
            """
            CREATE OR REPLACE FUNCTION public.spike_job01_list_plans_for_tzdb_audit(
                p_current_tzdb_version text,
                p_limit integer
            )
            RETURNS TABLE (
                plan_id uuid,
                trip_id uuid,
                scope_id varchar,
                plan_revision integer,
                materialized_events_json jsonb
            )
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = pg_catalog, public
            AS $$
            BEGIN
                IF COALESCE(current_setting('app.actor_type', true), '') <> 'system'
                   OR COALESCE(current_setting('app.actor_id', true), '') NOT LIKE 'sys:%' THEN
                    RAISE EXCEPTION 'System actor context required' USING ERRCODE = '42501';
                END IF;

                RETURN QUERY
                SELECT p.id, p.trip_id, p.scope_id, p.plan_revision, p.materialized_events_json
                FROM public.trip_plans p
                JOIN public.trips t ON t.id = p.trip_id
                WHERE t.deleted_at IS NULL
                  AND jsonb_array_length(p.materialized_events_json) > 0
                  AND EXISTS (
                      SELECT 1
                      FROM jsonb_array_elements(p.materialized_events_json) elem
                      WHERE COALESCE(elem->>'tzdb_version', '') <> p_current_tzdb_version
                  )
                ORDER BY p.updated_at ASC, p.id ASC
                LIMIT LEAST(GREATEST(p_limit, 1), 200);
            END;
            $$;
            """
        )

        mig_conn.execute(
            """
            CREATE OR REPLACE FUNCTION public.spike_job01_purge_expired_operational_records(
                p_now timestamptz,
                p_queue_retention_days integer,
                p_batch_limit integer
            )
            RETURNS TABLE (
                purged_idempotency integer,
                purged_outbox integer,
                purged_jobs integer
            )
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = pg_catalog, public
            AS $$
            DECLARE
                v_lim integer := LEAST(GREATEST(p_batch_limit, 1), 1000);
                v_days integer := GREATEST(p_queue_retention_days, 1);
                v_cutoff timestamptz := p_now - make_interval(days => v_days);
                v_idem integer := 0;
                v_outbox integer := 0;
                v_jobs integer := 0;
            BEGIN
                IF COALESCE(current_setting('app.actor_type', true), '') <> 'system'
                   OR COALESCE(current_setting('app.actor_id', true), '') NOT LIKE 'sys:%' THEN
                    RAISE EXCEPTION 'System actor context required' USING ERRCODE = '42501';
                END IF;

                WITH victims AS (
                    SELECT id FROM public.idempotency_records
                    WHERE expires_at < p_now
                    ORDER BY expires_at ASC
                    LIMIT v_lim
                )
                DELETE FROM public.idempotency_records r USING victims v WHERE r.id = v.id;
                GET DIAGNOSTICS v_idem = ROW_COUNT;

                WITH victims AS (
                    SELECT id FROM public.spike_job01_job_records
                    WHERE status IN ('SUCCEEDED', 'CANCELLED', 'DISCARDED')
                      AND updated_at < v_cutoff
                    ORDER BY updated_at ASC
                    LIMIT v_lim
                )
                DELETE FROM public.spike_job01_job_records j USING victims v WHERE j.id = v.id;
                GET DIAGNOSTICS v_jobs = ROW_COUNT;

                WITH victims AS (
                    SELECT id FROM public.spike_job01_outbox_messages
                    WHERE status IN ('DISPATCHED', 'CANCELLED')
                      AND COALESCE(dispatched_at, cancelled_at) < v_cutoff
                    ORDER BY created_at ASC
                    LIMIT v_lim
                )
                DELETE FROM public.spike_job01_outbox_messages o USING victims v WHERE o.id = v.id;
                GET DIAGNOSTICS v_outbox = ROW_COUNT;

                RETURN QUERY SELECT v_idem, v_outbox, v_jobs;
            END;
            $$;
            """
        )

        # 3. Strict allowlist-only privileges for tp_worker_spike (Candidate 1).
        for tbl in SPIKE_TABLES:
            mig_conn.execute(f"REVOKE ALL ON TABLE public.{tbl} FROM PUBLIC, tp_app")
            mig_conn.execute(
                f"GRANT SELECT, INSERT, UPDATE ON TABLE public.{tbl} TO {SPIKE_WORKER_ROLE}"
            )

        mig_conn.execute(
            f"GRANT SELECT, INSERT ON TABLE public.audit_events TO {SPIKE_WORKER_ROLE}"
        )
        mig_conn.execute(f"GRANT SELECT ON TABLE public.alembic_version TO {SPIKE_WORKER_ROLE}")

        for fn_sig in SPIKE_FUNCTIONS:
            mig_conn.execute(f"REVOKE ALL ON FUNCTION public.{fn_sig} FROM PUBLIC, tp_app")
            mig_conn.execute(f"GRANT EXECUTE ON FUNCTION public.{fn_sig} TO {SPIKE_WORKER_ROLE}")

        # Candidate 2 comparative setup (column-scoped grants + TO tp_worker_spike_c2 RLS).
        if include_candidate_2:
            for tbl in SPIKE_TABLES:
                mig_conn.execute(
                    f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.{tbl} "
                    f"TO {SPIKE_WORKER_C2_ROLE}"
                )
            mig_conn.execute(
                f"GRANT SELECT, INSERT ON TABLE public.audit_events TO {SPIKE_WORKER_C2_ROLE}"
            )
            mig_conn.execute(
                "GRANT SELECT, DELETE ON TABLE public.idempotency_records "
                f"TO {SPIKE_WORKER_C2_ROLE}"
            )
            mig_conn.execute(
                f"GRANT SELECT (id, trip_id, scope_id, plan_revision, materialized_events_json) "
                f"ON TABLE public.trip_plans TO {SPIKE_WORKER_C2_ROLE}"
            )
            mig_conn.execute(
                f"GRANT SELECT (id, owner_account_id, scope_id, status, start_at_utc, "
                f"end_at_utc, version, deleted_at), UPDATE (status, version, updated_at) "
                f"ON TABLE public.trips TO {SPIKE_WORKER_C2_ROLE}"
            )
            mig_conn.execute(
                f"GRANT SELECT, INSERT, DELETE ON TABLE public.sync_changes "
                f"TO {SPIKE_WORKER_C2_ROLE}"
            )
            mig_conn.execute(
                f"GRANT SELECT, UPDATE ON TABLE public.sync_watermarks TO {SPIKE_WORKER_C2_ROLE}"
            )
            sys_pred = (
                "COALESCE(current_setting('app.actor_type', true), '') = 'system' "
                "AND COALESCE(current_setting('app.actor_id', true), '') LIKE 'sys:%'"
            )
            mig_conn.execute(
                f"DROP POLICY IF EXISTS spike_c2_trips_sel ON public.trips;"
                f"CREATE POLICY spike_c2_trips_sel ON public.trips FOR SELECT "
                f"TO {SPIKE_WORKER_C2_ROLE} USING (deleted_at IS NULL AND {sys_pred});"
                f"DROP POLICY IF EXISTS spike_c2_trips_upd ON public.trips;"
                f"CREATE POLICY spike_c2_trips_upd ON public.trips FOR UPDATE "
                f"TO {SPIKE_WORKER_C2_ROLE} USING (deleted_at IS NULL AND {sys_pred}) "
                f"WITH CHECK (status IN ('ACTIVE', 'COMPLETED') AND {sys_pred});"
                f"DROP POLICY IF EXISTS spike_c2_plans_sel ON public.trip_plans;"
                f"CREATE POLICY spike_c2_plans_sel ON public.trip_plans FOR SELECT "
                f"TO {SPIKE_WORKER_C2_ROLE} USING ({sys_pred});"
                f"DROP POLICY IF EXISTS spike_c2_sync_sel ON public.sync_changes;"
                f"CREATE POLICY spike_c2_sync_sel ON public.sync_changes FOR SELECT "
                f"TO {SPIKE_WORKER_C2_ROLE} USING ({sys_pred});"
                f"DROP POLICY IF EXISTS spike_c2_sync_ins ON public.sync_changes;"
                f"CREATE POLICY spike_c2_sync_ins ON public.sync_changes FOR INSERT "
                f"TO {SPIKE_WORKER_C2_ROLE} WITH CHECK ({sys_pred});"
                f"DROP POLICY IF EXISTS spike_c2_sync_del ON public.sync_changes;"
                f"CREATE POLICY spike_c2_sync_del ON public.sync_changes FOR DELETE "
                f"TO {SPIKE_WORKER_C2_ROLE} USING (change_type = 'UPSERT' AND {sys_pred});"
            )


def teardown_spike_job01_roles_and_schema(migrator_db_url: str) -> None:
    """Cleanly drop all isolated spike functions, tables, policies, and temporary worker roles."""
    su_dsn = _superuser_dsn_for_test_db(migrator_db_url)
    mig_dsn = migrator_db_url.replace("postgresql+psycopg://", "postgresql://", 1)

    with psycopg.connect(mig_dsn, autocommit=True) as mig_conn:
        for tbl, pol in (
            ("trips", "spike_c2_trips_sel"),
            ("trips", "spike_c2_trips_upd"),
            ("trip_plans", "spike_c2_plans_sel"),
            ("sync_changes", "spike_c2_sync_sel"),
            ("sync_changes", "spike_c2_sync_ins"),
            ("sync_changes", "spike_c2_sync_del"),
        ):
            mig_conn.execute(f"DROP POLICY IF EXISTS {pol} ON public.{tbl}")
        for fn_sig in SPIKE_FUNCTIONS:
            mig_conn.execute(f"DROP FUNCTION IF EXISTS public.{fn_sig}")
        for tbl in SPIKE_TABLES:
            mig_conn.execute(f"DROP TABLE IF EXISTS public.{tbl}")
        for role_name in (SPIKE_WORKER_ROLE, SPIKE_WORKER_C2_ROLE):
            exists = mig_conn.execute(
                "SELECT 1 FROM pg_roles WHERE rolname = %s", (role_name,)
            ).fetchone()
            if exists is not None:
                mig_conn.execute(
                    f"REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM {role_name}"
                )
                mig_conn.execute(
                    f"REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM {role_name}"
                )
                mig_conn.execute(
                    f"REVOKE ALL PRIVILEGES ON ALL FUNCTIONS IN SCHEMA public FROM {role_name}"
                )

    with psycopg.connect(su_dsn, autocommit=True) as su_conn:
        for role_name in (SPIKE_WORKER_ROLE, SPIKE_WORKER_C2_ROLE):
            exists = su_conn.execute(
                "SELECT 1 FROM pg_roles WHERE rolname = %s", (role_name,)
            ).fetchone()
            if exists is not None:
                su_conn.execute(f"REVOKE ALL ON SCHEMA public FROM {role_name}")
                su_conn.execute(f"REVOKE ALL ON DATABASE travel_partner_test FROM {role_name}")
                su_conn.execute(f"DROP ROLE IF EXISTS {role_name}")


@dataclass(slots=True)
class SpikeOutboxInput:
    event_type: str
    dedup_key: str
    aggregate_type: str
    aggregate_id: str
    payload: dict[str, Any]
    available_at: datetime | None = None


class SpikeOutboxService:
    """Prototype outbox writer + canceller + dispatcher supporting CANCELLED & future schedules."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession], *, clock: Clock) -> None:
        self._sf = session_factory
        self._clock = clock

    async def enqueue(self, item: SpikeOutboxInput) -> UUID | None:
        now = self._clock.now()
        avail = item.available_at or now
        new_id = uuid4()
        async with SqlAlchemyUnitOfWork(
            self._sf, actor_context=DbActorContext.system("spike_outbox")
        ) as uow:
            inserted_id = (
                await uow.session.execute(
                    text(
                        "INSERT INTO public.spike_job01_outbox_messages ("
                        "  id, event_type, dedup_key, aggregate_type, aggregate_id, "
                        "  payload_json, status, available_at, created_at"
                        ") VALUES ("
                        "  :id, :event_type, :dedup_key, :agg_type, :agg_id, "
                        "  CAST(:payload AS jsonb), 'PENDING', :avail, :now"
                        ") ON CONFLICT (dedup_key) DO NOTHING RETURNING id"
                    ),
                    {
                        "id": new_id,
                        "event_type": item.event_type,
                        "dedup_key": item.dedup_key,
                        "agg_type": item.aggregate_type,
                        "agg_id": item.aggregate_id,
                        "payload": json.dumps(item.payload),
                        "avail": avail,
                        "now": now,
                    },
                )
            ).scalar_one_or_none()
            await uow.commit()
        return inserted_id if isinstance(inserted_id, UUID) else None

    async def cancel_pending_for_aggregate(
        self,
        *,
        aggregate_type: str,
        aggregate_id: str,
        dedup_prefix: str | None = None,
    ) -> tuple[int, int]:
        """Cancel pending outbox and job rows for superseded schedules/cancelled trips."""
        now = self._clock.now()
        prefix_filter = f"{dedup_prefix}%" if dedup_prefix else "%"
        async with SqlAlchemyUnitOfWork(
            self._sf, actor_context=DbActorContext.system("spike_outbox")
        ) as uow:
            r_out = await uow.session.execute(
                text(
                    "UPDATE public.spike_job01_outbox_messages "
                    "SET status = 'CANCELLED', cancelled_at = :now "
                    "WHERE status = 'PENDING' "
                    "  AND aggregate_type = :agg_type "
                    "  AND aggregate_id = :agg_id "
                    "  AND dedup_key LIKE :prefix"
                ),
                {
                    "now": now,
                    "agg_type": aggregate_type,
                    "agg_id": aggregate_id,
                    "prefix": prefix_filter,
                },
            )
            r_job = await uow.session.execute(
                text(
                    "UPDATE public.spike_job01_job_records "
                    "SET status = 'CANCELLED', cancelled_at = :now, updated_at = :now "
                    "WHERE status = 'PENDING' "
                    "  AND dedup_key LIKE :prefix "
                    "  AND source_outbox_id IN ("
                    "      SELECT id FROM public.spike_job01_outbox_messages "
                    "      WHERE aggregate_type = :agg_type "
                    "        AND aggregate_id = :agg_id "
                    "        AND dedup_key LIKE :prefix"
                    "  )"
                ),
                {
                    "now": now,
                    "agg_type": aggregate_type,
                    "agg_id": aggregate_id,
                    "prefix": prefix_filter,
                },
            )
            await uow.commit()
        r_out_c = cast(CursorResult[Any], r_out)
        r_job_c = cast(CursorResult[Any], r_job)
        return int(r_out_c.rowcount or 0), int(r_job_c.rowcount or 0)

    async def dispatch_batch(
        self,
        *,
        batch_size: int = 50,
        max_attempts: int = 4,
        dispatch_future: bool = True,
    ) -> int:
        """Relay PENDING outbox rows into idempotent executable jobs (preserving available_at)."""
        now = self._clock.now()
        time_clause = "" if dispatch_future else "AND available_at <= :now"
        async with SqlAlchemyUnitOfWork(
            self._sf, actor_context=DbActorContext.system("spike_dispatcher")
        ) as uow:
            rows = (
                await uow.session.execute(
                    text(
                        f"SELECT id, event_type, dedup_key, payload_json, available_at "  # noqa: S608
                        f"FROM public.spike_job01_outbox_messages "
                        f"WHERE status = 'PENDING' {time_clause} "
                        f"ORDER BY available_at ASC, created_at ASC "
                        f"LIMIT :lim FOR UPDATE SKIP LOCKED"
                    ),
                    {"now": now, "lim": batch_size},
                )
            ).all()
            count = 0
            for out_id, event_type, dedup_key, payload_json, avail_at in rows:
                await uow.session.execute(
                    text(
                        "INSERT INTO public.spike_job01_job_records ("
                        "  id, job_type, dedup_key, source_outbox_id, payload_json, "
                        "  status, attempt_count, max_attempts, available_at, "
                        "  created_at, updated_at"
                        ") VALUES ("
                        "  :id, :job_type, :dedup_key, :out_id, CAST(:payload AS jsonb), "
                        "  'PENDING', 0, :max_attempts, :avail, :now, :now"
                        ") ON CONFLICT (dedup_key) DO NOTHING"
                    ),
                    {
                        "id": uuid4(),
                        "job_type": event_type,
                        "dedup_key": dedup_key,
                        "out_id": out_id,
                        "payload": json.dumps(payload_json),
                        "max_attempts": max_attempts,
                        "avail": avail_at,
                        "now": now,
                    },
                )
                await uow.session.execute(
                    text(
                        "UPDATE public.spike_job01_outbox_messages "
                        "SET status = 'DISPATCHED', dispatched_at = :now "
                        "WHERE id = :out_id"
                    ),
                    {"now": now, "out_id": out_id},
                )
                count += 1
            await uow.commit()
        return count


@dataclass
class SpikeJobRunner:
    """Prototype job runner adding supervised lease heartbeat and graceful SIGTERM draining."""

    session_factory: async_sessionmaker[AsyncSession]
    handlers: dict[str, Callable[[JobContext], Coroutine[Any, Any, None]]]
    clock: Clock
    worker_id: str
    lease_seconds: float = 10.0
    backoff_base_seconds: float = 0.05
    backoff_max_seconds: float = 1.0
    enable_heartbeat: bool = True
    heartbeat_interval_seconds: float | None = None
    renewals_completed: int = 0
    lease_loss_cancellations: int = 0
    logger: logging.Logger = field(
        default_factory=lambda: logging.getLogger("travel_partner.spike.job01")
    )

    async def claim_one(self) -> JobContext | None:
        now = self.clock.now()
        lease_exp = now + timedelta(seconds=self.lease_seconds)
        async with SqlAlchemyUnitOfWork(
            self.session_factory, actor_context=DbActorContext.system("spike_runner")
        ) as uow:
            # Reap exhausted expired leases first.
            await uow.session.execute(
                text(
                    "UPDATE public.spike_job01_job_records "
                    "SET status = 'DEAD_LETTER', lease_token = NULL, leased_by = NULL, "
                    "    leased_at = NULL, lease_expires_at = NULL, "
                    "    last_error_code = 'LEASE_EXPIRED_MAX_ATTEMPTS', "
                    "    last_error_summary = 'Job lease expired after max attempts.', "
                    "    dead_lettered_at = :now, updated_at = :now "
                    "WHERE id IN ("
                    "  SELECT id FROM public.spike_job01_job_records "
                    "  WHERE status = 'LEASED' AND lease_expires_at <= :now "
                    "    AND attempt_count >= max_attempts "
                    "  FOR UPDATE SKIP LOCKED"
                    ")"
                ),
                {"now": now},
            )
            row = (
                await uow.session.execute(
                    text(
                        "SELECT id, job_type, dedup_key, source_outbox_id, payload_json, "
                        "       attempt_count, max_attempts "
                        "FROM public.spike_job01_job_records "
                        "WHERE (status = 'PENDING' AND available_at <= :now "
                        "       AND attempt_count < max_attempts) "
                        "   OR (status = 'LEASED' AND lease_expires_at <= :now "
                        "       AND attempt_count < max_attempts) "
                        "ORDER BY available_at ASC, created_at ASC "
                        "LIMIT 1 FOR UPDATE SKIP LOCKED"
                    ),
                    {"now": now},
                )
            ).one_or_none()
            if row is None:
                await uow.commit()
                return None

            job_id, job_type, dedup_key, src_outbox, payload, attempts, max_att = cast(
                tuple[Any, ...], row
            )
            new_token = uuid4()
            new_attempts = int(attempts) + 1
            await uow.session.execute(
                text(
                    "UPDATE public.spike_job01_job_records "
                    "SET status = 'LEASED', attempt_count = :att, lease_token = :tok, "
                    "    leased_by = :w, leased_at = :now, lease_expires_at = :exp, "
                    "    updated_at = :now "
                    "WHERE id = :id"
                ),
                {
                    "att": new_attempts,
                    "tok": new_token,
                    "w": self.worker_id,
                    "now": now,
                    "exp": lease_exp,
                    "id": job_id,
                },
            )
            await uow.commit()
            return JobContext(
                job_id=job_id,
                job_type=str(job_type),
                dedup_key=str(dedup_key),
                payload=dict(payload),
                attempt_count=new_attempts,
                max_attempts=int(max_att),
                lease_token=new_token,
                lease_expires_at=lease_exp,
                source_outbox_id=src_outbox,
            )

    async def renew_lease(self, *, job_id: UUID, lease_token: UUID) -> bool:
        now = self.clock.now()
        new_exp = now + timedelta(seconds=self.lease_seconds)
        async with SqlAlchemyUnitOfWork(
            self.session_factory, actor_context=DbActorContext.system("spike_runner")
        ) as uow:
            res = (
                await uow.session.execute(
                    text(
                        "UPDATE public.spike_job01_job_records "
                        "SET lease_expires_at = :exp, updated_at = :now "
                        "WHERE id = :id AND status = 'LEASED' AND lease_token = :tok "
                        "RETURNING id"
                    ),
                    {"exp": new_exp, "now": now, "id": job_id, "tok": lease_token},
                )
            ).scalar_one_or_none()
            await uow.commit()
        ok = res is not None
        if ok:
            self.renewals_completed += 1
        return ok

    async def ack_succeeded(self, *, job_id: UUID, lease_token: UUID) -> bool:
        now = self.clock.now()
        async with SqlAlchemyUnitOfWork(
            self.session_factory, actor_context=DbActorContext.system("spike_runner")
        ) as uow:
            res = (
                await uow.session.execute(
                    text(
                        "UPDATE public.spike_job01_job_records "
                        "SET status = 'SUCCEEDED', lease_token = NULL, leased_by = NULL, "
                        "    leased_at = NULL, lease_expires_at = NULL, "
                        "    last_error_code = NULL, last_error_summary = NULL, "
                        "    completed_at = :now, updated_at = :now "
                        "WHERE id = :id AND status = 'LEASED' AND lease_token = :tok "
                        "RETURNING id"
                    ),
                    {"now": now, "id": job_id, "tok": lease_token},
                )
            ).scalar_one_or_none()
            await uow.commit()
        return res is not None

    async def move_to_dead_letter(
        self,
        *,
        job_id: UUID,
        lease_token: UUID,
        error_code: str,
        safe_summary: str,
    ) -> bool:
        now = self.clock.now()
        clean_code = sanitize_error_code(error_code)
        clean_summary = sanitize_error_summary(safe_summary)
        async with SqlAlchemyUnitOfWork(
            self.session_factory, actor_context=DbActorContext.system("spike_runner")
        ) as uow:
            res = (
                await uow.session.execute(
                    text(
                        "UPDATE public.spike_job01_job_records "
                        "SET status = 'DEAD_LETTER', lease_token = NULL, leased_by = NULL, "
                        "    leased_at = NULL, lease_expires_at = NULL, "
                        "    last_error_code = :code, last_error_summary = :summary, "
                        "    dead_lettered_at = :now, updated_at = :now "
                        "WHERE id = :id AND status = 'LEASED' AND lease_token = :tok "
                        "RETURNING id"
                    ),
                    {
                        "code": clean_code,
                        "summary": clean_summary,
                        "now": now,
                        "id": job_id,
                        "tok": lease_token,
                    },
                )
            ).scalar_one_or_none()
            await uow.commit()
        return res is not None

    async def schedule_retry(
        self,
        *,
        job_id: UUID,
        lease_token: UUID,
        attempt_count: int,
        error_code: str,
        safe_summary: str,
    ) -> bool:
        now = self.clock.now()
        delay = compute_retry_delay_seconds(
            attempt_count=attempt_count,
            base_seconds=self.backoff_base_seconds,
            max_seconds=self.backoff_max_seconds,
        )
        next_avail = now + timedelta(seconds=delay)
        async with SqlAlchemyUnitOfWork(
            self.session_factory, actor_context=DbActorContext.system("spike_runner")
        ) as uow:
            res = (
                await uow.session.execute(
                    text(
                        "UPDATE public.spike_job01_job_records "
                        "SET status = 'PENDING', available_at = :avail, lease_token = NULL, "
                        "    leased_by = NULL, leased_at = NULL, lease_expires_at = NULL, "
                        "    last_error_code = :code, last_error_summary = :summary, "
                        "    updated_at = :now "
                        "WHERE id = :id AND status = 'LEASED' AND lease_token = :tok "
                        "RETURNING id"
                    ),
                    {
                        "avail": next_avail,
                        "code": sanitize_error_code(error_code),
                        "summary": sanitize_error_summary(safe_summary),
                        "now": now,
                        "id": job_id,
                        "tok": lease_token,
                    },
                )
            ).scalar_one_or_none()
            await uow.commit()
        return res is not None

    async def execute_claimed(self, ctx: JobContext) -> str:
        handler = self.handlers.get(ctx.job_type)
        if handler is None:
            applied = await self.move_to_dead_letter(
                job_id=ctx.job_id,
                lease_token=ctx.lease_token,
                error_code="UNKNOWN_HANDLER",
                safe_summary="No handler registered for job type.",
            )
            return "dead_letter" if applied else "lease_lost"

        interval = (
            self.heartbeat_interval_seconds
            if self.heartbeat_interval_seconds is not None
            else max(0.05, self.lease_seconds / 3.0)
        )
        renew_timeout = max(0.05, min(interval * 1.5, self.lease_seconds / 2.0))
        lease_lost_flag = False
        lease_lost_reason = "lease_lost"
        handler_task: asyncio.Task[None] = asyncio.create_task(handler(ctx))

        async def _heartbeat_loop() -> None:
            nonlocal lease_lost_flag, lease_lost_reason
            while not handler_task.done():
                await asyncio.sleep(interval)
                if handler_task.done():
                    break
                try:
                    still_owned = await asyncio.wait_for(
                        self.renew_lease(job_id=ctx.job_id, lease_token=ctx.lease_token),
                        timeout=renew_timeout,
                    )
                except TimeoutError:
                    lease_lost_flag = True
                    lease_lost_reason = "heartbeat_timeout"
                    self.lease_loss_cancellations += 1
                    handler_task.cancel()
                    break
                except Exception:
                    lease_lost_flag = True
                    lease_lost_reason = "heartbeat_error"
                    self.lease_loss_cancellations += 1
                    handler_task.cancel()
                    break
                if not still_owned:
                    lease_lost_flag = True
                    lease_lost_reason = "lease_superseded"
                    self.lease_loss_cancellations += 1
                    handler_task.cancel()
                    break

        hb_task: asyncio.Task[None] | None = (
            asyncio.create_task(_heartbeat_loop()) if self.enable_heartbeat else None
        )
        try:
            if hb_task is not None:
                done, _pending = await asyncio.wait(
                    {handler_task, hb_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if hb_task in done and not handler_task.done():
                    # If the heartbeat task exited for any reason before the handler finished,
                    # lease ownership can no longer be guaranteed: cancel handler immediately.
                    if not hb_task.cancelled():
                        _ = hb_task.exception()
                    if not lease_lost_flag:
                        lease_lost_flag = True
                        lease_lost_reason = "heartbeat_exited"
                        self.lease_loss_cancellations += 1
                    handler_task.cancel()
            await handler_task
        except asyncio.CancelledError:
            if lease_lost_flag:
                log_event(
                    self.logger,
                    logging.WARNING,
                    "spike.job.lease_lost_cancelled",
                    stage="runner",
                    worker_id=self.worker_id,
                    job_type=ctx.job_type,
                    outcome=lease_lost_reason,
                )
                return "lease_lost"
            raise
        except PermanentJobError as exc:
            applied = await self.move_to_dead_letter(
                job_id=ctx.job_id,
                lease_token=ctx.lease_token,
                error_code=exc.error_code,
                safe_summary=exc.safe_summary,
            )
            return "dead_letter" if applied else "lease_lost"
        except RetryableJobError as exc:
            if ctx.attempt_count >= ctx.max_attempts:
                applied = await self.move_to_dead_letter(
                    job_id=ctx.job_id,
                    lease_token=ctx.lease_token,
                    error_code=exc.error_code,
                    safe_summary=exc.safe_summary,
                )
                return "dead_letter" if applied else "lease_lost"
            applied = await self.schedule_retry(
                job_id=ctx.job_id,
                lease_token=ctx.lease_token,
                attempt_count=ctx.attempt_count,
                error_code=exc.error_code,
                safe_summary=exc.safe_summary,
            )
            return "retry" if applied else "lease_lost"
        finally:
            if hb_task is not None and not hb_task.done():
                hb_task.cancel()
            if not handler_task.done():
                handler_task.cancel()
            if hb_task is not None:
                if not hb_task.done():
                    with contextlib.suppress(asyncio.CancelledError):
                        await hb_task
                elif not hb_task.cancelled():
                    # Always observe any completed heartbeat exception so none escape silently.
                    _ = hb_task.exception()
            if not handler_task.done():
                with contextlib.suppress(asyncio.CancelledError):
                    await handler_task
            elif not handler_task.cancelled():
                _ = handler_task.exception()

        applied = await self.ack_succeeded(job_id=ctx.job_id, lease_token=ctx.lease_token)
        return "succeeded" if applied else "lease_lost"

    async def run_batch(
        self,
        *,
        max_slots: int = 10,
        stop_event: asyncio.Event | None = None,
    ) -> list[str]:
        """Claim and execute up to max_slots one-by-one, exiting cleanly on stop_event."""
        outcomes: list[str] = []
        for _ in range(max_slots):
            if stop_event is not None and stop_event.is_set():
                break
            claimed = await self.claim_one()
            if claimed is None:
                break
            outcomes.append(await self.execute_claimed(claimed))
        return outcomes


async def spike_list_dead_letter_jobs(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    principal: Principal,
    authorizer: Authorizer,
    limit: int = 50,
) -> list[dict[str, Any]]:
    await require_authorized(
        authorizer,
        AuthorizationRequest(
            principal=principal,
            action="worker.job.inspect",
            resource_type="job",
        ),
    )
    async with SqlAlchemyUnitOfWork(
        session_factory, actor_context=DbActorContext.system("spike_dlq_cli")
    ) as uow:
        rows = (
            await uow.session.execute(
                text(
                    "SELECT id, job_type, attempt_count, max_attempts, "
                    "       last_error_code, last_error_summary, dead_lettered_at "
                    "FROM public.spike_job01_job_records "
                    "WHERE status = 'DEAD_LETTER' "
                    "ORDER BY dead_lettered_at ASC LIMIT :lim"
                ),
                {"lim": limit},
            )
        ).all()
        await uow.commit()
    return [
        {
            "job_id": str(r[0]),
            "job_type": str(r[1]),
            "attempt_count": int(r[2]),
            "max_attempts": int(r[3]),
            "last_error_code": r[4],
            "last_error_summary": r[5],
            "dead_lettered_at": r[6].isoformat() if r[6] else None,
        }
        for r in rows
    ]


async def spike_replay_dead_letter_job(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    job_id: UUID,
    principal: Principal,
    authorizer: Authorizer,
    audit_writer: AuditWriter,
    clock: Clock,
    reason: str,
) -> None:
    await require_authorized(
        authorizer,
        AuthorizationRequest(
            principal=principal,
            action="worker.job.replay",
            resource_type="job",
            resource_id=str(job_id),
        ),
    )
    now = clock.now()
    async with SqlAlchemyUnitOfWork(
        session_factory, actor_context=DbActorContext.system("spike_dlq_cli")
    ) as uow:
        row = (
            await uow.session.execute(
                text(
                    "SELECT status, job_type, attempt_count "
                    "FROM public.spike_job01_job_records WHERE id = :id FOR UPDATE"
                ),
                {"id": job_id},
            )
        ).one_or_none()
        if row is None or row[0] != "DEAD_LETTER":
            raise AppError(code=ErrorCode.VERSION_CONFLICT, detail="Job is not in DEAD_LETTER.")
        await uow.session.execute(
            text(
                "UPDATE public.spike_job01_job_records "
                "SET status = 'PENDING', attempt_count = 0, available_at = :now, "
                "    dead_lettered_at = NULL, last_error_code = NULL, "
                "    last_error_summary = NULL, updated_at = :now "
                "WHERE id = :id"
            ),
            {"now": now, "id": job_id},
        )
        await audit_writer.record(
            uow.session,
            build_audit_event_for_principal(
                principal,
                action="worker.job.dead_letter_replayed",
                target_type="job",
                target_id=str(job_id),
                before_version=int(row[2]),
                after_version=0,
                metadata={
                    "reason": reason,
                    "job_id": str(job_id),
                    "job_type": str(row[1]),
                    "previous_status": "DEAD_LETTER",
                    "new_status": "PENDING",
                },
            ),
        )
        await uow.commit()


async def spike_discard_dead_letter_job(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    job_id: UUID,
    principal: Principal,
    authorizer: Authorizer,
    audit_writer: AuditWriter,
    clock: Clock,
    reason: str,
) -> None:
    await require_authorized(
        authorizer,
        AuthorizationRequest(
            principal=principal,
            action="worker.job.discard",
            resource_type="job",
            resource_id=str(job_id),
        ),
    )
    now = clock.now()
    async with SqlAlchemyUnitOfWork(
        session_factory, actor_context=DbActorContext.system("spike_dlq_cli")
    ) as uow:
        row = (
            await uow.session.execute(
                text(
                    "SELECT status, job_type, attempt_count "
                    "FROM public.spike_job01_job_records WHERE id = :id FOR UPDATE"
                ),
                {"id": job_id},
            )
        ).one_or_none()
        if row is None or row[0] != "DEAD_LETTER":
            raise AppError(code=ErrorCode.VERSION_CONFLICT, detail="Job is not in DEAD_LETTER.")
        await uow.session.execute(
            text(
                "UPDATE public.spike_job01_job_records "
                "SET status = 'DISCARDED', dead_lettered_at = NULL, "
                "    discarded_at = :now, updated_at = :now "
                "WHERE id = :id"
            ),
            {"now": now, "id": job_id},
        )
        await audit_writer.record(
            uow.session,
            build_audit_event_for_principal(
                principal,
                action="worker.job.dead_letter_discarded",
                target_type="job",
                target_id=str(job_id),
                before_version=int(row[2]),
                after_version=int(row[2]),
                metadata={
                    "reason": reason,
                    "job_id": str(job_id),
                    "job_type": str(row[1]),
                    "previous_status": "DEAD_LETTER",
                    "new_status": "DISCARDED",
                },
            ),
        )
        await uow.commit()


async def run_leader_safe_lifecycle_sweep(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    clock: Clock,
    schedule_key: str = "trip.lifecycle.catchup_sweep",
    actor_component: str = "trip_lifecycle_worker",
) -> list[dict[str, Any]]:
    """Claim periodic schedule via SKIP LOCKED and execute due trip transitions idempotently."""
    now = clock.now()
    lease_token = uuid4()
    lease_exp = now + timedelta(seconds=30)

    # Step 1: Acquire leader-safe schedule lease via FOR UPDATE SKIP LOCKED.
    async with SqlAlchemyUnitOfWork(
        session_factory, actor_context=DbActorContext.system(actor_component)
    ) as uow:
        sched = (
            await uow.session.execute(
                text(
                    "SELECT interval_seconds FROM public.spike_job01_schedules "
                    "WHERE schedule_key = :key AND enabled = true "
                    "  AND next_run_at <= :now "
                    "  AND (lease_expires_at IS NULL OR lease_expires_at <= :now) "
                    "FOR UPDATE SKIP LOCKED"
                ),
                {"key": schedule_key, "now": now},
            )
        ).one_or_none()
        if sched is None:
            await uow.commit()
            return []
        interval_sec = int(sched[0])
        await uow.session.execute(
            text(
                "UPDATE public.spike_job01_schedules "
                "SET lease_token = :tok, lease_expires_at = :exp "
                "WHERE schedule_key = :key"
            ),
            {"tok": lease_token, "exp": lease_exp, "key": schedule_key},
        )
        await uow.commit()

    # Step 2: Discover due trips via SECURITY DEFINER function and transition each atomically.
    transitions: list[dict[str, Any]] = []
    actor_id = f"sys:{actor_component}"
    async with SqlAlchemyUnitOfWork(
        session_factory, actor_context=DbActorContext.system(actor_component)
    ) as uow:
        due_rows = (
            await uow.session.execute(
                text("SELECT * FROM public.spike_job01_discover_due_trip_transitions(:now, :lim)"),
                {"now": now, "lim": 200},
            )
        ).all()
        await uow.commit()

    for raw_due in due_rows:
        trip_id, _owner_id, _scope_id, status, start_at, end_at, version = cast(
            tuple[Any, ...], raw_due
        )
        # Handle multi-day outages directly: if end_at <= now, transition directly to COMPLETED.
        target_status: str | None = None
        if status == "PLANNING":
            if end_at is not None and end_at <= now:
                target_status = "COMPLETED"
            elif start_at is not None and start_at <= now:
                target_status = "ACTIVE"
        elif status == "ACTIVE" and end_at is not None and end_at <= now:
            target_status = "COMPLETED"
        if target_status is None:
            continue

        origin_op = f"sys:trip.lifecycle:{trip_id}:{target_status}:v{int(version) + 1}"
        async with SqlAlchemyUnitOfWork(
            session_factory, actor_context=DbActorContext.system(actor_component)
        ) as uow:
            res = (
                await uow.session.execute(
                    text(
                        "SELECT * FROM public.spike_job01_apply_trip_lifecycle_transition("
                        "  :tid, :ver, :target, :op, :now, :actor"
                        ")"
                    ),
                    {
                        "tid": trip_id,
                        "ver": int(version),
                        "target": target_status,
                        "op": origin_op,
                        "now": now,
                        "actor": actor_id,
                    },
                )
            ).one()
            await uow.commit()
            if res[0] is True:
                transitions.append(
                    {
                        "trip_id": str(trip_id),
                        "previous_status": str(res[1]),
                        "new_status": str(res[2]),
                        "new_version": int(res[3]),
                        "change_seq": int(res[4]),
                    }
                )

    # Step 3: Advance next_run_at and release schedule lease (fenced by lease_token).
    async with SqlAlchemyUnitOfWork(
        session_factory, actor_context=DbActorContext.system(actor_component)
    ) as uow:
        await uow.session.execute(
            text(
                "UPDATE public.spike_job01_schedules "
                "SET last_run_at = :now, next_run_at = :next_run, "
                "    lease_token = NULL, lease_expires_at = NULL "
                "WHERE schedule_key = :key AND lease_token = :tok"
            ),
            {
                "now": now,
                "next_run": now + timedelta(seconds=interval_sec),
                "key": schedule_key,
                "tok": lease_token,
            },
        )
        await uow.commit()
    return transitions


class SpikeStandingWorkerMetrics:
    """Standing worker gauges validating EXP-JOB-08 observability and cardinality bounds."""

    def __init__(self) -> None:
        self._registry = CollectorRegistry(auto_describe=True)
        self.job_pending = Gauge(
            "job_pending",
            "Count of due PENDING jobs (excluding future-scheduled jobs).",
            labelnames=("job_type",),
            registry=self._registry,
        )
        self.job_oldest_due_age_seconds = Gauge(
            "job_oldest_due_age_seconds",
            "Age in seconds of oldest due PENDING job.",
            labelnames=("job_type",),
            registry=self._registry,
        )
        self.job_scheduled_future = Gauge(
            "job_scheduled_future",
            "Count of future-scheduled PENDING jobs (available_at > now).",
            labelnames=("job_type",),
            registry=self._registry,
        )
        self.job_dead_letter_count = Gauge(
            "job_dead_letter_count",
            "Current standing count of unresolved DEAD_LETTER jobs.",
            labelnames=("job_type",),
            registry=self._registry,
        )
        self.job_leased_active = Gauge(
            "job_leased_active",
            "Current standing count of LEASED jobs.",
            labelnames=("job_type",),
            registry=self._registry,
        )
        self.trip_lifecycle_overdue_count = Gauge(
            "trip_lifecycle_overdue_count",
            "Current count of trips past start/end boundary awaiting auto-transition.",
            registry=self._registry,
        )
        self.trip_lifecycle_transition_lag_seconds = Gauge(
            "trip_lifecycle_transition_lag_seconds",
            "Oldest overdue trip lifecycle boundary lag in seconds.",
            registry=self._registry,
        )
        self._seen_types: set[str] = set()

    async def collect(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        clock: Clock,
    ) -> None:
        now = clock.now()
        async with SqlAlchemyUnitOfWork(
            session_factory, actor_context=DbActorContext.system("spike_metrics")
        ) as uow:
            due_rows = (
                await uow.session.execute(
                    text(
                        "SELECT job_type, COUNT(*), MIN(available_at) "
                        "FROM public.spike_job01_job_records "
                        "WHERE status = 'PENDING' AND available_at <= :now "
                        "GROUP BY job_type"
                    ),
                    {"now": now},
                )
            ).all()
            fut_rows = (
                await uow.session.execute(
                    text(
                        "SELECT job_type, COUNT(*) "
                        "FROM public.spike_job01_job_records "
                        "WHERE status = 'PENDING' AND available_at > :now "
                        "GROUP BY job_type"
                    ),
                    {"now": now},
                )
            ).all()
            dlq_rows = (
                await uow.session.execute(
                    text(
                        "SELECT job_type, COUNT(*) "
                        "FROM public.spike_job01_job_records "
                        "WHERE status = 'DEAD_LETTER' GROUP BY job_type"
                    )
                )
            ).all()
            leased_rows = (
                await uow.session.execute(
                    text(
                        "SELECT job_type, COUNT(*) "
                        "FROM public.spike_job01_job_records "
                        "WHERE status = 'LEASED' GROUP BY job_type"
                    )
                )
            ).all()
            overdue = (
                await uow.session.execute(
                    text(
                        "SELECT * FROM public.spike_job01_discover_due_trip_transitions(:now, 500)"
                    ),
                    {"now": now},
                )
            ).all()
            await uow.commit()

        due_map = {str(r[0]): (int(r[1]), r[2]) for r in due_rows}
        fut_map = {str(r[0]): int(r[1]) for r in fut_rows}
        dlq_map = {str(r[0]): int(r[1]) for r in dlq_rows}
        leased_map = {str(r[0]): int(r[1]) for r in leased_rows}
        self._seen_types.update(due_map)
        self._seen_types.update(fut_map)
        self._seen_types.update(dlq_map)
        self._seen_types.update(leased_map)

        for jt in self._seen_types:
            due_cnt, oldest_due = due_map.get(jt, (0, None))
            age = max(0.0, (now - oldest_due).total_seconds()) if oldest_due else 0.0
            self.job_pending.labels(job_type=jt).set(due_cnt)
            self.job_oldest_due_age_seconds.labels(job_type=jt).set(age)
            self.job_scheduled_future.labels(job_type=jt).set(fut_map.get(jt, 0))
            self.job_dead_letter_count.labels(job_type=jt).set(dlq_map.get(jt, 0))
            self.job_leased_active.labels(job_type=jt).set(leased_map.get(jt, 0))

        self.trip_lifecycle_overdue_count.set(len(overdue))
        if overdue:
            max_lag = 0.0
            for raw_over in overdue:
                _tid, _own, _sc, st, start_at, end_at, _ver = cast(tuple[Any, ...], raw_over)
                boundary = start_at if st == "PLANNING" else end_at
                if boundary is not None:
                    max_lag = max(max_lag, max(0.0, (now - boundary).total_seconds()))
            self.trip_lifecycle_transition_lag_seconds.set(max_lag)
        else:
            self.trip_lifecycle_transition_lag_seconds.set(0.0)

    def render_prometheus(self) -> tuple[bytes, str]:
        return generate_latest(self._registry), CONTENT_TYPE_LATEST

    def sample_count(self) -> int:
        return sum(len(m.samples) for m in self._registry.collect())


class SpikeLoopbackMetricsServer:
    """Minimal private loopback HTTP server exposing GET /metrics and GET /health/live."""

    def __init__(self, metrics: SpikeStandingWorkerMetrics, *, host: str = "127.0.0.1") -> None:
        self._metrics = metrics
        self._host = host
        self._server: asyncio.Server | None = None
        self.bound_port: int | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, host=self._host, port=0)
        if self._server.sockets:
            self.bound_port = int(self._server.sockets[0].getsockname()[1])

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=2.0)
            req_line = raw.decode("ascii", errors="replace").split("\r\n", 1)[0]
            parts = req_line.split(" ")
            method = parts[0] if parts else ""
            path = parts[1] if len(parts) > 1 else ""
            if method == "GET" and path == "/metrics":
                body, ctype = self._metrics.render_prometheus()
                hdr = (
                    f"HTTP/1.1 200 OK\r\nContent-Type: {ctype}\r\n"
                    f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
                ).encode("ascii")
                writer.write(hdr + body)
            elif method == "GET" and path == "/health/live":
                body = json.dumps({"status": "ok", "ts": int(time.time())}).encode("utf-8")
                hdr = (
                    f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
                ).encode("ascii")
                writer.write(hdr + body)
            else:
                writer.write(
                    b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                )
            await writer.drain()
        except OSError, TimeoutError:
            logging.getLogger("travel_partner.spike.metrics").debug("Loopback scrape closed early.")
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()


async def dispose_engine_quietly(engine: AsyncEngine) -> None:
    await engine.dispose()
