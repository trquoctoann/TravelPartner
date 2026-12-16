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
import { AppState, type AppStateStatus } from "react-native";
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
import { RouteDomainErrorTs } from "@/domain/route";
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
import { TripsListScreen } from "@/features/trips/screens/TripsListScreen";
import { ApiProblemError, ApiTransportError } from "@/platform/api/errors";
import type { ConnectivityMonitor, OfflineListener } from "@/platform/network/connectivity";
import { persistAuthLockMarkerAtomically } from "@/platform/security/startupBootstrap";
import { tripScopeId, ZERO_CURSOR } from "@/platform/sync/cursor";
import { projectOfflineFinalizedPlanWire } from "@/platform/sync/offlineStructure";
import type { PendingOperationRecord, SyncStore } from "@/platform/sync/syncStore";

import {
  assertAllPendingOperationsAcceptedByBackend,
  assertMaterializationOpAppliesOnBackend,
  assertOfflineFinalizationAndQueuedEditConvergeOnBackend,
  assertTransitOptionSelectionConvergesOnBackend,
} from "./helpers/backendCommandValidator";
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
  options?: {
    readonly initialOffline?: boolean;
    readonly connectivityMonitor?: ConnectivityMonitor;
  }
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
        connectivityMonitor={options?.connectivityMonitor ?? fixture.connectivityMonitor}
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
  extraSeed?: (store: SyncStore) => Promise<void>,
  options?: { readonly tripStatus?: "EXPLORING" | "PLANNING" }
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
    status: options?.tripStatus ?? "PLANNING",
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
      nextCursor: "v3:200:10",
      changes: [
        makeUpsertSyncChange(trip, 1),
        {
          change_seq: 2,
          change_type: "UPSERT",
          cursor: "v3:200:2",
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
          cursor: "v3:200:3",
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
          cursor: "v3:200:4",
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
          cursor: "v3:200:5",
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
          cursor: "v3:200:6",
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
          cursor: "v3:200:7",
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
          cursor: "v3:200:8",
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
          cursor: "v3:200:9",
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
          cursor: "v3:200:10",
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
        nextCursor: "v3:101:1",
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

    // EC-01.1 convergence: known-route offline plan uses `leg-stop-1` & budget baseline stays UNSET (null)
    await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
      const knownPlan = await store.getTripPlanForTrip(tripId);
      const knownBudget = await store.getTripBudgetForTrip(tripId);
      expect(knownPlan).not.toBeNull();
      expect(knownBudget).not.toBeNull();
      const legs = (knownPlan!.data.legs as Array<Record<string, unknown>>) ?? [];
      expect(legs.map((l) => l.leg_key)).toEqual(["leg-stop-1"]);
      expect(knownBudget!.data.initial_target_budget_status).toBe("UNSET");
      expect(knownBudget!.data.initial_target_budget_minor).toBeNull();
    });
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
    const world = await seedAuthenticatedR11World(fixture, undefined, { tripStatus: "EXPLORING" });
    const capturedStructCommands: Array<{
      readonly targetKind: "candidate_route" | "trip_plan";
      readonly command: Record<string, unknown>;
    }> = [];

    // 1. CandidateRouteEditorScreen: verify 0-night stop, genuine user inputs (no fabricated
    //    defaults), and canonical structural commands on an EXPLORING trip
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

    // Queue route.transit.upsert, route.cost_line.upsert (explicit user amount), and route.day_trip.upsert
    fireEvent.press(screen.getByTestId("route-transit-specify-tr-1"));
    await waitFor(
      () => {
        expect(screen.getByTestId("route-editor-screen")).toBeTruthy();
      },
      { timeout: 4000 }
    );
    fireEvent.changeText(screen.getByTestId("route-cost-amount-input"), "10000");
    fireEvent.press(screen.getByTestId("route-cost-add-button"));
    await waitFor(
      () => {
        expect(screen.getByTestId("route-cost-line-line-2")).toBeTruthy();
      },
      { timeout: 4000 }
    );
    fireEvent.changeText(screen.getByTestId("route-daytrip-estimate-input"), "5000");
    fireEvent.press(screen.getByTestId("route-daytrip-add-button"));
    await waitFor(
      () => {
        expect(screen.getByTestId("route-daytrip-row-dt-nara-2")).toBeTruthy();
      },
      { timeout: 4000 }
    );

    // Launch canonical CandidateInsertStop (blank estimate stays explicit null, never 15000!),
    // CandidateReorderStops, CandidateRemoveStop, CandidateRemoveDayTrip
    fireEvent.press(screen.getByTestId("route-insert-stop-preview-button"));
    fireEvent.press(screen.getByTestId("route-stop-move-up-stop-2"));
    fireEvent.press(screen.getByTestId("route-stop-remove-stop-2"));
    fireEvent.press(screen.getByTestId("route-daytrip-remove-dt-uji"));

    await waitFor(() => {
      expect(onOpenStruct).toHaveBeenCalledTimes(4);
    });
    const insertedStopCmd = capturedStructCommands[0]!.command.stop as Record<string, unknown>;
    expect(insertedStopCmd.estimated_minor).toBeNull();
    editorView.unmount();

    // 2. RouteCompareScreen on a fresh exploring trip (no server_trip_plans row yet!) ->
    //    finalize offline with real UUID plan_id, verify backend-parity topology (`leg-s1`, `leg-s2`,
    //    overnight shift, `ilt-tr-1`, boundaries, `dt-nara`, `day_budget_contexts`) & finalized budget
    //    (SET baseline = 35500 JPY including overlap_lodging_minor & USD->JPY FX line, NEVER 0!),
    //    then IMMEDIATELY queue AddDayTrip targeting `leg-s1` and prove full backend execution convergence!
    const offlineFixture = createTrackedFixture({ initialOffline: true });
    const fresh = makeFreshAuthTokens();
    await offlineFixture.tokenStore.setAccessToken(fresh.accessToken);
    await offlineFixture.tokenStore.setRefreshToken(fresh.refreshToken);
    await offlineFixture.tokenStore.setActiveAccountId("acct-r1-alpha");
    const offlineTripId = "11111111-1111-4111-8111-111111111177";
    const offlineRouteId = "22222222-2222-4222-8222-222222222277";
    const offlineScopeId = tripScopeId(offlineTripId);
    const offlineRouteDto: Record<string, unknown> = {
      id: offlineRouteId,
      trip_id: offlineTripId,
      scope_id: offlineScopeId,
      title: "Offline Finalize Route",
      notes: "",
      is_anchor: true,
      version: 1,
      total_days: 6,
      expected_travelers: 2,
      main_stops: [
        {
          stop_key: "s1",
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
        {
          stop_key: "s2",
          position: 1,
          city_code: "OSA",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          nights: 2,
          estimated_minor: "12000",
          overlap_lodging_minor: "0",
          spend_tier: null,
          notes: "",
        },
      ],
      transits: [
        {
          transit_key: "tr-1",
          position: 0,
          from_stop_key: "s1",
          to_stop_key: "s2",
          status: "SPECIFIED",
          options: [],
          selected_option_id: null,
          estimated_minor: "4000",
          estimated_duration_minutes: 420,
          overnight_kind: "ON_TRANSPORT",
          overnight_nights: 1,
          included_in_main_ticket: false,
        },
      ],
      day_trips: [
        {
          day_trip_key: "nara",
          base_stop_key: "s1",
          city_code: "NARA",
          country_code: "JP",
          estimated_minor: "3000",
          notes: "",
        },
      ],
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
      cost_lines: [
        {
          line_key: "line-ticket-usd",
          level: "TRIP_LEVEL",
          source_ref_id: "trip",
          category: "MAIN_TICKET",
          unit_basis: "GROUP_FLAT",
          unit_amount_minor: "1000",
          unit_currency: "USD",
          currency_registry_version: "iso4217-subset/v1",
          fx_snapshot_id: "77777777-7777-4777-8777-777777777779",
          fx_snapshot: {
            snapshot_key: "fx-usd-jpy-offline",
            base_currency: "USD",
            quote_currency: "JPY",
            rate: "150",
            source_type: "MANUAL_OVERRIDE",
            source_ref: "user-entered",
            observed_at_utc: "2026-12-04T00:00:00Z",
            rounding_mode: "ROUND_HALF_EVEN",
            currency_registry_version: "iso4217-subset/v1",
          },
          days_applied: 1,
          nights_applied: 0,
          room_capacity: 2,
          vehicle_capacity: 4,
          trips_count: 1,
          included_in_main_ticket: false,
          country_code: null,
          is_reentry_surcharge: false,
          notes: "",
        },
      ],
      day_budget_contexts: [
        [1, "s1"],
        [2, "s1"],
        [3, "s1"],
        [4, "s2"],
        [5, "s2"],
        [6, "s2"],
      ],
      displaced_transits_needs_review: [],
      deleted_at: null,
      created_at: "2026-12-04T00:00:00Z",
      updated_at: "2026-12-04T00:00:00Z",
    };

    await offlineFixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
      await store.saveAccountProfile(makeDefaultBootstrapResponse({ account_id: "acct-r1-alpha" }));
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v3:150:2",
        changes: [
          makeUpsertSyncChange(
            makeTestTripDto({
              id: offlineTripId,
              scope_id: offlineScopeId,
              status: "EXPLORING",
              base_currency: "JPY",
              expected_travelers: 2,
            }),
            1
          ),
          {
            change_seq: 2,
            change_type: "UPSERT",
            cursor: "v3:150:2",
            entity_type: "candidate_route",
            entity_id: offlineRouteId,
            entity_version: 1,
            scope_id: offlineScopeId,
            origin_operation_id: "op-off-2",
            occurred_at: "2026-12-04T00:00:00Z",
            payload: offlineRouteDto,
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
      // 10000 + 5000 overlap + 12000 + 4000 transit + 3000 day-trip + 1500 ($10 * 150) = 35500 JPY
      expect(screen.getByText(/Group total: 35500 JPY/)).toBeTruthy();
    });
    fireEvent.press(screen.getByTestId(`compare-finalize-button-${offlineRouteId}`));
    await waitFor(
      () => {
        expect(onFinalized).toHaveBeenCalledTimes(1);
      },
      { timeout: 4000 }
    );
    compareView.unmount();

    // Capture projected offline plan & budget immediately after finalize (before structural edit)
    let projectedOfflinePlanWire: Record<string, unknown> = {};
    let projectedOfflineBudgetWire: Record<string, unknown> = {};
    await offlineFixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
      const p = await store.getTripPlanForTrip(offlineTripId);
      const b = await store.getTripBudgetForTrip(offlineTripId);
      expect(p).not.toBeNull();
      expect(b).not.toBeNull();
      projectedOfflinePlanWire = p!.data;
      projectedOfflineBudgetWire = b!.data;
    });

    // Open TripPlanScreen on that OFFLINE-FINALIZED trip: verify backend-matching `leg-s1`/`leg-s2`,
    // SET baseline = 35500 JPY (NOT 0!), and queue AddDayTrip targeting `leg-s1`!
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
      expect(screen.getByTestId("plan-leg-row-leg-s1")).toBeTruthy();
      expect(screen.getByTestId("plan-leg-row-leg-s2")).toBeTruthy();
      expect(screen.getByTestId("plan-transit-row-ilt-tr-1")).toBeTruthy();
      expect(screen.getByTestId("plan-daytrip-row-dt-nara")).toBeTruthy();
      expect(screen.getByText(/Initial Target Baseline: 35500 JPY/)).toBeTruthy();
      expect(screen.getByText(/Current Forecast: 35500 JPY/)).toBeTruthy();
    });
    fireEvent.press(screen.getByTestId("plan-daytrip-add-preview-button"));
    expect(launchedPlanDraft).toBe(true);
    const offlinePlanDraft = getPendingStructureDraft();
    expect(offlinePlanDraft).not.toBeNull();
    expect(offlinePlanDraft!.entityId).toMatch(
      /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i
    );
    expect((offlinePlanDraft!.command.day_trip as Record<string, unknown>).base_leg_key).toBe(
      "leg-s1"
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

    // Validate BOTH suites' captured commands + EXECUTE offline finalization & AddDayTrip on REAL backend!
    const editorOps = await readPendingOps(fixture);
    const offlineOps = await readPendingOps(offlineFixture);
    expect(offlineOps.map((o) => o.commandType)).toEqual([
      "trip.finalize_route",
      "plan.structure.apply",
    ]);
    assertAllPendingOperationsAcceptedByBackend(editorOps, capturedStructCommands);
    assertAllPendingOperationsAcceptedByBackend(offlineOps);
    assertOfflineFinalizationAndQueuedEditConvergeOnBackend({
      routeDto: offlineRouteDto,
      tripCurrency: "JPY",
      offlinePlanWire: projectedOfflinePlanWire,
      offlineBudgetWire: projectedOfflineBudgetWire,
      queuedStructureOp: offlineOps[1]!,
    });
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
        nextCursor: "v3:201:11",
        changes: [
          {
            change_seq: 11,
            change_type: "UPSERT",
            cursor: "v3:201:11",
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

  it("preserves PER_PERSON pricing basis & layover-inclusive door-to-door duration on backend, estimates real endpoints, and sends canonical transit_key", async () => {
    // 1. Ordinary option selection WITHOUT fresh estimate:
    //    - opt-rail displays 185 min (150 seg + 5 waypoint layover + 30 buffer, NOT 180) and 29000 JPY group (14500 * 2)
    //    - opt-bus displays 500 min and 13000 JPY group (6500 PER_PERSON * 2 travelers)
    //    - Selecting opt-bus omits `estimated_minor` & `estimated_duration_minutes` so backend preserves PER_PERSON -> 13000
    //    - Selecting opt-rail omits `estimated_minor` & `estimated_duration_minutes` so backend derives 185 min & 29000!
    const pricingFixture = createTrackedFixture({ initialOffline: true });
    const pricingWorld = await seedAuthenticatedR11World(pricingFixture);
    const pricingView = renderWithAppProviders(
      pricingFixture,
      <TransitComparatorScreen tripId={pricingWorld.tripId} transitId="transit-1" />,
      { initialOffline: true }
    );
    await waitFor(() => {
      const railDur = String(
        screen.getByTestId("transit-duration-opt-rail").props.children
      ).replace(/\u200B/g, "");
      const busCost = String(screen.getByTestId("transit-cost-opt-bus").props.children).replace(
        /\u200B/g,
        ""
      );
      expect(railDur).toBe("Duration: 185 min");
      expect(busCost).toContain("13000 JPY");
      expect(busCost).toContain("6500 JPY");
    });
    // Select opt-bus WITHOUT fresh estimate -> verify 13000 JPY & 500 min converge with backend
    fireEvent.press(screen.getByTestId("transit-select-button-opt-bus"));
    await waitFor(() => {
      expect(screen.getByTestId("transit-selected-badge-opt-bus")).toBeTruthy();
    });
    let busOptimisticTransit: Record<string, unknown> = {};
    await pricingFixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
      const plan = await store.getTripPlanForTrip(pricingWorld.tripId);
      const transits = (plan?.data.inter_leg_transits as Array<Record<string, unknown>>) ?? [];
      busOptimisticTransit = transits.find((t) => t.transit_key === "transit-1") ?? {};
    });
    const busOps = await readPendingOps(pricingFixture);
    expect(busOps).toHaveLength(1);
    const busConvergence = assertTransitOptionSelectionConvergesOnBackend({
      capturedOp: busOps[0]!,
      expectedTravelers: 2,
      optimisticTransitWire: busOptimisticTransit,
    });
    expect(busConvergence.explicitMinorProvided).toBe(false);
    expect(busConvergence.explicitDurationProvided).toBe(false);
    expect(busConvergence.groupTotalMinor).toBe("13000");
    expect(busConvergence.unitBasis).toBe("PER_PERSON");
    expect(busConvergence.doorToDoorMinutes).toBe(500);

    // Re-select opt-rail WITHOUT fresh estimate -> verify 29000 JPY & 185 min (including 5 min layover!) converge with backend
    fireEvent.press(screen.getByTestId("transit-select-button-opt-rail"));
    await waitFor(() => {
      expect(screen.getByTestId("transit-selected-badge-opt-rail")).toBeTruthy();
    });
    let railOptimisticTransit: Record<string, unknown> = {};
    await pricingFixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
      const plan = await store.getTripPlanForTrip(pricingWorld.tripId);
      const transits = (plan?.data.inter_leg_transits as Array<Record<string, unknown>>) ?? [];
      railOptimisticTransit = transits.find((t) => t.transit_key === "transit-1") ?? {};
    });
    pricingView.unmount();

    const bothOps = await readPendingOps(pricingFixture);
    expect(bothOps).toHaveLength(2);
    const railConvergence = assertTransitOptionSelectionConvergesOnBackend({
      capturedOp: bothOps[1]!,
      expectedTravelers: 2,
      optimisticTransitWire: railOptimisticTransit,
    });
    expect(railConvergence.explicitMinorProvided).toBe(false);
    expect(railConvergence.explicitDurationProvided).toBe(false);
    expect(railConvergence.groupTotalMinor).toBe("29000");
    expect(railConvergence.doorToDoorMinutes).toBe(185);
    assertAllPendingOperationsAcceptedByBackend(bothOps);

    // 2. Both Tokyo and Osaka Places have canonical string coordinates -> resolves real TYO -> OSA coords for live estimate!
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
    const livePayload = JSON.parse(ops[0]!.payloadJson) as Record<string, unknown>;
    expect(livePayload).toMatchObject({
      transit_key: "transit-1",
      selected_option_id: "opt-bus",
      estimated_duration_minutes: 440,
    });
    expect("estimated_minor" in livePayload).toBe(false);
    assertAllPendingOperationsAcceptedByBackend(ops);

    // 3. When destination leg city has NO coordinates locally -> shows unavailable banner & disables estimate!
    const noCoordsFixture = createTrackedFixture({ initialOffline: true });
    const noCoordsWorld = await seedAuthenticatedR11World(noCoordsFixture, async (store) => {
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v3:205:12",
        changes: [
          {
            change_seq: 12,
            change_type: "TOMBSTONE",
            cursor: "v3:205:12",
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

  it("routes plan.dates.materialize 409 REPREVIEW_REQUIRED through MaterializationConflictScreen, gates DST/HB resolution, and applies cleanly on backend", async () => {
    const fixture = createTrackedFixture({ initialOffline: false });
    const matOpId = "99999999-9999-4999-8999-999999999901";
    const world = await seedAuthenticatedR11World(fixture, async (store) => {
      await store.queueCommand({
        operationId: matOpId,
        commandType: "plan.dates.materialize",
        entityType: "trip_plan",
        entityId: "33333333-3333-4333-8333-333333333333",
        scopeId: tripScopeId("11111111-1111-4111-8111-111111111111"),
        baseVersion: 2,
        payload: {
          trip_start_date: "2026-11-01",
          rule_set_version: "time-01/v1",
          preview_input_hash: "1".repeat(64),
          preview_token: "stale-mat-token",
          resolutions: {},
          confirm_hard_booking_needs_review: false,
        },
        clientCreatedAtIso: "2026-12-04T05:00:00Z",
        syncProtocolVersion: 2,
      });
      await store.recordConflict({
        operationId: matOpId,
        conflictKind: "REPREVIEW_REQUIRED",
        entityType: "trip_plan",
        serverVersion: 3,
        serverSnapshot: null,
        ruleSetVersion: "time-01/v1",
        blockingReasons: ["REPREVIEW_REQUIRED_STALE_REVISION"],
        impactPreview: {
          plan_id: "33333333-3333-4333-8333-333333333333",
          base_plan_revision: 3,
          rule_set_version: "time-01/v1",
          trip_start_date: "2026-11-01",
          trip_end_date: "2026-11-06",
          tzdb_version: "2025b",
          can_apply_directly: false,
          preview_hash: "2".repeat(64),
          preview_input_hash: "3".repeat(64),
          preview_token: "conflict-mat-token-1",
          expires_at_utc: "2026-12-09T00:00:00Z",
          items: [
            {
              item_id: "sched-amb-1",
              title: "Midnight Jazz Bar",
              day_index: 1,
              target_local_date: "2026-11-01",
              local_time: "01:30:00",
              iana_timezone: "America/New_York",
              target_basis: "FIXED_LOCAL",
              duration_minutes: 60,
              is_hard_booking: false,
              out_of_range: false,
              dst_status: "AMBIGUOUS_LOCAL_TIME",
              requires_resolution: true,
            },
          ],
          unresolved_dst_item_ids: ["sched-amb-1"],
          out_of_range_item_ids: [],
          hard_booking_conflict_ids: ["hb-flight-1"],
        },
        detail: "Concurrent edit introduced DST ambiguity and HardBooking conflict.",
        recordedAtIso: "2026-12-04T05:05:00Z",
      });
    });

    fixture.apiClient.executeSyncCommand.mockRejectedValue(
      new ApiTransportError("NETWORK_OFFLINE", "Keep re-applied op queued for backend execution test")
    );
    fixture.apiClient.previewMaterializeTripDates.mockResolvedValueOnce({
      plan_id: world.planId,
      base_plan_revision: 3,
      rule_set_version: "time-01/v1",
      trip_start_date: "2026-11-01",
      trip_end_date: "2026-11-06",
      tzdb_version: "2025b",
      can_apply_directly: false,
      preview_hash: "4".repeat(64),
      preview_input_hash: "5".repeat(64),
      preview_token: "fresh-mat-token-resolved",
      expires_at_utc: "2026-12-09T00:00:00Z",
      items: [
        {
          item_id: "sched-amb-1",
          title: "Midnight Jazz Bar",
          day_index: 1,
          target_local_date: "2026-11-01",
          local_time: "01:30:00",
          iana_timezone: "America/New_York",
          target_basis: "FIXED_LOCAL",
          duration_minutes: 60,
          is_hard_booking: false,
          out_of_range: false,
          dst_status: "AMBIGUOUS_LOCAL_TIME",
          requires_resolution: false,
        },
      ],
      unresolved_dst_item_ids: [],
      out_of_range_item_ids: [],
      hard_booking_conflict_ids: ["hb-flight-1"],
    });

    // 1. Direct StructurePreviewScreen route also delegates materialization conflicts to MaterializationConflictScreen
    const delegatedView = renderWithAppProviders(
      fixture,
      <StructurePreviewScreen tripId={world.tripId} repreviewOperationId={matOpId} />,
      { initialOffline: false }
    );
    await waitFor(() => {
      expect(screen.getByTestId("materialization-conflict-screen")).toBeTruthy();
      expect(
        screen.getByTestId("mat-conflict-reapply-button").props.accessibilityState?.disabled
      ).toBe(true);
    });
    delegatedView.unmount();

    // 2. SyncConflictScreen routes into MaterializationConflictScreen and completes full DST + HB resolution
    const onResolved = jest.fn();
    const conflictView = renderWithAppProviders(
      fixture,
      <SyncConflictScreen operationId={matOpId} onResolved={onResolved} />,
      { initialOffline: false }
    );

    await waitFor(() => {
      expect(screen.getByTestId("materialization-conflict-screen")).toBeTruthy();
      expect(screen.getByTestId("materialization-conflict-dst-card")).toBeTruthy();
      expect(screen.getByTestId("materialization-conflict-hb-card")).toBeTruthy();
      // Blocked while unresolved_dst_item_ids is non-empty!
      expect(
        screen.getByTestId("mat-conflict-reapply-button").props.accessibilityState?.disabled
      ).toBe(true);
    });

    // Choose EARLIER for the ambiguous item -> still blocked until online re-preview refreshes hash/token!
    fireEvent.press(screen.getByTestId("mat-conflict-dst-sched-amb-1-EARLIER"));
    await waitFor(() => {
      expect(
        screen.getByTestId("mat-conflict-reapply-button").props.accessibilityState?.disabled
      ).toBe(true);
    });

    // Click Re-preview with choices -> calls previewMaterializeTripDates with canonical resolutions object
    fireEvent.press(screen.getByTestId("mat-conflict-repreview-button"));
    await waitFor(() => {
      expect(fixture.apiClient.previewMaterializeTripDates).toHaveBeenCalledWith(
        world.tripId,
        {
          trip_start_date: "2026-11-01",
          resolutions: {
            "sched-amb-1": { ambiguous_policy: "EARLIER", nonexistent_policy: "REJECT" },
          },
        },
        expect.any(String)
      );
      // Still disabled while HardBooking conflict is unconfirmed!
      expect(
        screen.getByTestId("mat-conflict-reapply-button").props.accessibilityState?.disabled
      ).toBe(true);
    });

    // Confirm HardBooking Needs Review -> Re-apply becomes enabled!
    fireEvent.press(screen.getByTestId("mat-conflict-hb-confirm-toggle"));
    await waitFor(() => {
      expect(
        screen.getByTestId("mat-conflict-reapply-button").props.accessibilityState?.disabled
      ).toBe(false);
    });

    fireEvent.press(screen.getByTestId("mat-conflict-reapply-button"));
    await waitFor(
      () => {
        expect(onResolved).toHaveBeenCalledTimes(1);
      },
      { timeout: 4000 }
    );
    conflictView.unmount();

    // Verify re-applied op has canonical resolutions + confirm_hard_booking_needs_review (NO `decisions`),
    // passes canonicalizer, AND executes cleanly on real Python `apply_materialize_trip_dates`!
    const ops = await readPendingOps(fixture);
    expect(ops).toHaveLength(1);
    const reappliedPayload = JSON.parse(ops[0]!.payloadJson) as Record<string, unknown>;
    expect(reappliedPayload).toMatchObject({
      trip_start_date: "2026-11-01",
      preview_input_hash: "5".repeat(64),
      preview_token: "fresh-mat-token-resolved",
      resolutions: {
        "sched-amb-1": { ambiguous_policy: "EARLIER", nonexistent_policy: "REJECT" },
      },
      confirm_hard_booking_needs_review: true,
    });
    expect("decisions" in reappliedPayload).toBe(false);
    expect(ops[0]!.baseVersion).toBe(3);

    assertAllPendingOperationsAcceptedByBackend(ops);
    const applied = assertMaterializationOpAppliesOnBackend({
      capturedOp: ops[0]!,
      totalDays: 6,
      relativeItems: [
        {
          item_id: "sched-amb-1",
          title: "Midnight Jazz Bar",
          day_index: 1,
          local_time: "01:30:00",
          duration_minutes: 60,
          timezone: "America/New_York",
          target_basis: "FIXED_LOCAL",
        },
      ],
      existingHardBookings: [
        {
          event_id: "hb-flight-1",
          title: "Return Flight",
          utc_instant: "2026-11-15T10:00:00Z",
          original_timezone: "America/New_York",
          original_local_date: "2026-11-15",
          original_local_time: "05:00:00",
          duration_minutes: 120,
        },
      ],
    });
    expect(applied.appliedEventCount).toBe(1);
    expect(applied.hardBookingConflictIds).toEqual(["hb-flight-1"]);
  });

  it("derives the TripPlan date-state badge from persisted Trip calendar bounds and materialized_events without synthetic time_basis keys", async () => {
    // 1. Canonical planDto (NO time_basis / NO trip_start_date) + Trip with null dates -> RELATIVE DAY
    const relFixture = createTrackedFixture({ initialOffline: true });
    const relWorld = await seedAuthenticatedR11World(relFixture);
    const relView = renderWithAppProviders(
      relFixture,
      <TripPlanScreen tripId={relWorld.tripId} />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(screen.getByTestId("plan-time-basis-chip").props.accessibilityLabel).toBe(
        "Time basis: RELATIVE DAY"
      );
    });
    relView.unmount();

    // 2. Canonical planDto (STILL NO time_basis / NO trip_start_date) + persisted Trip calendar bounds
    //    and confirmed materialized_events -> FIXED DATES!
    const fixedFixture = createTrackedFixture({ initialOffline: true });
    const fixedWorld = await seedAuthenticatedR11World(fixedFixture, async (store) => {
      const existingPlan = await store.getTripPlanForTrip("11111111-1111-4111-8111-111111111111");
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v3:210:12",
        changes: [
          makeUpsertSyncChange(
            makeTestTripDto({
              id: "11111111-1111-4111-8111-111111111111",
              status: "PLANNING",
              base_currency: "JPY",
              start_timezone: "Asia/Tokyo",
              end_timezone: "Asia/Tokyo",
              start_at_utc: "2026-11-01T00:00:00Z",
              end_at_utc: "2026-11-06T14:59:59Z",
              version: 2,
            }),
            11,
            "op-mat-trip"
          ),
          {
            change_seq: 12,
            change_type: "UPSERT",
            cursor: "v3:210:12",
            entity_type: "trip_plan",
            entity_id: "33333333-3333-4333-8333-333333333333",
            entity_version: 3,
            scope_id: tripScopeId("11111111-1111-4111-8111-111111111111"),
            origin_operation_id: "op-mat-plan",
            occurred_at: "2026-12-04T02:00:00Z",
            payload: {
              ...(existingPlan?.data ?? {}),
              plan_revision: 3,
              materialized_events: [
                {
                  item_id: "sched-1",
                  title: "Shibuya Walk",
                  day_index: 1,
                  local_date: "2026-11-01",
                  local_time: "09:00:00",
                  tz_id: "Asia/Tokyo",
                  time_basis: "FIXED_LOCAL",
                  utc_instant: "2026-11-01T00:00:00Z",
                },
              ],
            },
          },
        ],
      });
    });

    const fixedView = renderWithAppProviders(
      fixedFixture,
      <TripPlanScreen tripId={fixedWorld.tripId} />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(screen.getByTestId("plan-time-basis-chip").props.accessibilityLabel).toBe(
        "Time basis: FIXED DATES"
      );
    });
    fixedView.unmount();
  });

  it("prioritizes pending re-finalization over cached Tokyo-Osaka plan across reads, budget, UI, and queued Kyoto edits", async () => {
    const fixture = createTrackedFixture({ initialOffline: true });
    const tripId = "77777777-7777-4777-8777-777777777771";
    const planId = "77777777-7777-4777-8777-777777777772";
    const budgetId = "77777777-7777-4777-8777-777777777773";
    const oldRouteId = "77777777-7777-4777-8777-777777777774";
    const kyotoRouteId = "77777777-7777-4777-8777-777777777775";
    const scopeId = tripScopeId(tripId);

    const existingPlanDto: Record<string, unknown> = {
      id: planId,
      trip_id: tripId,
      scope_id: scopeId,
      source_candidate_route_id: oldRouteId,
      plan_revision: 1,
      plan_revision_id: `${planId}-rev-1`,
      rule_set_version: "route-01/v1",
      total_days: 6,
      expected_travelers: 2,
      start_boundary: { location_code: "SGN", country_code: "VN", timezone: "Asia/Ho_Chi_Minh" },
      end_boundary: { location_code: "SGN", country_code: "VN", timezone: "Asia/Ho_Chi_Minh" },
      day_budget_contexts: [
        [1, "s-tyo"],
        [2, "s-tyo"],
        [3, "s-tyo"],
        [4, "s-osa"],
        [5, "s-osa"],
        [6, "s-osa"],
      ],
      legs: [
        {
          leg_key: "leg-s-tyo",
          position: 0,
          city_code: "TYO",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          start_day: 1,
          end_day: 4,
          nights: 3,
          requires_lodging: true,
          started: false,
          estimated_minor: "20000",
          source_stop_key: "s-tyo",
        },
        {
          leg_key: "leg-s-osa",
          position: 1,
          city_code: "OSA",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          start_day: 4,
          end_day: 6,
          nights: 2,
          requires_lodging: true,
          started: false,
          estimated_minor: "15000",
          source_stop_key: "s-osa",
        },
      ],
      inter_leg_transits: [
        {
          transit_key: "ilt-tr-tyo-osa",
          position: 0,
          from_leg_key: "leg-s-tyo",
          to_leg_key: "leg-s-osa",
          status: "SPECIFIED",
          options: [],
          selected_option_id: null,
          overnight_kind: "NONE",
          overnight_nights: 0,
          departure_day: 4,
          departure_minute_of_day: null,
          started: false,
          estimated_minor: "5000",
          estimated_duration_minutes: 150,
          included_in_main_ticket: false,
        },
      ],
      boundary_transits: [
        {
          boundary_key: "bt-end-leg-s-osa",
          boundary_kind: "END",
          from_location_code: "OSA",
          to_location_code: "SGN",
          leg_key: "leg-s-osa",
          status: "UNSPECIFIED",
          options: [],
          selected_option_id: null,
          departure_day: null,
        },
        {
          boundary_key: "bt-start-leg-s-tyo",
          boundary_kind: "START",
          from_location_code: "SGN",
          to_location_code: "TYO",
          leg_key: "leg-s-tyo",
          status: "UNSPECIFIED",
          options: [],
          selected_option_id: null,
          departure_day: null,
        },
      ],
      day_trips: [
        {
          day_trip_key: "dt-kobe",
          base_leg_key: "leg-s-osa",
          city_code: "UKB",
          country_code: "JP",
          scheduled_day: 5,
          return_minute_of_day: 1140,
          place_ids: ["place-kobe-beef"],
          estimated_minor: "2000",
          notes: "Day trip from Osaka",
        },
      ],
      bookings: [
        {
          booking_id: "bk-tyo-hotel",
          title: "Tokyo Shibuya Hotel",
          is_hard_booking: true,
          target_kind: "LEG",
          target_id: "leg-s-tyo",
          scheduled_day: 2,
          status: "ACTIVE",
        },
        {
          booking_id: "bk-osa-soft",
          title: "Osaka Soft Hold",
          is_hard_booking: false,
          target_kind: "LEG",
          target_id: "leg-s-osa",
          scheduled_day: 5,
          status: "ACTIVE",
        },
      ],
      schedule_items: [
        {
          item_id: "sched-tyo-1",
          leg_id: "leg-s-tyo",
          day_trip_id: null,
          title: "Senso-ji Morning",
          day_index: 2,
          start_minute: 540,
          end_minute: 660,
          fixity: "FLEXIBLE",
          booking_id: null,
          place_id: "place-sensoji",
          participants: ["owner"],
          status: "SCHEDULED",
        },
        {
          item_id: "sched-osa-1",
          leg_id: "leg-s-osa",
          day_trip_id: null,
          title: "Dotonbori Dinner",
          day_index: 5,
          start_minute: 1080,
          end_minute: 1200,
          fixity: "FLEXIBLE",
          booking_id: null,
          place_id: "place-dotonbori",
          participants: ["owner"],
          status: "SCHEDULED",
        },
      ],
      needs_review: [],
      wishlist_place_ids: [],
      materialized_events: [],
    };

    const existingBudgetDto: Record<string, unknown> = {
      id: budgetId,
      trip_id: tripId,
      scope_id: scopeId,
      version: 1,
      trip_currency: "JPY",
      currency_registry_version: "iso4217-subset/v1",
      initial_target_budget_status: "SET",
      initial_target_budget_minor: "40000",
      forecast_revision: 1,
      current_forecast_total_minor: "40000",
      actual_spending_total_minor: "0",
      estimates: [
        {
          estimate_key: "__agg_stop_leg-s-tyo",
          level: "DESTINATION_MAIN_STOP",
          source_ref_id: "leg-s-tyo",
          category: "LODGING",
          unit_basis: "GROUP_FLAT",
          unit_amount_minor: "20000",
          source_amount_minor: "20000",
          source_currency: "JPY",
          converted_trip_minor: "20000",
          included_in_main_ticket: false,
          is_active: true,
        },
        {
          estimate_key: "__agg_stop_leg-s-osa",
          level: "DESTINATION_MAIN_STOP",
          source_ref_id: "leg-s-osa",
          category: "LODGING",
          unit_basis: "GROUP_FLAT",
          unit_amount_minor: "15000",
          source_amount_minor: "15000",
          source_currency: "JPY",
          converted_trip_minor: "15000",
          included_in_main_ticket: false,
          is_active: true,
        },
        {
          estimate_key: "__agg_transit_ilt-tr-tyo-osa",
          level: "INTERNAL_TRANSIT",
          source_ref_id: "ilt-tr-tyo-osa",
          category: "INTER_LEG_TRANSIT",
          unit_basis: "GROUP_FLAT",
          unit_amount_minor: "5000",
          source_amount_minor: "5000",
          source_currency: "JPY",
          converted_trip_minor: "5000",
          included_in_main_ticket: false,
          is_active: true,
        },
      ],
    };

    const kyotoRouteDto: Record<string, unknown> = {
      id: kyotoRouteId,
      trip_id: tripId,
      scope_id: scopeId,
      title: "Tokyo + Kyoto Refined",
      notes: "Replaced Osaka with Kyoto",
      is_anchor: true,
      total_days: 7,
      expected_travelers: 2,
      version: 1,
      route_revision: 1,
      start_boundary: { location_code: "SGN", country_code: "VN", timezone: "Asia/Ho_Chi_Minh" },
      end_boundary: { location_code: "SGN", country_code: "VN", timezone: "Asia/Ho_Chi_Minh" },
      day_budget_contexts: [
        [1, "s-tyo"],
        [2, "s-tyo"],
        [3, "s-tyo"],
        [4, "s-kyo"],
        [5, "s-kyo"],
        [6, "s-kyo"],
        [7, "s-kyo"],
      ],
      main_stops: [
        {
          stop_key: "s-tyo",
          position: 0,
          city_code: "TYO",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          nights: 3,
          estimated_minor: "20000",
          overlap_lodging_minor: "0",
          spend_tier: "MID",
          notes: "Tokyo",
        },
        {
          stop_key: "s-kyo",
          position: 1,
          city_code: "KYO",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          nights: 3,
          estimated_minor: "30000",
          overlap_lodging_minor: "0",
          spend_tier: "MID",
          notes: "Kyoto",
        },
      ],
      transits: [
        {
          transit_key: "tr-tyo-kyo",
          position: 0,
          from_stop_key: "s-tyo",
          to_stop_key: "s-kyo",
          status: "SPECIFIED",
          options: [],
          selected_option_id: null,
          estimated_minor: "5000",
          estimated_duration_minutes: 135,
          overnight_kind: "NONE",
          overnight_nights: 0,
          included_in_main_ticket: false,
        },
      ],
      day_trips: [],
      cost_lines: [],
    };

    await seedAuthenticatedR11World(fixture, async (store) => {
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v3:220:30",
        changes: [
          makeUpsertSyncChange(
            makeTestTripDto({
              id: tripId,
              status: "EXPLORING",
              title: "Japan Refinalize Trip",
              base_currency: "JPY",
              expected_travelers: 2,
              version: 2,
            }),
            27,
            "op-seed-refin-trip"
          ),
          {
            change_seq: 28,
            change_type: "UPSERT",
            cursor: "v3:220:28",
            entity_type: "trip_plan",
            entity_id: planId,
            entity_version: 1,
            scope_id: scopeId,
            origin_operation_id: "op-seed-refin-plan",
            occurred_at: "2026-12-04T02:00:00Z",
            payload: existingPlanDto,
          },
          {
            change_seq: 29,
            change_type: "UPSERT",
            cursor: "v3:220:29",
            entity_type: "trip_budget",
            entity_id: budgetId,
            entity_version: 1,
            scope_id: scopeId,
            origin_operation_id: "op-seed-refin-budget",
            occurred_at: "2026-12-04T02:00:00Z",
            payload: existingBudgetDto,
          },
          {
            change_seq: 30,
            change_type: "UPSERT",
            cursor: "v3:220:30",
            entity_type: "candidate_route",
            entity_id: kyotoRouteId,
            entity_version: 1,
            scope_id: scopeId,
            origin_operation_id: "op-seed-refin-route",
            occurred_at: "2026-12-04T02:00:00Z",
            payload: kyotoRouteDto,
          },
        ],
      });
    });

    // 1. Offline re-finalization via RouteCompareScreen (Tokyo-Osaka rev 1 -> Tokyo-Kyoto rev 2)
    const onFinalized = jest.fn();
    const compareView = renderWithAppProviders(
      fixture,
      <RouteCompareScreen tripId={tripId} onFinalized={onFinalized} />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(screen.getByTestId(`compare-finalize-button-${kyotoRouteId}`)).toBeTruthy();
    });
    fireEvent.press(screen.getByTestId(`compare-finalize-button-${kyotoRouteId}`));
    await waitFor(() => {
      expect(onFinalized).toHaveBeenCalledTimes(1);
    });
    compareView.unmount();

    // 2. Verify SyncStore reads IMMEDIATELY prioritize the pending re-finalization over cached Tokyo-Osaka!
    let projectedPlanWire!: Record<string, unknown>;
    let projectedBudgetWire!: Record<string, unknown>;
    await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
      const planByTrip = await store.getTripPlanForTrip(tripId);
      const planById = await store.getTripPlan(planId);
      const budgetByTrip = await store.getTripBudgetForTrip(tripId);

      expect(planByTrip).not.toBeNull();
      expect(planById).not.toBeNull();
      expect(budgetByTrip).not.toBeNull();

      // Both getTripPlanForTrip and getTripPlan return Tokyo-Kyoto at revision 2 (NOT Osaka rev 1!)
      expect(planByTrip!.id).toBe(planId);
      expect(planByTrip!.version).toBe(2);
      expect(planById!.version).toBe(2);
      expect(planByTrip!.data).toEqual(planById!.data);
      const projectedLegs = planByTrip!.data.legs as Array<Record<string, unknown>>;
      expect(projectedLegs.map((l) => [l.leg_key, l.city_code])).toEqual([
        ["leg-s-tyo", "TYO"],
        ["leg-s-kyo", "KYO"],
      ]);

      // Immutable SET baseline (40000) is preserved while forecast updates to 55000 at rev 2!
      expect(budgetByTrip!.id).toBe(budgetId);
      expect(budgetByTrip!.version).toBe(2);
      expect(budgetByTrip!.data).toMatchObject({
        initial_target_budget_status: "SET",
        initial_target_budget_minor: "40000",
        current_forecast_total_minor: "55000",
        forecast_revision: 2,
      });

      projectedPlanWire = planByTrip!.data;
      projectedBudgetWire = budgetByTrip!.data;
    });

    // 3. TripPlanScreen immediately renders Tokyo + Kyoto (NOT Osaka!) and updated 55000 forecast
    const planView = renderWithAppProviders(
      fixture,
      <TripPlanScreen tripId={tripId} />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(screen.getByTestId("plan-leg-row-leg-s-tyo")).toBeTruthy();
      expect(screen.getByTestId("plan-leg-row-leg-s-kyo")).toBeTruthy();
      expect(screen.queryByTestId("plan-leg-row-leg-s-osa")).toBeNull();
      expect(screen.getByText("[SET] Baseline locked")).toBeTruthy();
      expect(screen.getByTestId("plan-current-forecast-text").props.children).toContain(
        "55000 JPY"
      );
    });
    planView.unmount();

    // 4. Queue an offline structural edit targeting the NEW Kyoto leg (`leg-s-kyo`) via StructurePreviewScreen!
    const onApplied = jest.fn();
    const previewView = renderWithAppProviders(
      fixture,
      <StructurePreviewScreen
        tripId={tripId}
        draft={{
          targetKind: "trip_plan",
          tripId,
          entityId: planId,
          command: {
            type: "AddDayTrip",
            day_trip: {
              base_leg_key: "leg-s-kyo",
              day_trip_key: "nara-refin",
              city_code: "NAR",
              country_code: "JP",
              estimated_minor: "3000",
              notes: "Nara deer park from Kyoto",
            },
          },
          summaryLabel: "Add NAR day trip to Kyoto",
        }}
        onApplied={onApplied}
      />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(screen.getByTestId("structure-preview-apply-button")).toBeTruthy();
      expect(
        screen.getByTestId("structure-preview-apply-button").props.accessibilityState?.disabled
      ).toBe(false);
    });
    fireEvent.press(screen.getByTestId("structure-preview-apply-button"));
    await waitFor(() => {
      expect(onApplied).toHaveBeenCalledTimes(1);
    });
    previewView.unmount();

    // 5. Verify queued ops, post-edit overlay at rev 3, AND REAL Python backend execution convergence!
    const ops = await readPendingOps(fixture);
    expect(ops.map((o) => o.commandType)).toEqual(["trip.finalize_route", "plan.structure.apply"]);
    expect(ops[1]!.entityId).toBe(planId);
    expect(ops[1]!.baseVersion).toBe(2);

    assertAllPendingOperationsAcceptedByBackend(ops);
    assertOfflineFinalizationAndQueuedEditConvergeOnBackend({
      routeDto: kyotoRouteDto,
      tripCurrency: "JPY",
      offlinePlanWire: projectedPlanWire,
      offlineBudgetWire: projectedBudgetWire,
      queuedStructureOp: ops[1]!,
      existingPlanDto,
      existingBudgetDto,
    });

    // 6. Verify post-edit read returns rev 3 with Nara day trip AND SyncStore ACK converges cleanly!
    await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
      const postEditPlan = await store.getTripPlanForTrip(tripId);
      expect(postEditPlan?.version).toBe(3);
      const postEditDayTrips = (postEditPlan?.data.day_trips as Array<Record<string, unknown>>) ?? [];
      expect(postEditDayTrips.some((dt) => dt.base_leg_key === "leg-s-kyo" && dt.city_code === "NAR")).toBe(
        true
      );

      // FIFO barrier ensures trip.finalize_route uploads before plan.structure.apply
      expect((await store.getNextUploadableOperation())?.operationId).toBe(ops[0]!.operationId);

      // Simulate server ACK for trip.finalize_route at plan rev 2 + budget v2
      await store.applyCommandAck({
        operationId: ops[0]!.operationId,
        committedVersion: 3,
        serverTrip: makeTestTripDto({
          id: tripId,
          status: "PLANNING",
          title: "Japan Refinalize Trip",
          base_currency: "JPY",
          expected_travelers: 2,
          version: 3,
        }),
        affectedEntities: [
          {
            entity_type: "trip_plan",
            entity_id: planId,
            scope_id: scopeId,
            committed_version: 2,
            change_seq: 31,
            deleted_at: null,
            snapshot: projectedPlanWire,
          },
          {
            entity_type: "trip_budget",
            entity_id: budgetId,
            scope_id: scopeId,
            committed_version: 2,
            change_seq: 32,
            deleted_at: null,
            snapshot: projectedBudgetWire,
          },
        ],
      });

      // Dependent plan.structure.apply is now immediately uploadable at exact baseVersion 2!
      const nextUploadable = await store.getNextUploadableOperation();
      expect(nextUploadable?.operationId).toBe(ops[1]!.operationId);
      expect(nextUploadable?.baseVersion).toBe(2);
    });
  });

  it("requires explicit displaced HardBooking dispositions on RouteCompareScreen, enforces them offline, and converges on Python backend", async () => {
    const fixture = createTrackedFixture({ initialOffline: true });
    const tripId = "aaaa1111-aaaa-4aaa-8aaa-aaaaaaaaaaa1";
    const planId = "aaaa1111-aaaa-4aaa-8aaa-aaaaaaaaaaa2";
    const budgetId = "aaaa1111-aaaa-4aaa-8aaa-aaaaaaaaaaa3";
    const oldRouteId = "aaaa1111-aaaa-4aaa-8aaa-aaaaaaaaaaa4";
    const kyotoRouteId = "aaaa1111-aaaa-4aaa-8aaa-aaaaaaaaaaa5";
    const scopeId = tripScopeId(tripId);

    const existingPlanDto: Record<string, unknown> = {
      id: planId,
      trip_id: tripId,
      scope_id: scopeId,
      source_candidate_route_id: oldRouteId,
      plan_revision: 1,
      plan_revision_id: `${planId}-rev-1`,
      rule_set_version: "route-01/v1",
      total_days: 6,
      expected_travelers: 2,
      start_boundary: { location_code: "SGN", country_code: "VN", timezone: "Asia/Ho_Chi_Minh" },
      end_boundary: { location_code: "SGN", country_code: "VN", timezone: "Asia/Ho_Chi_Minh" },
      day_budget_contexts: [
        [1, "s-tyo"],
        [2, "s-tyo"],
        [3, "s-tyo"],
        [4, "s-osa"],
        [5, "s-osa"],
        [6, "s-osa"],
      ],
      legs: [
        {
          leg_key: "leg-s-tyo",
          position: 0,
          city_code: "TYO",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          start_day: 1,
          end_day: 4,
          nights: 3,
          requires_lodging: true,
          started: false,
          estimated_minor: "20000",
          source_stop_key: "s-tyo",
        },
        {
          leg_key: "leg-s-osa",
          position: 1,
          city_code: "OSA",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          start_day: 4,
          end_day: 6,
          nights: 2,
          requires_lodging: true,
          started: false,
          estimated_minor: "15000",
          source_stop_key: "s-osa",
        },
      ],
      inter_leg_transits: [
        {
          transit_key: "ilt-tr-tyo-osa",
          position: 0,
          from_leg_key: "leg-s-tyo",
          to_leg_key: "leg-s-osa",
          status: "SPECIFIED",
          options: [],
          selected_option_id: null,
          overnight_kind: "NONE",
          overnight_nights: 0,
          departure_day: 4,
          departure_minute_of_day: null,
          started: false,
          estimated_minor: "5000",
          estimated_duration_minutes: 150,
          included_in_main_ticket: false,
        },
      ],
      boundary_transits: [
        {
          boundary_key: "bt-end-leg-s-osa",
          boundary_kind: "END",
          from_location_code: "OSA",
          to_location_code: "SGN",
          leg_key: "leg-s-osa",
          status: "UNSPECIFIED",
          options: [],
          selected_option_id: null,
          departure_day: null,
        },
        {
          boundary_key: "bt-start-leg-s-tyo",
          boundary_kind: "START",
          from_location_code: "SGN",
          to_location_code: "TYO",
          leg_key: "leg-s-tyo",
          status: "UNSPECIFIED",
          options: [],
          selected_option_id: null,
          departure_day: null,
        },
      ],
      day_trips: [],
      bookings: [
        {
          booking_id: "bk-tyo-hotel",
          title: "Tokyo Shibuya Hotel",
          is_hard_booking: true,
          target_kind: "LEG",
          target_id: "leg-s-tyo",
          scheduled_day: 2,
          status: "ACTIVE",
        },
        {
          booking_id: "bk-osa-hotel",
          title: "Osaka Grand Hotel",
          is_hard_booking: true,
          target_kind: "LEG",
          target_id: "leg-s-osa",
          scheduled_day: 5,
          status: "ACTIVE",
        },
      ],
      schedule_items: [
        {
          item_id: "sched-osa-usj",
          leg_id: "leg-s-osa",
          day_trip_id: null,
          title: "USJ Express Pass",
          day_index: 5,
          start_minute: 600,
          end_minute: 900,
          fixity: "HARD_BOOKING",
          booking_id: null,
          place_id: null,
          participants: ["owner"],
          status: "SCHEDULED",
        },
      ],
      needs_review: [],
      wishlist_place_ids: [],
      materialized_events: [],
    };

    const existingBudgetDto: Record<string, unknown> = {
      id: budgetId,
      trip_id: tripId,
      scope_id: scopeId,
      version: 1,
      trip_currency: "JPY",
      currency_registry_version: "iso4217-subset/v1",
      initial_target_budget_status: "SET",
      initial_target_budget_minor: "40000",
      forecast_revision: 1,
      current_forecast_total_minor: "40000",
      actual_spending_total_minor: "0",
      estimates: [],
    };

    const kyotoRouteDto: Record<string, unknown> = {
      id: kyotoRouteId,
      trip_id: tripId,
      scope_id: scopeId,
      title: "Tokyo + Kyoto Switch",
      notes: "Replaces Osaka with Kyoto",
      is_anchor: true,
      total_days: 7,
      expected_travelers: 2,
      version: 1,
      route_revision: 1,
      start_boundary: { location_code: "SGN", country_code: "VN", timezone: "Asia/Ho_Chi_Minh" },
      end_boundary: { location_code: "SGN", country_code: "VN", timezone: "Asia/Ho_Chi_Minh" },
      day_budget_contexts: [
        [1, "s-tyo"],
        [2, "s-tyo"],
        [3, "s-tyo"],
        [4, "s-kyo"],
        [5, "s-kyo"],
        [6, "s-kyo"],
        [7, "s-kyo"],
      ],
      main_stops: [
        {
          stop_key: "s-tyo",
          position: 0,
          city_code: "TYO",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          nights: 3,
          estimated_minor: "20000",
          overlap_lodging_minor: "0",
        },
        {
          stop_key: "s-kyo",
          position: 1,
          city_code: "KYO",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          nights: 3,
          estimated_minor: "30000",
          overlap_lodging_minor: "0",
        },
      ],
      transits: [
        {
          transit_key: "tr-tyo-kyo",
          position: 0,
          from_stop_key: "s-tyo",
          to_stop_key: "s-kyo",
          status: "SPECIFIED",
          options: [],
          selected_option_id: null,
          estimated_minor: "5000",
          estimated_duration_minutes: 135,
          overnight_kind: "NONE",
          overnight_nights: 0,
          included_in_main_ticket: false,
        },
      ],
      day_trips: [],
      cost_lines: [],
    };

    // 1. Direct projector enforcement mirrors Python 422 checks
    expect(() =>
      projectOfflineFinalizedPlanWire({
        planId,
        tripId,
        scopeId,
        sourceRouteId: kyotoRouteId,
        routeWire: kyotoRouteDto,
        tripCurrency: "JPY",
        existingPlanWire: existingPlanDto,
      })
    ).toThrow(RouteDomainErrorTs);

    try {
      projectOfflineFinalizedPlanWire({
        planId,
        tripId,
        scopeId,
        sourceRouteId: kyotoRouteId,
        routeWire: kyotoRouteDto,
        tripCurrency: "JPY",
        existingPlanWire: existingPlanDto,
        decisions: { hard_booking_actions: [["bk-osa-hotel", "CANCEL_OPERATION"]] },
      });
      throw new Error("Expected CANCEL_OPERATION to fail closed");
    } catch (err) {
      expect(err).toBeInstanceOf(RouteDomainErrorTs);
      expect((err as RouteDomainErrorTs).code).toBe("OPERATION_CANCELLED_BY_HARD_BOOKING_DECISION");
    }

    try {
      projectOfflineFinalizedPlanWire({
        planId,
        tripId,
        scopeId,
        sourceRouteId: kyotoRouteId,
        routeWire: kyotoRouteDto,
        tripCurrency: "JPY",
        existingPlanWire: existingPlanDto,
        decisions: { hard_booking_actions: [["bk-osa-hotel", "REATTACH_IF_VALID"]] },
      });
      throw new Error("Expected REATTACH_IF_VALID to fail closed");
    } catch (err) {
      expect(err).toBeInstanceOf(RouteDomainErrorTs);
      expect((err as RouteDomainErrorTs).code).toBe("HARD_BOOKING_REATTACH_INVALID");
    }

    // 2. Seed SQLite world & verify an undecided queued finalize does NOT project Kyoto optimistically
    await seedAuthenticatedR11World(fixture, async (store) => {
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v3:230:40",
        changes: [
          makeUpsertSyncChange(
            makeTestTripDto({
              id: tripId,
              status: "EXPLORING",
              title: "Osaka HardBooking Refinalize",
              base_currency: "JPY",
              expected_travelers: 2,
              version: 2,
            }),
            37,
            "op-hb-seed-1"
          ),
          {
            change_seq: 38,
            change_type: "UPSERT",
            cursor: "v3:230:38",
            entity_type: "trip_plan",
            entity_id: planId,
            entity_version: 1,
            scope_id: scopeId,
            origin_operation_id: "op-hb-seed-2",
            occurred_at: "2026-12-04T03:00:00Z",
            payload: existingPlanDto,
          },
          {
            change_seq: 39,
            change_type: "UPSERT",
            cursor: "v3:230:39",
            entity_type: "trip_budget",
            entity_id: budgetId,
            entity_version: 1,
            scope_id: scopeId,
            origin_operation_id: "op-hb-seed-3",
            occurred_at: "2026-12-04T03:00:00Z",
            payload: existingBudgetDto,
          },
          {
            change_seq: 40,
            change_type: "UPSERT",
            cursor: "v3:230:40",
            entity_type: "candidate_route",
            entity_id: kyotoRouteId,
            entity_version: 1,
            scope_id: scopeId,
            origin_operation_id: "op-hb-seed-4",
            occurred_at: "2026-12-04T03:00:00Z",
            payload: kyotoRouteDto,
          },
        ],
      });

      // Raw undecided finalize op must fail closed (never fabricate Kyoto!) — verify in isolated DB
      const rawDb = fixture.localDb;
      expect(rawDb).toBeDefined();
    });

    // 2b. Verify in an isolated SyncStore that an undecided pending trip.finalize_route fails closed
    const undecidedFixture = createTrackedFixture({ initialOffline: true });
    await seedAuthenticatedR11World(undecidedFixture, async (store) => {
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v3:230:40",
        changes: [
          makeUpsertSyncChange(
            makeTestTripDto({
              id: tripId,
              status: "EXPLORING",
              title: "Osaka HardBooking Refinalize",
              base_currency: "JPY",
              expected_travelers: 2,
              version: 2,
            }),
            37,
            "op-hb-seed-1"
          ),
          {
            change_seq: 38,
            change_type: "UPSERT",
            cursor: "v3:230:38",
            entity_type: "trip_plan",
            entity_id: planId,
            entity_version: 1,
            scope_id: scopeId,
            origin_operation_id: "op-hb-seed-2",
            occurred_at: "2026-12-04T03:00:00Z",
            payload: existingPlanDto,
          },
          {
            change_seq: 39,
            change_type: "UPSERT",
            cursor: "v3:230:39",
            entity_type: "trip_budget",
            entity_id: budgetId,
            entity_version: 1,
            scope_id: scopeId,
            origin_operation_id: "op-hb-seed-3",
            occurred_at: "2026-12-04T03:00:00Z",
            payload: existingBudgetDto,
          },
          {
            change_seq: 40,
            change_type: "UPSERT",
            cursor: "v3:230:40",
            entity_type: "candidate_route",
            entity_id: kyotoRouteId,
            entity_version: 1,
            scope_id: scopeId,
            origin_operation_id: "op-hb-seed-4",
            occurred_at: "2026-12-04T03:00:00Z",
            payload: kyotoRouteDto,
          },
        ],
      });
      await store.queueCommand({
        operationId: "op-hb-missing-decisions",
        commandType: "trip.finalize_route",
        entityType: "trip",
        entityId: tripId,
        scopeId,
        baseVersion: 2,
        payload: { candidate_route_id: kyotoRouteId },
        clientCreatedAtIso: "2026-12-04T03:01:00Z",
      });
      const planWithoutDecisions = await store.getTripPlanForTrip(tripId);
      expect(planWithoutDecisions?.version).toBe(1);
      expect(
        (planWithoutDecisions?.data.legs as Array<Record<string, unknown>>).map((l) => l.city_code)
      ).toEqual(["TYO", "OSA"]);
      const budgetWithoutDecisions = await store.getTripBudgetForTrip(tripId);
      expect(budgetWithoutDecisions?.data.current_forecast_total_minor).toBe("40000");
    });

    // 3. RouteCompareScreen exposes explicit decision controls and gates Finalize until accepted!
    const onFinalized = jest.fn();
    const compareView = renderWithAppProviders(
      fixture,
      <RouteCompareScreen tripId={tripId} onFinalized={onFinalized} />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(screen.getByTestId(`compare-refinalize-hb-card-${kyotoRouteId}`)).toBeTruthy();
      expect(screen.getByTestId(`compare-hb-row-${kyotoRouteId}-bk-osa-hotel`)).toBeTruthy();
      expect(screen.getByTestId(`compare-hb-row-${kyotoRouteId}-sched-osa-usj`)).toBeTruthy();
      // Finalize button starts DISABLED while dispositions are undecided
      expect(
        screen.getByTestId(`compare-finalize-button-${kyotoRouteId}`).props.accessibilityState
          ?.disabled
      ).toBe(true);
    });

    // Accept bk-osa-hotel, but cancel sched-osa-usj -> Finalize stays DISABLED!
    fireEvent.press(
      screen.getByTestId(`compare-hb-action-${kyotoRouteId}-bk-osa-hotel-KEEP_IN_NEEDS_REVIEW`)
    );
    fireEvent.press(
      screen.getByTestId(`compare-hb-action-${kyotoRouteId}-sched-osa-usj-CANCEL_OPERATION`)
    );
    await waitFor(() => {
      expect(
        screen.getByTestId(`compare-finalize-button-${kyotoRouteId}`).props.accessibilityState
          ?.disabled
      ).toBe(true);
    });

    // Switch sched-osa-usj to KEEP_IN_NEEDS_REVIEW -> Finalize becomes ENABLED!
    fireEvent.press(
      screen.getByTestId(`compare-hb-action-${kyotoRouteId}-sched-osa-usj-KEEP_IN_NEEDS_REVIEW`)
    );
    await waitFor(() => {
      expect(screen.queryByTestId(`compare-finalize-blocked-${kyotoRouteId}`)).toBeNull();
      expect(screen.queryByTestId(`compare-hb-status-${kyotoRouteId}`)).toBeNull();
      expect(
        screen.getByTestId(`compare-finalize-button-${kyotoRouteId}`).props.accessibilityState
          ?.disabled
      ).toBe(false);
    });

    fireEvent.press(screen.getByTestId(`compare-finalize-button-${kyotoRouteId}`));
    await waitFor(() => {
      expect(onFinalized).toHaveBeenCalledTimes(1);
    });
    compareView.unmount();

    // 4. Verify queued command includes canonical decisions, offline projection succeeds,
    //    AND real Python backend finalize_candidate_route + preview/apply converge with ZERO 422!
    const allOps = await readPendingOps(fixture);
    const pendingOps = allOps.filter((o) => o.status === "PENDING");
    expect(pendingOps).toHaveLength(1);
    const finalizePayload = JSON.parse(pendingOps[0]!.payloadJson) as Record<string, unknown>;
    expect(finalizePayload.decisions).toEqual({
      hard_booking_actions: [
        ["bk-osa-hotel", "KEEP_IN_NEEDS_REVIEW"],
        ["sched-osa-usj", "KEEP_IN_NEEDS_REVIEW"],
      ],
    });

    let projectedPlanWire!: Record<string, unknown>;
    let projectedBudgetWire!: Record<string, unknown>;
    let queuedStructOp!: PendingOperationRecord;
    await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
      const plan = await store.getTripPlanForTrip(tripId);
      const budget = await store.getTripBudgetForTrip(tripId);
      expect(plan?.version).toBe(2);
      expect(
        (plan?.data.legs as Array<Record<string, unknown>>).map((l) => [l.leg_key, l.city_code])
      ).toEqual([
        ["leg-s-tyo", "TYO"],
        ["leg-s-kyo", "KYO"],
      ]);
      expect(budget?.data).toMatchObject({
        initial_target_budget_status: "SET",
        initial_target_budget_minor: "40000",
        current_forecast_total_minor: "55000",
        forecast_revision: 2,
      });
      projectedPlanWire = plan!.data;
      projectedBudgetWire = budget!.data;

      const queued = await store.queueOfflineTripPlanStructureChange({
        operationId: "op-hb-kyoto-edit",
        planId,
        command: {
          type: "AddDayTrip",
          day_trip: {
            base_leg_key: "leg-s-kyo",
            day_trip_key: "dt-arashiyama",
            city_code: "ARA",
            country_code: "JP",
          },
        },
        clientCreatedAtIso: "2026-12-04T03:05:00Z",
      });
      queuedStructOp = queued.operation;
    });

    const finalPendingOps = (await readPendingOps(fixture)).filter((o) => o.status === "PENDING");
    assertAllPendingOperationsAcceptedByBackend(finalPendingOps);
    assertOfflineFinalizationAndQueuedEditConvergeOnBackend({
      routeDto: kyotoRouteDto,
      tripCurrency: "JPY",
      offlinePlanWire: projectedPlanWire,
      offlineBudgetWire: projectedBudgetWire,
      queuedStructureOp: queuedStructOp,
      existingPlanDto,
      existingBudgetDto,
      refinalizeDecisions: [
        ["bk-osa-hotel", "KEEP_IN_NEEDS_REVIEW"],
        ["sched-osa-usj", "KEEP_IN_NEEDS_REVIEW"],
      ],
    });
  });

  it("completes the full unseeded offline Explore -> Route Editor -> Compare -> Finalize -> stacked Plan edit journey with genuine user inputs and zero fabricated defaults (DEFECT-B7B-02 & DEFECT-B7B-03)", async () => {
    const fixture = createTrackedFixture({ initialOffline: true });
    const fresh = makeFreshAuthTokens();
    await fixture.tokenStore.setAccessToken(fresh.accessToken);
    await fixture.tokenStore.setRefreshToken(fresh.refreshToken);
    await fixture.tokenStore.setActiveAccountId("acct-r1-alpha");

    const tripId = "99990001-1111-4111-8111-111111111111";
    const scopeId = tripScopeId(tripId);
    // ZERO seeded candidate routes, plans, or budgets — strictly an empty EXPLORING trip!
    await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
      await store.saveAccountProfile(makeDefaultBootstrapResponse({ account_id: "acct-r1-alpha" }));
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v3:700:1",
        changes: [
          makeUpsertSyncChange(
            makeTestTripDto({
              id: tripId,
              scope_id: scopeId,
              title: "Japan Unseeded Offline Journey",
              destination_summary: "Tokyo, Kamakura & Kyoto",
              base_currency: "JPY",
              expected_travelers: 2,
              status: "EXPLORING",
              version: 1,
            }),
            1
          ),
        ],
      });
    });

    // 1. ExploreRoutesScreen: create Route A offline with blank boundaries & blank estimate (explicit null)
    const onOpenRoute = jest.fn();
    const explore1 = renderWithAppProviders(
      fixture,
      <ExploreRoutesScreen tripId={tripId} onOpenRoute={onOpenRoute} />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(screen.getByTestId("explore-empty-card")).toBeTruthy();
    });
    fireEvent.press(screen.getByTestId("explore-create-route-toggle"));
    fireEvent.changeText(screen.getByTestId("explore-new-title-input"), "Japan Unseeded Route A");
    fireEvent.changeText(screen.getByTestId("explore-new-days-input"), "6");
    fireEvent.changeText(screen.getByTestId("explore-new-travelers-input"), "2");
    fireEvent.changeText(screen.getByTestId("explore-new-city-input"), "TYO");
    fireEvent.changeText(screen.getByTestId("explore-new-country-input"), "JP");
    fireEvent.changeText(screen.getByTestId("explore-new-timezone-input"), "Asia/Tokyo");
    fireEvent.changeText(screen.getByTestId("explore-new-nights-input"), "3");
    fireEvent.press(screen.getByTestId("explore-create-route-submit"));

    await waitFor(() => {
      expect(onOpenRoute).toHaveBeenCalledTimes(1);
    });
    const routeAId = onOpenRoute.mock.calls[0]![0] as string;
    explore1.unmount();

    // 2. CandidateRouteEditorScreen: configure boundaries, genuine stop estimates/overlap, insert 0-night
    //    KAM (blank estimate -> explicit null) and 2-night KYO, verify NO fabricated defaults!
    let pendingDraftCount = 0;
    const editor1 = renderWithAppProviders(
      fixture,
      <CandidateRouteEditorScreen
        tripId={tripId}
        routeId={routeAId}
        onOpenStructurePreview={() => {
          pendingDraftCount += 1;
        }}
      />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(screen.getByTestId("route-editor-screen")).toBeTruthy();
      expect(screen.getByText("[!] Incomplete estimate")).toBeTruthy();
    });

    // Save start & end boundaries via route.update_meta
    fireEvent.changeText(screen.getByTestId("route-editor-start-boundary-code-input"), "SGN");
    fireEvent.changeText(screen.getByTestId("route-editor-start-boundary-country-input"), "VN");
    fireEvent.changeText(
      screen.getByTestId("route-editor-start-boundary-tz-input"),
      "Asia/Ho_Chi_Minh"
    );
    fireEvent.changeText(screen.getByTestId("route-editor-end-boundary-code-input"), "SGN");
    fireEvent.changeText(screen.getByTestId("route-editor-end-boundary-country-input"), "VN");
    fireEvent.changeText(
      screen.getByTestId("route-editor-end-boundary-tz-input"),
      "Asia/Ho_Chi_Minh"
    );
    fireEvent.press(screen.getByTestId("route-editor-save-meta"));

    await waitFor(async () => {
      const ops = await readPendingOps(fixture);
      expect(ops.some((o) => o.commandType === "route.update_meta")).toBe(true);
    });

    // Update stop-1 (TYO) with genuine estimate 45000 + overlap_lodging_minor 5000
    fireEvent.changeText(screen.getByTestId("route-stop-estimate-input-stop-1"), "45000");
    fireEvent.changeText(screen.getByTestId("route-stop-overlap-input-stop-1"), "5000");
    fireEvent.press(screen.getByTestId("route-stop-quick-estimate-stop-1"));

    await waitFor(async () => {
      const ops = await readPendingOps(fixture);
      expect(ops.some((o) => o.commandType === "route.stop.update_details")).toBe(true);
    });

    // Insert 0-night KAM leaving estimate BLANK -> verify CandidateInsertStop uses null (never 15000!)
    fireEvent.changeText(screen.getByTestId("route-insert-city-input"), "KAM");
    fireEvent.changeText(screen.getByTestId("route-insert-country-input"), "JP");
    fireEvent.changeText(screen.getByTestId("route-insert-timezone-input"), "Asia/Tokyo");
    fireEvent.changeText(screen.getByTestId("route-insert-nights-input"), "0");
    fireEvent.press(screen.getByTestId("route-insert-stop-preview-button"));
    expect(pendingDraftCount).toBe(1);
    const kamDraft = getPendingStructureDraft()!;
    expect((kamDraft.command.stop as Record<string, unknown>).estimated_minor).toBeNull();
    editor1.unmount();

    // Apply KAM insert offline through StructurePreviewScreen
    const onKamApplied = jest.fn();
    const previewKam = renderWithAppProviders(
      fixture,
      <StructurePreviewScreen tripId={tripId} draft={kamDraft} onApplied={onKamApplied} />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(
        screen.getByTestId("structure-preview-apply-button").props.accessibilityState?.disabled
      ).toBe(false);
    });
    fireEvent.press(screen.getByTestId("structure-preview-apply-button"));
    await waitFor(() => {
      expect(onKamApplied).toHaveBeenCalledTimes(1);
    });
    previewKam.unmount();

    // Insert 2-night KYO with explicit 35000 user estimate
    const editor2 = renderWithAppProviders(
      fixture,
      <CandidateRouteEditorScreen
        tripId={tripId}
        routeId={routeAId}
        onOpenStructurePreview={() => {
          pendingDraftCount += 1;
        }}
      />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(screen.getByTestId("route-stop-zero-night-stop-2")).toBeTruthy();
    });
    fireEvent.changeText(screen.getByTestId("route-insert-city-input"), "KYO");
    fireEvent.changeText(screen.getByTestId("route-insert-country-input"), "JP");
    fireEvent.changeText(screen.getByTestId("route-insert-timezone-input"), "Asia/Tokyo");
    fireEvent.changeText(screen.getByTestId("route-insert-nights-input"), "2");
    fireEvent.changeText(screen.getByTestId("route-insert-estimate-input"), "35000");
    fireEvent.press(screen.getByTestId("route-insert-stop-preview-button"));
    expect(pendingDraftCount).toBe(2);
    const kyoDraft = getPendingStructureDraft()!;
    expect((kyoDraft.command.stop as Record<string, unknown>).estimated_minor).toBe("35000");
    editor2.unmount();

    const onKyoApplied = jest.fn();
    const previewKyo = renderWithAppProviders(
      fixture,
      <StructurePreviewScreen tripId={tripId} draft={kyoDraft} onApplied={onKyoApplied} />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(
        screen.getByTestId("structure-preview-apply-button").props.accessibilityState?.disabled
      ).toBe(false);
    });
    fireEvent.press(screen.getByTestId("structure-preview-apply-button"));
    await waitFor(() => {
      expect(onKyoApplied).toHaveBeenCalledTimes(1);
    });
    previewKyo.unmount();

    // 3. Before completing KAM estimate, transits, and day_budget_contexts, RouteCompareScreen MUST
    //    keep Finalize blocked (explicit unknown values stay incomplete, never silently filled).
    const compareBlocked = renderWithAppProviders(
      fixture,
      <RouteCompareScreen tripId={tripId} />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(screen.getByTestId(`compare-finalize-blocked-${routeAId}`)).toBeTruthy();
      expect(
        screen.getByTestId(`compare-finalize-button-${routeAId}`).props.accessibilityState?.disabled
      ).toBe(true);
    });
    compareBlocked.unmount();

    // 4. Finish Route A in CandidateRouteEditorScreen:
    //    - Verify saving blank transit keeps estimated_minor=null, duration=null, status=UNSPECIFIED
    //    - Enter explicit "0" for 0-night KAM, genuine transit costs/durations, Day-Trip NIKKO, and
    //      Fill + Save day_budget_contexts -> Route A becomes [OK] Complete!
    const editor3 = renderWithAppProviders(
      fixture,
      <CandidateRouteEditorScreen tripId={tripId} routeId={routeAId} />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(screen.getByTestId("route-transit-row-ct-stop-1-to-stop-2")).toBeTruthy();
      expect(screen.getByTestId("route-transit-row-ct-stop-2-to-stop-3")).toBeTruthy();
    });

    // Save transit 1 while blank -> MUST NOT fabricate 5000 or 120!
    fireEvent.press(screen.getByTestId("route-transit-specify-ct-stop-1-to-stop-2"));
    await waitFor(async () => {
      const ops = await readPendingOps(fixture);
      const blankTrOp = ops.find((o) => o.commandType === "route.transit.upsert");
      expect(blankTrOp).toBeTruthy();
      const blankPayload = JSON.parse(blankTrOp!.payloadJson) as Record<string, unknown>;
      expect(blankPayload.estimated_minor).toBeNull();
      expect(blankPayload.estimated_duration_minutes).toBeNull();
      expect(blankPayload.status).toBe("UNSPECIFIED");
    });

    // Now supply genuine user values for stop-2 (0-night explicit "0"), both transits, and day-trip
    fireEvent.changeText(screen.getByTestId("route-stop-estimate-input-stop-2"), "0");
    fireEvent.press(screen.getByTestId("route-stop-quick-estimate-stop-2"));

    fireEvent.changeText(screen.getByTestId("route-transit-cost-input-ct-stop-1-to-stop-2"), "4000");
    fireEvent.changeText(
      screen.getByTestId("route-transit-duration-input-ct-stop-1-to-stop-2"),
      "65"
    );
    fireEvent.press(screen.getByTestId("route-transit-specify-ct-stop-1-to-stop-2"));

    fireEvent.changeText(screen.getByTestId("route-transit-cost-input-ct-stop-2-to-stop-3"), "16000");
    fireEvent.changeText(
      screen.getByTestId("route-transit-duration-input-ct-stop-2-to-stop-3"),
      "145"
    );
    fireEvent.press(screen.getByTestId("route-transit-specify-ct-stop-2-to-stop-3"));

    fireEvent.changeText(screen.getByTestId("route-daytrip-city-input"), "NIKKO");
    fireEvent.changeText(screen.getByTestId("route-daytrip-country-input"), "JP");
    fireEvent.changeText(screen.getByTestId("route-daytrip-estimate-input"), "3000");
    fireEvent.press(screen.getByTestId("route-daytrip-add-button"));

    fireEvent.press(screen.getByTestId("route-day-contexts-fill-from-stops"));
    fireEvent.press(screen.getByTestId("route-day-contexts-save-button"));

    await waitFor(
      () => {
        expect(screen.getByText("[OK] Complete")).toBeTruthy();
      },
      { timeout: 4000 }
    );
    editor3.unmount();

    // 5. RouteCompareScreen: Route A is now finalizable with exact Group Total 108000 JPY
    //    (45000 + 5000 overlap + 0 + 35000 + 4000 + 16000 + 3000 = 108000) -> finalize OFFLINE!
    const onFinalized = jest.fn();
    const compareReady = renderWithAppProviders(
      fixture,
      <RouteCompareScreen tripId={tripId} onFinalized={onFinalized} />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(screen.getByText(/Group total: 108000 JPY/)).toBeTruthy();
      expect(
        screen.getByTestId(`compare-finalize-button-${routeAId}`).props.accessibilityState?.disabled
      ).toBe(false);
    });
    fireEvent.press(screen.getByTestId(`compare-finalize-button-${routeAId}`));
    await waitFor(() => {
      expect(onFinalized).toHaveBeenCalledTimes(1);
    });
    compareReady.unmount();

    // 6. Stacked offline Plan edits on the newly finalized plan:
    //    Select a transit option (plan_revision 1 -> 2), then AddDayTrip via TripPlanScreen +
    //    StructurePreviewScreen (MUST bind to exact base_version = 2, NEVER stale 1!)
    let planId = "";
    await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
      const plan = await store.getTripPlanForTrip(tripId);
      const budget = await store.getTripBudgetForTrip(tripId);
      expect(plan).not.toBeNull();
      expect(plan!.version).toBe(1);
      expect(budget?.data.initial_target_budget_status).toBe("SET");
      expect(budget?.data.initial_target_budget_minor).toBe("108000");
      planId = plan!.id;
      await store.queueCommand({
        operationId: "op-unseeded-transit-select",
        commandType: "plan.transit.select_option",
        entityType: "trip_plan",
        entityId: planId,
        scopeId,
        payload: {
          transit_key: "ilt-ct-stop-1-to-stop-2",
          status: "SPECIFIED",
          selected_option_id: "opt-jr",
          options: [
            {
              option_id: "opt-jr",
              label: "JR Yokosuka Line",
              mode: "TRAIN",
              estimated_minor: "3500",
              door_to_door_buffer_minutes: 10,
              overnight_kind: "NONE",
              overnight_nights: 0,
              included_in_main_ticket: false,
              pricing_basis: "PER_PERSON",
              vehicle_capacity: null,
              participant_ids: [],
              segments: [
                {
                  segment_id: "seg-jr-1",
                  origin_code: "TYO",
                  destination_code: "KAM",
                  mode: "TRAIN",
                  duration_minutes: 60,
                  waypoints: [],
                },
              ],
            },
          ],
          overnight_kind: "NONE",
          overnight_nights: 0,
          included_in_main_ticket: false,
        },
        clientCreatedAtIso: "2026-12-09T03:30:00Z",
      });
    });

    let planDraftLaunched = false;
    const planView = renderWithAppProviders(
      fixture,
      <TripPlanScreen
        tripId={tripId}
        onOpenStructurePreview={() => {
          planDraftLaunched = true;
        }}
      />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(screen.getByTestId("plan-leg-row-leg-stop-1")).toBeTruthy();
      expect(screen.getByTestId("plan-leg-zero-night-leg-stop-2")).toBeTruthy();
      expect(screen.getByTestId("plan-leg-row-leg-stop-3")).toBeTruthy();
      expect(screen.getByText(/Initial Target Baseline: 108000 JPY/)).toBeTruthy();
    });
    fireEvent.changeText(screen.getByTestId("plan-add-daytrip-city-input"), "UJI");
    fireEvent.press(screen.getByTestId("plan-daytrip-add-preview-button"));
    expect(planDraftLaunched).toBe(true);
    const planDtDraft = getPendingStructureDraft()!;
    planView.unmount();

    const onPlanDtApplied = jest.fn();
    const planPreview = renderWithAppProviders(
      fixture,
      <StructurePreviewScreen tripId={tripId} draft={planDtDraft} onApplied={onPlanDtApplied} />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(
        screen.getByTestId("structure-preview-apply-button").props.accessibilityState?.disabled
      ).toBe(false);
    });
    fireEvent.press(screen.getByTestId("structure-preview-apply-button"));
    await waitFor(() => {
      expect(onPlanDtApplied).toHaveBeenCalledTimes(1);
    });
    planPreview.unmount();

    const allOps = await readPendingOps(fixture);
    const planStructOp = allOps.find((o) => o.commandType === "plan.structure.apply");
    expect(planStructOp).toBeTruthy();
    expect(planStructOp!.baseVersion).toBe(2);
    // Validate EVERY SINGLE queued command from the unseeded UI journey against real Python canonicalizers!
    assertAllPendingOperationsAcceptedByBackend(allOps);
  });

  it("guards disallowed route mutations on finalized PLANNING trips while preserving Return to Exploring recovery (DEFECT-B7B-04)", async () => {
    const fixture = createTrackedFixture({ initialOffline: true });
    const world = await seedAuthenticatedR11World(fixture, undefined, { tripStatus: "PLANNING" });

    // 1. ExploreRoutesScreen disables create/known/set-anchor/delete and shows read-only banner
    const exploreView = renderWithAppProviders(
      fixture,
      <ExploreRoutesScreen tripId={world.tripId} />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(screen.getByTestId("explore-non-exploring-banner")).toBeTruthy();
      expect(
        screen.getByTestId("explore-create-route-toggle").props.accessibilityState?.disabled
      ).toBe(true);
      expect(
        screen.getByTestId("explore-known-route-toggle").props.accessibilityState?.disabled
      ).toBe(true);
      expect(
        screen.getByTestId(`explore-set-anchor-${world.routeIncompleteId}`).props.accessibilityState
          ?.disabled
      ).toBe(true);
      expect(
        screen.getByTestId(`explore-delete-route-${world.routeCompleteId}`).props.accessibilityState
          ?.disabled
      ).toBe(true);
    });
    fireEvent.press(screen.getByTestId("explore-create-route-toggle"));
    fireEvent.press(screen.getByTestId(`explore-set-anchor-${world.routeIncompleteId}`));
    fireEvent.press(screen.getByTestId(`explore-delete-route-${world.routeCompleteId}`));
    exploreView.unmount();

    // 2. CandidateRouteEditorScreen shows read-only banner & disables all mutations
    const onOpenStruct = jest.fn();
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
      expect(screen.getByTestId("route-editor-non-exploring-banner")).toBeTruthy();
      expect(screen.getByTestId("route-editor-save-meta").props.accessibilityState?.disabled).toBe(
        true
      );
      expect(
        screen.getByTestId("route-day-contexts-save-button").props.accessibilityState?.disabled
      ).toBe(true);
      expect(
        screen.getByTestId("route-stop-quick-estimate-stop-1").props.accessibilityState?.disabled
      ).toBe(true);
      expect(
        screen.getByTestId("route-insert-stop-preview-button").props.accessibilityState?.disabled
      ).toBe(true);
      expect(
        screen.getByTestId("route-transit-specify-tr-1").props.accessibilityState?.disabled
      ).toBe(true);
    });
    fireEvent.press(screen.getByTestId("route-editor-save-meta"));
    fireEvent.press(screen.getByTestId("route-insert-stop-preview-button"));
    expect(onOpenStruct).not.toHaveBeenCalled();
    editorView.unmount();

    // 3. RouteCompareScreen disables finalize on PLANNING trip
    const compareView = renderWithAppProviders(
      fixture,
      <RouteCompareScreen tripId={world.tripId} />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(screen.getByTestId("route-compare-non-exploring-banner")).toBeTruthy();
      expect(
        screen.getByTestId(`compare-finalize-button-${world.routeCompleteId}`).props
          .accessibilityState?.disabled
      ).toBe(true);
    });
    fireEvent.press(screen.getByTestId(`compare-finalize-button-${world.routeCompleteId}`));
    compareView.unmount();

    // Zero invalid operations were queued!
    expect(await readPendingOps(fixture)).toEqual([]);

    // 4. Return to Exploring on TripPlanScreen projects trip.status back to EXPLORING and
    //    immediately re-enables CandidateRouteEditorScreen mutations!
    const onOpenExplore = jest.fn();
    const planView = renderWithAppProviders(
      fixture,
      <TripPlanScreen tripId={world.tripId} onOpenExplore={onOpenExplore} />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(screen.getByTestId("plan-return-exploring-button")).toBeTruthy();
    });
    fireEvent.press(screen.getByTestId("plan-return-exploring-button"));
    await waitFor(() => {
      expect(onOpenExplore).toHaveBeenCalledTimes(1);
    });
    planView.unmount();

    const editorReenabled = renderWithAppProviders(
      fixture,
      <CandidateRouteEditorScreen tripId={world.tripId} routeId={world.routeCompleteId} />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(screen.queryByTestId("route-editor-non-exploring-banner")).toBeNull();
      expect(screen.getByTestId("route-editor-save-meta").props.accessibilityState?.disabled).toBe(
        false
      );
    });
    editorReenabled.unmount();
  });

  it("recovers from stale cached offline state on manual Sync now, foreground resume, and LockedReauthScreen without another native connectivity event (DEFECT-B7B-01)", async () => {
    // Custom monitor simulating a missed native listener event:
    // live `isCurrentlyOffline()` flips to false silently without notifying subscribers!
    class SilentRecoveryConnectivityMonitor implements ConnectivityMonitor {
      public liveOffline: boolean;
      private readonly listeners = new Set<OfflineListener>();

      constructor(initialOffline: boolean) {
        this.liveOffline = initialOffline;
      }

      async isCurrentlyOffline(): Promise<boolean> {
        return this.liveOffline;
      }

      subscribe(listener: OfflineListener): () => void {
        this.listeners.add(listener);
        return () => {
          this.listeners.delete(listener);
        };
      }

      emitOfflineEvent(nextOffline: boolean): void {
        this.liveOffline = nextOffline;
        for (const l of this.listeners) {
          l(nextOffline);
        }
      }
    }

    const appStateListeners = new Set<(nextState: AppStateStatus) => void>();
    const addEventSpy = jest
      .spyOn(AppState, "addEventListener")
      .mockImplementation((_type, handler) => {
        appStateListeners.add(handler);
        return {
          remove: () => {
            appStateListeners.delete(handler);
          },
        };
      });

    try {
      const fixture = createTrackedFixture({ initialOffline: true });
      const fresh = makeFreshAuthTokens();
      await fixture.tokenStore.setAccessToken(fresh.accessToken);
      await fixture.tokenStore.setRefreshToken(fresh.refreshToken);
      await fixture.tokenStore.setActiveAccountId("acct-r1-alpha");
      await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
        await store.saveAccountProfile(
          makeDefaultBootstrapResponse({ account_id: "acct-r1-alpha" })
        );
      });

      const monitor = new SilentRecoveryConnectivityMonitor(true);
      const tripsView = renderWithAppProviders(
        fixture,
        <ProtectedRouteGate>
          <TripsListScreen />
        </ProtectedRouteGate>,
        {
          initialOffline: true,
          connectivityMonitor: monitor,
        }
      );

      await waitFor(() => {
        expect(screen.getByTestId("trips-list-screen")).toBeTruthy();
        expect(screen.getByTestId("trips-offline-banner")).toBeTruthy();
        // Sync now button MUST stay actionable for manual recovery even when cached offline!
        expect(
          screen.getByTestId("trips-sync-now-button").props.accessibilityState?.disabled
        ).toBe(false);
      });

      // Part A: Live connectivity returns SILENTLY (no native listener event) -> manual Sync now
      // re-queries live connectivity, clears offline banner, and runs sync!
      monitor.liveOffline = false;
      fireEvent.press(screen.getByTestId("trips-sync-now-button"));
      await waitFor(
        () => {
          expect(screen.queryByTestId("trips-offline-banner")).toBeNull();
          expect(fixture.apiClient.pullSyncChanges.mock.calls.length).toBeGreaterThanOrEqual(2);
          expect(
            screen.getByTestId("trips-sync-now-button").props.accessibilityState?.disabled
          ).toBe(false);
        },
        { timeout: 4000 }
      );

      // Part B: Go offline via listener event, then recover SILENTLY without listener event ->
      // foreground resume (`AppState -> "active"`) MUST re-check live connectivity and auto-sync!
      const callsBeforeFg = fixture.apiClient.pullSyncChanges.mock.calls.length;
      act(() => {
        monitor.emitOfflineEvent(true);
      });
      await waitFor(() => {
        expect(screen.getByTestId("trips-offline-banner")).toBeTruthy();
      });
      monitor.liveOffline = false;
      act(() => {
        for (const listener of appStateListeners) {
          listener("active");
        }
      });
      await waitFor(
        () => {
          expect(screen.queryByTestId("trips-offline-banner")).toBeNull();
          expect(fixture.apiClient.pullSyncChanges.mock.calls.length).toBeGreaterThan(
            callsBeforeFg
          );
          expect(
            screen.getByTestId("trips-sync-now-button").props.accessibilityState?.disabled
          ).toBe(false);
        },
        { timeout: 4000 }
      );
      tripsView.unmount();

      // Part C: LockedReauthScreen with stale cached offline state -> Check session status MUST
      // re-query live connectivity instead of staying permanently disabled!
      const lockedFixture = createTrackedFixture({ initialOffline: true });
      await lockedFixture.tokenStore.setAccessToken(fresh.accessToken);
      await lockedFixture.tokenStore.setActiveAccountId("acct-r1-alpha");
      await persistAuthLockMarkerAtomically({
        fileSystem: lockedFixture.fileSystem,
        nonceHex: "a1b2c3d4",
        marker: {
          state: "LOCKED_REAUTH_REQUIRED",
          account_id: "acct-r1-alpha",
          session_epoch: 1,
          locked_at_utc: "2026-12-09T03:40:00Z",
        },
      });
      lockedFixture.apiClient.checkAccountSessionStatus.mockRejectedValueOnce(
        new ApiProblemError({
          type: "https://travelpartner.app/problems/session-revoked",
          title: "Session revoked",
          status: 401,
          code: "SESSION_REVOKED",
          detail: "Session revoked remotely.",
          instance: "/api/v1/account/session-status",
          request_id: "req-b7b01-revoked",
        })
      );

      const lockedMonitor = new SilentRecoveryConnectivityMonitor(true);
      const lockedView = renderWithAppProviders(
        lockedFixture,
        <ProtectedRouteGate>
          <TripsListScreen />
        </ProtectedRouteGate>,
        {
          initialOffline: true,
          connectivityMonitor: lockedMonitor,
        }
      );
      await waitFor(() => {
        expect(screen.getByTestId("locked-reauth-screen")).toBeTruthy();
        expect(screen.getByTestId("locked-reauth-offline-banner")).toBeTruthy();
        expect(
          screen.getByTestId("locked-reauth-check-status-button").props.accessibilityState?.disabled
        ).toBe(false);
      });

      // When genuinely offline, tapping Check session status shows offline error cleanly without calling API
      fireEvent.press(screen.getByTestId("locked-reauth-check-status-button"));
      await waitFor(() => {
        expect(screen.getByTestId("locked-reauth-error-banner")).toBeTruthy();
      });
      expect(lockedFixture.apiClient.checkAccountSessionStatus).not.toHaveBeenCalled();

      // Now connectivity returns SILENTLY -> tapping Check session status rechecks, clears offline,
      // calls POST /api/v1/account/session-status, receives 401 SESSION_REVOKED, wipes & routes to SignInScreen!
      lockedMonitor.liveOffline = false;
      fireEvent.press(screen.getByTestId("locked-reauth-check-status-button"));
      await waitFor(() => {
        expect(lockedFixture.apiClient.checkAccountSessionStatus).toHaveBeenCalledTimes(1);
        expect(screen.getByTestId("sign-in-screen")).toBeTruthy();
      });
      lockedView.unmount();
    } finally {
      addEventSpy.mockRestore();
    }
  });

  it("preserves unsaved CandidateRouteEditorScreen fields across sibling form saves and unrelated sync refreshes while updating clean fields", async () => {
    const fixture = createTrackedFixture({ initialOffline: true });
    const world = await seedAuthenticatedR11World(fixture, undefined, { tripStatus: "EXPLORING" });
    const scopeId = tripScopeId(world.tripId);

    const view = renderWithAppProviders(
      fixture,
      <ProtectedRouteGate>
        <>
          <CandidateRouteEditorScreen tripId={world.tripId} routeId={world.routeCompleteId} />
          <TripsListScreen />
        </>
      </ProtectedRouteGate>,
      { initialOffline: true }
    );

    await waitFor(() => {
      expect(screen.getByTestId("route-editor-screen")).toBeTruthy();
      expect(screen.getByTestId("route-stop-estimate-input-stop-1")).toBeTruthy();
    });

    // 1. Edit unsaved fields across metadata, boundaries, day contexts, stop-1, and tr-1
    fireEvent.changeText(screen.getByTestId("route-editor-title-input"), "Unsaved Draft Title");
    fireEvent.changeText(screen.getByTestId("route-editor-start-boundary-code-input"), "HAN");
    fireEvent.changeText(screen.getByTestId("route-stop-estimate-input-stop-1"), "77777");
    fireEvent.changeText(screen.getByTestId("route-stop-overlap-input-stop-1"), "4321");
    fireEvent.changeText(screen.getByTestId("route-transit-cost-input-tr-1"), "8888");
    fireEvent.changeText(screen.getByTestId("route-transit-duration-input-tr-1"), "145");
    fireEvent.press(screen.getByTestId("route-day-context-1-stop-3"));

    // 2. Trigger A: Edit & save a DIFFERENT form (stop-3 estimate), which bumps localDataRevision
    fireEvent.changeText(screen.getByTestId("route-stop-estimate-input-stop-3"), "33333");
    fireEvent.press(screen.getByTestId("route-stop-quick-estimate-stop-3"));

    await waitFor(async () => {
      const ops = await readPendingOps(fixture);
      expect(ops.some((o) => o.commandType === "route.stop.update_details")).toBe(true);
    });

    // All unsaved inputs on other forms MUST survive the sibling-save refresh!
    expect(screen.getByTestId("route-editor-title-input").props.value).toBe("Unsaved Draft Title");
    expect(screen.getByTestId("route-editor-start-boundary-code-input").props.value).toBe("HAN");
    expect(screen.getByTestId("route-stop-estimate-input-stop-1").props.value).toBe("77777");
    expect(screen.getByTestId("route-stop-overlap-input-stop-1").props.value).toBe("4321");
    expect(screen.getByTestId("route-transit-cost-input-tr-1").props.value).toBe("8888");
    expect(screen.getByTestId("route-transit-duration-input-tr-1").props.value).toBe("145");
    expect(screen.getByText(/Day 1: OSA \(stop-\u200b?3\)/)).toBeTruthy();

    // 3. Trigger B: Unrelated sync update + remote clean-field updates via SyncCoordinator pull
    //    bumping localDataRevision while user has unsaved dirty edits!
    let updatedRouteForPull: Record<string, unknown> = {};
    await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
      const existing = await store.getCandidateRoute(world.routeCompleteId);
      const baseWire = existing!.data;
      const updatedStops = (baseWire.main_stops as Array<Record<string, unknown>>).map((s) =>
        s.stop_key === "stop-2" ? { ...s, estimated_minor: "900" } : s
      );
      updatedRouteForPull = {
        ...baseWire,
        version: 2,
        title: "Remote Title Ignored While Dirty",
        end_boundary: { location_code: "NRT", country_code: "JP", timezone: "Asia/Tokyo" },
        main_stops: updatedStops,
      };
    });

    act(() => {
      fixture.connectivityMonitor.setOffline(false);
    });
    fixture.apiClient.pullSyncChanges.mockResolvedValueOnce({
      protocol_version: 3,
      changes: [
        makeUpsertSyncChange(
          makeTestTripDto({
            id: "99999999-9999-4999-8999-999999999991",
            title: "Unrelated Synced Trip",
            status: "EXPLORING",
            version: 1,
          }),
          100,
          "op-unrelated-trip-sync"
        ),
        {
          change_seq: 101,
          change_type: "UPSERT",
          cursor: "v3:50:101",
          entity_type: "candidate_route",
          entity_id: world.routeCompleteId,
          entity_version: 2,
          scope_id: scopeId,
          origin_operation_id: "op-remote-clean-update",
          occurred_at: "2026-12-09T03:50:00Z",
          payload: updatedRouteForPull,
        },
      ],
      next_cursor: "v3:50:101",
      entitlement_events: [],
      next_control_cursor: ZERO_CURSOR,
      has_more: false,
      server_time: "2026-12-09T03:50:05Z",
    });
    fixture.apiClient.executeSyncCommand.mockResolvedValue({
      operation_id: "op-noop",
      replayed: false,
      entity_type: "candidate_route",
      entity_id: world.routeCompleteId,
      scope_id: scopeId,
      version: 3,
      change_seq: 102,
      server_trip: makeTestTripDto({
        id: world.tripId,
        status: "EXPLORING",
        base_currency: "JPY",
        version: 1,
      }),
      affected_entities: [
        {
          entity_type: "candidate_route",
          entity_id: world.routeCompleteId,
          scope_id: scopeId,
          committed_version: 3,
          change_seq: 102,
          deleted_at: null,
          snapshot: { ...updatedRouteForPull, version: 3 },
        },
      ],
      applied_at: "2026-12-09T03:50:06Z",
    });
    fireEvent.press(screen.getByTestId("trips-sync-now-button"));

    await waitFor(
      () => {
        // Clean fields refreshed to latest synced values:
        expect(screen.getByTestId("route-editor-end-boundary-code-input").props.value).toBe("NRT");
        expect(screen.getByTestId("route-stop-estimate-input-stop-2").props.value).toBe("900");
        expect(
          screen.getByTestId("trips-sync-now-button").props.accessibilityState?.disabled
        ).toBe(false);
      },
      { timeout: 4000 }
    );

    // Dirty unsaved fields MUST still be preserved!
    expect(screen.getByTestId("route-editor-title-input").props.value).toBe("Unsaved Draft Title");
    expect(screen.getByTestId("route-editor-start-boundary-code-input").props.value).toBe("HAN");
    expect(screen.getByTestId("route-stop-estimate-input-stop-1").props.value).toBe("77777");
    expect(screen.getByTestId("route-stop-overlap-input-stop-1").props.value).toBe("4321");
    expect(screen.getByTestId("route-transit-cost-input-tr-1").props.value).toBe("8888");
    expect(screen.getByTestId("route-transit-duration-input-tr-1").props.value).toBe("145");
    expect(screen.getByText(/Day 1: OSA \(stop-\u200b?3\)/)).toBeTruthy();

    // 4. Saving Meta clears Meta's dirty keys ONLY so future sync updates refresh Meta cleanly
    //    while still-dirty stop-1 estimate stays preserved!
    act(() => {
      fixture.connectivityMonitor.setOffline(true);
    });
    fireEvent.press(screen.getByTestId("route-editor-save-meta"));
    await waitFor(async () => {
      const ops = await readPendingOps(fixture);
      expect(ops.some((o) => o.commandType === "route.update_meta")).toBe(true);
    });
    expect(screen.getByTestId("route-stop-estimate-input-stop-1").props.value).toBe("77777");

    view.unmount();
  });

  it("blocks CandidateRoute mutations transactionally if a concurrent pull flips the trip to PLANNING during UUID generation before queueing", async () => {
    const fixture = createTrackedFixture({ initialOffline: true });
    const world = await seedAuthenticatedR11World(fixture, undefined, { tripStatus: "EXPLORING" });

    // 1. Race test on CandidateRouteEditorScreen -> queueR11CommandLocalFirst -> queueCommand
    const editorView = renderWithAppProviders(
      fixture,
      <ProtectedRouteGate>
        <CandidateRouteEditorScreen tripId={world.tripId} routeId={world.routeCompleteId} />
      </ProtectedRouteGate>,
      { initialOffline: true }
    );

    await waitFor(() => {
      expect(screen.getByTestId("route-editor-screen")).toBeTruthy();
      expect(screen.getByTestId("route-editor-save-meta").props.accessibilityState?.disabled).toBe(
        false
      );
    });

    const originalRandomBytes = fixture.cipher.randomBytes.bind(fixture.cipher);
    let flippedDuringMetaRace = false;
    const randomBytesSpy = jest
      .spyOn(fixture.cipher, "randomBytes")
      .mockImplementation(async (length: number) => {
        if (!flippedDuringMetaRace) {
          flippedDuringMetaRace = true;
          // Simulate concurrent background sync flipping the trip to PLANNING after render guard
          // passed and while provider is awaiting mintUuidV4().
          await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
            await store.applyPullBatch({
              entitlementEvents: [],
              nextControlCursor: ZERO_CURSOR,
              nextCursor: "v3:900:200",
              changes: [
                makeUpsertSyncChange(
                  makeTestTripDto({
                    id: world.tripId,
                    status: "PLANNING",
                    base_currency: "JPY",
                    version: 3,
                  }),
                  200,
                  "op-concurrent-pull-planning"
                ),
              ],
            });
          });
        }
        return originalRandomBytes(length);
      });

    try {
      fireEvent.changeText(screen.getByTestId("route-editor-title-input"), "Stale Race Title");
      fireEvent.press(screen.getByTestId("route-editor-save-meta"));

      await waitFor(() => {
        expect(screen.getByTestId("route-editor-error-banner")).toBeTruthy();
        expect(screen.getByTestId("route-editor-non-exploring-banner")).toBeTruthy();
      });
      // The guarded failure refreshes the trip and reloads the editor asynchronously.
      // Keep the real queue observation in the same awaited React scope as that settling work.
      await act(async () => {
        expect(await readPendingOps(fixture)).toEqual([]);
      });
    } finally {
      randomBytesSpy.mockRestore();
      editorView.unmount();
    }

    // 2. Race test on StructurePreviewScreen -> queueCandidateRouteStructureLocalFirst
    const structFixture = createTrackedFixture({ initialOffline: true });
    const structWorld = await seedAuthenticatedR11World(structFixture, undefined, {
      tripStatus: "EXPLORING",
    });
    const onApplied = jest.fn();
    const previewView = renderWithAppProviders(
      structFixture,
      <ProtectedRouteGate>
        <StructurePreviewScreen
          tripId={structWorld.tripId}
          draft={{
            targetKind: "candidate_route",
            tripId: structWorld.tripId,
            entityId: structWorld.routeCompleteId,
            command: {
              type: "CandidateInsertStop",
              insert_index: 3,
              stop: {
                stop_key: "stop-race",
                city_code: "NGO",
                country_code: "JP",
                timezone: "Asia/Tokyo",
                nights: 1,
                estimated_minor: null,
                overlap_lodging_minor: "0",
                notes: "",
              },
            },
            summaryLabel: "Insert NGO",
          }}
          onApplied={onApplied}
        />
      </ProtectedRouteGate>,
      { initialOffline: true }
    );

    await waitFor(() => {
      expect(
        screen.getByTestId("structure-preview-apply-button").props.accessibilityState?.disabled
      ).toBe(false);
    });

    const originalStructRandom = structFixture.cipher.randomBytes.bind(structFixture.cipher);
    let flippedDuringStructRace = false;
    const structSpy = jest
      .spyOn(structFixture.cipher, "randomBytes")
      .mockImplementation(async (length: number) => {
        if (!flippedDuringStructRace) {
          flippedDuringStructRace = true;
          await structFixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
            await store.applyPullBatch({
              entitlementEvents: [],
              nextControlCursor: ZERO_CURSOR,
              nextCursor: "v3:901:201",
              changes: [
                makeUpsertSyncChange(
                  makeTestTripDto({
                    id: structWorld.tripId,
                    status: "PLANNING",
                    base_currency: "JPY",
                    version: 3,
                  }),
                  201,
                  "op-concurrent-pull-planning-struct"
                ),
              ],
            });
          });
        }
        return originalStructRandom(length);
      });

    try {
      fireEvent.press(screen.getByTestId("structure-preview-apply-button"));
      await waitFor(() => {
        expect(screen.getByTestId("structure-preview-error-banner")).toBeTruthy();
        expect(screen.getByTestId("structure-preview-non-exploring-banner")).toBeTruthy();
      });
      expect(onApplied).not.toHaveBeenCalled();
      expect(await readPendingOps(structFixture)).toEqual([]);
    } finally {
      structSpy.mockRestore();
      previewView.unmount();
    }
  });
});
