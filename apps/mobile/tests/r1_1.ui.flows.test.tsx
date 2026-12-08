/**
 * R1.1-B6 host RNTL interaction, canonical backend DTO, and Python canonicalizer verification
 * across all 8 native R1.1 screens:
 * - ExploreRoutesScreen (empty, create offline, anchor/delete, EC-01.1 known route)
 * - CandidateRouteEditorScreen (0-night stop, meta/stop/transit/day-trip/cost-line, all 5 structural commands)
 * - RouteCompareScreen (comparison matrix vs Anchor including overlap_lodging_minor, blocked vs complete finalize)
 * - TripPlanScreen (authoritative wire keys, NeedsReview OPEN-only, Three-View Budget converted_trip_minor,
 *   UNSET->SET baseline, estimate upsert, AddDayTrip & ScheduleDayTrip, DST resolution + HardBooking conflict
 *   confirmation materialization, Return to Exploring)
 * - StructurePreviewScreen (offline finalized plan writable on same UUID, standalone affected_hard_booking_item_ids
 *   merged into decisions, blocking disable, 409 REPREVIEW_REQUIRED Re-apply & Discard)
 * - TransitComparatorScreen (real endpoint coordinates from local Places vs unavailable banner, transit_key)
 * - TripWishlistScreen (authoritative leg_key filtering, repeated-city sharing, leg_assignments map,
 *   Expand Day-Trip search, opening_hours note override, priority toggle, empty remove payload)
 * - AddPlaceScreen (>=400ms debounce & >=3 chars, provider place_snapshot single-op flow, 100m duplicate
 *   string-coord parsing + cross-city isolation Kyoto vs Tokyo, 503/offline manual fallback)
 * - ProtectedRouteGate fail-closed check under LOCKED_REAUTH_REQUIRED
 */

import React from "react";
import { SafeAreaInsetsContext } from "react-native-safe-area-context";
import { notifyManager, QueryClient } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react-native";

jest.mock("expo-router", () => ({
  useRouter: () => ({
    push: jest.fn(),
    replace: jest.fn(),
    back: jest.fn(),
  }),
  useLocalSearchParams: () => ({}),
}));

jest.mock("expo-linking", () => ({
  getInitialURL: jest.fn(async () => null),
  addEventListener: jest.fn(() => ({ remove: jest.fn() })),
}));

import { AppProviders } from "@/bootstrap/providers";
import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { CandidateRouteEditorScreen } from "@/features/explore/screens/CandidateRouteEditorScreen";
import { ExploreRoutesScreen } from "@/features/explore/screens/ExploreRoutesScreen";
import { RouteCompareScreen } from "@/features/explore/screens/RouteCompareScreen";
import { AddPlaceScreen } from "@/features/places/screens/AddPlaceScreen";
import { TripWishlistScreen } from "@/features/places/screens/TripWishlistScreen";
import { StructurePreviewScreen } from "@/features/plan/screens/StructurePreviewScreen";
import { TransitComparatorScreen } from "@/features/plan/screens/TransitComparatorScreen";
import { TripPlanScreen } from "@/features/plan/screens/TripPlanScreen";
import { evaluateCandidateRouteLocally } from "@/features/r1_1/shared";
import {
  clearPendingStructureDraft,
  getPendingStructureDraft,
} from "@/features/r1_1/structureDraftBridge";
import { SyncConflictScreen } from "@/features/trips/screens/SyncConflictScreen";
import { ApiProblemError, ApiTransportError } from "@/platform/api/errors";
import { persistAuthLockMarkerAtomically } from "@/platform/security/startupBootstrap";
import { tripScopeId, ZERO_CURSOR } from "@/platform/sync/cursor";
import type { PendingOperationRecord, SyncStore } from "@/platform/sync/syncStore";

import { assertAllPendingOperationsAcceptedByBackend } from "./helpers/backendCommandValidator";
import {
  type ActWarningGuard,
  createR1TestFixture,
  installActWarningGuard,
  makeDefaultBootstrapResponse,
  makeFreshAuthTokens,
  makeTestTripDto,
  makeUpsertSyncChange,
  type R1TestRuntimeFixture,
  TEST_MOBILE_CONFIG,
} from "./helpers/r1TestHarness";

beforeAll(() => {
  notifyManager.setNotifyFunction((callback) => {
    act(() => {
      callback();
    });
  });
});

afterAll(() => {
  notifyManager.setNotifyFunction((callback) => {
    callback();
  });
});

function createTestQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0 },
      mutations: { retry: false },
    },
  });
}

const TEST_SAFE_AREA = { top: 24, right: 0, bottom: 24, left: 0 };

function renderWithAppProviders(
  fixture: R1TestRuntimeFixture,
  ui: React.ReactElement,
  options?: { readonly initialOffline?: boolean }
) {
  return render(
    <SafeAreaInsetsContext.Provider value={TEST_SAFE_AREA}>
      <AppProviders
        config={TEST_MOBILE_CONFIG}
        apiClient={fixture.apiClient}
        authClient={fixture.authClient}
        tokenStore={fixture.tokenStore}
        keyVault={fixture.keyVault}
        fileSystem={fixture.fileSystem}
        cipher={fixture.cipher}
        localDb={fixture.localDb}
        connectivityMonitor={fixture.connectivityMonitor}
        initialOffline={options?.initialOffline ?? true}
        queryClient={createTestQueryClient()}
        openAccountStorage={fixture.openAccountStorage}
        wipeAccountStorage={fixture.wipeAccountStorage}
      >
        {ui}
      </AppProviders>
    </SafeAreaInsetsContext.Provider>
  );
}

async function readPendingOps(
  fixture: R1TestRuntimeFixture,
  accountId = "acct-r1-alpha"
): Promise<PendingOperationRecord[]> {
  let ops: PendingOperationRecord[] = [];
  await fixture.seedLocalAccountData(accountId, async (store) => {
    ops = await store.listAllPendingOperations();
  });
  return ops;
}

/**
 * Seeds an authenticated account using EXACT canonical backend `to_sync_dto()` shapes
 * (`leg_key`, `transit_key`, `from_leg_key`, `to_leg_key`, `day_trip_key`, `base_leg_key`,
 * `needs_review`, `estimates[].converted_trip_minor`, string coordinates, `leg_assignments` map,
 * `opening_hours: { note }`, `overlap_lodging_minor`).
 */
async function seedAuthenticatedR11World(
  fixture: R1TestRuntimeFixture,
  extraSeed?: (store: SyncStore) => Promise<void>
): Promise<{
  readonly tripId: string;
  readonly routeCompleteId: string;
  readonly routeIncompleteId: string;
  readonly planId: string;
  readonly budgetId: string;
  readonly placeTokyoId: string;
  readonly placeOsakaId: string;
  readonly placeNikkoId: string;
}> {
  const fresh = makeFreshAuthTokens();
  await fixture.tokenStore.setAccessToken(fresh.accessToken);
  await fixture.tokenStore.setRefreshToken(fresh.refreshToken);
  await fixture.tokenStore.setActiveAccountId("acct-r1-alpha");

  const tripId = "11111111-1111-4111-8111-111111111111";
  const scopeId = tripScopeId(tripId);
  const routeCompleteId = "22222222-2222-4222-8222-222222222221";
  const routeIncompleteId = "22222222-2222-4222-8222-222222222222";
  const planId = "33333333-3333-4333-8333-333333333331";
  const budgetId = "44444444-4444-4444-8444-444444444441";
  const placeTokyoId = "55555555-5555-4555-8555-555555555551";
  const placeOsakaId = "55555555-5555-4555-8555-555555555553";
  const placeNikkoId = "55555555-5555-4555-8555-555555555552";

  const trip = makeTestTripDto({
    id: tripId,
    scope_id: scopeId,
    title: "Japan Golden Autumn",
    destination_summary: "Tokyo & Kyoto, Japan",
    base_currency: "JPY",
    expected_travelers: 2,
    status: "PLANNING",
    version: 1,
  });

  // Canonical StoredCandidateRoute.to_sync_dto()
  const completeRoute = {
    id: routeCompleteId,
    trip_id: tripId,
    scope_id: scopeId,
    title: "Classic Kansai Anchor",
    notes: "",
    is_anchor: true,
    version: 1,
    total_days: 5,
    expected_travelers: 2,
    main_stops: [
      {
        stop_key: "stop-1",
        position: 0,
        city_code: "TYO",
        country_code: "JP",
        timezone: "Asia/Tokyo",
        nights: 2,
        estimated_minor: "40000",
        overlap_lodging_minor: "5000",
        spend_tier: null,
        notes: "",
      },
      {
        stop_key: "stop-2",
        position: 1,
        city_code: "KYO",
        country_code: "JP",
        timezone: "Asia/Tokyo",
        nights: 0,
        estimated_minor: "0",
        overlap_lodging_minor: "0",
        spend_tier: null,
        notes: "Pass-through stop",
      },
      {
        stop_key: "stop-3",
        position: 2,
        city_code: "OSA",
        country_code: "JP",
        timezone: "Asia/Tokyo",
        nights: 2,
        estimated_minor: "30000",
        overlap_lodging_minor: "0",
        spend_tier: null,
        notes: "",
      },
    ],
    transits: [
      {
        transit_key: "tr-1",
        position: 0,
        from_stop_key: "stop-1",
        to_stop_key: "stop-2",
        status: "SPECIFIED",
        options: [],
        selected_option_id: null,
        estimated_minor: "14000",
        estimated_duration_minutes: 135,
        overnight_kind: "NONE",
        overnight_nights: 0,
        included_in_main_ticket: false,
      },
      {
        transit_key: "tr-2",
        position: 1,
        from_stop_key: "stop-2",
        to_stop_key: "stop-3",
        status: "SPECIFIED",
        options: [],
        selected_option_id: null,
        estimated_minor: "2000",
        estimated_duration_minutes: 30,
        overnight_kind: "NONE",
        overnight_nights: 0,
        included_in_main_ticket: false,
      },
    ],
    day_trips: [
      {
        day_trip_key: "dt-uji",
        base_stop_key: "stop-1",
        city_code: "NIKKO",
        country_code: "JP",
        estimated_minor: "4000",
        notes: "",
      },
    ],
    start_boundary: { location_code: "SGN", country_code: "VN", timezone: "Asia/Ho_Chi_Minh" },
    end_boundary: { location_code: "SGN", country_code: "VN", timezone: "Asia/Ho_Chi_Minh" },
    cost_lines: [
      {
        line_key: "visa-jp",
        level: "COUNTRY_VISA",
        source_ref_id: "JP",
        category: "VISA_DOCS",
        unit_basis: "PER_PERSON",
        unit_amount_minor: "3000",
        unit_currency: "JPY",
        currency_registry_version: "iso4217-subset/v1",
        country_code: "JP",
        is_reentry_surcharge: false,
        included_in_main_ticket: false,
        fx_snapshot: {
          snapshot_key: "fx-1",
          base_currency: "JPY",
          quote_currency: "JPY",
          rate: "1",
          source_type: "PROVIDER_REFERENCE",
          source_ref: "identity",
          observed_at_utc: "2026-12-01T00:00:00Z",
          rounding_mode: "ROUND_HALF_EVEN",
          currency_registry_version: "iso4217-subset/v1",
        },
        notes: "",
      },
    ],
    day_budget_contexts: [
      [1, "stop-1"],
      [2, "stop-1"],
      [3, "stop-2"],
      [4, "stop-3"],
      [5, "stop-3"],
    ],
    displaced_transits_needs_review: [],
    deleted_at: null,
    created_at: "2026-12-04T00:00:00Z",
    updated_at: "2026-12-04T00:00:00Z",
  };

  const incompleteRoute = {
    id: routeIncompleteId,
    trip_id: tripId,
    scope_id: scopeId,
    title: "Multi-Country Draft",
    notes: "",
    is_anchor: false,
    version: 1,
    total_days: 6,
    expected_travelers: 2,
    main_stops: [
      {
        stop_key: "s-a",
        position: 0,
        city_code: "TYO",
        country_code: "JP",
        timezone: "Asia/Tokyo",
        nights: 2,
        estimated_minor: null,
        overlap_lodging_minor: "0",
        spend_tier: null,
        notes: "",
      },
      {
        stop_key: "s-b",
        position: 1,
        city_code: "SEL",
        country_code: "KR",
        timezone: "Asia/Seoul",
        nights: 2,
        estimated_minor: "35000",
        overlap_lodging_minor: "0",
        spend_tier: null,
        notes: "",
      },
      {
        stop_key: "s-c",
        position: 2,
        city_code: "OSA",
        country_code: "JP",
        timezone: "Asia/Tokyo",
        nights: 1,
        estimated_minor: "25000",
        overlap_lodging_minor: "0",
        spend_tier: null,
        notes: "",
      },
    ],
    transits: [
      {
        transit_key: "tr-a",
        position: 0,
        from_stop_key: "s-a",
        to_stop_key: "s-b",
        status: "UNSPECIFIED",
        options: [],
        selected_option_id: null,
        estimated_minor: null,
        estimated_duration_minutes: null,
        overnight_kind: "NONE",
        overnight_nights: 0,
        included_in_main_ticket: false,
      },
      {
        transit_key: "tr-b",
        position: 1,
        from_stop_key: "s-b",
        to_stop_key: "s-c",
        status: "SPECIFIED",
        options: [],
        selected_option_id: null,
        estimated_minor: "22000",
        estimated_duration_minutes: 110,
        overnight_kind: "NONE",
        overnight_nights: 0,
        included_in_main_ticket: false,
      },
    ],
    day_trips: [],
    start_boundary: null,
    end_boundary: null,
    cost_lines: [],
    day_budget_contexts: [],
    displaced_transits_needs_review: [],
    deleted_at: null,
    created_at: "2026-12-04T00:00:00Z",
    updated_at: "2026-12-04T00:00:00Z",
  };

  // Canonical StoredTripPlan.to_sync_dto() — leg_key, transit_key, from_leg_key, to_leg_key,
  // boundary_key, day_trip_key, base_leg_key, needs_review (OPEN & RESOLVED)
  const planDto = {
    id: planId,
    trip_id: tripId,
    scope_id: scopeId,
    source_candidate_route_id: routeCompleteId,
    plan_revision: 2,
    rule_set_version: "route-rules/v1",
    total_days: 6,
    expected_travelers: 2,
    time_basis: "RELATIVE_DAY",
    trip_start_date: null,
    start_boundary: { location_code: "SGN", country_code: "VN", timezone: "Asia/Ho_Chi_Minh" },
    end_boundary: { location_code: "SGN", country_code: "VN", timezone: "Asia/Ho_Chi_Minh" },
    legs: [
      {
        leg_key: "leg-tyo-1",
        position: 0,
        city_code: "TYO",
        country_code: "JP",
        timezone: "Asia/Tokyo",
        start_day: 1,
        end_day: 3,
        nights: 2,
        requires_lodging: true,
        started: false,
        estimated_minor: "40000",
        source_stop_key: "stop-1",
      },
      {
        leg_key: "leg-osa-2",
        position: 1,
        city_code: "OSA",
        country_code: "JP",
        timezone: "Asia/Tokyo",
        start_day: 3,
        end_day: 5,
        nights: 2,
        requires_lodging: true,
        started: false,
        estimated_minor: "30000",
        source_stop_key: "stop-3",
      },
      {
        leg_key: "leg-tyo-3",
        position: 2,
        city_code: "TYO",
        country_code: "JP",
        timezone: "Asia/Tokyo",
        start_day: 5,
        end_day: 6,
        nights: 1,
        requires_lodging: true,
        started: false,
        estimated_minor: "20000",
        source_stop_key: null,
      },
    ],
    inter_leg_transits: [
      {
        transit_key: "transit-1",
        position: 0,
        from_leg_key: "leg-tyo-1",
        to_leg_key: "leg-osa-2",
        status: "SPECIFIED",
        selected_option_id: "opt-rail",
        estimated_minor: "14500",
        estimated_duration_minutes: 150,
        overnight_kind: "NONE",
        overnight_nights: 0,
        departure_day: null,
        departure_minute_of_day: null,
        started: false,
        included_in_main_ticket: false,
        options: [
          {
            option_id: "opt-rail",
            label: "Shinkansen Nozomi",
            mode: "TRAIN",
            estimated_minor: "14500",
            door_to_door_buffer_minutes: 30,
            overnight_kind: "NONE",
            overnight_nights: 0,
            included_in_main_ticket: false,
            pricing_basis: "PER_PERSON",
            vehicle_capacity: null,
            participant_ids: [],
            segments: [
              {
                segment_id: "seg-1",
                origin_code: "TYO",
                destination_code: "OSA",
                mode: "TRAIN",
                duration_minutes: 150,
                waypoints: [
                  {
                    waypoint_id: "wp-1",
                    city_code: "NGO",
                    country_code: "JP",
                    layover_minutes: 5,
                    transit_hotel_night: false,
                  },
                ],
              },
            ],
          },
          {
            option_id: "opt-bus",
            label: "Overnight Highway Bus",
            mode: "BUS",
            estimated_minor: "6500",
            door_to_door_buffer_minutes: 20,
            overnight_kind: "ON_TRANSPORT",
            overnight_nights: 1,
            included_in_main_ticket: false,
            pricing_basis: "PER_PERSON",
            vehicle_capacity: null,
            participant_ids: [],
            segments: [
              {
                segment_id: "seg-b1",
                origin_code: "TYO",
                destination_code: "OSA",
                mode: "BUS",
                duration_minutes: 480,
                waypoints: [],
              },
            ],
          },
        ],
      },
      {
        transit_key: "transit-2",
        position: 1,
        from_leg_key: "leg-osa-2",
        to_leg_key: "leg-tyo-3",
        status: "SPECIFIED",
        selected_option_id: "opt-return",
        estimated_minor: "14500",
        estimated_duration_minutes: 150,
        overnight_kind: "NONE",
        overnight_nights: 0,
        departure_day: null,
        departure_minute_of_day: null,
        started: false,
        included_in_main_ticket: false,
        options: [],
      },
    ],
    boundary_transits: [
      {
        boundary_key: "bt-start",
        boundary_kind: "START",
        from_location_code: "SGN",
        to_location_code: "TYO",
        leg_key: "leg-tyo-1",
        status: "SPECIFIED",
        options: [],
        selected_option_id: null,
        departure_day: 1,
      },
    ],
    day_trips: [
      {
        day_trip_key: "dt-nikko",
        base_leg_key: "leg-tyo-1",
        city_code: "NIKKO",
        country_code: "JP",
        scheduled_day: 2,
        return_minute_of_day: 1080,
        place_ids: [],
        estimated_minor: "5000",
        notes: "",
      },
    ],
    bookings: [
      {
        booking_id: "bk-osa-hotel",
        title: "Osaka Namba Hotel",
        is_hard_booking: true,
        target_kind: "LEG",
        target_id: "leg-osa-2",
        scheduled_day: 3,
        status: "ACTIVE",
      },
    ],
    schedule_items: [],
    needs_review: [
      {
        entry_key: "nr-open-1",
        source_kind: "TRANSIT",
        source_id: "tr-old",
        reason: "BROKEN_TRANSIT_PARKED",
        original_target_id: "leg-old",
        resolution_status: "OPEN",
        resolved_at: null,
      },
      {
        entry_key: "nr-resolved-2",
        source_kind: "BOOKING",
        source_id: "bk-old",
        reason: "REATTACHED",
        original_target_id: "leg-old",
        resolution_status: "RESOLVED",
        resolved_at: "2026-12-03T12:00:00Z",
      },
    ],
    wishlist_place_ids: [],
    materialized_events: [],
    created_at: "2026-12-04T00:00:00Z",
    updated_at: "2026-12-04T00:00:00Z",
  };

  // Canonical StoredTripBudgetState.to_sync_dto() — estimates[].converted_trip_minor + totals
  const budgetDto = {
    id: budgetId,
    trip_id: tripId,
    scope_id: scopeId,
    trip_currency: "JPY",
    currency_registry_version: "iso4217-subset/v1",
    version: 1,
    initial_target_budget_status: "UNSET",
    initial_target_budget_minor: null,
    initial_target_budget_amount: null,
    initial_target_budget_set_at: null,
    forecast_revision: 2,
    current_forecast_total_minor: "70000",
    current_forecast_total_amount: "70000",
    actual_spending_total_minor: "0",
    actual_spending_total_amount: "0",
    forecast_vs_baseline_delta_minor: null,
    forecast_vs_baseline_delta_amount: null,
    estimates: [
      {
        estimate_key: "est-lodging",
        level: "TRIP_LEVEL",
        source_ref_id: "trip",
        category: "LODGING",
        source_amount_minor: "70000",
        source_currency: "JPY",
        currency_registry_version: "iso4217-subset/v1",
        fx_snapshot_id: "77777777-7777-4777-8777-777777777771",
        converted_trip_minor: "70000",
        included_in_main_ticket: false,
        country_code: null,
        is_reentry_surcharge: null,
        is_active: true,
        notes: "",
      },
    ],
    revisions: [],
    created_at: "2026-12-04T00:00:00Z",
    updated_at: "2026-12-04T00:00:00Z",
  };

  // Canonical StoredPlace.to_sync_dto() — decimal string coordinates, { note } opening_hours
  const placeTokyo = {
    id: placeTokyoId,
    display_name: "Senso-ji Temple",
    native_name: "浅草寺",
    normalized_name: "senso ji temple",
    city: "Tokyo",
    city_key: "tokyo",
    country_code: "JP",
    iana_timezone: "Asia/Tokyo",
    address: "2-3-1 Asakusa, Taito, Tokyo",
    category: "TEMPLE",
    source_type: "PROVIDER_GEOAPIFY",
    source_ref: "geoapify:sensoji-seed",
    attribution_text: "© Geoapify · © OpenStreetMap contributors",
    is_verified: true,
    latitude: "35.7148",
    longitude: "139.7967",
    opening_hours: { note: "Daily 06:00-17:00" },
    observed_at_utc: "2026-12-04T00:00:00Z",
    expires_at_utc: null,
    notes: "",
    version: 1,
    deleted_at: null,
    created_at: "2026-12-04T00:00:00Z",
    updated_at: "2026-12-04T00:00:00Z",
  };

  const placeOsaka = {
    id: placeOsakaId,
    display_name: "Dotonbori Canal",
    native_name: "道頓堀",
    normalized_name: "dotonbori canal",
    city: "Osaka",
    city_key: "osaka",
    country_code: "JP",
    iana_timezone: "Asia/Tokyo",
    address: "Chuo Ward, Osaka",
    category: "SIGHTSEEING",
    source_type: "PROVIDER_GEOAPIFY",
    source_ref: "geoapify:dotonbori-seed",
    attribution_text: "© Geoapify · © OpenStreetMap contributors",
    is_verified: true,
    latitude: "34.6687",
    longitude: "135.5013",
    opening_hours: { is_24_7: true },
    observed_at_utc: "2026-12-04T00:00:00Z",
    expires_at_utc: null,
    notes: "",
    version: 1,
    deleted_at: null,
    created_at: "2026-12-04T00:00:00Z",
    updated_at: "2026-12-04T00:00:00Z",
  };

  const placeNikko = {
    id: placeNikkoId,
    display_name: "Toshogu Shrine",
    native_name: null,
    normalized_name: "toshogu shrine",
    city: "Nikko",
    city_key: "nikko",
    country_code: "JP",
    iana_timezone: "Asia/Tokyo",
    address: "2301 Sannai, Nikko",
    category: "SHRINE",
    source_type: "MANUAL_USER",
    source_ref: null,
    attribution_text: "User-entered place (Unverified)",
    is_verified: false,
    latitude: null,
    longitude: null,
    opening_hours: null,
    observed_at_utc: "2026-12-04T00:00:00Z",
    expires_at_utc: null,
    notes: "",
    version: 1,
    deleted_at: null,
    created_at: "2026-12-04T00:00:00Z",
    updated_at: "2026-12-04T00:00:00Z",
  };

  await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
    await store.saveAccountProfile(makeDefaultBootstrapResponse({ account_id: "acct-r1-alpha" }));
    await store.applyPullBatch({
      entitlementEvents: [],
      nextControlCursor: ZERO_CURSOR,
      nextCursor: "v2:200:10",
      changes: [
        makeUpsertSyncChange(trip, 1),
        {
          change_seq: 2,
          change_type: "UPSERT",
          cursor: "v2:200:2",
          entity_type: "candidate_route",
          entity_id: routeCompleteId,
          entity_version: 1,
          scope_id: scopeId,
          origin_operation_id: "op-seed-2",
          occurred_at: "2026-12-04T00:00:00Z",
          payload: completeRoute,
        },
        {
          change_seq: 3,
          change_type: "UPSERT",
          cursor: "v2:200:3",
          entity_type: "candidate_route",
          entity_id: routeIncompleteId,
          entity_version: 1,
          scope_id: scopeId,
          origin_operation_id: "op-seed-3",
          occurred_at: "2026-12-04T00:00:00Z",
          payload: incompleteRoute,
        },
        {
          change_seq: 4,
          change_type: "UPSERT",
          cursor: "v2:200:4",
          entity_type: "trip_plan",
          entity_id: planId,
          entity_version: 2,
          scope_id: scopeId,
          origin_operation_id: "op-seed-4",
          occurred_at: "2026-12-04T00:00:00Z",
          payload: planDto,
        },
        {
          change_seq: 5,
          change_type: "UPSERT",
          cursor: "v2:200:5",
          entity_type: "trip_budget",
          entity_id: budgetId,
          entity_version: 1,
          scope_id: scopeId,
          origin_operation_id: "op-seed-5",
          occurred_at: "2026-12-04T00:00:00Z",
          payload: budgetDto,
        },
        {
          change_seq: 6,
          change_type: "UPSERT",
          cursor: "v2:200:6",
          entity_type: "place",
          entity_id: placeTokyoId,
          entity_version: 1,
          scope_id: scopeId,
          origin_operation_id: "op-seed-6",
          occurred_at: "2026-12-04T00:00:00Z",
          payload: placeTokyo,
        },
        {
          change_seq: 7,
          change_type: "UPSERT",
          cursor: "v2:200:7",
          entity_type: "place",
          entity_id: placeOsakaId,
          entity_version: 1,
          scope_id: scopeId,
          origin_operation_id: "op-seed-7",
          occurred_at: "2026-12-04T00:00:00Z",
          payload: placeOsaka,
        },
        {
          change_seq: 8,
          change_type: "UPSERT",
          cursor: "v2:200:8",
          entity_type: "place",
          entity_id: placeNikkoId,
          entity_version: 1,
          scope_id: scopeId,
          origin_operation_id: "op-seed-8",
          occurred_at: "2026-12-04T00:00:00Z",
          payload: placeNikko,
        },
        {
          change_seq: 9,
          change_type: "UPSERT",
          cursor: "v2:200:9",
          entity_type: "wishlist_item",
          entity_id: "66666666-6666-4666-8666-666666666661",
          entity_version: 1,
          scope_id: scopeId,
          origin_operation_id: "op-seed-9",
          occurred_at: "2026-12-04T00:00:00Z",
          payload: {
            id: "66666666-6666-4666-8666-666666666661",
            trip_id: tripId,
            scope_id: scopeId,
            place_id: placeTokyoId,
            city_key: "tokyo",
            priority: "MUST_GO",
            leg_assignments: { "leg-tyo-1": "SCHEDULED" },
            opening_hours_override: null,
            notes: "",
            version: 1,
            deleted_at: null,
            created_at: "2026-12-04T00:00:00Z",
            updated_at: "2026-12-04T00:00:00Z",
          },
        },
        {
          change_seq: 10,
          change_type: "UPSERT",
          cursor: "v2:200:10",
          entity_type: "wishlist_item",
          entity_id: "66666666-6666-4666-8666-666666666662",
          entity_version: 1,
          scope_id: scopeId,
          origin_operation_id: "op-seed-10",
          occurred_at: "2026-12-04T00:00:00Z",
          payload: {
            id: "66666666-6666-4666-8666-666666666662",
            trip_id: tripId,
            scope_id: scopeId,
            place_id: placeNikkoId,
            city_key: "nikko",
            priority: "BACKUP",
            leg_assignments: {},
            opening_hours_override: null,
            notes: "",
            version: 1,
            deleted_at: null,
            created_at: "2026-12-04T00:00:00Z",
            updated_at: "2026-12-04T00:00:00Z",
          },
        },
      ],
    });
    if (extraSeed) {
      await extraSeed(store);
    }
  });

  return {
    tripId,
    routeCompleteId,
    routeIncompleteId,
    planId,
    budgetId,
    placeTokyoId,
    placeOsakaId,
    placeNikkoId,
  };
}

describe("R1.1-B6 native Explore, Plan, Preview, Transit, Wishlist, and Places RNTL suites", () => {
  let activeFixtures: R1TestRuntimeFixture[] = [];
  let actGuard: ActWarningGuard | null = null;

  const createTrackedFixture = (options?: Parameters<typeof createR1TestFixture>[0]) => {
    const f = createR1TestFixture(options);
    activeFixtures.push(f);
    return f;
  };

  beforeEach(() => {
    clearPendingStructureDraft();
    actGuard = installActWarningGuard();
  });

  afterEach(async () => {
    jest.useRealTimers();
    clearPendingStructureDraft();
    const toClean = activeFixtures;
    activeFixtures = [];
    for (const f of toClean) {
      await f.cleanup();
    }
    const guard = actGuard;
    actGuard = null;
    try {
      guard?.assertNoActWarnings();
    } finally {
      guard?.restore();
    }
  });

  it("validates Explore create/anchor/delete/known-route commands against the real Python backend canonicalizer", async () => {
    const fixture = createTrackedFixture({ initialOffline: true });
    const fresh = makeFreshAuthTokens();
    await fixture.tokenStore.setAccessToken(fresh.accessToken);
    await fixture.tokenStore.setRefreshToken(fresh.refreshToken);
    await fixture.tokenStore.setActiveAccountId("acct-r1-alpha");
    const tripId = "11111111-1111-4111-8111-111111111199";
    await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
      await store.saveAccountProfile(makeDefaultBootstrapResponse({ account_id: "acct-r1-alpha" }));
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:101:1",
        changes: [
          makeUpsertSyncChange(
            makeTestTripDto({ id: tripId, status: "EXPLORING", base_currency: "USD" }),
            1
          ),
        ],
      });
    });

    const onOpenRoute = jest.fn();
    const onOpenPlan = jest.fn();
    const view = renderWithAppProviders(
      fixture,
      <ExploreRoutesScreen
        tripId={tripId}
        onOpenRoute={onOpenRoute}
        onOpenPlan={onOpenPlan}
      />,
      { initialOffline: true }
    );

    await waitFor(() => {
      expect(screen.getByTestId("explore-empty-card")).toBeTruthy();
      expect(screen.getByTestId("explore-offline-chip")).toBeTruthy();
    });

    // 1. Create route #1 locally offline -> NO main_stops[].position
    fireEvent.press(screen.getByTestId("explore-create-route-toggle"));
    fireEvent.changeText(screen.getByTestId("explore-new-title-input"), "Hokkaido Roadtrip");
    fireEvent.press(screen.getByTestId("explore-create-route-submit"));

    await waitFor(() => {
      expect(onOpenRoute).toHaveBeenCalledTimes(1);
      expect(screen.getByText("Hokkaido Roadtrip")).toBeTruthy();
      expect(screen.getByText("[ANCHOR] Anchor")).toBeTruthy();
      expect(screen.getByText("[!] Incomplete estimate")).toBeTruthy();
      expect(screen.getByText("[...] Pending sync")).toBeTruthy();
    });

    // 2. Create route #2, set it as anchor (empty payload {}), then delete route #1 (empty payload {})
    fireEvent.press(screen.getByTestId("explore-create-route-toggle"));
    fireEvent.changeText(screen.getByTestId("explore-new-title-input"), "Kyushu Scenic");
    fireEvent.press(screen.getByTestId("explore-create-route-submit"));
    await waitFor(() => {
      expect(onOpenRoute).toHaveBeenCalledTimes(2);
      expect(screen.getByText("Kyushu Scenic")).toBeTruthy();
    });
    const route1Id = onOpenRoute.mock.calls[0]![0] as string;
    const route2Id = onOpenRoute.mock.calls[1]![0] as string;

    fireEvent.press(screen.getByTestId(`explore-set-anchor-${route2Id}`));
    await waitFor(
      () => {
        expect(screen.getByTestId(`explore-anchor-badge-${route2Id}`)).toBeTruthy();
      },
      { timeout: 4000 }
    );

    fireEvent.press(screen.getByTestId(`explore-delete-route-${route1Id}`));
    await waitFor(
      () => {
        expect({
          hasCard: Boolean(screen.queryByTestId(`explore-route-card-${route1Id}`)),
          err: screen.queryByTestId("explore-action-error-banner-summary")?.props
            .accessibilityLabel ?? null,
          loadErr: screen.queryByTestId("explore-load-error-banner-summary")?.props
            .accessibilityLabel ?? null,
        }).toEqual({ hasCard: false, err: null, loadErr: null });
      },
      { timeout: 4000 }
    );

    // 3. EC-01.1: "I already know my route" -> queues route.create + trip.start_known_route(candidate_route_id)
    fireEvent.press(screen.getByTestId("explore-known-route-toggle"));
    fireEvent.press(screen.getByTestId("explore-known-route-submit"));
    await waitFor(
      () => {
        expect(onOpenPlan).toHaveBeenCalledTimes(1);
      },
      { timeout: 4000 }
    );
    view.unmount();

    const ops = await readPendingOps(fixture);
    const cmdTypes = ops.map((o) => o.commandType);
    expect(cmdTypes).toEqual([
      "route.create",
      "route.create",
      "route.set_anchor",
      "route.delete",
      "route.create",
      "trip.start_known_route",
    ]);
    assertAllPendingOperationsAcceptedByBackend(ops);
  });

  it("includes overlap_lodging_minor in route comparisons, validates Route Editor mutations & structural commands, and makes an offline finalized plan writable", async () => {
    // Pure rollup regression check for P2 overlap_lodging_minor (10000 + 5000 = 15000)
    const overlapSummary = evaluateCandidateRouteLocally(
      {
        id: "22222222-2222-4222-8222-222222222288",
        version: 1,
        total_days: 3,
        expected_travelers: 1,
        main_stops: [
          {
            stop_key: "stop-1",
            position: 0,
            city_code: "TYO",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            nights: 2,
            estimated_minor: "10000",
            overlap_lodging_minor: "5000",
          },
        ],
        transits: [],
        day_trips: [],
        cost_lines: [],
      },
      "JPY"
    );
    expect(overlapSummary.rollup.groupTotalMinor).toBe(15000n);

    // Explicit OVERLAP_LODGING line covers overlap without double-counting
    const explicitOverlapSummary = evaluateCandidateRouteLocally(
      {
        id: "22222222-2222-4222-8222-222222222289",
        version: 1,
        total_days: 3,
        expected_travelers: 1,
        main_stops: [
          {
            stop_key: "stop-1",
            position: 0,
            city_code: "TYO",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            nights: 2,
            estimated_minor: "10000",
            overlap_lodging_minor: "5000",
          },
        ],
        transits: [],
        day_trips: [],
        cost_lines: [
          {
            line_key: "ovl-1",
            level: "DESTINATION_MAIN_STOP",
            source_ref_id: "stop-1",
            category: "OVERLAP_LODGING",
            unit_basis: "GROUP_FLAT",
            unit_amount_minor: "6000",
            unit_currency: "JPY",
            included_in_main_ticket: false,
            fx_snapshot: { rate: "1", observed_at_utc: "2026-12-01T00:00:00Z" },
          },
        ],
      },
      "JPY"
    );
    expect(explicitOverlapSummary.rollup.groupTotalMinor).toBe(16000n);

    const fixture = createTrackedFixture({ initialOffline: true });
    const world = await seedAuthenticatedR11World(fixture);
    const capturedStructCommands: Array<{
      readonly targetKind: "candidate_route" | "trip_plan";
      readonly command: Record<string, unknown>;
    }> = [];

    // 1. CandidateRouteEditorScreen: verify 0-night stop, mutations, and canonical structural commands
    const onOpenStruct = jest.fn(() => {
      const draft = getPendingStructureDraft();
      if (draft) {
        capturedStructCommands.push({ targetKind: draft.targetKind, command: draft.command });
      }
    });
    const editorView = renderWithAppProviders(
      fixture,
      <CandidateRouteEditorScreen
        tripId={world.tripId}
        routeId={world.routeCompleteId}
        onOpenStructurePreview={onOpenStruct}
      />,
      { initialOffline: true }
    );

    await waitFor(() => {
      expect(screen.getByTestId("route-editor-screen")).toBeTruthy();
      expect(screen.getByTestId("route-stop-zero-night-stop-2")).toBeTruthy();
      expect(screen.getByText("[OK] Complete")).toBeTruthy();
    });

    // Queue route.transit.upsert, route.cost_line.upsert, and route.day_trip.upsert sequentially
    fireEvent.press(screen.getByTestId("route-transit-specify-tr-1"));
    await waitFor(
      () => {
        expect(screen.getByTestId("route-editor-screen")).toBeTruthy();
      },
      { timeout: 4000 }
    );
    fireEvent.press(screen.getByTestId("route-cost-add-button"));
    await waitFor(
      () => {
        expect(screen.getByTestId("route-cost-line-line-2")).toBeTruthy();
      },
      { timeout: 4000 }
    );
    fireEvent.press(screen.getByTestId("route-daytrip-add-button"));
    await waitFor(
      () => {
        expect(screen.getByTestId("route-daytrip-row-dt-nara-2")).toBeTruthy();
      },
      { timeout: 4000 }
    );

    // Launch canonical CandidateInsertStop, CandidateReorderStops, CandidateRemoveStop, CandidateRemoveDayTrip
    fireEvent.press(screen.getByTestId("route-insert-stop-preview-button"));
    fireEvent.press(screen.getByTestId("route-stop-move-up-stop-2"));
    fireEvent.press(screen.getByTestId("route-stop-remove-stop-2"));
    fireEvent.press(screen.getByTestId("route-daytrip-remove-dt-uji"));

    await waitFor(() => {
      expect(onOpenStruct).toHaveBeenCalledTimes(4);
    });
    editorView.unmount();

    // 2. RouteCompareScreen on a fresh exploring trip (no server_trip_plans row yet!) ->
    //    finalize offline with real UUID plan_id, then IMMEDIATELY perform an offline structural edit!
    const offlineFixture = createTrackedFixture({ initialOffline: true });
    const fresh = makeFreshAuthTokens();
    await offlineFixture.tokenStore.setAccessToken(fresh.accessToken);
    await offlineFixture.tokenStore.setRefreshToken(fresh.refreshToken);
    await offlineFixture.tokenStore.setActiveAccountId("acct-r1-alpha");
    const offlineTripId = "11111111-1111-4111-8111-111111111177";
    const offlineRouteId = "22222222-2222-4222-8222-222222222277";
    await offlineFixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
      await store.saveAccountProfile(makeDefaultBootstrapResponse({ account_id: "acct-r1-alpha" }));
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:150:2",
        changes: [
          makeUpsertSyncChange(
            makeTestTripDto({
              id: offlineTripId,
              scope_id: tripScopeId(offlineTripId),
              status: "EXPLORING",
              base_currency: "JPY",
              expected_travelers: 2,
            }),
            1
          ),
          {
            change_seq: 2,
            change_type: "UPSERT",
            cursor: "v2:150:2",
            entity_type: "candidate_route",
            entity_id: offlineRouteId,
            entity_version: 1,
            scope_id: tripScopeId(offlineTripId),
            origin_operation_id: "op-off-2",
            occurred_at: "2026-12-04T00:00:00Z",
            payload: {
              id: offlineRouteId,
              trip_id: offlineTripId,
              scope_id: tripScopeId(offlineTripId),
              title: "Offline Finalize Route",
              notes: "",
              is_anchor: true,
              version: 1,
              total_days: 3,
              expected_travelers: 2,
              main_stops: [
                {
                  stop_key: "stop-1",
                  position: 0,
                  city_code: "TYO",
                  country_code: "JP",
                  timezone: "Asia/Tokyo",
                  nights: 2,
                  estimated_minor: "10000",
                  overlap_lodging_minor: "5000",
                  spend_tier: null,
                  notes: "",
                },
              ],
              transits: [],
              day_trips: [],
              start_boundary: {
                location_code: "SGN",
                country_code: "VN",
                timezone: "Asia/Ho_Chi_Minh",
              },
              end_boundary: {
                location_code: "SGN",
                country_code: "VN",
                timezone: "Asia/Ho_Chi_Minh",
              },
              cost_lines: [],
              day_budget_contexts: [
                [1, "stop-1"],
                [2, "stop-1"],
                [3, "stop-1"],
              ],
              displaced_transits_needs_review: [],
              deleted_at: null,
              created_at: "2026-12-04T00:00:00Z",
              updated_at: "2026-12-04T00:00:00Z",
            },
          },
        ],
      });
    });

    const onFinalized = jest.fn();
    const compareView = renderWithAppProviders(
      offlineFixture,
      <RouteCompareScreen tripId={offlineTripId} onFinalized={onFinalized} />,
      { initialOffline: true }
    );

    await waitFor(() => {
      expect(screen.getByTestId(`compare-route-card-${offlineRouteId}`)).toBeTruthy();
      // Group total reflects 10000 + 5000 overlap lodging = 15000 JPY!
      expect(screen.getByText(/Group total: 15000 JPY/)).toBeTruthy();
    });
    fireEvent.press(screen.getByTestId(`compare-finalize-button-${offlineRouteId}`));
    await waitFor(
      () => {
        expect(onFinalized).toHaveBeenCalledTimes(1);
      },
      { timeout: 4000 }
    );
    compareView.unmount();

    // Now open TripPlanScreen on that OFFLINE-FINALIZED trip and launch InsertTripLeg -> Preview -> Apply!
    let launchedPlanDraft = false;
    const planView = renderWithAppProviders(
      offlineFixture,
      <TripPlanScreen
        tripId={offlineTripId}
        onOpenStructurePreview={() => {
          launchedPlanDraft = true;
        }}
      />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(screen.getByTestId("trip-plan-screen")).toBeTruthy();
      expect(screen.getByTestId("plan-leg-row-stop-1")).toBeTruthy();
    });
    fireEvent.press(screen.getByTestId("plan-insert-leg-preview-button"));
    expect(launchedPlanDraft).toBe(true);
    const offlinePlanDraft = getPendingStructureDraft();
    expect(offlinePlanDraft).not.toBeNull();
    // Must be a real UUID, NOT "offline-plan-..."
    expect(offlinePlanDraft!.entityId).toMatch(
      /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i
    );
    planView.unmount();

    const onOfflineApplied = jest.fn();
    const previewOfflineView = renderWithAppProviders(
      offlineFixture,
      <StructurePreviewScreen
        tripId={offlineTripId}
        draft={offlinePlanDraft}
        onApplied={onOfflineApplied}
      />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(screen.getByTestId("structure-preview-screen")).toBeTruthy();
      expect(
        screen.getByTestId("structure-preview-apply-button").props.accessibilityState?.disabled
      ).toBe(false);
    });
    fireEvent.press(screen.getByTestId("structure-preview-apply-button"));
    await waitFor(
      () => {
        expect({
          called: onOfflineApplied.mock.calls.length,
          err: screen.queryByTestId("structure-preview-error-banner-summary")?.props
            .accessibilityLabel ?? null,
        }).toEqual({ called: 1, err: null });
      },
      { timeout: 4000 }
    );
    previewOfflineView.unmount();

    // Validate BOTH suites' captured commands + structural commands against real Python backend!
    const editorOps = await readPendingOps(fixture);
    const offlineOps = await readPendingOps(offlineFixture);
    expect(offlineOps.map((o) => o.commandType)).toEqual([
      "trip.finalize_route",
      "plan.structure.apply",
    ]);
    assertAllPendingOperationsAcceptedByBackend(editorOps, capturedStructCommands);
    assertAllPendingOperationsAcceptedByBackend(offlineOps);
  });

  it("decodes authoritative plan/budget DTOs, exposes AddDayTrip/ScheduleDayTrip, handles DST & HardBooking materialization flows, and validates all commands on backend", async () => {
    const fixture = createTrackedFixture({ initialOffline: false });
    const world = await seedAuthenticatedR11World(fixture);
    fixture.apiClient.executeSyncCommand.mockRejectedValue(
      new ApiTransportError("NETWORK_OFFLINE", "Keep queued for backend canonicalizer check")
    );

    // Mock 2-step DST + HardBooking conflict materialization preview
    fixture.apiClient.previewMaterializeTripDates
      .mockResolvedValueOnce({
        plan_id: world.planId,
        base_plan_revision: 2,
        trip_start_date: "2026-11-01",
        trip_end_date: "2026-11-06",
        tzdb_version: "2025b",
        rule_set_version: "time-01/v1",
        preview_hash: "a".repeat(64),
        preview_input_hash: "b".repeat(64),
        preview_token: "signed-mat-token-1",
        expires_at_utc: "2026-12-09T00:00:00Z",
        can_apply_directly: false,
        items: [
          {
            item_id: "sched-fold-1",
            day_index: 1,
            target_local_date: "2026-11-01",
            local_time: "01:30:00",
            iana_timezone: "America/New_York",
            target_basis: "FIXED_LOCAL",
            duration_minutes: 60,
            is_hard_booking: false,
            out_of_range: false,
            dst_status: "AMBIGUOUS_LOCAL_TIME",
            resolved_utc_instant: null,
            resolved_offset_seconds: null,
            requires_resolution: true,
            probe: null,
          },
        ],
        out_of_range_item_ids: [],
        unresolved_dst_item_ids: ["sched-fold-1"],
        hard_booking_conflict_ids: ["bk-osa-hotel"],
      })
      .mockResolvedValueOnce({
        plan_id: world.planId,
        base_plan_revision: 2,
        trip_start_date: "2026-11-01",
        trip_end_date: "2026-11-06",
        tzdb_version: "2025b",
        rule_set_version: "time-01/v1",
        preview_hash: "c".repeat(64),
        preview_input_hash: "d".repeat(64),
        preview_token: "signed-mat-token-2",
        expires_at_utc: "2026-12-09T00:00:00Z",
        can_apply_directly: false,
        items: [
          {
            item_id: "sched-fold-1",
            day_index: 1,
            target_local_date: "2026-11-01",
            local_time: "01:30:00",
            iana_timezone: "America/New_York",
            target_basis: "FIXED_LOCAL",
            duration_minutes: 60,
            is_hard_booking: false,
            out_of_range: false,
            dst_status: "AMBIGUOUS_LOCAL_TIME",
            resolved_utc_instant: "2026-11-01T05:30:00Z",
            resolved_offset_seconds: -14400,
            requires_resolution: false,
            probe: null,
          },
        ],
        out_of_range_item_ids: [],
        unresolved_dst_item_ids: [],
        hard_booking_conflict_ids: ["bk-osa-hotel"],
      });

    const capturedPlanCommands: Array<{
      readonly targetKind: "candidate_route" | "trip_plan";
      readonly command: Record<string, unknown>;
    }> = [];
    const onOpenExplore = jest.fn();
    const view = renderWithAppProviders(
      fixture,
      <TripPlanScreen
        tripId={world.tripId}
        onOpenExplore={onOpenExplore}
        onOpenStructurePreview={() => {
          const d = getPendingStructureDraft();
          if (d) {
            capturedPlanCommands.push({ targetKind: d.targetKind, command: d.command });
          }
        }}
      />,
      { initialOffline: false }
    );

    await waitFor(() => {
      expect(screen.getByTestId("trip-plan-screen")).toBeTruthy();
      // Authoritative leg_key rows decoded (NOT synthetic leg-1/leg-2)
      expect(screen.getByTestId("plan-leg-row-leg-tyo-1")).toBeTruthy();
      expect(screen.getByTestId("plan-leg-row-leg-osa-2")).toBeTruthy();
      // Authoritative needs_review banner shows only the 1 OPEN entry (excludes RESOLVED entry)
      expect(screen.getByTestId("plan-needs-review-banner")).toBeTruthy();
      expect(screen.getByText(/1 parked item/)).toBeTruthy();
      // Authoritative estimates[].converted_trip_minor = 70000 JPY (NOT 0!)
      expect(screen.getByTestId("plan-current-forecast-text").props.children).toContain(
        "70000 JPY"
      );
      expect(screen.getByTestId("plan-baseline-unset-panel")).toBeTruthy();
    });

    // Launch canonical MoveTripLeg, RemoveTripLeg, AddDayTrip, ScheduleDayTrip, PromoteDayTripToTripLeg, RemoveDayTrip
    fireEvent.press(screen.getByTestId("plan-leg-move-up-leg-osa-2"));
    fireEvent.press(screen.getByTestId("plan-leg-remove-leg-osa-2"));
    fireEvent.press(screen.getByTestId("plan-daytrip-add-preview-button"));
    fireEvent.press(screen.getByTestId("plan-daytrip-schedule-dt-nikko"));
    fireEvent.press(screen.getByTestId("plan-daytrip-promote-dt-nikko"));
    fireEvent.press(screen.getByTestId("plan-daytrip-remove-dt-nikko"));
    expect(capturedPlanCommands.map((c) => c.command.type)).toEqual([
      "MoveTripLeg",
      "RemoveTripLeg",
      "AddDayTrip",
      "ScheduleDayTrip",
      "PromoteDayTripToTripLeg",
      "RemoveDayTrip",
    ]);

    // Confirm initial baseline once -> target_amount_minor
    fireEvent.changeText(screen.getByTestId("plan-baseline-input"), "100000");
    fireEvent.press(screen.getByTestId("plan-baseline-confirm-button"));
    await waitFor(() => {
      expect(screen.getByText("[SET] Baseline locked")).toBeTruthy();
      expect(screen.getByTestId("plan-baseline-variance")).toBeTruthy();
    });

    // Upsert forecast estimate -> canonical estimate_key/source_amount_minor/fx_snapshot -> forecast 70000+12000=82000
    fireEvent.press(screen.getByTestId("plan-estimate-save-button"));
    await waitFor(() => {
      expect(screen.getByTestId("plan-current-forecast-text").props.children).toContain(
        "82000 JPY"
      );
    });

    // Date materialization: preview -> select DST EARLIER -> re-preview -> confirm HardBooking Needs Review -> Apply
    fireEvent.changeText(screen.getByTestId("plan-materialize-date-input"), "2026-11-01");
    fireEvent.press(screen.getByTestId("plan-materialize-preview-button"));
    await waitFor(() => {
      expect(screen.getByTestId("plan-materialize-dst-controls")).toBeTruthy();
      expect(screen.getByTestId("plan-materialize-hb-conflicts")).toBeTruthy();
      expect(
        screen.getByTestId("plan-materialize-apply-button").props.accessibilityState?.disabled
      ).toBe(true);
    });

    fireEvent.press(screen.getByTestId("plan-mat-dst-sched-fold-1-EARLIER"));
    fireEvent.press(screen.getByTestId("plan-materialize-repreview-button"));
    await waitFor(() => {
      expect(fixture.apiClient.previewMaterializeTripDates).toHaveBeenCalledTimes(2);
      expect(fixture.apiClient.previewMaterializeTripDates).toHaveBeenLastCalledWith(
        world.tripId,
        {
          trip_start_date: "2026-11-01",
          resolutions: {
            "sched-fold-1": { ambiguous_policy: "EARLIER", nonexistent_policy: "REJECT" },
          },
        },
        expect.any(String)
      );
    });

    // Still disabled until HardBooking placement conflict is explicitly confirmed
    expect(
      screen.getByTestId("plan-materialize-apply-button").props.accessibilityState?.disabled
    ).toBe(true);
    fireEvent.press(screen.getByTestId("plan-materialize-confirm-hb-toggle"));
    await waitFor(() => {
      expect(
        screen.getByTestId("plan-materialize-apply-button").props.accessibilityState?.disabled
      ).toBe(false);
    });
    fireEvent.press(screen.getByTestId("plan-materialize-apply-button"));
    await waitFor(
      () => {
        expect({
          hasPreview: Boolean(screen.queryByTestId("plan-materialize-preview-result")),
          err: screen.queryByTestId("plan-error-banner-summary")?.props.accessibilityLabel ?? null,
          btn: screen.queryByTestId("plan-materialize-apply-button")?.props.accessibilityState ?? null,
        }).toEqual({ hasPreview: false, err: null, btn: null });
      },
      { timeout: 8000 }
    );

    // Return to exploring -> queues { new_route_id: UUID }
    fireEvent.press(screen.getByTestId("plan-return-exploring-button"));
    await waitFor(
      () => {
        expect(onOpenExplore).toHaveBeenCalledTimes(1);
      },
      { timeout: 8000 }
    );
    view.unmount();

    const ops = await readPendingOps(fixture);
    expect(ops.map((o) => o.commandType)).toEqual([
      "budget.confirm_initial_baseline",
      "budget.estimate.upsert",
      "plan.dates.materialize",
      "trip.return_to_exploring",
    ]);
    assertAllPendingOperationsAcceptedByBackend(ops, capturedPlanCommands);
  });

  it("merges standalone affected_hard_booking_item_ids into StructurePreview decisions and resolves 409 REPREVIEW_REQUIRED", async () => {
    const fixture = createTrackedFixture({ initialOffline: true });
    // Seed plan with BOTH a HardBooking record AND a standalone HARD_BOOKING schedule_item on leg-osa-2
    const world = await seedAuthenticatedR11World(fixture, async (store) => {
      const seedTripId = "11111111-1111-4111-8111-111111111111";
      const seedPlanId = "33333333-3333-4333-8333-333333333331";
      const existingPlan = await store.getTripPlan(seedPlanId);
      expect(existingPlan).not.toBeNull();
      const updatedPlanPayload = {
        ...existingPlan!.data,
        schedule_items: [
          {
            item_id: "sched-hb-standalone-1",
            title: "Universal Studios Express Pass",
            leg_id: "leg-osa-2",
            day_trip_id: null,
            day_index: 4,
            start_minute: 600,
            end_minute: 780,
            fixity: "HARD_BOOKING",
            status: "SCHEDULED",
          },
        ],
      };
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:201:11",
        changes: [
          {
            change_seq: 11,
            change_type: "UPSERT",
            cursor: "v2:201:11",
            entity_type: "trip_plan",
            entity_id: seedPlanId,
            entity_version: 2,
            scope_id: tripScopeId(seedTripId),
            origin_operation_id: "op-seed-11",
            occurred_at: "2026-12-04T00:05:00Z",
            payload: updatedPlanPayload,
          },
        ],
      });
    });

    const onApplied = jest.fn();
    const previewView = renderWithAppProviders(
      fixture,
      <StructurePreviewScreen
        tripId={world.tripId}
        draft={{
          targetKind: "trip_plan",
          tripId: world.tripId,
          entityId: world.planId,
          command: { type: "RemoveTripLeg", leg_key: "leg-osa-2" },
          summaryLabel: "Remove OSA",
        }}
        onApplied={onApplied}
      />,
      { initialOffline: true }
    );

    await waitFor(() => {
      expect(screen.getByTestId("structure-preview-screen")).toBeTruthy();
      expect(screen.getByTestId("structure-preview-offline-banner")).toBeTruthy();
      // BOTH bk-osa-hotel AND standalone sched-hb-standalone-1 appear with decision controls!
      expect(screen.getByTestId("preview-hard-booking-bk-osa-hotel")).toBeTruthy();
      expect(screen.getByTestId("preview-hard-booking-sched-hb-standalone-1")).toBeTruthy();
      expect(screen.getByTestId("structure-preview-merge-card")).toBeTruthy();
    });

    fireEvent.press(screen.getByTestId("structure-preview-confirm-merge-toggle"));
    await waitFor(() => {
      expect(
        screen.getByTestId("structure-preview-apply-button").props.accessibilityState?.disabled
      ).toBe(false);
    });
    fireEvent.press(screen.getByTestId("structure-preview-apply-button"));
    await waitFor(() => {
      expect(onApplied).toHaveBeenCalledTimes(1);
    });
    previewView.unmount();

    const ops = await readPendingOps(fixture);
    expect(ops).toHaveLength(1);
    assertAllPendingOperationsAcceptedByBackend(ops);

    // 409 REPREVIEW_REQUIRED Re-apply & Discard flows with canonical command wire keys
    for (const action of ["reapply", "discard"] as const) {
      const repFixture = createTrackedFixture({ initialOffline: true });
      const opId = `op-repreview-${action}`;
      const repWorld = await seedAuthenticatedR11World(repFixture, async (store) => {
        await store.queueOfflineTripPlanStructureChange({
          operationId: opId,
          planId: "33333333-3333-4333-8333-333333333331",
          command: {
            type: "InsertTripLeg",
            insert_index: 1,
            duration_strategy: "EXTEND_TRIP",
            added_days: 1,
            redistributed_leg_nights: [],
            new_leg: {
              leg_key: "leg-kix",
              city_code: "KIX",
              country_code: "JP",
              timezone: "Asia/Tokyo",
              nights: 1,
              start_day: 3,
              end_day: 4,
              estimated_minor: null,
            },
          },
          decisions: {
            hard_booking_actions: [["bk-osa-hotel", "MOVE_TO_NEEDS_REVIEW"]],
            transit_data_actions: [["transit-1", "KEEP_IN_NEEDS_REVIEW"]],
            day_trip_actions: [],
            confirm_adjacent_city_merge: false,
            confirm_pinned_swap: false,
            confirm_apply_with_red_conflicts: false,
          },
          clientCreatedAtIso: "2026-12-04T02:00:00Z",
        });
        await store.recordConflict({
          operationId: opId,
          conflictKind: "REPREVIEW_REQUIRED",
          serverVersion: 3,
          serverSnapshot: null,
          ruleSetVersion: "route-rules/v1",
          impactPreview: {
            command_type: "InsertTripLeg",
            plan_id: "33333333-3333-4333-8333-333333333331",
            base_plan_revision: 3,
            rule_set_version: "route-rules/v1",
            preview_input_hash: "e".repeat(64),
            preview_token: "fresh-token-v3",
            blocking_reasons: [],
            affected_hard_booking_ids: [],
            affected_hard_booking_item_ids: [],
            broken_transits_with_data_ids: ["transit-1"],
            reusable_broken_transit_ids: [],
            orphaned_day_trip_ids: [],
            adjacent_merge_pairs: [],
            red_conflict_item_ids: [],
            visa_reentry_warnings: [],
            can_proceed_with_decisions: true,
          },
          detail: "Server plan revision advanced to 3.",
          recordedAtIso: "2026-12-04T03:00:00Z",
        });
      });

      const onResolved = jest.fn();
      const repView = renderWithAppProviders(
        repFixture,
        <SyncConflictScreen operationId={opId} onResolved={onResolved} />,
        { initialOffline: true }
      );
      await waitFor(() => {
        expect(screen.getByTestId("structure-preview-repreview-banner")).toBeTruthy();
      });
      fireEvent.press(
        screen.getByTestId(
          action === "reapply"
            ? "structure-preview-reapply-button"
            : "structure-preview-discard-button"
        )
      );
      await waitFor(() => {
        expect(onResolved).toHaveBeenCalledTimes(1);
      });
      expect(repWorld.tripId).toBeTruthy();
      repView.unmount();

      if (action === "reapply") {
        const reappliedOps = await readPendingOps(repFixture);
        assertAllPendingOperationsAcceptedByBackend(reappliedOps);
      }
    }
  });

  it("estimates actual transit endpoints from local Places, marks missing coordinates unavailable, and sends canonical transit_key", async () => {
    // 1. Both Tokyo and Osaka Places have canonical string coordinates -> resolves real TYO -> OSA coords!
    const fixture = createTrackedFixture({ initialOffline: false });
    const world = await seedAuthenticatedR11World(fixture);
    fixture.apiClient.executeSyncCommand.mockRejectedValue(
      new ApiTransportError("NETWORK_OFFLINE", "Defer sync")
    );
    fixture.apiClient.estimateTransitDuration.mockResolvedValue({
      provider_status: "OK",
      cache_hit: false,
      estimate: {
        mode: "BUS",
        distance_km: 403.5,
        duration_minutes: 420,
        source_type: "PROVIDER_ORS",
        source_ref: "ors:driving-car",
        attribution_text: "© openrouteservice.org",
        observed_at_utc: "2026-12-04T06:00:00Z",
        expires_at_utc: null,
        is_fallback: false,
      },
    });

    const onSelected = jest.fn();
    const view = renderWithAppProviders(
      fixture,
      <TransitComparatorScreen
        tripId={world.tripId}
        transitId="transit-1"
        onSelected={onSelected}
      />,
      { initialOffline: false }
    );

    await waitFor(() => {
      expect(screen.getByTestId("transit-option-card-opt-rail")).toBeTruthy();
      expect(screen.getByTestId("transit-option-card-opt-bus")).toBeTruthy();
      expect(screen.getByTestId("transit-selected-badge-opt-rail")).toBeTruthy();
      expect(screen.getByTestId("transit-waypoints-opt-rail")).toBeTruthy();
      expect(screen.queryByTestId("transit-coords-unavailable-banner")).toBeNull();
    });

    fireEvent.press(screen.getByTestId("transit-estimate-button-opt-bus"));
    await waitFor(() => {
      expect(fixture.apiClient.estimateTransitDuration).toHaveBeenCalledWith(
        expect.objectContaining({
          origin_latitude: 35.7148,
          origin_longitude: 139.7967,
          destination_latitude: 34.6687,
          destination_longitude: 135.5013,
          mode: "BUS",
        }),
        expect.any(String)
      );
      expect(screen.getByTestId("transit-source-chip-opt-bus")).toBeTruthy();
    });

    fireEvent.press(screen.getByTestId("transit-select-button-opt-bus"));
    await waitFor(() => {
      expect(onSelected).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId("transit-selected-badge-opt-bus")).toBeTruthy();
    });
    view.unmount();

    const ops = await readPendingOps(fixture);
    expect(ops).toHaveLength(1);
    expect(JSON.parse(ops[0]!.payloadJson)).toMatchObject({
      transit_key: "transit-1",
      selected_option_id: "opt-bus",
    });
    assertAllPendingOperationsAcceptedByBackend(ops);

    // 2. When destination leg city has NO coordinates locally -> shows unavailable banner & disables estimate!
    const noCoordsFixture = createTrackedFixture({ initialOffline: true });
    const noCoordsWorld = await seedAuthenticatedR11World(noCoordsFixture, async (store) => {
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:205:12",
        changes: [
          {
            change_seq: 12,
            change_type: "TOMBSTONE",
            cursor: "v2:205:12",
            entity_type: "place",
            entity_id: "55555555-5555-4555-8555-555555555553",
            entity_version: 2,
            scope_id: tripScopeId("11111111-1111-4111-8111-111111111111"),
            origin_operation_id: "op-del-osa",
            occurred_at: "2026-12-04T01:00:00Z",
            payload: {
              id: "55555555-5555-4555-8555-555555555553",
              version: 2,
              deleted_at: "2026-12-04T01:00:00Z",
              updated_at: "2026-12-04T01:00:00Z",
            },
          },
        ],
      });
    });

    const missingView = renderWithAppProviders(
      noCoordsFixture,
      <TransitComparatorScreen tripId={noCoordsWorld.tripId} transitId="transit-1" />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(screen.getByTestId("transit-coords-unavailable-banner")).toBeTruthy();
      expect(
        screen.getByTestId("transit-estimate-button-opt-bus").props.accessibilityState?.disabled
      ).toBe(true);
    });
    missingView.unmount();
  });

  it("filters Wishlist by authoritative leg_key across repeated cities, handles canonical wishlist writes, and validates on backend", async () => {
    const fixture = createTrackedFixture({ initialOffline: true });
    const world = await seedAuthenticatedR11World(fixture);

    const view = renderWithAppProviders(
      fixture,
      <TripWishlistScreen tripId={world.tripId} />,
      { initialOffline: true }
    );

    await waitFor(() => {
      expect(screen.getByText("Senso-ji Temple")).toBeTruthy();
      expect(screen.getByText("Toshogu Shrine")).toBeTruthy();
      expect(
        screen.getByTestId("wishlist-scheduled-badge-66666666-6666-4666-8666-666666666661")
      ).toBeTruthy();
      const sharedLegsText = String(
        screen.getByTestId("wishlist-shared-legs-66666666-6666-4666-8666-666666666661").props
          .children
      ).replace(/\u200B/g, "");
      expect(sharedLegsText).toBe("Shared across legs: leg-tyo-1, leg-tyo-3");
    });

    // Filter to authoritative leg_key `leg-tyo-1` -> shows Tokyo place, hides Nikko place
    fireEvent.press(screen.getByTestId("wishlist-filter-leg-leg-tyo-1"));
    await waitFor(() => {
      expect(screen.getByText("Senso-ji Temple")).toBeTruthy();
      expect(screen.queryByText("Toshogu Shrine")).toBeNull();
    });

    // Expand Day-Trip search -> Nikko day-trip place reappears
    fireEvent.press(screen.getByTestId("wishlist-expand-daytrip-toggle"));
    await waitFor(() => {
      expect(screen.getByText("Toshogu Shrine")).toBeTruthy();
    });

    // Queue wishlist.override_hours ({ opening_hours_override: { note } }), wishlist.upsert priority, wishlist.remove ({})
    fireEvent.changeText(
      screen.getByTestId("wishlist-hours-input-66666666-6666-4666-8666-666666666661"),
      "Mon-Sun 07:00-19:00"
    );
    fireEvent.press(
      screen.getByTestId("wishlist-save-hours-66666666-6666-4666-8666-666666666661")
    );
    await waitFor(() => {
      const plain = String(
        screen.getByTestId("wishlist-hours-66666666-6666-4666-8666-666666666661").props.children
      ).replace(/\u200B/g, "");
      expect(plain).toBe("Hours: Mon-Sun 07:00-19:00");
    });

    fireEvent.press(
      screen.getByTestId("wishlist-toggle-priority-66666666-6666-4666-8666-666666666661")
    );
    await waitFor(
      () => {
        expect(
          screen.getByTestId("wishlist-priority-badge-66666666-6666-4666-8666-666666666661").props
            .accessibilityLabel
        ).toBe("[BACKUP] Backup");
      },
      { timeout: 4000 }
    );
    fireEvent.press(screen.getByTestId("wishlist-remove-66666666-6666-4666-8666-666666666662"));
    await waitFor(
      () => {
        const card = screen.queryByTestId(
          "wishlist-item-card-66666666-6666-4666-8666-666666666662"
        );
        const err = screen.queryByTestId("wishlist-error-banner");
        expect({ hasCard: card !== null, hasErr: err !== null }).toEqual({
          hasCard: false,
          hasErr: false,
        });
      },
      { timeout: 2500 }
    );
    view.unmount();

    const ops = await readPendingOps(fixture);
    expect(ops.map((o) => o.commandType)).toEqual([
      "wishlist.override_hours",
      "wishlist.upsert",
      "wishlist.remove",
    ]);
    assertAllPendingOperationsAcceptedByBackend(ops);
  });

  it("enforces place_snapshot provider saves, string-coordinate & cross-city duplicate isolation, and validates all Place/Wishlist commands on backend", async () => {
    const fixture = createTrackedFixture({ initialOffline: false });
    const world = await seedAuthenticatedR11World(fixture);
    fixture.apiClient.executeSyncCommand.mockRejectedValue(
      new ApiTransportError("NETWORK_OFFLINE", "Defer sync")
    );

    fixture.apiClient.searchPlaces.mockResolvedValue({
      items: [
        {
          candidate: {
            display_name: "Senso-ji Main Hall",
            city: "Tokyo",
            country_code: "JP",
            address: "2-3-1 Asakusa, Taito, Tokyo",
            category: "TEMPLE",
            latitude: 35.71485,
            longitude: 139.79672,
            source_type: "PROVIDER_GEOAPIFY",
            source_ref: "geoapify:sensoji-1",
            attribution_text: "© Geoapify · © OpenStreetMap contributors",
            observed_at_utc: "2026-12-04T06:00:00Z",
          },
          duplicate_matches: [
            {
              place_id: world.placeTokyoId,
              display_name: "Senso-ji Temple",
              city: "Tokyo",
              country_code: "JP",
              distance_meters: 12,
              match_reason: "PROXIMITY_AND_NAME",
              name_similarity: 0.85,
              is_verified: true,
              source_type: "PROVIDER_GEOAPIFY",
            },
          ],
        },
      ],
      provider_status: "OK",
      attribution_text: "© Geoapify · © OpenStreetMap contributors",
      cache_hit: false,
      manual_fallback_available: true,
    });

    const view = renderWithAppProviders(
      fixture,
      <AddPlaceScreen tripId={world.tripId} />,
      { initialOffline: false }
    );

    await waitFor(() => {
      expect(fixture.getOpenCallCount()).toBeGreaterThanOrEqual(1);
      expect(fixture.apiClient.pullSyncChanges).toHaveBeenCalled();
      expect(screen.getByTestId("add-place-search-input")).toBeTruthy();
    });

    jest.useFakeTimers();
    fireEvent.changeText(screen.getByTestId("add-place-search-input"), "Se");
    await act(async () => {
      jest.advanceTimersByTime(600);
      await Promise.resolve();
    });
    expect(fixture.apiClient.searchPlaces).not.toHaveBeenCalled();

    fireEvent.changeText(screen.getByTestId("add-place-search-input"), "Senso");
    await act(async () => {
      jest.advanceTimersByTime(300);
      await Promise.resolve();
    });
    expect(fixture.apiClient.searchPlaces).not.toHaveBeenCalled();

    await act(async () => {
      jest.advanceTimersByTime(150);
      await Promise.resolve();
    });
    jest.useRealTimers();

    await waitFor(() => {
      expect(fixture.apiClient.searchPlaces).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId("search-result-item-0")).toBeTruthy();
    });

    // 1. Use existing place -> wishlist.upsert (no city_key)
    fireEvent.press(screen.getByTestId("search-select-item-0"));
    await waitFor(() => {
      expect(screen.getByTestId("add-place-duplicate-modal")).toBeTruthy();
    });
    fireEvent.press(screen.getByTestId(`duplicate-use-existing-${world.placeTokyoId}`));
    await waitFor(
      () => {
        expect({
          hasModal: Boolean(screen.queryByTestId("add-place-duplicate-modal")),
          hasSaved: Boolean(screen.queryByTestId("add-place-saved-banner")),
          err: screen.queryByTestId("add-place-error-banner-summary")?.props.accessibilityLabel ?? null,
        }).toEqual({ hasModal: false, hasSaved: true, err: null });
      },
      { timeout: 4000 }
    );

    // 2. Create new anyway for provider candidate -> single wishlist.upsert with place_snapshot!
    fireEvent.press(screen.getByTestId("search-select-item-0"));
    await waitFor(() => {
      expect(screen.getByTestId("add-place-duplicate-modal")).toBeTruthy();
    });
    fireEvent.press(screen.getByTestId("duplicate-create-new-anyway"));
    await waitFor(
      () => {
        expect({
          hasModal: Boolean(screen.queryByTestId("add-place-duplicate-modal")),
          saved: screen.queryByTestId("add-place-saved-banner-summary")?.props.accessibilityLabel ?? null,
          err: screen.queryByTestId("add-place-error-banner-summary")?.props.accessibilityLabel ?? null,
        }).toEqual({
          hasModal: false,
          saved: expect.stringContaining("Senso-ji Main Hall"),
          err: null,
        });
      },
      { timeout: 8000 }
    );

    // 3. Cross-city duplicate isolation (P2): adding "Senso-ji Temple" in Kyoto MUST NOT match Tokyo Senso-ji Temple!
    fireEvent.changeText(screen.getByTestId("manual-place-name-input"), "Senso-ji Temple");
    fireEvent.changeText(screen.getByTestId("manual-place-city-input"), "Kyoto");
    fireEvent.changeText(screen.getByTestId("manual-place-country-input"), "JP");
    fireEvent.press(screen.getByTestId("manual-place-save-button"));
    await waitFor(
      () => {
        expect(screen.queryByTestId("add-place-duplicate-modal")).toBeNull();
        expect(screen.getByTestId("add-place-saved-banner-summary").props.accessibilityLabel).toContain(
          "Senso-ji Temple"
        );
      },
      { timeout: 8000 }
    );

    // 4. Spatial string-coord duplicate detection (P2): adding "Senso-ji Temple" within 15m of Tokyo's
    //    string coordinates ("35.7148", "139.7967") DOES open the duplicate modal with distance!
    fireEvent.changeText(screen.getByTestId("manual-place-name-input"), "Senso-ji Temple");
    fireEvent.changeText(screen.getByTestId("manual-place-city-input"), "Tokyo");
    fireEvent.changeText(screen.getByTestId("manual-place-lat-input"), "35.7149");
    fireEvent.changeText(screen.getByTestId("manual-place-lon-input"), "139.7967");
    fireEvent.press(screen.getByTestId("manual-place-save-button"));
    await waitFor(() => {
      expect(screen.getByTestId("add-place-duplicate-modal")).toBeTruthy();
      expect(screen.getByTestId(`duplicate-match-${world.placeTokyoId}`)).toBeTruthy();
      expect(screen.getByText(/m away/)).toBeTruthy();
    });
    fireEvent.press(screen.getByTestId("duplicate-cancel-button"));

    // 5. Provider 503 degradation does not block manual save
    fixture.apiClient.searchPlaces.mockRejectedValueOnce(
      new ApiProblemError({
        type: "https://travelpartner.app/problems/provider-unavailable",
        title: "Provider Unavailable",
        status: 503,
        detail: "Place search provider is temporarily down.",
        instance: "urn:travel-partner:occurrence:req-503",
        code: "PROVIDER_UNAVAILABLE",
        request_id: "req-503",
      })
    );
    fireEvent.changeText(screen.getByTestId("add-place-search-input"), "Kyoto Tower");
    await waitFor(
      () => {
        expect(screen.getByTestId("add-place-provider-unavailable-banner")).toBeTruthy();
      },
      { timeout: 2500 }
    );
    view.unmount();

    const ops = await readPendingOps(fixture);
    expect(ops.map((o) => o.commandType)).toEqual([
      "wishlist.upsert", // use existing
      "wishlist.upsert", // provider place_snapshot (atomic, no place.create_manual!)
      "place.create_manual", // manual Kyoto place (includes trip_id, no forbidden fields!)
      "wishlist.upsert", // wishlist link for Kyoto place (no city_key!)
    ]);
    const providerSnapPayload = JSON.parse(ops[1]!.payloadJson) as Record<string, unknown>;
    expect(providerSnapPayload.place_snapshot).toBeTruthy();
    expect(providerSnapPayload.confirm_duplicate_override).toBe(true);
    assertAllPendingOperationsAcceptedByBackend(ops);
  });

  it("fails closed under ProtectedRouteGate when session is LOCKED_REAUTH_REQUIRED with zero Route/Plan/Place PII exposed", async () => {
    const fixture = createTrackedFixture({ initialOffline: true });
    await persistAuthLockMarkerAtomically({
      fileSystem: fixture.fileSystem,
      nonceHex: "a1b2c3d4",
      marker: {
        state: "LOCKED_REAUTH_REQUIRED",
        account_id: "acct-r1-alpha",
        session_epoch: 1,
        locked_at_utc: "2026-12-04T06:00:00Z",
      },
    });

    const view = renderWithAppProviders(
      fixture,
      <ProtectedRouteGate>
        <ExploreRoutesScreen tripId="11111111-1111-4111-8111-111111111111" />
      </ProtectedRouteGate>,
      { initialOffline: true }
    );

    await waitFor(() => {
      expect(screen.queryByTestId("explore-routes-screen")).toBeNull();
      expect(screen.queryByText("Classic Kansai Anchor")).toBeNull();
    });

    view.unmount();
  });
});
