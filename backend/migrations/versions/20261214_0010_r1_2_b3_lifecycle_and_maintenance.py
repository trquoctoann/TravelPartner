"""Add B3 tzdb audit checkpoints and refine worker lifecycle/tzdb SQL functions.

Revision ID: 20261214_0010
Revises: 20261214_0009
Create Date: 2026-12-14 19:00:00+07:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261214_0010"
down_revision: str | Sequence[str] | None = "20261214_0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Operational non-PII deduplication & multi-page progress checkpoints for tzdb audits.
    op.create_table(
        "tzdb_audit_checkpoints",
        sa.Column("plan_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("plan_revision", sa.Integer(), nullable=False),
        sa.Column("audited_tzdb_version", sa.String(length=64), nullable=False),
        sa.Column("trip_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("finding_count", sa.Integer(), nullable=False),
        sa.Column("outcome", sa.String(length=32), nullable=False),
        sa.Column(
            "audited_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint(
            "plan_id",
            "plan_revision",
            "audited_tzdb_version",
            name="pk_tzdb_audit_checkpoints",
        ),
        sa.CheckConstraint(
            "plan_revision >= 1",
            name="ck_tzdb_audit_checkpoints_plan_revision_positive",
        ),
        sa.CheckConstraint(
            "btrim(audited_tzdb_version) <> ''",
            name="ck_tzdb_audit_checkpoints_tzdb_non_blank",
        ),
        sa.CheckConstraint(
            "finding_count >= 0",
            name="ck_tzdb_audit_checkpoints_finding_count_non_negative",
        ),
        sa.CheckConstraint(
            "outcome IN ('NO_FINDINGS', 'FINDINGS_RECORDED')",
            name="ck_tzdb_audit_checkpoints_outcome_valid",
        ),
    )
    op.create_index(
        "ix_tzdb_audit_checkpoints_audited_at",
        "tzdb_audit_checkpoints",
        ["audited_at"],
    )
    op.execute(
        sa.text(
            "REVOKE ALL ON TABLE public.tzdb_audit_checkpoints FROM PUBLIC, tp_app; "
            "GRANT SELECT, INSERT ON TABLE public.tzdb_audit_checkpoints TO tp_worker;"
        )
    )

    # 2. Refine worker_apply_trip_lifecycle_transition (same 6 input arg types, 5-fn boundary):
    #    - Emits canonical 20-key Trip v3 projection (previous_status + canonical alert_settings)
    #      matching user writes bit-for-bit (v1/v2 feeds strip v3-only keys on read).
    #    - Prevents PLANNING -> ACTIVE when end_at_utc already elapsed (direct COMPLETED instead).
    #    - Returns next_end_at_utc on ACTIVE transitions so the worker handler atomically schedules
    #      the replacement COMPLETED job inside the same transaction without widening grants.
    op.execute(
        sa.text(
            "DROP FUNCTION public.worker_apply_trip_lifecycle_transition("
            "uuid, integer, text, text, timestamptz, text);"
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
                change_seq bigint,
                next_end_at_utc timestamptz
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
                v_alert_settings jsonb;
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
                                        NULL::integer, NULL::bigint, NULL::timestamptz;
                    RETURN;
                END IF;

                IF v_trip.version <> p_expected_version THEN
                    RETURN QUERY SELECT false, v_trip.status, v_trip.status,
                                        v_trip.version, NULL::bigint, NULL::timestamptz;
                    RETURN;
                END IF;

                IF EXISTS (
                    SELECT 1
                    FROM public.sync_changes sc
                    WHERE sc.scope_id = v_trip.scope_id
                      AND sc.origin_operation_id = p_origin_op_id
                ) THEN
                    RETURN QUERY SELECT false, v_trip.status, v_trip.status,
                                        v_trip.version, NULL::bigint, NULL::timestamptz;
                    RETURN;
                END IF;

                IF NOT (
                    (v_trip.status = 'PLANNING' AND p_new_status = 'ACTIVE'
                        AND v_trip.start_at_utc IS NOT NULL AND v_trip.start_at_utc <= p_now
                        AND (v_trip.end_at_utc IS NULL OR v_trip.end_at_utc > p_now))
                    OR
                    (v_trip.status = 'PLANNING' AND p_new_status = 'COMPLETED'
                        AND v_trip.start_at_utc IS NOT NULL AND v_trip.start_at_utc <= p_now
                        AND v_trip.end_at_utc IS NOT NULL AND v_trip.end_at_utc <= p_now)
                    OR
                    (v_trip.status = 'ACTIVE' AND p_new_status = 'COMPLETED'
                        AND v_trip.end_at_utc IS NOT NULL AND v_trip.end_at_utc <= p_now)
                ) THEN
                    RETURN QUERY SELECT false, v_trip.status, v_trip.status,
                                        v_trip.version, NULL::bigint, NULL::timestamptz;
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

                v_alert_settings := pg_catalog.jsonb_build_object(
                    'backtracking_enabled', COALESCE(
                        (v_trip.alert_settings_json->>'backtracking_enabled')::boolean, true
                    ),
                    'continuous_density_enabled', COALESCE(
                        (v_trip.alert_settings_json->>'continuous_density_enabled')::boolean, true
                    ),
                    'continuous_density_hours', COALESCE(
                        (v_trip.alert_settings_json->>'continuous_density_hours')::integer, 6
                    ),
                    'long_travel_enabled', COALESCE(
                        (v_trip.alert_settings_json->>'long_travel_enabled')::boolean, true
                    ),
                    'long_travel_minutes', COALESCE(
                        (v_trip.alert_settings_json->>'long_travel_minutes')::integer, 90
                    ),
                    'missing_meal_enabled', COALESCE(
                        (v_trip.alert_settings_json->>'missing_meal_enabled')::boolean, true
                    ),
                    'peak_overlap_enabled', COALESCE(
                        (v_trip.alert_settings_json->>'peak_overlap_enabled')::boolean, true
                    )
                );

                -- Emit canonical 20-key Trip v3 projection (zero owner_account_id).
                v_payload := pg_catalog.jsonb_build_object(
                    'id', v_trip.id::text,
                    'scope_id', v_trip.scope_id,
                    'mode', v_trip.mode,
                    'status', p_new_status,
                    'previous_status', v_trip.previous_status,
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
                    'alert_settings', v_alert_settings,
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

                RETURN QUERY SELECT
                    true,
                    v_trip.status,
                    p_new_status::varchar,
                    v_next_version,
                    v_seq,
                    CASE WHEN p_new_status = 'ACTIVE' THEN v_trip.end_at_utc ELSE NULL END;
            END;
            $$;
            """
        )
    )
    op.execute(
        sa.text(
            "REVOKE ALL ON FUNCTION public.worker_apply_trip_lifecycle_transition("
            "uuid, integer, text, text, timestamptz, text) FROM PUBLIC, tp_app; "
            "GRANT EXECUTE ON FUNCTION public.worker_apply_trip_lifecycle_transition("
            "uuid, integer, text, text, timestamptz, text) TO tp_worker;"
        )
    )

    # 3. Refine worker_list_plans_for_tzdb_audit (exact same signature & return columns):
    #    - Restrict to PLANNING/ACTIVE non-deleted active-membership trips.
    #    - Exclude plans already checkpointed for (plan_id, plan_revision, current_tzdb_version)
    #      so multi-page progress advances past limit and no-finding completions deduplicate.
    op.execute(
        sa.text(
            """
            CREATE OR REPLACE FUNCTION public.worker_list_plans_for_tzdb_audit(
                p_current_tzdb_version text,
                p_limit integer DEFAULT 200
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
                  AND t.status IN ('PLANNING', 'ACTIVE')
                  AND pg_catalog.jsonb_typeof(p.materialized_events_json) = 'array'
                  AND pg_catalog.jsonb_array_length(p.materialized_events_json) > 0
                  AND EXISTS (
                      SELECT 1
                      FROM pg_catalog.jsonb_array_elements(p.materialized_events_json) elem
                      WHERE COALESCE(elem->>'tzdb_version', '') <> p_current_tzdb_version
                  )
                  AND NOT EXISTS (
                      SELECT 1
                      FROM public.tzdb_audit_checkpoints c
                      WHERE c.plan_id = p.id
                        AND c.plan_revision = p.plan_revision
                        AND c.audited_tzdb_version = p_current_tzdb_version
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
            "REVOKE ALL ON FUNCTION public.worker_list_plans_for_tzdb_audit(text, integer) "
            "FROM PUBLIC, tp_app; "
            "GRANT EXECUTE ON FUNCTION public.worker_list_plans_for_tzdb_audit(text, integer) "
            "TO tp_worker;"
        )
    )


def downgrade() -> None:
    # Restore Migration 0008 worker_list_plans_for_tzdb_audit before dropping checkpoint table.
    op.execute(
        sa.text(
            """
            CREATE OR REPLACE FUNCTION public.worker_list_plans_for_tzdb_audit(
                p_current_tzdb_version text,
                p_limit integer DEFAULT 200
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
            "REVOKE ALL ON FUNCTION public.worker_list_plans_for_tzdb_audit(text, integer) "
            "FROM PUBLIC, tp_app; "
            "GRANT EXECUTE ON FUNCTION public.worker_list_plans_for_tzdb_audit(text, integer) "
            "TO tp_worker;"
        )
    )

    # Restore Migration 0008 worker_apply_trip_lifecycle_transition (5 return columns).
    op.execute(
        sa.text(
            "DROP FUNCTION public.worker_apply_trip_lifecycle_transition("
            "uuid, integer, text, text, timestamptz, text);"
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
            "REVOKE ALL ON FUNCTION public.worker_apply_trip_lifecycle_transition("
            "uuid, integer, text, text, timestamptz, text) FROM PUBLIC, tp_app; "
            "GRANT EXECUTE ON FUNCTION public.worker_apply_trip_lifecycle_transition("
            "uuid, integer, text, text, timestamptz, text) TO tp_worker;"
        )
    )

    op.drop_index("ix_tzdb_audit_checkpoints_audited_at", table_name="tzdb_audit_checkpoints")
    op.drop_table("tzdb_audit_checkpoints")
