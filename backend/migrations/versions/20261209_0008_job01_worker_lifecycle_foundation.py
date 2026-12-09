"""Add R1.2-B0 worker lifecycle foundation: queue states, schedules, and Candidate 1 SQL.

Revision ID: 20261209_0008
Revises: 20261209_0007
Create Date: 2026-12-09 16:40:00+07:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261209_0008"
down_revision: str | Sequence[str] | None = "20261209_0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_WORKER_FUNCTION_SIGNATURES: tuple[str, ...] = (
    "worker_discover_due_trip_transitions(timestamptz, integer)",
    "worker_apply_trip_lifecycle_transition(uuid, integer, text, text, timestamptz, text)",
    "worker_compact_sync_changes(timestamptz)",
    "worker_list_plans_for_tzdb_audit(text, integer)",
    "worker_purge_expired_operational_records(timestamptz, integer, integer)",
)


def upgrade() -> None:
    # 0. Verify dedicated worker role was provisioned by administrator bootstrap (01-roles.sql).
    # tp_migrator remains NOCREATEROLE and never creates PostgreSQL roles inside migrations.
    op.execute(
        sa.text(
            """
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'tp_worker') THEN
                    RAISE EXCEPTION
                        'Required role tp_worker does not exist; run role bootstrap (01-roles.sql) '
                        'before applying Migration 20261209_0008.'
                        USING ERRCODE = '42704';
                END IF;
            END
            $$;
            """
        )
    )

    # 1. Expand outbox_messages with CANCELLED state and aggregate lookup index.
    op.add_column(
        "outbox_messages",
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.drop_constraint(
        op.f("ck_outbox_messages_status_valid"),
        "outbox_messages",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_outbox_messages_state_invariants"),
        "outbox_messages",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_outbox_messages_status_valid"),
        "outbox_messages",
        "status IN ('PENDING', 'DISPATCHED', 'CANCELLED')",
    )
    op.create_check_constraint(
        op.f("ck_outbox_messages_state_invariants"),
        "outbox_messages",
        "(status = 'PENDING' AND dispatched_at IS NULL AND cancelled_at IS NULL) OR "
        "(status = 'DISPATCHED' AND dispatched_at IS NOT NULL AND cancelled_at IS NULL) OR "
        "(status = 'CANCELLED' AND dispatched_at IS NULL AND cancelled_at IS NOT NULL)",
    )
    op.create_index(
        "ix_outbox_messages_aggregate",
        "outbox_messages",
        ["aggregate_type", "aggregate_id"],
        unique=False,
    )

    # 2. Expand job_records with CANCELLED and DISCARDED states, cancelled_at, and resolved_at.
    op.add_column(
        "job_records",
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "job_records",
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.drop_constraint(
        op.f("ck_job_records_status_valid"),
        "job_records",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_job_records_state_invariants"),
        "job_records",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_job_records_status_valid"),
        "job_records",
        "status IN ('PENDING', 'LEASED', 'SUCCEEDED', 'DEAD_LETTER', 'CANCELLED', 'DISCARDED')",
    )
    op.create_check_constraint(
        op.f("ck_job_records_state_invariants"),
        "job_records",
        "(status = 'LEASED' AND lease_token IS NOT NULL AND leased_by IS NOT NULL "
        "AND leased_at IS NOT NULL AND lease_expires_at IS NOT NULL "
        "AND completed_at IS NULL AND dead_lettered_at IS NULL "
        "AND cancelled_at IS NULL AND resolved_at IS NULL) OR "
        "(status = 'PENDING' AND lease_token IS NULL AND leased_by IS NULL "
        "AND leased_at IS NULL AND lease_expires_at IS NULL "
        "AND completed_at IS NULL AND dead_lettered_at IS NULL "
        "AND cancelled_at IS NULL AND resolved_at IS NULL) OR "
        "(status = 'SUCCEEDED' AND lease_token IS NULL AND leased_by IS NULL "
        "AND leased_at IS NULL AND lease_expires_at IS NULL "
        "AND completed_at IS NOT NULL AND dead_lettered_at IS NULL "
        "AND cancelled_at IS NULL AND resolved_at IS NULL) OR "
        "(status = 'DEAD_LETTER' AND lease_token IS NULL AND leased_by IS NULL "
        "AND leased_at IS NULL AND lease_expires_at IS NULL "
        "AND completed_at IS NULL AND dead_lettered_at IS NOT NULL "
        "AND cancelled_at IS NULL AND resolved_at IS NULL) OR "
        "(status = 'CANCELLED' AND lease_token IS NULL AND leased_by IS NULL "
        "AND leased_at IS NULL AND lease_expires_at IS NULL "
        "AND completed_at IS NULL AND dead_lettered_at IS NULL "
        "AND cancelled_at IS NOT NULL AND resolved_at IS NULL) OR "
        "(status = 'DISCARDED' AND lease_token IS NULL AND leased_by IS NULL "
        "AND leased_at IS NULL AND lease_expires_at IS NULL "
        "AND completed_at IS NULL AND dead_lettered_at IS NOT NULL "
        "AND cancelled_at IS NULL AND resolved_at IS NOT NULL)",
    )
    op.create_index(
        "ix_job_records_source_outbox",
        "job_records",
        ["source_outbox_id"],
        unique=False,
        postgresql_where=sa.text("source_outbox_id IS NOT NULL"),
    )

    # 3. Create worker-only job_schedules table and seed disabled R1.2 definitions (enabled in B3).
    op.create_table(
        "job_schedules",
        sa.Column("schedule_key", sa.String(length=128), nullable=False),
        sa.Column("job_type", sa.String(length=128), nullable=False),
        sa.Column("interval_seconds", sa.Integer(), nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "enabled",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "payload_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "max_attempts",
            sa.Integer(),
            server_default=sa.text("5"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "btrim(schedule_key) <> ''",
            name=op.f("ck_job_schedules_schedule_key_non_blank"),
        ),
        sa.CheckConstraint(
            "btrim(job_type) <> ''",
            name=op.f("ck_job_schedules_job_type_non_blank"),
        ),
        sa.CheckConstraint(
            "interval_seconds >= 1",
            name=op.f("ck_job_schedules_interval_positive"),
        ),
        sa.CheckConstraint(
            "max_attempts >= 1",
            name=op.f("ck_job_schedules_max_attempts_positive"),
        ),
        sa.CheckConstraint(
            "(lease_token IS NULL AND lease_expires_at IS NULL) OR "
            "(lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)",
            name=op.f("ck_job_schedules_lease_pair"),
        ),
        sa.PrimaryKeyConstraint("schedule_key", name=op.f("pk_job_schedules")),
    )
    op.create_index(
        "ix_job_schedules_enabled_next_run",
        "job_schedules",
        ["next_run_at"],
        unique=False,
        postgresql_where=sa.text("enabled = true"),
    )

    op.execute(
        sa.text(
            """
            INSERT INTO public.job_schedules
                (schedule_key, job_type, interval_seconds, next_run_at, enabled)
            VALUES
                ('trip.lifecycle.catchup_sweep', 'trip.lifecycle.catchup_sweep', 60, NOW(), false),
                ('sync.changes.compact', 'sync.changes.compact', 86400, NOW(), false),
                ('temporal.tzdb_upgrade_audit', 'temporal.tzdb_upgrade_audit', 86400, NOW(), false),
                (
                    'retention.purge_expired_operational_records',
                    'retention.purge_expired_operational_records',
                    86400,
                    NOW(),
                    false
                )
            ON CONFLICT (schedule_key) DO NOTHING;
            """
        )
    )

    # 4. Add trip lifecycle foundation columns and partial due-lifecycle index.
    op.add_column(
        "trips",
        sa.Column("previous_status", sa.String(length=24), nullable=True),
    )
    op.add_column(
        "trips",
        sa.Column(
            "alert_settings_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.create_check_constraint(
        op.f("ck_trips_previous_status_valid"),
        "trips",
        "previous_status IS NULL OR previous_status IN ('COMPLETED', 'CANCELLED')",
    )
    op.create_index(
        "ix_trips_lifecycle_due",
        "trips",
        ["status", "start_at_utc", "end_at_utc"],
        unique=False,
        postgresql_where=sa.text("deleted_at IS NULL AND status IN ('PLANNING', 'ACTIVE')"),
    )

    # 5. Install exactly five tp_migrator-owned SECURITY DEFINER functions (ADR-007 Candidate 1).
    op.execute(
        sa.text(
            """
            CREATE FUNCTION public.worker_discover_due_trip_transitions(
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
                version integer,
                total_overdue_count bigint,
                oldest_due_lag_seconds double precision
            )
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = pg_catalog, public
            AS $$
            BEGIN
                IF COALESCE(pg_catalog.current_setting('app.actor_type', true), '') <> 'system'
                   OR COALESCE(pg_catalog.current_setting('app.actor_id', true), '')
                      NOT LIKE 'sys:%'
                   OR pg_catalog.length(
                          pg_catalog.btrim(
                              COALESCE(pg_catalog.current_setting('app.actor_id', true), '')
                          )
                      ) <= 4
                   OR COALESCE(pg_catalog.current_setting('app.account_id', true), '') <> ''
                   OR COALESCE(
                          pg_catalog.current_setting('app.external_identity_hash', true), ''
                      ) <> '' THEN
                    RAISE EXCEPTION 'System actor context required with empty account scope'
                        USING ERRCODE = '42501';
                END IF;

                IF p_now IS NULL OR p_limit IS NULL OR p_limit < 0 OR p_limit > 500 THEN
                    RAISE EXCEPTION 'Invalid discovery parameters (0 <= p_limit <= 500)'
                        USING ERRCODE = '22023';
                END IF;

                RETURN QUERY
                WITH eligible AS (
                    SELECT
                        t.id,
                        t.owner_account_id,
                        t.scope_id,
                        t.status,
                        t.start_at_utc,
                        t.end_at_utc,
                        t.version,
                        CASE
                            WHEN t.status = 'PLANNING' THEN t.start_at_utc
                            ELSE t.end_at_utc
                        END AS due_at
                    FROM public.trips t
                    JOIN public.trip_memberships m
                      ON m.trip_id = t.id
                     AND m.scope_id = t.scope_id
                     AND m.account_id = t.owner_account_id
                     AND m.status = 'ACTIVE'
                    WHERE t.deleted_at IS NULL
                      AND t.status IN ('PLANNING', 'ACTIVE')
                      AND (
                          (t.status = 'PLANNING' AND t.start_at_utc IS NOT NULL
                              AND t.start_at_utc <= p_now)
                          OR
                          (t.status = 'ACTIVE' AND t.end_at_utc IS NOT NULL
                              AND t.end_at_utc <= p_now)
                      )
                ),
                summary AS (
                    SELECT
                        COUNT(*)::bigint AS total_overdue_count,
                        COALESCE(
                            GREATEST(
                                0.0::double precision,
                                pg_catalog.extract(
                                    'epoch', p_now - MIN(due_at)
                                )::double precision
                            ),
                            0.0::double precision
                        ) AS oldest_due_lag_seconds
                    FROM eligible
                ),
                limited AS (
                    SELECT
                        e.id,
                        e.owner_account_id,
                        e.scope_id,
                        e.status,
                        e.start_at_utc,
                        e.end_at_utc,
                        e.version
                    FROM eligible e
                    ORDER BY e.due_at ASC, e.id ASC
                    LIMIT p_limit
                )
                SELECT
                    l.id,
                    l.owner_account_id,
                    l.scope_id,
                    l.status,
                    l.start_at_utc,
                    l.end_at_utc,
                    l.version,
                    s.total_overdue_count,
                    s.oldest_due_lag_seconds
                FROM summary s
                LEFT JOIN limited l ON true;
            END;
            $$;
            """
        )
    )

    op.execute(
        sa.text(
            """
            CREATE FUNCTION public.worker_apply_trip_lifecycle_transition(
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
                v_start_iso text;
                v_end_iso text;
                v_created_iso text;
                v_updated_iso text;
            BEGIN
                IF COALESCE(pg_catalog.current_setting('app.actor_type', true), '') <> 'system'
                   OR COALESCE(pg_catalog.current_setting('app.actor_id', true), '')
                      NOT LIKE 'sys:%'
                   OR pg_catalog.length(
                          pg_catalog.btrim(
                              COALESCE(pg_catalog.current_setting('app.actor_id', true), '')
                          )
                      ) <= 4
                   OR COALESCE(pg_catalog.current_setting('app.account_id', true), '') <> ''
                   OR COALESCE(
                          pg_catalog.current_setting('app.external_identity_hash', true), ''
                      ) <> '' THEN
                    RAISE EXCEPTION 'System actor context required with empty account scope'
                        USING ERRCODE = '42501';
                END IF;

                IF p_actor_id IS NULL
                   OR p_actor_id <> pg_catalog.btrim(p_actor_id)
                   OR pg_catalog.length(p_actor_id) > 128
                   OR p_actor_id NOT LIKE 'sys:%'
                   OR pg_catalog.current_setting('app.actor_id', true) <> p_actor_id THEN
                    RAISE EXCEPTION 'System actor context mismatch'
                        USING ERRCODE = '42501';
                END IF;

                IF p_trip_id IS NULL
                   OR p_expected_version IS NULL
                   OR p_expected_version < 1
                   OR p_now IS NULL THEN
                    RAISE EXCEPTION 'Invalid lifecycle transition parameters'
                        USING ERRCODE = '22023';
                END IF;

                IF p_new_status IS NULL OR p_new_status NOT IN ('ACTIVE', 'COMPLETED') THEN
                    RAISE EXCEPTION 'Unsupported worker target status'
                        USING ERRCODE = '22023';
                END IF;

                IF p_origin_op_id IS NULL
                   OR p_origin_op_id <> pg_catalog.btrim(p_origin_op_id)
                   OR pg_catalog.length(p_origin_op_id) > 128
                   OR p_origin_op_id NOT LIKE 'sys:%' THEN
                    RAISE EXCEPTION 'Invalid system origin_operation_id'
                        USING ERRCODE = '22023';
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

                IF NOT FOUND THEN
                    RETURN QUERY SELECT false, NULL::varchar, NULL::varchar,
                                        NULL::integer, NULL::bigint;
                    RETURN;
                END IF;

                IF v_trip.version <> p_expected_version THEN
                    RETURN QUERY SELECT false, v_trip.status, v_trip.status,
                                        v_trip.version, NULL::bigint;
                    RETURN;
                END IF;

                IF EXISTS (
                    SELECT 1
                    FROM public.sync_changes sc
                    WHERE sc.scope_id = v_trip.scope_id
                      AND sc.origin_operation_id = p_origin_op_id
                ) THEN
                    RETURN QUERY SELECT false, v_trip.status, v_trip.status,
                                        v_trip.version, NULL::bigint;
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

                v_start_iso := CASE
                    WHEN v_trip.start_at_utc IS NULL THEN NULL
                    WHEN pg_catalog.to_char(
                        v_trip.start_at_utc AT TIME ZONE 'UTC', 'US'
                    ) = '000000' THEN pg_catalog.to_char(
                        v_trip.start_at_utc AT TIME ZONE 'UTC',
                        'YYYY-MM-DD"T"HH24:MI:SS"Z"'
                    )
                    ELSE pg_catalog.to_char(
                        v_trip.start_at_utc AT TIME ZONE 'UTC',
                        'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'
                    )
                END;

                v_end_iso := CASE
                    WHEN v_trip.end_at_utc IS NULL THEN NULL
                    WHEN pg_catalog.to_char(
                        v_trip.end_at_utc AT TIME ZONE 'UTC', 'US'
                    ) = '000000' THEN pg_catalog.to_char(
                        v_trip.end_at_utc AT TIME ZONE 'UTC',
                        'YYYY-MM-DD"T"HH24:MI:SS"Z"'
                    )
                    ELSE pg_catalog.to_char(
                        v_trip.end_at_utc AT TIME ZONE 'UTC',
                        'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'
                    )
                END;

                v_created_iso := CASE
                    WHEN pg_catalog.to_char(
                        v_trip.created_at AT TIME ZONE 'UTC', 'US'
                    ) = '000000' THEN pg_catalog.to_char(
                        v_trip.created_at AT TIME ZONE 'UTC',
                        'YYYY-MM-DD"T"HH24:MI:SS"Z"'
                    )
                    ELSE pg_catalog.to_char(
                        v_trip.created_at AT TIME ZONE 'UTC',
                        'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'
                    )
                END;

                v_updated_iso := CASE
                    WHEN pg_catalog.to_char(
                        p_now AT TIME ZONE 'UTC', 'US'
                    ) = '000000' THEN pg_catalog.to_char(
                        p_now AT TIME ZONE 'UTC',
                        'YYYY-MM-DD"T"HH24:MI:SS"Z"'
                    )
                    ELSE pg_catalog.to_char(
                        p_now AT TIME ZONE 'UTC',
                        'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'
                    )
                END;

                -- Emit exact Trip.to_sync_dto() v1/v2 shape (18 keys, zero owner_account_id).
                v_payload := pg_catalog.jsonb_build_object(
                    'id', v_trip.id::text,
                    'scope_id', v_trip.scope_id,
                    'mode', v_trip.mode,
                    'status', p_new_status,
                    'title', v_trip.title,
                    'destination_summary', v_trip.destination_summary,
                    'notes', v_trip.notes,
                    'base_currency', pg_catalog.btrim(v_trip.base_currency),
                    'currency_registry_version', v_trip.currency_registry_version,
                    'expected_travelers', v_trip.expected_travelers,
                    'start_timezone', v_trip.start_timezone,
                    'end_timezone', v_trip.end_timezone,
                    'start_at_utc', v_start_iso,
                    'end_at_utc', v_end_iso,
                    'version', v_next_version,
                    'deleted_at', NULL,
                    'created_at', v_created_iso,
                    'updated_at', v_updated_iso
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
                    pg_catalog.gen_random_uuid(), p_now, p_actor_id, 'system',
                    'trip.lifecycle.auto_transitioned',
                    'trip', v_trip.id::text, v_trip.version, v_next_version,
                    p_origin_op_id,
                    pg_catalog.jsonb_build_object(
                        'previous_status', v_trip.status,
                        'new_status', p_new_status,
                        'source', 'trip_lifecycle_worker'
                    )
                );

                RETURN QUERY SELECT true, v_trip.status, p_new_status::varchar,
                                    v_next_version, v_seq;
            END;
            $$;
            """
        )
    )

    op.execute(
        sa.text(
            """
            CREATE FUNCTION public.worker_compact_sync_changes(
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
                v_safe_xmin xid8 := pg_catalog.pg_snapshot_xmin(
                    pg_catalog.pg_current_snapshot()
                );
                v_min_retained_live_xid xid8;
                v_upper_xid xid8;
                v_target_xid xid8;
                v_target_seq bigint;
                v_deleted integer := 0;
            BEGIN
                IF COALESCE(pg_catalog.current_setting('app.actor_type', true), '') <> 'system'
                   OR COALESCE(pg_catalog.current_setting('app.actor_id', true), '')
                      NOT LIKE 'sys:%'
                   OR pg_catalog.length(
                          pg_catalog.btrim(
                              COALESCE(pg_catalog.current_setting('app.actor_id', true), '')
                          )
                      ) <= 4
                   OR COALESCE(pg_catalog.current_setting('app.account_id', true), '') <> ''
                   OR COALESCE(
                          pg_catalog.current_setting('app.external_identity_hash', true), ''
                      ) <> '' THEN
                    RAISE EXCEPTION 'System actor context required with empty account scope'
                        USING ERRCODE = '42501';
                END IF;

                IF p_retention_cutoff IS NULL THEN
                    RAISE EXCEPTION 'p_retention_cutoff must not be null'
                        USING ERRCODE = '22023';
                END IF;

                -- Serialize watermark advancement across concurrent compaction invocations.
                PERFORM 1 FROM public.sync_watermarks w WHERE w.id = 1 FOR UPDATE;

                -- Enforce both safe snapshot xmin and minimum live-retention xid to protect
                -- fresh history from clock-skewed or backdated out-of-order rows.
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
                    FROM public.sync_watermarks w
                    WHERE w.id = 1;
                    RETURN;
                END IF;

                UPDATE public.sync_watermarks
                SET min_retained_xid = v_target_xid,
                    min_retained_seq = v_target_seq,
                    updated_at = NOW()
                WHERE id = 1
                  AND (min_retained_xid, min_retained_seq) < (v_target_xid, v_target_seq);

                -- Preserve TOMBSTONE rows per ADR-004; prune only aged superseded UPSERT rows.
                DELETE FROM public.sync_changes
                WHERE change_type = 'UPSERT'
                  AND occurred_at < p_retention_cutoff
                  AND commit_xid < v_upper_xid
                  AND (commit_xid, change_seq) <= (v_target_xid, v_target_seq);
                GET DIAGNOSTICS v_deleted = ROW_COUNT;

                RETURN QUERY
                SELECT v_deleted, w.min_retained_xid::text, w.min_retained_seq
                FROM public.sync_watermarks w
                WHERE w.id = 1;
            END;
            $$;
            """
        )
    )

    op.execute(
        sa.text(
            """
            CREATE FUNCTION public.worker_list_plans_for_tzdb_audit(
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
                IF COALESCE(pg_catalog.current_setting('app.actor_type', true), '') <> 'system'
                   OR COALESCE(pg_catalog.current_setting('app.actor_id', true), '')
                      NOT LIKE 'sys:%'
                   OR pg_catalog.length(
                          pg_catalog.btrim(
                              COALESCE(pg_catalog.current_setting('app.actor_id', true), '')
                          )
                      ) <= 4
                   OR COALESCE(pg_catalog.current_setting('app.account_id', true), '') <> ''
                   OR COALESCE(
                          pg_catalog.current_setting('app.external_identity_hash', true), ''
                      ) <> '' THEN
                    RAISE EXCEPTION 'System actor context required with empty account scope'
                        USING ERRCODE = '42501';
                END IF;

                IF p_current_tzdb_version IS NULL
                   OR pg_catalog.btrim(p_current_tzdb_version) = ''
                   OR pg_catalog.length(p_current_tzdb_version) > 64
                   OR p_limit IS NULL
                   OR p_limit < 1
                   OR p_limit > 200 THEN
                    RAISE EXCEPTION 'Invalid tzdb audit parameters (1 <= p_limit <= 200)'
                        USING ERRCODE = '22023';
                END IF;

                RETURN QUERY
                SELECT
                    p.id,
                    p.trip_id,
                    p.scope_id,
                    p.plan_revision,
                    p.materialized_events_json
                FROM public.trip_plans p
                JOIN public.trips t ON t.id = p.trip_id
                JOIN public.trip_memberships m
                  ON m.trip_id = t.id
                 AND m.scope_id = t.scope_id
                 AND m.account_id = t.owner_account_id
                 AND m.status = 'ACTIVE'
                WHERE t.deleted_at IS NULL
                  AND pg_catalog.jsonb_typeof(p.materialized_events_json) = 'array'
                  AND pg_catalog.jsonb_array_length(p.materialized_events_json) > 0
                  AND EXISTS (
                      SELECT 1
                      FROM pg_catalog.jsonb_array_elements(p.materialized_events_json) elem
                      WHERE COALESCE(elem->>'tzdb_version', '') <> p_current_tzdb_version
                  )
                ORDER BY p.updated_at ASC, p.id ASC
                LIMIT p_limit;
            END;
            $$;
            """
        )
    )

    op.execute(
        sa.text(
            """
            CREATE FUNCTION public.worker_purge_expired_operational_records(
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
                v_cutoff timestamptz;
                v_idem integer := 0;
                v_outbox integer := 0;
                v_jobs integer := 0;
            BEGIN
                IF COALESCE(pg_catalog.current_setting('app.actor_type', true), '') <> 'system'
                   OR COALESCE(pg_catalog.current_setting('app.actor_id', true), '')
                      NOT LIKE 'sys:%'
                   OR pg_catalog.length(
                          pg_catalog.btrim(
                              COALESCE(pg_catalog.current_setting('app.actor_id', true), '')
                          )
                      ) <= 4
                   OR COALESCE(pg_catalog.current_setting('app.account_id', true), '') <> ''
                   OR COALESCE(
                          pg_catalog.current_setting('app.external_identity_hash', true), ''
                      ) <> '' THEN
                    RAISE EXCEPTION 'System actor context required with empty account scope'
                        USING ERRCODE = '42501';
                END IF;

                IF p_now IS NULL
                   OR p_queue_retention_days IS NULL
                   OR p_queue_retention_days < 1
                   OR p_queue_retention_days > 3650
                   OR p_batch_limit IS NULL
                   OR p_batch_limit < 1
                   OR p_batch_limit > 1000 THEN
                    RAISE EXCEPTION 'Invalid operational purge parameters'
                        USING ERRCODE = '22023';
                END IF;

                v_cutoff := p_now - pg_catalog.make_interval(days => p_queue_retention_days);

                -- Purge strictly expired completed idempotency records (preserving >= 180d window).
                WITH victims AS (
                    SELECT r.id
                    FROM public.idempotency_records r
                    WHERE r.status = 'COMPLETED'
                      AND r.expires_at < p_now
                    ORDER BY r.expires_at ASC, r.id ASC
                    LIMIT p_batch_limit
                )
                DELETE FROM public.idempotency_records r
                USING victims v
                WHERE r.id = v.id;
                GET DIAGNOSTICS v_idem = ROW_COUNT;

                -- Purge strictly aged terminal job rows; never touch PENDING/LEASED/DEAD_LETTER.
                WITH victims AS (
                    SELECT j.id
                    FROM public.job_records j
                    WHERE j.status IN ('SUCCEEDED', 'CANCELLED', 'DISCARDED')
                      AND j.updated_at < v_cutoff
                    ORDER BY j.updated_at ASC, j.id ASC
                    LIMIT p_batch_limit
                )
                DELETE FROM public.job_records j
                USING victims v
                WHERE j.id = v.id;
                GET DIAGNOSTICS v_jobs = ROW_COUNT;

                -- Respect job_records.source_outbox_id FK: delete aged terminal outbox rows only
                -- when no job_records row still references them (preserving active/DLQ provenance).
                WITH victims AS (
                    SELECT o.id
                    FROM public.outbox_messages o
                    WHERE o.status IN ('DISPATCHED', 'CANCELLED')
                      AND COALESCE(o.dispatched_at, o.cancelled_at) < v_cutoff
                      AND NOT EXISTS (
                          SELECT 1
                          FROM public.job_records j
                          WHERE j.source_outbox_id = o.id
                      )
                    ORDER BY o.created_at ASC, o.id ASC
                    LIMIT p_batch_limit
                )
                DELETE FROM public.outbox_messages o
                USING victims v
                WHERE o.id = v.id;
                GET DIAGNOSTICS v_outbox = ROW_COUNT;

                RETURN QUERY SELECT v_idem, v_outbox, v_jobs;
            END;
            $$;
            """
        )
    )

    # 6. Apply explicit allowlist-only privileges for tp_worker and lock down schedules/functions.
    op.execute(sa.text("REVOKE ALL ON TABLE public.job_schedules FROM PUBLIC;"))
    op.execute(
        sa.text(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'tp_app') THEN
                    REVOKE ALL ON TABLE public.job_schedules FROM tp_app;
                END IF;
            END
            $$;
            """
        )
    )
    op.execute(
        sa.text("GRANT SELECT, INSERT, UPDATE ON TABLE public.outbox_messages TO tp_worker;")
    )
    op.execute(sa.text("GRANT SELECT, INSERT, UPDATE ON TABLE public.job_records TO tp_worker;"))
    op.execute(sa.text("GRANT SELECT, INSERT, UPDATE ON TABLE public.job_schedules TO tp_worker;"))
    op.execute(sa.text("GRANT SELECT, INSERT ON TABLE public.audit_events TO tp_worker;"))
    op.execute(sa.text("GRANT SELECT ON TABLE public.alembic_version TO tp_worker;"))

    op.execute(
        sa.text(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'tp_app') THEN
                    REVOKE ALL ON FUNCTION
                        public.worker_discover_due_trip_transitions(timestamptz, integer)
                        FROM tp_app;
                    REVOKE ALL ON FUNCTION
                        public.worker_apply_trip_lifecycle_transition(
                            uuid, integer, text, text, timestamptz, text
                        )
                        FROM tp_app;
                    REVOKE ALL ON FUNCTION
                        public.worker_compact_sync_changes(timestamptz)
                        FROM tp_app;
                    REVOKE ALL ON FUNCTION
                        public.worker_list_plans_for_tzdb_audit(text, integer)
                        FROM tp_app;
                    REVOKE ALL ON FUNCTION
                        public.worker_purge_expired_operational_records(
                            timestamptz, integer, integer
                        )
                        FROM tp_app;
                END IF;
            END
            $$;
            """
        )
    )
    for fn_sig in _WORKER_FUNCTION_SIGNATURES:
        op.execute(sa.text(f"REVOKE ALL ON FUNCTION public.{fn_sig} FROM PUBLIC;"))
        op.execute(sa.text(f"GRANT EXECUTE ON FUNCTION public.{fn_sig} TO tp_worker;"))


def downgrade() -> None:
    # Fail-closed preflight: refuse downgrade atomically when B0-only state exists rather than
    # reactivating or silently deleting cancelled/discarded work or lifecycle metadata.
    op.execute(
        sa.text(
            """
            DO $$
            DECLARE
                v_outbox_cancelled bigint;
                v_jobs_unsupported bigint;
                v_trips_prev_status bigint;
                v_trips_alert_settings bigint;
                v_custom_schedules bigint;
            BEGIN
                SELECT COUNT(*) INTO v_outbox_cancelled
                FROM public.outbox_messages
                WHERE status = 'CANCELLED' OR cancelled_at IS NOT NULL;
                IF v_outbox_cancelled > 0 THEN
                    RAISE EXCEPTION
                        'Cannot downgrade 20261209_0008: % outbox_messages row(s) in CANCELLED.',
                        v_outbox_cancelled
                        USING ERRCODE = '22023';
                END IF;

                SELECT COUNT(*) INTO v_jobs_unsupported
                FROM public.job_records
                WHERE status IN ('CANCELLED', 'DISCARDED')
                   OR cancelled_at IS NOT NULL
                   OR resolved_at IS NOT NULL;
                IF v_jobs_unsupported > 0 THEN
                    RAISE EXCEPTION
                        'Cannot downgrade 20261209_0008: % job_records row(s) in B0-only state.',
                        v_jobs_unsupported
                        USING ERRCODE = '22023';
                END IF;

                SELECT COUNT(*) INTO v_trips_prev_status
                FROM public.trips
                WHERE previous_status IS NOT NULL;
                IF v_trips_prev_status > 0 THEN
                    RAISE EXCEPTION
                        'Cannot downgrade 20261209_0008: % trips row(s) set previous_status.',
                        v_trips_prev_status
                        USING ERRCODE = '22023';
                END IF;

                SELECT COUNT(*) INTO v_trips_alert_settings
                FROM public.trips
                WHERE alert_settings_json <> '{}'::jsonb;
                IF v_trips_alert_settings > 0 THEN
                    RAISE EXCEPTION
                        'Cannot downgrade 20261209_0008: % trips row(s) set alert_settings_json.',
                        v_trips_alert_settings
                        USING ERRCODE = '22023';
                END IF;

                SELECT COUNT(*) INTO v_custom_schedules
                FROM public.job_schedules
                WHERE enabled = true
                   OR last_run_at IS NOT NULL
                   OR lease_token IS NOT NULL
                   OR payload_json <> '{}'::jsonb
                   OR schedule_key NOT IN (
                       'trip.lifecycle.catchup_sweep',
                       'sync.changes.compact',
                       'temporal.tzdb_upgrade_audit',
                       'retention.purge_expired_operational_records'
                   );
                IF v_custom_schedules > 0 THEN
                    RAISE EXCEPTION
                        'Cannot downgrade 20261209_0008: % job_schedules row(s) have active state.',
                        v_custom_schedules
                        USING ERRCODE = '22023';
                END IF;
            END
            $$;
            """
        )
    )

    for fn_sig in reversed(_WORKER_FUNCTION_SIGNATURES):
        op.execute(sa.text(f"DROP FUNCTION IF EXISTS public.{fn_sig};"))

    op.execute(
        sa.text(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'tp_worker') THEN
                    REVOKE ALL ON TABLE public.outbox_messages FROM tp_worker;
                    REVOKE ALL ON TABLE public.job_records FROM tp_worker;
                    REVOKE ALL ON TABLE public.job_schedules FROM tp_worker;
                    REVOKE ALL ON TABLE public.audit_events FROM tp_worker;
                    REVOKE ALL ON TABLE public.alembic_version FROM tp_worker;
                END IF;
            END
            $$;
            """
        )
    )

    op.drop_index(
        "ix_job_schedules_enabled_next_run",
        table_name="job_schedules",
        postgresql_where=sa.text("enabled = true"),
    )
    op.drop_table("job_schedules")

    op.drop_index(
        "ix_trips_lifecycle_due",
        table_name="trips",
        postgresql_where=sa.text("deleted_at IS NULL AND status IN ('PLANNING', 'ACTIVE')"),
    )
    op.drop_constraint(op.f("ck_trips_previous_status_valid"), "trips", type_="check")
    op.drop_column("trips", "alert_settings_json")
    op.drop_column("trips", "previous_status")

    op.drop_index(
        "ix_job_records_source_outbox",
        table_name="job_records",
        postgresql_where=sa.text("source_outbox_id IS NOT NULL"),
    )
    op.drop_constraint(op.f("ck_job_records_state_invariants"), "job_records", type_="check")
    op.drop_constraint(op.f("ck_job_records_status_valid"), "job_records", type_="check")
    op.create_check_constraint(
        op.f("ck_job_records_status_valid"),
        "job_records",
        "status IN ('PENDING', 'LEASED', 'SUCCEEDED', 'DEAD_LETTER')",
    )
    op.create_check_constraint(
        op.f("ck_job_records_state_invariants"),
        "job_records",
        "(status = 'LEASED' AND lease_token IS NOT NULL AND leased_by IS NOT NULL "
        "AND leased_at IS NOT NULL AND lease_expires_at IS NOT NULL "
        "AND completed_at IS NULL AND dead_lettered_at IS NULL) OR "
        "(status = 'PENDING' AND lease_token IS NULL AND leased_by IS NULL "
        "AND leased_at IS NULL AND lease_expires_at IS NULL "
        "AND completed_at IS NULL AND dead_lettered_at IS NULL) OR "
        "(status = 'SUCCEEDED' AND lease_token IS NULL AND leased_by IS NULL "
        "AND leased_at IS NULL AND lease_expires_at IS NULL "
        "AND completed_at IS NOT NULL AND dead_lettered_at IS NULL) OR "
        "(status = 'DEAD_LETTER' AND lease_token IS NULL AND leased_by IS NULL "
        "AND leased_at IS NULL AND lease_expires_at IS NULL "
        "AND completed_at IS NULL AND dead_lettered_at IS NOT NULL)",
    )
    op.drop_column("job_records", "resolved_at")
    op.drop_column("job_records", "cancelled_at")

    op.drop_index("ix_outbox_messages_aggregate", table_name="outbox_messages")
    op.drop_constraint(
        op.f("ck_outbox_messages_state_invariants"),
        "outbox_messages",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_outbox_messages_status_valid"),
        "outbox_messages",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_outbox_messages_status_valid"),
        "outbox_messages",
        "status IN ('PENDING', 'DISPATCHED')",
    )
    op.create_check_constraint(
        op.f("ck_outbox_messages_state_invariants"),
        "outbox_messages",
        "(status = 'PENDING' AND dispatched_at IS NULL) OR "
        "(status = 'DISPATCHED' AND dispatched_at IS NOT NULL)",
    )
    op.drop_column("outbox_messages", "cancelled_at")
