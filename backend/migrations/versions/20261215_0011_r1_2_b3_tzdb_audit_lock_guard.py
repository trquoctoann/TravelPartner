"""Add canonical FOR SHARE locking to worker_list_plans_for_tzdb_audit.

Revision ID: 20261215_0011
Revises: 20261214_0010
Create Date: 2026-12-15 10:00:00+07:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261215_0011"
down_revision: str | Sequence[str] | None = "20261214_0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Refine the 5th Candidate 1 SECURITY DEFINER function in place (same signature & return
    # columns, zero widened grants) so Step 3 of the TZDB upgrade audit holds canonical
    # FOR SHARE row locks on public.trips (first) and public.trip_plans (second) in ascending
    # trip_id order from re-verification through checkpoint/outbox/audit commit (B3-F4).
    op.execute(
        sa.text(
            """
            CREATE OR REPLACE FUNCTION public.worker_list_plans_for_tzdb_audit(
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
            DECLARE
                v_trip_ids uuid[];
                v_tid uuid;
                v_trip_locked uuid;
                v_plan public.trip_plans%ROWTYPE;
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

                -- Pick up to p_limit oldest unaudited candidates, then sort by trip_id ASC so
                -- row locks always follow canonical deadlock-free order (trips -> trip_plans).
                SELECT COALESCE(
                    pg_catalog.array_agg(cand.trip_id ORDER BY cand.trip_id ASC),
                    ARRAY[]::uuid[]
                )
                INTO v_trip_ids
                FROM (
                    SELECT p.trip_id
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
                    LIMIT p_limit
                ) cand;

                FOREACH v_tid IN ARRAY v_trip_ids LOOP
                    SELECT t.id
                    INTO v_trip_locked
                    FROM public.trips t
                    JOIN public.trip_memberships m
                      ON m.trip_id = t.id
                     AND m.scope_id = t.scope_id
                     AND m.account_id = t.owner_account_id
                     AND m.status = 'ACTIVE'
                    WHERE t.id = v_tid
                      AND t.deleted_at IS NULL
                      AND t.status IN ('PLANNING', 'ACTIVE')
                    FOR SHARE OF t;

                    IF NOT FOUND THEN
                        CONTINUE;
                    END IF;

                    SELECT p.*
                    INTO v_plan
                    FROM public.trip_plans p
                    WHERE p.trip_id = v_tid
                    FOR SHARE OF p;

                    IF NOT FOUND THEN
                        CONTINUE;
                    END IF;

                    IF pg_catalog.jsonb_typeof(v_plan.materialized_events_json) = 'array'
                       AND pg_catalog.jsonb_array_length(v_plan.materialized_events_json) > 0
                       AND EXISTS (
                           SELECT 1
                           FROM pg_catalog.jsonb_array_elements(
                               v_plan.materialized_events_json
                           ) elem
                           WHERE COALESCE(elem->>'tzdb_version', '') <> p_current_tzdb_version
                       )
                       AND NOT EXISTS (
                           SELECT 1
                           FROM public.tzdb_audit_checkpoints c
                           WHERE c.plan_id = v_plan.id
                             AND c.plan_revision = v_plan.plan_revision
                             AND c.audited_tzdb_version = p_current_tzdb_version
                       ) THEN
                        RETURN QUERY SELECT
                            v_plan.id,
                            v_plan.trip_id,
                            v_plan.scope_id,
                            v_plan.plan_revision,
                            v_plan.materialized_events_json;
                    END IF;
                END LOOP;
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
    # Restore Migration 0010 worker_list_plans_for_tzdb_audit cleanly.
    op.execute(
        sa.text(
            """
            CREATE OR REPLACE FUNCTION public.worker_list_plans_for_tzdb_audit(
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
