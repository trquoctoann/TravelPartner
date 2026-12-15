import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import {
  computeSnapshotChecksumV3,
  DEFAULT_TRIP_ALERT_SETTINGS,
  tripScopeId,
} from "@/platform/sync/cursor";
import {
  computeBoundariesImpactLocal,
  computeCancelImpactLocal,
  evaluateTripConflictsLocal,
  ExecutionAdapterError,
  previewDisruptionRecoveryLocal,
  previewRippleShiftLocal,
  previewTransportSwitchLocal,
  previewTripBoundariesLocal,
  previewTripCancelLocal,
  queueBookingCancelOffline,
  queueBookingUpsertOffline,
  queueChecklistItemCreateOffline,
  queueChecklistItemDeleteOffline,
  queueChecklistItemSetStatusOffline,
  queueChecklistItemUpdateOffline,
  queueDisruptionApplyOffline,
  queueLodgingDeleteOffline,
  queueLodgingUpsertOffline,
  queueNeedsReviewResolveOffline,
  queueRippleShiftApplyOffline,
  queueScheduleItemCreateOffline,
  queueScheduleItemDeleteOffline,
  queueScheduleItemPinToggleOffline,
  queueScheduleItemSetStatusOffline,
  queueScheduleItemUpdateOffline,
  queueTransportSwitchOffline,
  queueTripActivateOffline,
  queueTripArchiveOffline,
  queueTripCancelOffline,
  queueTripCompleteOffline,
  queueTripRestoreOffline,
  queueTripSettingsUpdateOffline,
  queueTripUpdateBoundariesOffline,
  redactConfirmationRef,
  segmentTransportEstimateKey,
} from "@/platform/sync/offlineExecution";
import { SyncStore, V3BootstrapRequiredError } from "@/platform/sync/syncStore";
import type { SyncSnapshotResponseDto } from "@/platform/api/errors";

import {
  assertAllV3PendingOperationsAcceptedByBackend,
  computeBackendLifecycleImpact,
} from "./helpers/backendCommandValidator";
import { RealSqliteBridgeAdapter } from "./helpers/realSqliteAdapter";

const ACCOUNT_ID = "11111111-1111-4111-8111-111111111111";
const TRIP_ID = "22222222-2222-4222-8222-222222222222";
const PLAN_ID = "33333333-3333-4333-8333-333333333333";
const BUDGET_ID = "44444444-4444-4444-8444-444444444444";
const PLACE_SENSOJI_ID = "55555555-5555-4555-8555-555555555551";
const PLACE_BACKUP_ID = "55555555-5555-4555-8555-555555555552";
const WISHLIST_SENSOJI_ID = "66666666-6666-4666-8666-666666666661";
const WISHLIST_BACKUP_ID = "66666666-6666-4666-8666-666666666662";
const ITEM_1_ID = "77777777-7777-4777-8777-777777777771";
const ITEM_2_ID = "77777777-7777-4777-8777-777777777772";
const ITEM_HB_ID = "77777777-7777-4777-8777-777777777773";
const ITEM_NR_ID = "77777777-7777-4777-8777-777777777774";
const ITEM_DT_ID = "77777777-7777-4777-8777-777777777775";
const BOOKING_1_ID = "88888888-8888-4888-8888-888888888881";
const LODGING_1_ID = "99999999-9999-4999-8999-999999999991";
const CHECKLIST_1_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1";
const SCOPE_ID = tripScopeId(TRIP_ID);
const NOW_ISO = "2026-06-01T00:00:00Z";

function makeV3Snapshot(overrides?: {
  tripOverrides?: Record<string, unknown>;
  extraTrips?: Array<Record<string, unknown>>;
  scheduleItems?: Array<Record<string, unknown>>;
  bookings?: Array<Record<string, unknown>>;
  tripLodgings?: Array<Record<string, unknown>>;
  checklistItems?: Array<Record<string, unknown>>;
  needsReview?: Array<Record<string, unknown>>;
  materializedEvents?: Array<Record<string, unknown>>;
  wishlistItems?: Array<Record<string, unknown>>;
  places?: Array<Record<string, unknown>>;
  budgetOverrides?: Record<string, unknown>;
}): SyncSnapshotResponseDto {
  const trip = {
    id: TRIP_ID,
    scope_id: SCOPE_ID,
    title: "Tokyo Solo Execution",
    destination_summary: "Tokyo, Japan",
    notes: "Offline-first execution test",
    base_currency: "JPY",
    currency_registry_version: "iso4217-v1",
    expected_travelers: 1,
    mode: "PLANNING",
    status: "PLANNING",
    previous_status: null,
    start_at_utc: "2026-06-01T00:00:00Z",
    end_at_utc: "2026-06-05T14:00:00Z",
    start_timezone: "Asia/Tokyo",
    end_timezone: "Asia/Tokyo",
    alert_settings: { ...DEFAULT_TRIP_ALERT_SETTINGS },
    version: 3,
    created_at: "2026-05-01T00:00:00Z",
    updated_at: "2026-05-20T00:00:00Z",
    deleted_at: null,
    ...(overrides?.tripOverrides ?? {}),
  };

  const tripPlan = {
    id: PLAN_ID,
    trip_id: TRIP_ID,
    scope_id: SCOPE_ID,
    source_candidate_route_id: null,
    active_route_label: "Tokyo Classic",
    plan_revision: 4,
    total_days: 5,
    legs: [
      {
        id: "00000000-0000-4000-8000-000000000101",
        leg_key: "leg-tokyo",
        sort_order: 0,
        city_code: "tokyo",
        city_name: "Tokyo",
        country_code: "JP",
        timezone: "Asia/Tokyo",
        start_day: 1,
        end_day: 5,
        nights: 4,
        transport_settings: {
          default_mode: "PUBLIC_TRANSIT",
          max_walk_minutes: 25,
          prefer_door_to_door: false,
        },
      },
    ],
    inter_leg_transits: [],
    boundary_transits: [],
    day_trips: [
      {
        id: "00000000-0000-4000-8000-000000000201",
        day_trip_key: "dt-kamakura",
        base_leg_key: "leg-tokyo",
        destination_name: "Kamakura",
        scheduled_day: 3,
        return_minute_of_day: 1080, // 18:00 local cutoff
      },
    ],
    materialized_events: overrides?.materializedEvents ?? [],
    needs_review: overrides?.needsReview ?? [
      {
        entry_key: "nr-booking-1",
        entity_kind: "BOOKING",
        entity_id: BOOKING_1_ID,
        reason_codes: ["STRUCTURE_CHANGE_DETACHED"],
        status: "OPEN",
      },
    ],
    created_at: "2026-05-01T00:00:00Z",
    updated_at: "2026-05-20T00:00:00Z",
    deleted_at: null,
  };

  const tripBudget = {
    id: BUDGET_ID,
    trip_id: TRIP_ID,
    scope_id: SCOPE_ID,
    trip_currency: "JPY",
    initial_target_baseline_minor: "100000",
    estimates: [
      {
        estimate_key: "est-food",
        level: "DESTINATION_MAIN_STOP",
        source_ref_id: "leg-tokyo",
        category: "FOOD",
        source_amount_minor: "20000",
        converted_trip_minor: "20000",
        is_active: true,
        included_in_main_ticket: false,
      },
      {
        estimate_key: "est-local-transit",
        level: "DESTINATION_MAIN_STOP",
        source_ref_id: "leg-tokyo",
        category: "LOCAL_TRANSIT",
        source_amount_minor: "3000",
        converted_trip_minor: "3000",
        is_active: true,
        included_in_main_ticket: false,
      },
    ],
    booking_commitments: [
      {
        commitment_key: "bk-1",
        status: "CONFIRMED",
        converted_trip_minor: "15000",
      },
    ],
    actual_spending_total_minor: "5000",
    confirmed_bookings_minor: "15000",
    current_forecast_total_minor: "23000",
    forecast_revision: 1,
    version: 2,
    created_at: "2026-05-01T00:00:00Z",
    updated_at: "2026-05-20T00:00:00Z",
    deleted_at: null,
    ...(overrides?.budgetOverrides ?? {}),
  };

  const places = overrides?.places ?? [
    {
      id: PLACE_SENSOJI_ID,
      scope_id: `account:${ACCOUNT_ID}`,
      display_name: "Senso-ji Temple",
      city_key: "tokyo",
      latitude: "35.714765",
      longitude: "139.796655",
      suggested_duration_minutes: 90,
      version: 1,
      deleted_at: null,
    },
    {
      id: PLACE_BACKUP_ID,
      scope_id: `account:${ACCOUNT_ID}`,
      display_name: "Ueno National Museum",
      city_key: "tokyo",
      latitude: "35.718835",
      longitude: "139.776522",
      suggested_duration_minutes: 90,
      version: 1,
      deleted_at: null,
    },
  ];

  const wishlistItems = overrides?.wishlistItems ?? [
    {
      id: WISHLIST_SENSOJI_ID,
      trip_id: TRIP_ID,
      scope_id: SCOPE_ID,
      place_id: PLACE_SENSOJI_ID,
      city_key: "tokyo",
      priority: "MUST_GO",
      leg_assignments: { "leg-tokyo": "SCHEDULED" },
      schedule_status: "SCHEDULED",
      version: 1,
      deleted_at: null,
    },
    {
      id: WISHLIST_BACKUP_ID,
      trip_id: TRIP_ID,
      scope_id: SCOPE_ID,
      place_id: PLACE_BACKUP_ID,
      city_key: "tokyo",
      priority: "BACKUP",
      leg_assignments: { "leg-tokyo": "UNSCHEDULED" },
      schedule_status: "UNSCHEDULED",
      version: 1,
      deleted_at: null,
    },
  ];

  const bookings = overrides?.bookings ?? [
    {
      id: BOOKING_1_ID,
      plan_id: PLAN_ID,
      trip_id: TRIP_ID,
      scope_id: SCOPE_ID,
      booking_key: "bk-shinkansen",
      title: "Shinkansen Reserved Seat",
      is_hard_booking: true,
      target_kind: "LEG",
      target_id: "leg-tokyo",
      scheduled_day: 2,
      time_basis: "FIXED_INSTANT",
      start_utc: "2026-06-02T05:00:00Z", // 14:00 JST
      end_utc: "2026-06-02T06:00:00Z", // 15:00 JST
      local_date: "2026-06-02",
      local_time: "14:00:00",
      iana_timezone: "Asia/Tokyo",
      duration_minutes: 60,
      check_in_buffer_minutes: 15,
      provider_name: "JR Central",
      confirmation_ref_redacted: "***9012",
      source_amount_minor: "15000",
      source_currency: "JPY",
      converted_trip_minor: "15000",
      trip_currency: "JPY",
      free_cancellation_deadline_utc: "2026-06-01T10:00:00Z",
      place_id: null,
      notes: "",
      status: "ACTIVE",
      version: 1,
      deleted_at: null,
    },
  ];

  const scheduleItems = overrides?.scheduleItems ?? [
    {
      id: ITEM_1_ID,
      plan_id: PLAN_ID,
      trip_id: TRIP_ID,
      scope_id: SCOPE_ID,
      item_key: "item-morning",
      sort_order: 0,
      title: "Senso-ji Visit 1",
      kind: "SINGLE_PLACE",
      fixity: "FLEXIBLE",
      execution_status: "PLANNED",
      plan_status: "SCHEDULED",
      leg_key: "leg-tokyo",
      day_trip_key: null,
      day_index: 2,
      time_basis: "FIXED_LOCAL",
      start_utc: "2026-06-02T00:00:00Z",
      end_utc: "2026-06-02T01:00:00Z",
      local_date: "2026-06-02",
      local_time: "09:00:00",
      iana_timezone: "Asia/Tokyo",
      offset_seconds: 32400,
      fold: 0,
      ambiguous_policy: "REJECT",
      nonexistent_policy: "REJECT",
      tzdb_version: "2025b",
      start_minute: 540,
      end_minute: 600,
      duration_minutes: 60,
      place_id: PLACE_SENSOJI_ID,
      child_place_ids: [],
      meals_included: [],
      is_meal: false,
      is_must_go: true,
      indoor_suitable: false,
      booking_id: null,
      booking_key: null,
      notes: "",
      segment_transport: null,
      dismissed_warnings: [],
      version: 1,
      deleted_at: null,
    },
    {
      id: ITEM_2_ID,
      plan_id: PLAN_ID,
      trip_id: TRIP_ID,
      scope_id: SCOPE_ID,
      item_key: "item-midday",
      sort_order: 1,
      title: "Senso-ji Visit 2",
      kind: "SINGLE_PLACE",
      fixity: "FLEXIBLE",
      execution_status: "PLANNED",
      plan_status: "SCHEDULED",
      leg_key: "leg-tokyo",
      day_trip_key: null,
      day_index: 2,
      time_basis: "FIXED_LOCAL",
      start_utc: "2026-06-02T01:30:00Z",
      end_utc: "2026-06-02T02:30:00Z",
      local_date: "2026-06-02",
      local_time: "10:30:00",
      iana_timezone: "Asia/Tokyo",
      offset_seconds: 32400,
      fold: 0,
      ambiguous_policy: "REJECT",
      nonexistent_policy: "REJECT",
      tzdb_version: "2025b",
      start_minute: 630,
      end_minute: 690,
      duration_minutes: 60,
      place_id: PLACE_SENSOJI_ID,
      child_place_ids: [],
      meals_included: [],
      is_meal: false,
      is_must_go: false,
      indoor_suitable: true,
      booking_id: null,
      booking_key: null,
      notes: "",
      segment_transport: {
        mode: "PUBLIC_TRANSIT",
        from_item_id: "item-morning",
        duration_minutes: 15,
        cost_minor: "500",
        cost_currency: "JPY",
      },
      dismissed_warnings: [],
      version: 1,
      deleted_at: null,
    },
    {
      id: ITEM_HB_ID,
      plan_id: PLAN_ID,
      trip_id: TRIP_ID,
      scope_id: SCOPE_ID,
      item_key: "item-hard-booking",
      sort_order: 2,
      title: "Shinkansen Reserved Seat",
      kind: "SINGLE_PLACE",
      fixity: "HARD_BOOKING",
      execution_status: "PLANNED",
      plan_status: "SCHEDULED",
      leg_key: "leg-tokyo",
      day_trip_key: null,
      day_index: 2,
      time_basis: "FIXED_INSTANT",
      start_utc: "2026-06-02T05:00:00Z",
      end_utc: "2026-06-02T06:00:00Z",
      local_date: "2026-06-02",
      local_time: "14:00:00",
      iana_timezone: "Asia/Tokyo",
      offset_seconds: 32400,
      fold: 0,
      ambiguous_policy: null,
      nonexistent_policy: null,
      tzdb_version: "2025b",
      start_minute: 840,
      end_minute: 900,
      duration_minutes: 60,
      place_id: null,
      child_place_ids: [],
      meals_included: [],
      is_meal: false,
      is_must_go: true,
      indoor_suitable: true,
      booking_id: BOOKING_1_ID,
      booking_key: "bk-shinkansen",
      notes: "",
      segment_transport: null,
      dismissed_warnings: [],
      version: 1,
      deleted_at: null,
    },
    {
      id: ITEM_NR_ID,
      plan_id: PLAN_ID,
      trip_id: TRIP_ID,
      scope_id: SCOPE_ID,
      item_key: "item-needs-review",
      sort_order: 3,
      title: "Unplaced Museum Visit",
      kind: "SINGLE_PLACE",
      fixity: "FLEXIBLE",
      execution_status: "PLANNED",
      plan_status: "NEEDS_REVIEW",
      leg_key: null,
      day_trip_key: null,
      day_index: null,
      time_basis: "RELATIVE_DAY",
      start_utc: null,
      end_utc: null,
      local_date: null,
      local_time: "16:00:00",
      iana_timezone: "Asia/Tokyo",
      offset_seconds: null,
      fold: null,
      ambiguous_policy: null,
      nonexistent_policy: null,
      tzdb_version: null,
      start_minute: 960,
      end_minute: 1020,
      duration_minutes: 60,
      place_id: null,
      child_place_ids: [],
      meals_included: [],
      is_meal: false,
      is_must_go: false,
      indoor_suitable: true,
      booking_id: null,
      booking_key: null,
      notes: "",
      segment_transport: null,
      dismissed_warnings: [],
      version: 1,
      deleted_at: null,
    },
    {
      id: ITEM_DT_ID,
      plan_id: PLAN_ID,
      trip_id: TRIP_ID,
      scope_id: SCOPE_ID,
      item_key: "item-kamakura",
      sort_order: 4,
      title: "Kamakura Great Buddha",
      kind: "SINGLE_PLACE",
      fixity: "FLEXIBLE",
      execution_status: "PLANNED",
      plan_status: "SCHEDULED",
      leg_key: "leg-tokyo",
      day_trip_key: "dt-kamakura",
      day_index: 3,
      time_basis: "FIXED_LOCAL",
      start_utc: "2026-06-03T07:30:00Z",
      end_utc: "2026-06-03T08:30:00Z",
      local_date: "2026-06-03",
      local_time: "16:30:00",
      iana_timezone: "Asia/Tokyo",
      offset_seconds: 32400,
      fold: 0,
      ambiguous_policy: "REJECT",
      nonexistent_policy: "REJECT",
      tzdb_version: "2025b",
      start_minute: 990,
      end_minute: 1050,
      duration_minutes: 60,
      place_id: null,
      child_place_ids: [],
      meals_included: [],
      is_meal: false,
      is_must_go: false,
      indoor_suitable: false,
      booking_id: null,
      booking_key: null,
      notes: "",
      segment_transport: null,
      dismissed_warnings: [],
      version: 1,
      deleted_at: null,
    },
  ];

  const tripLodgings = overrides?.tripLodgings ?? [
    {
      id: LODGING_1_ID,
      plan_id: PLAN_ID,
      trip_id: TRIP_ID,
      scope_id: SCOPE_ID,
      leg_key: "leg-tokyo",
      name: "Shinjuku Granbell Hotel",
      address: "Shinjuku, Tokyo",
      latitude: "35.696",
      longitude: "139.704",
      check_in_local_date: "2026-06-01",
      check_in_local_time: "15:00:00",
      check_out_local_date: "2026-06-05",
      check_out_local_time: "11:00:00",
      iana_timezone: "Asia/Tokyo",
      occupants: 1,
      estimated_minor: "60000",
      booking_id: null,
      notes: "",
      version: 1,
      deleted_at: null,
    },
  ];

  const checklistItems = overrides?.checklistItems ?? [
    {
      id: CHECKLIST_1_ID,
      trip_id: TRIP_ID,
      scope_id: SCOPE_ID,
      title: "Activate eSIM",
      phase: "BEFORE_DEPARTURE",
      status: "NOT_STARTED",
      due_date: "2026-05-30",
      notes: "",
      linked_place_id: null,
      linked_booking_id: null,
      version: 1,
      deleted_at: null,
    },
  ];

  const allTrips: Array<Record<string, unknown>> = [
    trip,
    ...(overrides?.extraTrips ?? []).map((t) => ({
      currency_registry_version: "iso4217-v1",
      ...t,
    })),
  ];
  const authorizedScopes = [
    { scope_id: `account:${ACCOUNT_ID}`, key_epoch: 1, scope_version: 1 },
    ...allTrips.map((t) => ({ scope_id: String(t.scope_id), key_epoch: 1, scope_version: 1 })),
  ];

  const base = {
    protocol_version: 3 as const,
    snapshot_cursor: "v3:100:50",
    latest_control_cursor: "10:1",
    generated_at: "2026-06-01T00:00:00Z",
    authorized_scopes: authorizedScopes,
    items: allTrips,
    tombstones: [],
    candidate_routes: [],
    candidate_route_tombstones: [],
    trip_plans: [tripPlan],
    trip_budgets: [tripBudget],
    places,
    wishlist_items: wishlistItems,
    wishlist_item_tombstones: [],
    bookings,
    booking_tombstones: [],
    schedule_items: scheduleItems,
    schedule_item_tombstones: [],
    trip_lodgings: tripLodgings,
    trip_lodging_tombstones: [],
    checklist_items: checklistItems,
    checklist_item_tombstones: [],
  };
  const checksum_sha256 = computeSnapshotChecksumV3(
    base as unknown as Omit<SyncSnapshotResponseDto, "checksum_sha256">
  );
  return {
    ...(base as unknown as Omit<SyncSnapshotResponseDto, "checksum_sha256">),
    checksum_sha256,
  };
}

describe("R1.2-B4 Stage D — Atomic Execution & Lifecycle Adapters", () => {
  const tempDirs: string[] = [];

  async function createReadyStore(snapshotOverrides?: Parameters<typeof makeV3Snapshot>[0]): Promise<{
    db: RealSqliteBridgeAdapter;
    store: SyncStore;
    snapshot: SyncSnapshotResponseDto;
  }> {
    const snapshot = makeV3Snapshot(snapshotOverrides);
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "tp-b4-stage-d-"));
    tempDirs.push(dir);
    const db = await RealSqliteBridgeAdapter.open(path.join(dir, "account.db"));
    try {
      const store = new SyncStore(db);
      await store.initialize();
      await store.applySnapshotResync(snapshot);
      // Explicitly prepare validated current execution-engine tzdb basis (`B4-F1`)
      await store.setServerTzdbVersion("2025b");
      return { db, store, snapshot };
    } catch (err) {
      await db.closeAsync();
      throw err;
    }
  }

  afterEach(() => {
    for (const dir of tempDirs.splice(0, tempDirs.length)) {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });

  it("queues all 17 R1.2-B2 and 7 R1.2-B3 Sync v3 commands with exact backend Python canonicalizer acceptance", async () => {
    const { db, store } = await createReadyStore({
      extraTrips: [
        {
          id: "22222222-2222-4222-8222-222222222223",
          scope_id: tripScopeId("22222222-2222-4222-8222-222222222223"),
          title: "Active Trip For Complete",
          destination_summary: "Osaka",
          notes: "",
          base_currency: "JPY",
          expected_travelers: 1,
          mode: "PLANNING",
          status: "ACTIVE",
          previous_status: null,
          start_at_utc: "2026-05-30T00:00:00Z",
          end_at_utc: "2026-06-04T00:00:00Z",
          start_timezone: "Asia/Tokyo",
          end_timezone: "Asia/Tokyo",
          alert_settings: { ...DEFAULT_TRIP_ALERT_SETTINGS },
          version: 2,
          created_at: "2026-05-01T00:00:00Z",
          updated_at: "2026-05-30T00:00:00Z",
          deleted_at: null,
        },
        {
          id: "22222222-2222-4222-8222-222222222224",
          scope_id: tripScopeId("22222222-2222-4222-8222-222222222224"),
          title: "Completed Trip For Archive",
          destination_summary: "Kyoto",
          notes: "",
          base_currency: "JPY",
          expected_travelers: 1,
          mode: "PLANNING",
          status: "COMPLETED",
          previous_status: null,
          start_at_utc: "2026-04-01T00:00:00Z",
          end_at_utc: "2026-04-05T00:00:00Z",
          start_timezone: "Asia/Tokyo",
          end_timezone: "Asia/Tokyo",
          alert_settings: { ...DEFAULT_TRIP_ALERT_SETTINGS },
          version: 4,
          created_at: "2026-03-01T00:00:00Z",
          updated_at: "2026-04-05T00:00:00Z",
          deleted_at: null,
        },
        {
          id: "22222222-2222-4222-8222-222222222225",
          scope_id: tripScopeId("22222222-2222-4222-8222-222222222225"),
          title: "Archived Trip For Restore",
          destination_summary: "Hokkaido",
          notes: "",
          base_currency: "JPY",
          expected_travelers: 1,
          mode: "PLANNING",
          status: "ARCHIVED",
          previous_status: "COMPLETED",
          start_at_utc: "2026-03-01T00:00:00Z",
          end_at_utc: "2026-03-05T00:00:00Z",
          start_timezone: "Asia/Tokyo",
          end_timezone: "Asia/Tokyo",
          alert_settings: { ...DEFAULT_TRIP_ALERT_SETTINGS },
          version: 5,
          created_at: "2026-02-01T00:00:00Z",
          updated_at: "2026-03-06T00:00:00Z",
          deleted_at: null,
        },
        {
          id: "22222222-2222-4222-8222-222222222226",
          scope_id: tripScopeId("22222222-2222-4222-8222-222222222226"),
          title: "Trashed Trip For Restore",
          destination_summary: "Nara",
          notes: "",
          base_currency: "JPY",
          expected_travelers: 1,
          mode: "PLANNING",
          status: "PLANNING",
          previous_status: null,
          start_at_utc: "2026-07-01T00:00:00Z",
          end_at_utc: "2026-07-05T00:00:00Z",
          start_timezone: "Asia/Tokyo",
          end_timezone: "Asia/Tokyo",
          alert_settings: { ...DEFAULT_TRIP_ALERT_SETTINGS },
          version: 2,
          created_at: "2026-05-01T00:00:00Z",
          updated_at: "2026-05-20T00:00:00Z",
          deleted_at: "2026-05-25T00:00:00Z",
        },
        {
          id: "22222222-2222-4222-8222-222222222227",
          scope_id: tripScopeId("22222222-2222-4222-8222-222222222227"),
          title: "Planning Trip For Cancel",
          destination_summary: "Sapporo",
          notes: "",
          base_currency: "JPY",
          expected_travelers: 1,
          mode: "PLANNING",
          status: "PLANNING",
          previous_status: null,
          start_at_utc: "2026-08-01T00:00:00Z",
          end_at_utc: "2026-08-05T00:00:00Z",
          start_timezone: "Asia/Tokyo",
          end_timezone: "Asia/Tokyo",
          alert_settings: { ...DEFAULT_TRIP_ALERT_SETTINGS },
          version: 2,
          created_at: "2026-05-01T00:00:00Z",
          updated_at: "2026-05-20T00:00:00Z",
          deleted_at: null,
        },
      ],
    });

    try {
      const queuedOps = [];

      // 1. schedule.item.create
      const createdItemId = "77777777-7777-4777-8777-777777777790";
      queuedOps.push(
        (
          await queueScheduleItemCreateOffline({
            store,
            operationId: "op-b2-01",
            tripId: TRIP_ID,
            itemId: createdItemId,
            payload: {
              title: "Evening Izakaya Dinner",
              kind: "SINGLE_PLACE",
              fixity: "FLEXIBLE",
              leg_key: "leg-tokyo",
              day_index: 2,
              time_basis: "FIXED_LOCAL",
              local_date: "2026-06-02",
              local_time: "18:30:00",
              iana_timezone: "Asia/Tokyo",
              duration_minutes: 90,
              is_meal: true,
            },
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // 2. schedule.item.update (notes-only execution patch + structural time patch)
      queuedOps.push(
        (
          await queueScheduleItemUpdateOffline({
            store,
            operationId: "op-b2-02",
            tripId: TRIP_ID,
            itemId: ITEM_1_ID,
            patch: { notes: "Arrive via Kaminarimon Gate" },
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // 3. schedule.item.pin_toggle
      queuedOps.push(
        (
          await queueScheduleItemPinToggleOffline({
            store,
            operationId: "op-b2-03",
            tripId: TRIP_ID,
            itemId: ITEM_1_ID,
            pinned: true,
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // 4. schedule.item.set_status
      queuedOps.push(
        (
          await queueScheduleItemSetStatusOffline({
            store,
            operationId: "op-b2-04",
            tripId: TRIP_ID,
            itemId: ITEM_1_ID,
            executionStatus: "DONE",
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // 5. schedule.ripple_shift.apply (shift item-midday +15m)
      const rippleReq = {
        anchor_item_id: "item-midday",
        delta_minutes: 15,
        scope_leg_id: "leg-tokyo",
        scope_day_index: 2,
      };
      const ripplePreview = await previewRippleShiftLocal({
        store,
        tripId: TRIP_ID,
        request: rippleReq,
      });
      expect(ripplePreview.can_apply).toBe(true);
      queuedOps.push(
        (
          await queueRippleShiftApplyOffline({
            store,
            operationId: "op-b2-05",
            tripId: TRIP_ID,
            request: rippleReq,
            expectedPreviewInputHash: ripplePreview.preview_input_hash,
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // 6. schedule.disruption.apply (weather disruption swapping item-midday with backup)
      const disruptionReq = {
        trigger: "BAD_WEATHER" as const,
        scope_leg_id: "leg-tokyo",
        scope_day_index: 2,
        resume_after_utc: "2026-06-02T01:45:00Z",
        disrupted_item_id: "item-midday",
        decisions: {
          item_actions: {
            "item-midday": {
              action: "SWAP_WITH_BACKUP" as const,
              backup_place_id: PLACE_BACKUP_ID,
              return_to_backup: true,
            },
          },
        },
      };
      const disruptionPreview = await previewDisruptionRecoveryLocal({
        store,
        tripId: TRIP_ID,
        request: disruptionReq,
      });
      expect(disruptionPreview.can_apply).toBe(true);
      queuedOps.push(
        (
          await queueDisruptionApplyOffline({
            store,
            operationId: "op-b2-06",
            tripId: TRIP_ID,
            request: disruptionReq,
            expectedPreviewInputHash: disruptionPreview.preview_input_hash,
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // 7. schedule.transport.switch (PUBLIC_TRANSIT -> TAXI with known cost -> segtr: budget effect)
      const switchReq = {
        from_item_id: "item-morning",
        to_item_id: "item-midday",
        planned_mode: "PUBLIC_TRANSIT" as const,
        new_mode: "TAXI" as const,
        new_duration_minutes: 10,
        new_cost_minor: "2500",
        new_cost_currency: "JPY",
      };
      const switchPreview = await previewTransportSwitchLocal({
        store,
        tripId: TRIP_ID,
        request: switchReq,
      });
      expect(switchPreview.can_apply).toBe(true);
      queuedOps.push(
        (
          await queueTransportSwitchOffline({
            store,
            operationId: "op-b2-07",
            tripId: TRIP_ID,
            request: switchReq,
            expectedPreviewInputHash: switchPreview.preview_input_hash,
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // 8. schedule.item.delete
      queuedOps.push(
        (
          await queueScheduleItemDeleteOffline({
            store,
            operationId: "op-b2-08",
            tripId: TRIP_ID,
            itemId: createdItemId,
            returnToBackup: false,
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // 9. booking.upsert (with raw confirmation_ref -> verify NFR-32 redaction in cache/preimage!)
      const newBookingId = "88888888-8888-4888-8888-888888888899";
      const bkRes = await queueBookingUpsertOffline({
        store,
        operationId: "op-b2-09",
        tripId: TRIP_ID,
        bookingId: newBookingId,
        payload: {
          booking_key: "bk-teamlab",
          title: "teamLab Planets Ticket",
          is_hard_booking: true,
          target_kind: "LEG",
          target_id: "leg-tokyo",
          scheduled_day: 4,
          time_basis: "FIXED_LOCAL",
          local_date: "2026-06-04",
          local_time: "11:00:00",
          iana_timezone: "Asia/Tokyo",
          duration_minutes: 90,
          provider_name: "teamLab",
          confirmation_ref: "TLP-884129",
          source_amount_minor: "4200",
          source_currency: "JPY",
        },
        clientCreatedAtIso: NOW_ISO,
      });
      queuedOps.push(bkRes.operation);
      // Verify NFR-32 redaction: raw confirmation_ref is NOT stored in preimage optimistic_effects or visible overlay!
      const serializedEffects = JSON.stringify(bkRes.preimage.optimisticEffects);
      expect(serializedEffects).not.toContain("TLP-884129");
      expect(serializedEffects).toContain("***4129");
      expect(redactConfirmationRef("TLP-884129")).toBe("***4129");
      expect(redactConfirmationRef("AB12")).toBe("***");
      const visibleBookings = await store.listBookingsForTrip(TRIP_ID);
      expect(visibleBookings.availability).toBe("READY");
      const createdBkOverlay = visibleBookings.data!.find((b) => b.id === newBookingId);
      expect(createdBkOverlay?.data.confirmation_ref_redacted).toBe("***4129");
      expect(createdBkOverlay?.data.confirmation_ref).toBeUndefined();

      // 10. booking.cancel
      queuedOps.push(
        (
          await queueBookingCancelOffline({
            store,
            operationId: "op-b2-10",
            tripId: TRIP_ID,
            bookingId: newBookingId,
            reason: "Changed plan",
            removeLinkedScheduleItems: true,
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // 11. needs_review.resolve
      queuedOps.push(
        (
          await queueNeedsReviewResolveOffline({
            store,
            operationId: "op-b2-11",
            tripId: TRIP_ID,
            entryKey: "nr-booking-1",
            resolutionAction: "REATTACH",
            targetKind: "LEG",
            targetId: "leg-tokyo",
            scheduledDay: 2,
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // 12. lodging.upsert
      const newLodgingId = "99999999-9999-4999-8999-999999999992";
      queuedOps.push(
        (
          await queueLodgingUpsertOffline({
            store,
            operationId: "op-b2-12",
            tripId: TRIP_ID,
            lodgingId: newLodgingId,
            payload: {
              leg_key: "leg-tokyo",
              name: "Asakusa Ryokan",
              address: "Asakusa, Tokyo",
              check_in_local_date: "2026-06-03",
              check_in_local_time: "15:00:00",
              check_out_local_date: "2026-06-05",
              check_out_local_time: "10:00:00",
              iana_timezone: "Asia/Tokyo",
              occupants: 1,
            },
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // 13. lodging.delete
      queuedOps.push(
        (
          await queueLodgingDeleteOffline({
            store,
            operationId: "op-b2-13",
            tripId: TRIP_ID,
            lodgingId: newLodgingId,
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // 14. checklist.item.create
      const newChecklistId = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2";
      queuedOps.push(
        (
          await queueChecklistItemCreateOffline({
            store,
            operationId: "op-b2-14",
            tripId: TRIP_ID,
            checklistItemId: newChecklistId,
            title: "Print JR Pass voucher",
            phase: "DOCUMENTS",
            dueDate: "2026-05-28",
            notes: "Keep in carry-on",
            linkedBookingId: BOOKING_1_ID,
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // 15. checklist.item.update
      queuedOps.push(
        (
          await queueChecklistItemUpdateOffline({
            store,
            operationId: "op-b2-15",
            tripId: TRIP_ID,
            checklistItemId: CHECKLIST_1_ID,
            patch: { title: "Activate Japan eSIM", due_date: "2026-05-31" },
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // 16. checklist.item.set_status
      queuedOps.push(
        (
          await queueChecklistItemSetStatusOffline({
            store,
            operationId: "op-b2-16",
            tripId: TRIP_ID,
            checklistItemId: CHECKLIST_1_ID,
            status: "DONE",
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // 17. checklist.item.delete
      queuedOps.push(
        (
          await queueChecklistItemDeleteOffline({
            store,
            operationId: "op-b2-17",
            tripId: TRIP_ID,
            checklistItemId: newChecklistId,
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // 18. trip.settings.update (partial + reset_to_defaults)
      queuedOps.push(
        (
          await queueTripSettingsUpdateOffline({
            store,
            operationId: "op-b3-01a",
            tripId: TRIP_ID,
            patch: { long_travel_minutes: 120, peak_overlap_enabled: false },
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );
      queuedOps.push(
        (
          await queueTripSettingsUpdateOffline({
            store,
            operationId: "op-b3-01b",
            tripId: TRIP_ID,
            patch: {},
            resetToDefaults: true,
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // 19. trip.update_boundaries (extend end_at_utc by 1 day on main trip)
      const boundaryImpact = await previewTripBoundariesLocal({
        store,
        tripId: TRIP_ID,
        proposed: { end_at_utc: "2026-06-06T14:00:00Z" },
        nowUtcIso: NOW_ISO,
      });
      expect(boundaryImpact.can_apply).toBe(true);
      queuedOps.push(
        (
          await queueTripUpdateBoundariesOffline({
            store,
            operationId: "op-b3-02",
            tripId: TRIP_ID,
            proposed: { end_at_utc: "2026-06-06T14:00:00Z" },
            expectedPreviewInputHash: boundaryImpact.preview_input_hash,
            nowUtcIso: NOW_ISO,
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // 20. trip.activate (within 24h window with ANCHORED clock; start_at_utc is 2026-06-01T00:00:00Z)
      queuedOps.push(
        (
          await queueTripActivateOffline({
            store,
            operationId: "op-b3-03",
            tripId: TRIP_ID,
            clock: { anchorState: "ANCHORED", trustedNowUtcIso: "2026-05-31T12:00:00Z" },
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // 21. trip.complete
      queuedOps.push(
        (
          await queueTripCompleteOffline({
            store,
            operationId: "op-b3-04",
            tripId: "22222222-2222-4222-8222-222222222223",
            confirmComplete: true,
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // 22. trip.archive
      queuedOps.push(
        (
          await queueTripArchiveOffline({
            store,
            operationId: "op-b3-05",
            tripId: "22222222-2222-4222-8222-222222222224",
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // 23. trip.restore (ARCHIVE + TRASH)
      queuedOps.push(
        (
          await queueTripRestoreOffline({
            store,
            operationId: "op-b3-06a",
            tripId: "22222222-2222-4222-8222-222222222225",
            restoreKind: "ARCHIVE",
            nowUtcIso: NOW_ISO,
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );
      queuedOps.push(
        (
          await queueTripRestoreOffline({
            store,
            operationId: "op-b3-06b",
            tripId: "22222222-2222-4222-8222-222222222226",
            restoreKind: "TRASH",
            nowUtcIso: NOW_ISO,
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // 24. trip.cancel
      const cancelImpact = await previewTripCancelLocal({
        store,
        tripId: "22222222-2222-4222-8222-222222222227",
        nowUtcIso: NOW_ISO,
      });
      queuedOps.push(
        (
          await queueTripCancelOffline({
            store,
            operationId: "op-b3-07",
            tripId: "22222222-2222-4222-8222-222222222227",
            confirmCancel: true,
            expectedPreviewInputHash: cancelImpact.preview_input_hash,
            nowUtcIso: NOW_ISO,
            clientCreatedAtIso: NOW_ISO,
          })
        ).operation
      );

      // Verify every single one of the 24 distinct command types is covered and accepted by real Python!
      const uniqueCommandTypes = new Set(queuedOps.map((op) => op.commandType));
      expect(uniqueCommandTypes.size).toBe(24);
      const canonicalized = assertAllV3PendingOperationsAcceptedByBackend(queuedOps);
      expect(canonicalized).toHaveLength(queuedOps.length);
    } finally {
      await db.closeAsync();
    }
  });

  it("rolls back pending_operations and local_execution_preimages atomically on mid-transaction failure and enforces V3_BOOTSTRAP_REQUIRED", async () => {
    const { db, store } = await createReadyStore();
    try {
      const beforePending = await store.listTripPendingChanges(TRIP_ID);
      const beforeItems = await store.listScheduleItemsForTrip(TRIP_ID);
      expect(beforePending).toHaveLength(0);
      expect(beforeItems.availability).toBe("READY");
      const beforeCount = beforeItems.data!.length;

      // Inject mid-transaction failure inside queueScheduleItemCreateOffline
      await expect(
        queueScheduleItemCreateOffline({
          store,
          operationId: "op-fail-create",
          tripId: TRIP_ID,
          itemId: "77777777-7777-4777-8777-777777777781",
          payload: {
            title: "Should Roll Back",
            kind: "SINGLE_PLACE",
            fixity: "FLEXIBLE",
            leg_key: "leg-tokyo",
            day_index: 2,
            time_basis: "FIXED_LOCAL",
            local_date: "2026-06-02",
            local_time: "18:00:00",
            iana_timezone: "Asia/Tokyo",
            duration_minutes: 60,
          },
          clientCreatedAtIso: NOW_ISO,
          onBeforeCommitInTx: async () => {
            throw new Error("INJECTED_DISK_IO_FAILURE");
          },
        })
      ).rejects.toThrow("INJECTED_DISK_IO_FAILURE");

      // Zero partial queue rows, zero preimage rows, unchanged visible items
      expect(await store.listTripPendingChanges(TRIP_ID)).toHaveLength(0);
      const preimageCount = await db.getFirstAsync<{ cnt: number }>(
        "SELECT COUNT(*) AS cnt FROM local_execution_preimages"
      );
      expect(preimageCount?.cnt).toBe(0);
      const afterItems = await store.listScheduleItemsForTrip(TRIP_ID);
      expect(afterItems.data!).toHaveLength(beforeCount);

      // Inject mid-transaction failure inside queueRippleShiftApplyOffline too
      const rp = await previewRippleShiftLocal({
        store,
        tripId: TRIP_ID,
        request: {
          anchor_item_id: "item-midday",
          delta_minutes: 10,
          scope_leg_id: "leg-tokyo",
          scope_day_index: 2,
        },
      });
      await expect(
        queueRippleShiftApplyOffline({
          store,
          operationId: "op-fail-ripple",
          tripId: TRIP_ID,
          request: {
            anchor_item_id: "item-midday",
            delta_minutes: 10,
            scope_leg_id: "leg-tokyo",
            scope_day_index: 2,
          },
          expectedPreviewInputHash: rp.preview_input_hash,
          clientCreatedAtIso: NOW_ISO,
          onBeforeCommitInTx: async () => {
            throw new Error("INJECTED_RIPPLE_ROLLBACK");
          },
        })
      ).rejects.toThrow("INJECTED_RIPPLE_ROLLBACK");
      expect(await store.listTripPendingChanges(TRIP_ID)).toHaveLength(0);
      const preimageCount2 = await db.getFirstAsync<{ cnt: number }>(
        "SELECT COUNT(*) AS cnt FROM local_execution_preimages"
      );
      expect(preimageCount2?.cnt).toBe(0);
    } finally {
      await db.closeAsync();
    }

    // Separate upgraded pre-v3 store (protocol_upgrade_resync_required = 1) must fail closed with V3BootstrapRequiredError
    const dir2 = fs.mkdtempSync(path.join(os.tmpdir(), "tp-b4-stage-d-v2gate-"));
    tempDirs.push(dir2);
    const db2 = await RealSqliteBridgeAdapter.open(path.join(dir2, "v2.db"));
    const store2 = new SyncStore(db2);
    try {
      await store2.initialize();
      await db2.runAsync(
        "INSERT OR REPLACE INTO sync_meta (key, value) VALUES ('synced_protocol_version', '2'), ('protocol_upgrade_resync_required', '1'), ('sync_cursor', 'v2:50:1')"
      );
      await expect(
        queueChecklistItemCreateOffline({
          store: store2,
          operationId: "op-v2-blocked",
          tripId: TRIP_ID,
          checklistItemId: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa9",
          title: "Blocked before v3 bootstrap",
          clientCreatedAtIso: NOW_ISO,
        })
      ).rejects.toThrow(V3BootstrapRequiredError);
    } finally {
      await db2.closeAsync();
    }
  });

  it("enforces live Red conflicts, HardBooking protections, B2 F5 NEEDS_REVIEW rename preservation, and BR-04.17 Day-Trip return window", async () => {
    const { db, store } = await createReadyStore();
    try {
      // 1. Overlapping schedule item blocks with RED_CONFLICTS_REQUIRE_DECISION unless allow_needs_review=true
      await expect(
        queueScheduleItemCreateOffline({
          store,
          operationId: "op-red-block",
          tripId: TRIP_ID,
          itemId: "77777777-7777-4777-8777-777777777782",
          payload: {
            title: "Overlapping Walk",
            kind: "SINGLE_PLACE",
            fixity: "FLEXIBLE",
            leg_key: "leg-tokyo",
            day_index: 2,
            time_basis: "FIXED_LOCAL",
            local_date: "2026-06-02",
            local_time: "09:15:00", // overlaps item-morning 09:00-10:00
            iana_timezone: "Asia/Tokyo",
            duration_minutes: 60,
          },
          clientCreatedAtIso: NOW_ISO,
        })
      ).rejects.toMatchObject({ code: "RED_CONFLICTS_REQUIRE_DECISION" });

      // Allowing allow_needs_review=true succeeds and parks item as NEEDS_REVIEW
      const parkedItemId = "77777777-7777-4777-8777-777777777783";
      await queueScheduleItemCreateOffline({
        store,
        operationId: "op-red-park",
        tripId: TRIP_ID,
        itemId: parkedItemId,
        payload: {
          title: "Overlapping Walk Parked",
          kind: "SINGLE_PLACE",
          fixity: "FLEXIBLE",
          leg_key: "leg-tokyo",
          day_index: 2,
          time_basis: "FIXED_LOCAL",
          local_date: "2026-06-02",
          local_time: "09:15:00",
          iana_timezone: "Asia/Tokyo",
          duration_minutes: 60,
          allow_needs_review: true,
        },
        clientCreatedAtIso: NOW_ISO,
      });
      const schedAfterPark = await store.listScheduleItemsForTrip(TRIP_ID);
      expect(schedAfterPark.data!.find((s) => s.id === parkedItemId)?.data.plan_status).toBe(
        "NEEDS_REVIEW"
      );

      // 2. HardBooking protection on create, timing update, delete, pin toggle
      await expect(
        queueScheduleItemCreateOffline({
          store,
          operationId: "op-hb-create",
          tripId: TRIP_ID,
          itemId: "77777777-7777-4777-8777-777777777784",
          payload: {
            title: "Illegal HB",
            fixity: "HARD_BOOKING",
            leg_key: "leg-tokyo",
            day_index: 2,
            time_basis: "FIXED_LOCAL",
            local_date: "2026-06-02",
            local_time: "17:00:00",
            iana_timezone: "Asia/Tokyo",
            duration_minutes: 30,
          },
          clientCreatedAtIso: NOW_ISO,
        })
      ).rejects.toMatchObject({ code: "HARD_BOOKING_PROTECTED" });

      await expect(
        queueScheduleItemUpdateOffline({
          store,
          operationId: "op-hb-move",
          tripId: TRIP_ID,
          itemId: ITEM_HB_ID,
          patch: { local_time: "15:00:00" },
          clientCreatedAtIso: NOW_ISO,
        })
      ).rejects.toMatchObject({ code: "HARD_BOOKING_PROTECTED" });

      await expect(
        queueScheduleItemDeleteOffline({
          store,
          operationId: "op-hb-del",
          tripId: TRIP_ID,
          itemId: ITEM_HB_ID,
          clientCreatedAtIso: NOW_ISO,
        })
      ).rejects.toMatchObject({ code: "HARD_BOOKING_PROTECTED" });

      await expect(
        queueScheduleItemPinToggleOffline({
          store,
          operationId: "op-hb-pin",
          tripId: TRIP_ID,
          itemId: ITEM_HB_ID,
          pinned: false,
          clientCreatedAtIso: NOW_ISO,
        })
      ).rejects.toMatchObject({ code: "HARD_BOOKING_PROTECTED" });

      // 3. B2 F5 parity: renaming a NEEDS_REVIEW item preserves plan_status === "NEEDS_REVIEW"
      await queueScheduleItemUpdateOffline({
        store,
        operationId: "op-nr-rename",
        tripId: TRIP_ID,
        itemId: ITEM_NR_ID,
        patch: { title: "Renamed Unplaced Museum Visit" },
        clientCreatedAtIso: NOW_ISO,
      });
      const schedAfterRename = await store.listScheduleItemsForTrip(TRIP_ID);
      const renamedNr = schedAfterRename.data!.find((s) => s.id === ITEM_NR_ID);
      expect(renamedNr?.data.title).toBe("Renamed Unplaced Museum Visit");
      expect(renamedNr?.data.plan_status).toBe("NEEDS_REVIEW");

      // 4. BR-04.17 & B2 F3 parity: Day-Trip wrong-day assignment & return-window overflow
      await expect(
        queueScheduleItemCreateOffline({
          store,
          operationId: "op-dt-wrong-day",
          tripId: TRIP_ID,
          itemId: "77777777-7777-4777-8777-777777777785",
          payload: {
            title: "Kamakura Wrong Day",
            leg_key: "leg-tokyo",
            day_trip_key: "dt-kamakura",
            day_index: 2, // dt-kamakura is scheduled_day 3!
            time_basis: "FIXED_LOCAL",
            local_date: "2026-06-02",
            local_time: "12:00:00",
            iana_timezone: "Asia/Tokyo",
            duration_minutes: 60,
          },
          clientCreatedAtIso: NOW_ISO,
        })
      ).rejects.toMatchObject({ code: "DAY_TRIP_DAY_MISMATCH" });

      // Ripple shift pushing Kamakura item (16:30-17:30) by +60m -> 17:30-18:30 exceeds 18:00 return cutoff!
      const dtRipplePreview = await previewRippleShiftLocal({
        store,
        tripId: TRIP_ID,
        request: {
          anchor_item_id: "item-kamakura",
          delta_minutes: 60,
          scope_leg_id: "leg-tokyo",
          scope_day_index: 3,
          scope_day_trip_id: "dt-kamakura",
        },
      });
      expect(dtRipplePreview.can_apply).toBe(false);
      expect(dtRipplePreview.blocking_reason_codes).toContain("DAY_TRIP_RETURN_WINDOW_EXCEEDED");

      // Stale preview hash rejection
      await expect(
        queueRippleShiftApplyOffline({
          store,
          operationId: "op-stale-hash",
          tripId: TRIP_ID,
          request: {
            anchor_item_id: "item-midday",
            delta_minutes: 15,
            scope_leg_id: "leg-tokyo",
            scope_day_index: 2,
          },
          expectedPreviewInputHash: "0".repeat(64),
          clientCreatedAtIso: NOW_ISO,
        })
      ).rejects.toMatchObject({ code: "PREVIEW_HASH_MISMATCH" });

      // Live conflicts read helper returns deterministic evaluation
      const liveEval = await evaluateTripConflictsLocal({ store, tripId: TRIP_ID });
      expect(Array.isArray(liveEval.red_errors)).toBe(true);
      expect(Array.isArray(liveEval.yellow_warnings)).toBe(true);
    } finally {
      await db.closeAsync();
    }
  });

  it("applies B2 F4 surviving-visit wishlist reconciliation and B2 F2 segtr: transport budget effect without mutating InitialTargetBaseline", async () => {
    const { db, store } = await createReadyStore();
    try {
      // B2 F4: Place Senso-ji has TWO visits (ITEM_1_ID and ITEM_2_ID).
      // Deleting ONE visit must keep Wishlist status === "SCHEDULED"!
      await queueScheduleItemDeleteOffline({
        store,
        operationId: "op-del-visit-1",
        tripId: TRIP_ID,
        itemId: ITEM_1_ID,
        returnToBackup: true,
        clientCreatedAtIso: NOW_ISO,
      });
      const wlAfterFirstDelete = await store.listWishlistItemsForTrip(TRIP_ID);
      const wlAfterFirst = wlAfterFirstDelete.find((w) => w.id === WISHLIST_SENSOJI_ID);
      expect(wlAfterFirst?.data.schedule_status).toBe("SCHEDULED");
      expect((wlAfterFirst?.data.leg_assignments as Record<string, string>)["leg-tokyo"]).toBe(
        "SCHEDULED"
      );

      // Deleting the LAST remaining visit must transition Wishlist to UNSCHEDULED + BACKUP!
      await queueScheduleItemDeleteOffline({
        store,
        operationId: "op-del-visit-2",
        tripId: TRIP_ID,
        itemId: ITEM_2_ID,
        returnToBackup: true,
        clientCreatedAtIso: NOW_ISO,
      });
      const wlAfterLastDelete = await store.listWishlistItemsForTrip(TRIP_ID);
      const wlSenso = wlAfterLastDelete.find((w) => w.id === WISHLIST_SENSOJI_ID);
      expect(wlSenso?.data.schedule_status).toBe("UNSCHEDULED");
      expect((wlSenso?.data.leg_assignments as Record<string, string>)["leg-tokyo"]).toBe(
        "UNSCHEDULED"
      );
      expect(wlSenso?.data.priority).toBe("BACKUP");
    } finally {
      await db.closeAsync();
    }

    // B2 F2: Transport switch with known cost creates/updates segtr:<hash> without altering InitialTargetBaseline or actual spend
    const { db: db2, store: store2 } = await createReadyStore();
    try {
      const budgetBefore = await store2.getTripBudgetForTrip(TRIP_ID);
      expect(budgetBefore?.data.initial_target_baseline_minor).toBe("100000");
      expect(budgetBefore?.data.actual_spending_total_minor).toBe("5000");

      const switchReq = {
        from_item_id: "item-morning",
        to_item_id: "item-midday",
        planned_mode: "PUBLIC_TRANSIT" as const,
        new_mode: "TAXI" as const,
        new_duration_minutes: 10,
        new_cost_minor: "2500",
        new_cost_currency: "JPY",
      };
      const prev = await previewTransportSwitchLocal({
        store: store2,
        tripId: TRIP_ID,
        request: switchReq,
      });
      expect(prev.can_apply).toBe(true);
      await queueTransportSwitchOffline({
        store: store2,
        operationId: "op-switch-budget",
        tripId: TRIP_ID,
        request: switchReq,
        expectedPreviewInputHash: prev.preview_input_hash,
        clientCreatedAtIso: NOW_ISO,
      });

      const budgetAfter = await store2.getTripBudgetForTrip(TRIP_ID);
      expect(budgetAfter?.data.initial_target_baseline_minor).toBe("100000");
      expect(budgetAfter?.data.actual_spending_total_minor).toBe("5000");
      const estimates = budgetAfter?.data.estimates as Array<Record<string, unknown>>;
      const expectedSegKey = segmentTransportEstimateKey("item-morning", "item-midday");
      const segLine = estimates.find((l) => l.estimate_key === expectedSegKey);
      expect(segLine).toBeDefined();
      expect(segLine?.converted_trip_minor).toBe("2500");
      // Unbooked estimates: food (20000) + carved local transit (3000 - 500 = 2500) + new segtr taxi (2500) = 25000;
      // Confirmed booking (bk-shinkansen) = 15000; combined CurrentForecast = 40000!
      expect(budgetAfter?.data.unbooked_estimates_minor).toBe("25000");
      expect(budgetAfter?.data.confirmed_bookings_minor).toBe("15000");
      expect(budgetAfter?.data.current_forecast_total_minor).toBe("40000");
    } finally {
      await db2.closeAsync();
    }
  });

  it("matches backend Python preview_input_hash byte-for-byte on cancel & boundaries and enforces B3-F2, B3-F5, Archive-vs-Trash, and offline clock Start gate", async () => {
    const doneHistoryId = "77777777-7777-4777-8777-777777777795";
    const futurePlannedId = "77777777-7777-4777-8777-777777777796";
    const futureSkippedHbItemId = "77777777-7777-4777-8777-777777777797";
    const futureHbBookingId = "88888888-8888-4888-8888-888888888895";

    const activeNow = "2026-06-02T12:00:00Z";
    const { db, store, snapshot } = await createReadyStore({
      tripOverrides: {
        status: "ACTIVE",
        start_at_utc: "2026-06-01T00:00:00Z",
        end_at_utc: "2026-06-05T14:00:00Z",
        version: 4,
      },
      bookings: [
        {
          id: futureHbBookingId,
          plan_id: PLAN_ID,
          trip_id: TRIP_ID,
          scope_id: SCOPE_ID,
          booking_key: "bk-future-hb",
          title: "Future HardBooking Flight",
          is_hard_booking: true,
          target_kind: "LEG",
          target_id: "leg-tokyo",
          scheduled_day: 5,
          time_basis: "FIXED_INSTANT",
          start_utc: "2026-06-05T02:00:00Z",
          end_utc: "2026-06-05T04:00:00Z",
          local_date: "2026-06-05",
          local_time: "11:00:00",
          iana_timezone: "Asia/Tokyo",
          duration_minutes: 120,
          check_in_buffer_minutes: 30,
          provider_name: "ANA",
          confirmation_ref_redacted: "***7777",
          source_amount_minor: "25000",
          source_currency: "JPY",
          converted_trip_minor: "25000",
          trip_currency: "JPY",
          free_cancellation_deadline_utc: "2026-06-01T00:00:00Z",
          place_id: null,
          notes: "",
          status: "ACTIVE",
          version: 1,
          deleted_at: null,
        },
      ],
      scheduleItems: [
        {
          id: doneHistoryId,
          plan_id: PLAN_ID,
          trip_id: TRIP_ID,
          scope_id: SCOPE_ID,
          item_key: "item-done-history",
          sort_order: 0,
          title: "Completed Past Visit",
          kind: "SINGLE_PLACE",
          fixity: "FLEXIBLE",
          execution_status: "DONE",
          plan_status: "SCHEDULED",
          leg_key: "leg-tokyo",
          day_trip_key: null,
          day_index: 1,
          time_basis: "FIXED_INSTANT",
          start_utc: "2026-06-01T02:00:00Z",
          end_utc: "2026-06-01T03:00:00Z",
          local_date: "2026-06-01",
          local_time: "11:00:00",
          iana_timezone: "Asia/Tokyo",
          duration_minutes: 60,
          booking_id: null,
          booking_key: null,
          version: 2,
          deleted_at: null,
        },
        {
          id: futurePlannedId,
          plan_id: PLAN_ID,
          trip_id: TRIP_ID,
          scope_id: SCOPE_ID,
          item_key: "item-future-planned",
          sort_order: 1,
          title: "Future Planned Museum",
          kind: "SINGLE_PLACE",
          fixity: "FLEXIBLE",
          execution_status: "PLANNED",
          plan_status: "SCHEDULED",
          leg_key: "leg-tokyo",
          day_trip_key: null,
          day_index: 4,
          time_basis: "FIXED_INSTANT",
          start_utc: "2026-06-04T02:00:00Z",
          end_utc: "2026-06-04T03:00:00Z",
          local_date: "2026-06-04",
          local_time: "11:00:00",
          iana_timezone: "Asia/Tokyo",
          duration_minutes: 60,
          booking_id: null,
          booking_key: null,
          version: 1,
          deleted_at: null,
        },
        {
          // B3-F2: SKIPPED schedule item linked to future ACTIVE HardBooking MUST STILL BLOCK shortening!
          id: futureSkippedHbItemId,
          plan_id: PLAN_ID,
          trip_id: TRIP_ID,
          scope_id: SCOPE_ID,
          item_key: "item-skipped-hb",
          sort_order: 2,
          title: "Future HardBooking Flight",
          kind: "SINGLE_PLACE",
          fixity: "HARD_BOOKING",
          execution_status: "SKIPPED",
          plan_status: "SCHEDULED",
          leg_key: "leg-tokyo",
          day_trip_key: null,
          day_index: 5,
          time_basis: "FIXED_INSTANT",
          start_utc: "2026-06-05T02:00:00Z",
          end_utc: "2026-06-05T04:00:00Z",
          local_date: "2026-06-05",
          local_time: "11:00:00",
          iana_timezone: "Asia/Tokyo",
          duration_minutes: 120,
          booking_id: futureHbBookingId,
          booking_key: "bk-future-hb",
          version: 1,
          deleted_at: null,
        },
      ],
      materializedEvents: [
        {
          item_id: "item-done-history",
          leg_key: "leg-tokyo",
          time_basis: "FIXED_INSTANT",
          day_index: 1,
          local_date: "2026-06-01",
          local_time: "11:00:00",
          iana_timezone: "Asia/Tokyo",
          duration_minutes: 60,
          utc_instant: "2026-06-01T02:00:00Z",
          offset_at_confirmation_seconds: 32400,
          fold: 0,
          tzdb_version: "2025b",
          is_hard_booking: false,
          needs_review: false,
        },
      ],
      tripLodgings: [],
    });

    try {
      // 1. Byte-for-byte cancel preview_input_hash parity against real Python compute_cancel_impact
      const tripView = (await store.listVisibleTrips()).find((t) => t.id === TRIP_ID)!;
      const bks = (await store.listBookingsForTrip(TRIP_ID)).data!;
      const sis = (await store.listScheduleItemsForTrip(TRIP_ID)).data!;
      const cls = (await store.listChecklistItemsForTrip(TRIP_ID)).data!;
      const localCancel = computeCancelImpactLocal({
        trip: tripView,
        bookings: bks,
        scheduleItems: sis,
        checklistItems: cls,
        budget: null,
        nowUtcIso: activeNow,
      });
      const pyCancel = computeBackendLifecycleImpact({
        mode: "cancel",
        nowUtc: activeNow,
        trip: snapshot.items[0] as unknown as Record<string, unknown>,
        plan: snapshot.trip_plans![0] as unknown as Record<string, unknown>,
        bookings: snapshot.bookings as unknown as Array<Record<string, unknown>>,
        scheduleItems: snapshot.schedule_items as unknown as Array<Record<string, unknown>>,
        checklistItems: snapshot.checklist_items as unknown as Array<Record<string, unknown>>,
      });
      expect(localCancel.preview_input_hash).toBe(pyCancel.preview_input_hash);
      expect(localCancel.requires_hard_booking_acknowledgement).toBe(true);

      // 2. B3-F2: ACTIVE shortening past SKIPPED future HardBooking -> BLOCKED & byte-identical hash with Python!
      const localShorten = await previewTripBoundariesLocal({
        store,
        tripId: TRIP_ID,
        proposed: { end_at_utc: "2026-06-03T14:00:00Z" },
        nowUtcIso: activeNow,
      });
      const pyShorten = computeBackendLifecycleImpact({
        mode: "boundaries",
        nowUtc: activeNow,
        trip: snapshot.items[0] as unknown as Record<string, unknown>,
        plan: snapshot.trip_plans![0] as unknown as Record<string, unknown>,
        bookings: snapshot.bookings as unknown as Array<Record<string, unknown>>,
        scheduleItems: snapshot.schedule_items as unknown as Array<Record<string, unknown>>,
        lodgings: [],
        proposed: { end_at_utc: "2026-06-03T14:00:00Z" },
      });
      expect(localShorten.can_apply).toBe(false);
      expect(localShorten.blocking_reasons).toEqual([
        "ACTIVE_TRIP_END_SHORTEN_BLOCKED_BY_HARD_BOOKING",
      ]);
      expect(localShorten.protected_hard_booking_ids).toEqual([futureHbBookingId]);
      // B3-F5: item-done-history MUST NOT appear in out_of_range_schedule_item_ids or affected_materialized_event_ids!
      expect(localShorten.out_of_range_schedule_item_ids).not.toContain(doneHistoryId);
      expect(localShorten.affected_materialized_event_ids).not.toContain("item-done-history");
      expect(localShorten.preview_input_hash).toBe(pyShorten.preview_input_hash);

      // 3. ACTIVE start immutability check + byte-identical hash with Python!
      const localStartMut = computeBoundariesImpactLocal({
        trip: tripView,
        plan: await store.getTripPlanForTrip(TRIP_ID),
        bookings: bks,
        scheduleItems: sis,
        lodgings: [],
        proposed: { start_at_utc: "2026-06-01T10:00:00Z" },
        providedFields: new Set(["start_at_utc"]),
        nowUtcIso: activeNow,
      });
      const pyStartMut = computeBackendLifecycleImpact({
        mode: "boundaries",
        nowUtc: activeNow,
        trip: snapshot.items[0] as unknown as Record<string, unknown>,
        plan: snapshot.trip_plans![0] as unknown as Record<string, unknown>,
        bookings: snapshot.bookings as unknown as Array<Record<string, unknown>>,
        scheduleItems: snapshot.schedule_items as unknown as Array<Record<string, unknown>>,
        lodgings: [],
        proposed: { start_at_utc: "2026-06-01T10:00:00Z" },
      });
      expect(localStartMut.can_apply).toBe(false);
      expect(localStartMut.blocking_reasons).toContain("ACTIVE_TRIP_START_IMMUTABLE");
      // B3-F5: DONE history at 2026-06-01T02:00Z is NOT marked out-of-range even when start shifts to 10:00Z!
      expect(localStartMut.out_of_range_schedule_item_ids).not.toContain(doneHistoryId);
      expect(localStartMut.affected_materialized_event_ids).not.toContain("item-done-history");
      expect(localStartMut.preview_input_hash).toBe(pyStartMut.preview_input_hash);
    } finally {
      await db.closeAsync();
    }

    // 4. Offline Start gate (UNVERIFIED_OFFLINE_CLOCK & >24h early) + Archive vs expired 30-day Trash restore
    const { db: db2, store: store2 } = await createReadyStore({
      extraTrips: [
        {
          id: "22222222-2222-4222-8222-222222222230",
          scope_id: tripScopeId("22222222-2222-4222-8222-222222222230"),
          title: "Expired Trash Trip",
          destination_summary: "Fukuoka",
          notes: "",
          base_currency: "JPY",
          expected_travelers: 1,
          mode: "PLANNING",
          status: "PLANNING",
          previous_status: null,
          start_at_utc: "2026-08-01T00:00:00Z",
          end_at_utc: "2026-08-05T00:00:00Z",
          start_timezone: "Asia/Tokyo",
          end_timezone: "Asia/Tokyo",
          alert_settings: { ...DEFAULT_TRIP_ALERT_SETTINGS },
          version: 2,
          created_at: "2026-04-01T00:00:00Z",
          updated_at: "2026-04-15T00:00:00Z",
          deleted_at: "2026-04-15T00:00:00Z", // > 30 days before 2026-06-01
        },
      ],
    });
    try {
      await expect(
        queueTripActivateOffline({
          store: store2,
          operationId: "op-act-unanchored",
          tripId: TRIP_ID,
          clock: { anchorState: "UNANCHORED_OFFLINE", trustedNowUtcIso: NOW_ISO },
          clientCreatedAtIso: NOW_ISO,
        })
      ).rejects.toMatchObject({ code: "UNVERIFIED_OFFLINE_CLOCK" });

      await expect(
        queueTripActivateOffline({
          store: store2,
          operationId: "op-act-too-early",
          tripId: TRIP_ID,
          clock: { anchorState: "ANCHORED", trustedNowUtcIso: "2026-05-30T00:00:00Z" },
          clientCreatedAtIso: NOW_ISO,
        })
      ).rejects.toMatchObject({ code: "ACTIVATION_WINDOW_NOT_OPEN" });

      // Expired 30-day Trash fails closed with TRASH_RETENTION_EXPIRED
      await expect(
        queueTripRestoreOffline({
          store: store2,
          operationId: "op-restore-expired",
          tripId: "22222222-2222-4222-8222-222222222230",
          restoreKind: "TRASH",
          nowUtcIso: NOW_ISO,
          clientCreatedAtIso: NOW_ISO,
        })
      ).rejects.toMatchObject({ code: "TRASH_RETENTION_EXPIRED" });

      // Wrong restore_kind (ARCHIVE on trashed trip) fails closed
      await expect(
        queueTripRestoreOffline({
          store: store2,
          operationId: "op-restore-wrong-kind",
          tripId: "22222222-2222-4222-8222-222222222230",
          restoreKind: "ARCHIVE",
          nowUtcIso: NOW_ISO,
          clientCreatedAtIso: NOW_ISO,
        })
      ).rejects.toMatchObject({ code: "INVALID_RESTORE_KIND" });
    } finally {
      await db2.closeAsync();
    }
  });
});
