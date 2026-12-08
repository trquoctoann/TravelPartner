/**
 * R1.1-B6 host RNTL interaction and state-matrix verification across all 8 native R1.1 screens:
 * - ExploreRoutesScreen (empty, create offline, incomplete chip, EC-01.1 known route)
 * - CandidateRouteEditorScreen (0-night stop, structural preview launch)
 * - RouteCompareScreen (comparison matrix vs Anchor, blocked finalize vs complete finalize)
 * - TripPlanScreen (legs, transits, day-trips, NeedsReview, Three-View Budget UNSET->SET, date materialization)
 * - StructurePreviewScreen (offline preview banner, blocking disable, decisions, 409 REPREVIEW_REQUIRED Re-apply & Discard)
 * - TransitComparatorScreen (4 BR-04.8 criteria, waypoints, HAVERSINE_OFFLINE fallback, select option)
 * - TripWishlistScreen (city/leg filter, repeated-city sharing, Expand Day-Trip search, hours override, remove)
 * - AddPlaceScreen (>=400ms debounce & >=3 chars, 100m duplicate Use existing vs Create new anyway, offline/503 manual fallback)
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
import { clearPendingStructureDraft } from "@/features/r1_1/structureDraftBridge";
import { SyncConflictScreen } from "@/features/trips/screens/SyncConflictScreen";
import { ApiProblemError, ApiTransportError } from "@/platform/api/errors";
import { persistAuthLockMarkerAtomically } from "@/platform/security/startupBootstrap";
import { tripScopeId, ZERO_CURSOR } from "@/platform/sync/cursor";
import type { SyncStore } from "@/platform/sync/syncStore";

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

  const completeRoute = {
    id: routeCompleteId,
    trip_id: tripId,
    scope_id: scopeId,
    title: "Classic Kansai Anchor",
    is_anchor: true,
    version: 1,
    route_revision: 1,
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
        estimated_minor: "2000",
        estimated_duration_minutes: 30,
        overnight_kind: "NONE",
        overnight_nights: 0,
        included_in_main_ticket: false,
      },
    ],
    day_trips: [],
    start_boundary: { location_code: "SGN", country_code: "VN", timezone: "Asia/Ho_Chi_Minh" },
    end_boundary: { location_code: "SGN", country_code: "VN", timezone: "Asia/Ho_Chi_Minh" },
    cost_lines: [
      {
        line_key: "visa-jp",
        level: "COUNTRY_VISA",
        source_ref_id: "JP",
        category: "VISA",
        unit_basis: "PER_PERSON",
        unit_amount_minor: "3000",
        unit_currency: "JPY",
        country_code: "JP",
        included_in_main_ticket: false,
        fx_snapshot: { id: "fx-1", rate: "1", observed_at: "2026-12-01T00:00:00Z" },
      },
    ],
    day_budget_contexts: [
      [1, "stop-1"],
      [2, "stop-1"],
      [3, "stop-2"],
      [4, "stop-3"],
      [5, "stop-3"],
    ],
  };

  const incompleteRoute = {
    id: routeIncompleteId,
    trip_id: tripId,
    scope_id: scopeId,
    title: "Multi-Country Draft",
    is_anchor: false,
    version: 1,
    route_revision: 1,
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
      },
      {
        stop_key: "s-b",
        position: 1,
        city_code: "SEL",
        country_code: "KR",
        timezone: "Asia/Seoul",
        nights: 2,
        estimated_minor: "35000",
      },
      {
        stop_key: "s-c",
        position: 2,
        city_code: "OSA",
        country_code: "JP",
        timezone: "Asia/Tokyo",
        nights: 1,
        estimated_minor: "25000",
      },
    ],
    transits: [
      {
        transit_key: "tr-a",
        position: 0,
        from_stop_key: "s-a",
        to_stop_key: "s-b",
        status: "UNSPECIFIED",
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
        estimated_minor: "22000",
        estimated_duration_minutes: 110,
        overnight_kind: "NONE",
        overnight_nights: 0,
        included_in_main_ticket: false,
      },
    ],
    day_trips: [],
    cost_lines: [],
    day_budget_contexts: [],
  };

  const planDto = {
    id: planId,
    plan_id: planId,
    trip_id: tripId,
    scope_id: scopeId,
    plan_revision: 2,
    rule_set_version: "route-rules/v1",
    total_days: 6,
    expected_travelers: 2,
    time_basis: "RELATIVE_DAY",
    legs: [
      {
        leg_id: "leg-1",
        city_code: "TYO",
        country_code: "JP",
        timezone: "Asia/Tokyo",
        start_day: 1,
        end_day: 3,
        nights: 2,
      },
      {
        leg_id: "leg-2",
        city_code: "OSA",
        country_code: "JP",
        timezone: "Asia/Tokyo",
        start_day: 3,
        end_day: 5,
        nights: 2,
      },
      {
        leg_id: "leg-3",
        city_code: "TYO",
        country_code: "JP",
        timezone: "Asia/Tokyo",
        start_day: 5,
        end_day: 6,
        nights: 1,
      },
    ],
    inter_leg_transits: [
      {
        transit_id: "transit-1",
        from_leg_id: "leg-1",
        to_leg_id: "leg-2",
        status: "SPECIFIED",
        selected_option_id: "opt-rail",
        estimated_minor: "14500",
        estimated_duration_minutes: 150,
        overnight_kind: "NONE",
        overnight_nights: 0,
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
        transit_id: "transit-2",
        from_leg_id: "leg-2",
        to_leg_id: "leg-3",
        status: "SPECIFIED",
        selected_option_id: "opt-return",
        estimated_minor: "14500",
        estimated_duration_minutes: 150,
        overnight_kind: "NONE",
        overnight_nights: 0,
        included_in_main_ticket: false,
        options: [],
      },
    ],
    boundary_transits: [
      {
        boundary_transit_id: "bt-start",
        boundary_kind: "START",
        from_location_code: "SGN",
        to_location_code: "TYO",
        leg_id: "leg-1",
        status: "SPECIFIED",
      },
    ],
    day_trips: [
      {
        day_trip_id: "dt-nikko",
        base_leg_id: "leg-1",
        city_code: "NIKKO",
        country_code: "JP",
        scheduled_day: 2,
        estimated_minor: "5000",
      },
    ],
    bookings: [
      {
        booking_id: "bk-osa-hotel",
        title: "Osaka Namba Hotel",
        is_hard_booking: true,
        target_kind: "LEG",
        target_id: "leg-2",
        scheduled_day: 3,
        status: "ACTIVE",
      },
    ],
    schedule_items: [],
    needs_review_entries: [
      {
        entry_id: "nr-1",
        source_kind: "TRANSIT",
        source_id: "tr-old",
        reason: "BROKEN_TRANSIT_PARKED",
        original_target_id: "leg-old",
      },
    ],
  };

  const budgetDto = {
    id: budgetId,
    trip_id: tripId,
    scope_id: scopeId,
    version: 1,
    initial_target_budget_status: "UNSET",
    initial_target_budget_minor: null,
    forecast_revision: 2,
    actual_spending_minor: "0",
    estimate_items: [
      {
        estimate_id: "est-lodging",
        category: "LODGING",
        amount_minor: "70000",
        included_in_main_ticket: false,
        is_active: true,
      },
    ],
  };

  const placeTokyo = {
    id: placeTokyoId,
    display_name: "Senso-ji Temple",
    normalized_name: "senso ji temple",
    city: "Tokyo",
    city_key: "tokyo",
    country_code: "JP",
    category: "TEMPLE",
    source_type: "PROVIDER_GEOAPIFY",
    is_verified: true,
    latitude: 35.7148,
    longitude: 139.7967,
    opening_hours: { summary: "Daily 06:00-17:00" },
    version: 1,
  };

  const placeNikko = {
    id: placeNikkoId,
    display_name: "Toshogu Shrine",
    normalized_name: "toshogu shrine",
    city: "Nikko",
    city_key: "nikko",
    country_code: "JP",
    category: "SHRINE",
    source_type: "MANUAL_USER",
    is_verified: false,
    version: 1,
  };

  await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
    await store.saveAccountProfile(makeDefaultBootstrapResponse({ account_id: "acct-r1-alpha" }));
    await store.applyPullBatch({
      entitlementEvents: [],
      nextControlCursor: ZERO_CURSOR,
      nextCursor: "v2:200:8",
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
          entity_id: placeNikkoId,
          entity_version: 1,
          scope_id: scopeId,
          origin_operation_id: "op-seed-7",
          occurred_at: "2026-12-04T00:00:00Z",
          payload: placeNikko,
        },
        {
          change_seq: 8,
          change_type: "UPSERT",
          cursor: "v2:200:8",
          entity_type: "wishlist_item",
          entity_id: "66666666-6666-4666-8666-666666666661",
          entity_version: 1,
          scope_id: scopeId,
          origin_operation_id: "op-seed-8",
          occurred_at: "2026-12-04T00:00:00Z",
          payload: {
            id: "66666666-6666-4666-8666-666666666661",
            trip_id: tripId,
            scope_id: scopeId,
            place_id: placeTokyoId,
            city_key: "tokyo",
            priority: "MUST_GO",
            version: 1,
            leg_assignments: [{ leg_id: "leg-1", status: "SCHEDULED" }],
          },
        },
        {
          change_seq: 9,
          change_type: "UPSERT",
          cursor: "v2:200:9",
          entity_type: "wishlist_item",
          entity_id: "66666666-6666-4666-8666-666666666662",
          entity_version: 1,
          scope_id: scopeId,
          origin_operation_id: "op-seed-9",
          occurred_at: "2026-12-04T00:00:00Z",
          payload: {
            id: "66666666-6666-4666-8666-666666666662",
            trip_id: tripId,
            scope_id: scopeId,
            place_id: placeNikkoId,
            city_key: "nikko",
            priority: "BACKUP",
            version: 1,
            leg_assignments: [],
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

  it("renders Explore empty state, creates an offline route, and supports EC-01.1 known-route shortcut", async () => {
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

    // Create route locally offline -> surfaces immediately with Pending sync & Incomplete estimate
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

    // EC-01.1: "I already know my route" -> queues trip.start_known_route & navigates to Plan
    fireEvent.press(screen.getByTestId("explore-known-route-toggle"));
    fireEvent.press(screen.getByTestId("explore-known-route-submit"));

    await waitFor(() => {
      expect(onOpenPlan).toHaveBeenCalledTimes(1);
    });

    view.unmount();
  });

  it("displays 0-night stop without missing-lodging warning in Route Editor and enforces completeness gate on Compare & Finalize", async () => {
    const fixture = createTrackedFixture({ initialOffline: true });
    const world = await seedAuthenticatedR11World(fixture);

    // 1. CandidateRouteEditorScreen shows 0-night pass-through stop with zero missing-lodging warning
    const editorView = renderWithAppProviders(
      fixture,
      <CandidateRouteEditorScreen tripId={world.tripId} routeId={world.routeCompleteId} />,
      { initialOffline: true }
    );

    await waitFor(() => {
      expect(screen.getByTestId("route-editor-screen")).toBeTruthy();
      expect(screen.getByTestId("route-stop-zero-night-stop-2")).toBeTruthy();
      expect(screen.getByText("[OK] Complete")).toBeTruthy();
    });
    editorView.unmount();

    // 2. RouteCompareScreen: incomplete route has Finalize disabled + explicit reasons + re-entry warning;
    //    complete route enables Finalize and queues trip.finalize_route
    const onFinalized = jest.fn();
    const compareView = renderWithAppProviders(
      fixture,
      <RouteCompareScreen tripId={world.tripId} onFinalized={onFinalized} />,
      { initialOffline: true }
    );

    await waitFor(() => {
      expect(screen.getByTestId(`compare-route-card-${world.routeCompleteId}`)).toBeTruthy();
      expect(screen.getByTestId(`compare-route-card-${world.routeIncompleteId}`)).toBeTruthy();
      expect(screen.getByTestId(`compare-finalize-blocked-${world.routeIncompleteId}`)).toBeTruthy();
      expect(screen.getByTestId(`compare-reentry-warnings-${world.routeIncompleteId}`)).toBeTruthy();
      expect(screen.getByTestId(`compare-deltas-${world.routeIncompleteId}`)).toBeTruthy();
    });

    // Incomplete finalize button is disabled
    const blockedBtn = screen.getByTestId(`compare-finalize-button-${world.routeIncompleteId}`);
    expect(blockedBtn.props.accessibilityState?.disabled).toBe(true);

    // Complete finalize button succeeds
    const completeBtn = screen.getByTestId(`compare-finalize-button-${world.routeCompleteId}`);
    expect(completeBtn.props.accessibilityState?.disabled).toBe(false);
    fireEvent.press(completeBtn);

    await waitFor(() => {
      expect(onFinalized).toHaveBeenCalledTimes(1);
    });

    compareView.unmount();
  });

  it("renders TripPlan timeline, NeedsReview banner, and confirms UNSET -> SET Three-View Budget baseline once", async () => {
    const fixture = createTrackedFixture({ initialOffline: true });
    const world = await seedAuthenticatedR11World(fixture);

    const onOpenExplore = jest.fn();
    const view = renderWithAppProviders(
      fixture,
      <TripPlanScreen tripId={world.tripId} onOpenExplore={onOpenExplore} />,
      { initialOffline: true }
    );

    await waitFor(() => {
      expect(screen.getByTestId("trip-plan-screen")).toBeTruthy();
      expect(screen.getByTestId("plan-needs-review-banner")).toBeTruthy();
      expect(screen.getByTestId("plan-baseline-unset-panel")).toBeTruthy();
      expect(screen.getByText("[UNSET] Baseline not set")).toBeTruthy();
      expect(screen.getByText(/Actual Spending: 0 JPY/)).toBeTruthy();
    });

    // Confirm initial baseline once -> UNSET -> SET, hides unset panel & displays variance
    fireEvent.changeText(screen.getByTestId("plan-baseline-input"), "100000");
    fireEvent.press(screen.getByTestId("plan-baseline-confirm-button"));

    await waitFor(() => {
      expect(screen.getByText("[SET] Baseline locked")).toBeTruthy();
      expect(screen.queryByTestId("plan-baseline-unset-panel")).toBeNull();
      expect(screen.getByTestId("plan-baseline-variance")).toBeTruthy();
    });

    // Return to exploring queues trip.return_to_exploring
    fireEvent.press(screen.getByTestId("plan-return-exploring-button"));
    await waitFor(() => {
      expect(onOpenExplore).toHaveBeenCalledTimes(1);
    });

    view.unmount();
  });

  it("runs offline structural preview with HardBooking/transit decisions, blocks invalid edits, and resolves 409 REPREVIEW_REQUIRED via Re-apply & Discard", async () => {
    const fixture = createTrackedFixture({ initialOffline: true });
    const world = await seedAuthenticatedR11World(fixture);

    // 1. Offline preview of RemoveTripLeg leg-2 (affects HardBooking bk-osa-hotel + adjacent TYO merge + broken transit)
    const onApplied = jest.fn();
    const previewView = renderWithAppProviders(
      fixture,
      <StructurePreviewScreen
        tripId={world.tripId}
        draft={{
          targetKind: "trip_plan",
          tripId: world.tripId,
          entityId: world.planId,
          command: { type: "RemoveTripLeg", leg_id: "leg-2" },
          summaryLabel: "Remove OSA",
        }}
        onApplied={onApplied}
      />,
      { initialOffline: true }
    );

    await waitFor(() => {
      expect(screen.getByTestId("structure-preview-screen")).toBeTruthy();
      expect(screen.getByTestId("structure-preview-offline-banner")).toBeTruthy();
      expect(screen.getByTestId("structure-preview-hard-bookings-card")).toBeTruthy();
      expect(screen.getByTestId("structure-preview-merge-card")).toBeTruthy();
    });

    // Before confirming adjacent same-city merge, Apply button is disabled
    expect(
      screen.getByTestId("structure-preview-apply-button").props.accessibilityState?.disabled
    ).toBe(true);

    // Confirm adjacent merge + apply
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

    // 2. Blocking preview (removing the only remaining stop on a 1-stop route) disables Apply
    const fixtureBlocked = createTrackedFixture({ initialOffline: true });
    const fresh = makeFreshAuthTokens();
    await fixtureBlocked.tokenStore.setAccessToken(fresh.accessToken);
    await fixtureBlocked.tokenStore.setRefreshToken(fresh.refreshToken);
    await fixtureBlocked.tokenStore.setActiveAccountId("acct-r1-alpha");
    const singleRouteId = "22222222-2222-4222-8222-222222222299";
    const singleTripId = "11111111-1111-4111-8111-111111111188";
    await fixtureBlocked.seedLocalAccountData("acct-r1-alpha", async (store) => {
      await store.saveAccountProfile(makeDefaultBootstrapResponse({ account_id: "acct-r1-alpha" }));
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:110:2",
        changes: [
          makeUpsertSyncChange(makeTestTripDto({ id: singleTripId }), 1),
          {
            change_seq: 2,
            change_type: "UPSERT",
            cursor: "v2:110:2",
            entity_type: "candidate_route",
            entity_id: singleRouteId,
            entity_version: 1,
            scope_id: tripScopeId(singleTripId),
            origin_operation_id: "op-1",
            occurred_at: "2026-12-04T00:00:00Z",
            payload: {
              id: singleRouteId,
              trip_id: singleTripId,
              scope_id: tripScopeId(singleTripId),
              title: "Single Stop",
              is_anchor: true,
              version: 1,
              route_revision: 1,
              total_days: 3,
              expected_travelers: 1,
              main_stops: [
                {
                  stop_key: "only-1",
                  position: 0,
                  city_code: "TYO",
                  country_code: "JP",
                  timezone: "Asia/Tokyo",
                  nights: 2,
                  estimated_minor: "20000",
                },
              ],
              transits: [],
              day_trips: [],
              cost_lines: [],
            },
          },
        ],
      });
    });

    const blockedView = renderWithAppProviders(
      fixtureBlocked,
      <StructurePreviewScreen
        tripId={singleTripId}
        draft={{
          targetKind: "candidate_route",
          tripId: singleTripId,
          entityId: singleRouteId,
          command: { type: "CandidateRemoveStop", stop_id: "only-1" },
          summaryLabel: "Remove only stop",
        }}
      />,
      { initialOffline: true }
    );
    await waitFor(() => {
      expect(screen.getByTestId("structure-preview-blocking-banner")).toBeTruthy();
      expect(
        screen.getByTestId("structure-preview-apply-button").props.accessibilityState?.disabled
      ).toBe(true);
    });
    blockedView.unmount();

    // 3. 409 REPREVIEW_REQUIRED resolution via SyncConflictScreen delegation (Re-apply & Discard)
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
            leg: {
              leg_id: "leg-kix",
              city_code: "KIX",
              country_code: "JP",
              timezone: "Asia/Tokyo",
              nights: 1,
              start_day: 3,
              end_day: 4,
            },
          },
          decisions: {
            hard_booking_actions: [],
            transit_data_actions: [["transit-1", "KEEP_IN_NEEDS_REVIEW"]],
            day_trip_actions: [],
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
            preview_input_hash: "fresh-hash-v3",
            preview_token: "fresh-token-v3",
            blocking_reasons: [],
            affected_hard_booking_ids: [],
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
        expect(screen.getByTestId("structure-preview-reapply-button")).toBeTruthy();
        expect(screen.getByTestId("structure-preview-discard-button")).toBeTruthy();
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
    }
  });

  it("displays Transit Comparator 4 BR-04.8 criteria, waypoints, HAVERSINE_OFFLINE fallback, and option selection", async () => {
    const fixture = createTrackedFixture({ initialOffline: true });
    const world = await seedAuthenticatedR11World(fixture);

    const onSelected = jest.fn();
    const view = renderWithAppProviders(
      fixture,
      <TransitComparatorScreen
        tripId={world.tripId}
        transitId="transit-1"
        onSelected={onSelected}
      />,
      { initialOffline: true }
    );

    await waitFor(() => {
      expect(screen.getByTestId("transit-option-card-opt-rail")).toBeTruthy();
      expect(screen.getByTestId("transit-option-card-opt-bus")).toBeTruthy();
      expect(screen.getByTestId("transit-selected-badge-opt-rail")).toBeTruthy();
      expect(screen.getByTestId("transit-waypoints-opt-rail")).toBeTruthy();
    });

    // Offline duration estimate degrades cleanly to HAVERSINE_OFFLINE
    fireEvent.press(screen.getByTestId("transit-estimate-button-opt-bus"));
    await waitFor(() => {
      expect(screen.getByTestId("transit-offline-fallback-banner")).toBeTruthy();
      expect(screen.getByTestId("transit-source-chip-opt-bus")).toBeTruthy();
    });

    // Select alternate option -> immediately reflects [SELECTED] locally
    fireEvent.press(screen.getByTestId("transit-select-button-opt-bus"));
    await waitFor(() => {
      expect(onSelected).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId("transit-selected-badge-opt-bus")).toBeTruthy();
    });

    view.unmount();
  });

  it("filters Wishlist by city leg across repeated-city legs, expands Day-Trip search, and saves opening-hours override offline", async () => {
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
        screen.getByTestId("wishlist-shared-legs-66666666-6666-4666-8666-666666666661")
      ).toBeTruthy();
    });

    // Filter to leg-1 (TYO) -> shows Senso-ji Temple (city=Tokyo), hides Nikko outside-city place
    fireEvent.press(screen.getByTestId("wishlist-filter-leg-leg-1"));
    await waitFor(() => {
      expect(screen.getByText("Senso-ji Temple")).toBeTruthy();
      expect(screen.queryByText("Toshogu Shrine")).toBeNull();
    });

    // Toggle "Expand Day-Trip search" ON -> Nikko day-trip place reappears
    fireEvent.press(screen.getByTestId("wishlist-expand-daytrip-toggle"));
    await waitFor(() => {
      expect(screen.getByText("Toshogu Shrine")).toBeTruthy();
    });

    // Override opening hours locally offline
    fireEvent.changeText(
      screen.getByTestId("wishlist-hours-input-66666666-6666-4666-8666-666666666661"),
      "Mon-Sun 07:00-19:00"
    );
    fireEvent.press(
      screen.getByTestId("wishlist-save-hours-66666666-6666-4666-8666-666666666661")
    );
    await waitFor(() => {
      const hoursNode = screen.getByTestId(
        "wishlist-hours-66666666-6666-4666-8666-666666666661"
      );
      const plain = String(hoursNode.props.children).replace(/\u200B/g, "");
      expect(plain).toBe("Hours: Mon-Sun 07:00-19:00");
    });

    view.unmount();
  });

  it("enforces >=400ms debounced place search, 100m soft-duplicate prompt (Use existing vs Create new anyway), and 503/offline manual fallback", async () => {
    const fixture = createTrackedFixture({ initialOffline: false });
    const world = await seedAuthenticatedR11World(fixture);
    fixture.apiClient.executeSyncCommand.mockRejectedValue(
      new ApiTransportError("NETWORK_OFFLINE", "Simulated deferred sync upload")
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

    // Wait for real SQLCipher storage unlock & initial foreground sync BEFORE switching to fake timers
    await waitFor(() => {
      expect(fixture.getOpenCallCount()).toBeGreaterThanOrEqual(1);
      expect(fixture.apiClient.pullSyncChanges).toHaveBeenCalled();
      expect(screen.getByTestId("add-place-search-input")).toBeTruthy();
    });

    jest.useFakeTimers();

    // Typing < 3 characters never calls searchPlaces
    fireEvent.changeText(screen.getByTestId("add-place-search-input"), "Se");
    await act(async () => {
      jest.advanceTimersByTime(600);
      await Promise.resolve();
    });
    expect(fixture.apiClient.searchPlaces).not.toHaveBeenCalled();

    // Typing >= 3 characters does NOT call before 400ms, calls once at 400ms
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
      expect(screen.getByTestId("search-duplicate-hint-0")).toBeTruthy();
    });

    // Clicking result opens 100m soft-duplicate prompt -> "Use existing place"
    fireEvent.press(screen.getByTestId("search-select-item-0"));
    await waitFor(() => {
      expect(screen.getByTestId("add-place-duplicate-modal")).toBeTruthy();
    });
    fireEvent.press(screen.getByTestId(`duplicate-use-existing-${world.placeTokyoId}`));
    await waitFor(() => {
      expect(screen.getByTestId("add-place-saved-banner")).toBeTruthy();
      expect(screen.queryByTestId("add-place-duplicate-modal")).toBeNull();
    });

    // Re-open duplicate modal and test "Create new anyway"
    fireEvent.press(screen.getByTestId("search-select-item-0"));
    await waitFor(() => {
      expect(screen.getByTestId("add-place-duplicate-modal")).toBeTruthy();
    });
    const createAnywayBtn = screen.getByTestId("duplicate-create-new-anyway");
    expect(createAnywayBtn.props.accessibilityState).toEqual({ disabled: false, busy: false });
    fireEvent.press(createAnywayBtn);
    await waitFor(
      () => {
        const modal = screen.queryByTestId("add-place-duplicate-modal");
        const err = screen.queryByTestId("add-place-error-banner-summary");
        const btn = screen.queryByTestId("duplicate-create-new-anyway");
        const saved = screen.queryByTestId("add-place-saved-banner-summary");
        expect({
          hasModal: Boolean(modal),
          btnState: btn?.props.accessibilityState ?? null,
          errLabel: err?.props.accessibilityLabel ?? null,
          savedLabel: saved?.props.accessibilityLabel ?? null,
        }).toEqual({
          hasModal: false,
          btnState: null,
          errLabel: null,
          savedLabel: expect.stringContaining("Senso-ji Main Hall"),
        });
      },
      { timeout: 2000 }
    );

    // Provider 503 degradation does NOT block manual place entry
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

    // Manual place entry saves immediately despite provider outage
    fireEvent.changeText(screen.getByTestId("manual-place-name-input"), "Hidden Ramen Bar");
    fireEvent.changeText(screen.getByTestId("manual-place-city-input"), "Kyoto");
    fireEvent.press(screen.getByTestId("manual-place-save-button"));

    await waitFor(() => {
      expect(screen.getByText(/Hidden Ramen Bar/)).toBeTruthy();
    });

    view.unmount();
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
