/**
 * Host-side mocked 200% font-scale layout-invariant regression checks across all 8 new R1.1
 * screens on both 360dp and 407dp viewports (plan §6.1 / R1.1-B6).
 *
 * IMPORTANT: These are host-side Jest/RNTL mocked-dimension and tree-invariant regression checks,
 * NOT native Android Fabric glyph/pixel rendering proof (physical Android validation remains
 * scheduled for R1.1-B7).
 */

import React from "react";
import {
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  type TextStyle,
  View,
  type ViewStyle,
} from "react-native";
import { SafeAreaInsetsContext } from "react-native-safe-area-context";
import { notifyManager, QueryClient } from "@tanstack/react-query";
import { act, render, waitFor } from "@testing-library/react-native";

let mockedDimensions = { width: 360, height: 800, scale: 3, fontScale: 2.0 };

jest.mock("react-native/Libraries/Utilities/useWindowDimensions", () => ({
  __esModule: true,
  default: () => mockedDimensions,
}));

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
import { CandidateRouteEditorScreen } from "@/features/explore/screens/CandidateRouteEditorScreen";
import { ExploreRoutesScreen } from "@/features/explore/screens/ExploreRoutesScreen";
import { RouteCompareScreen } from "@/features/explore/screens/RouteCompareScreen";
import { AddPlaceScreen } from "@/features/places/screens/AddPlaceScreen";
import { TripWishlistScreen } from "@/features/places/screens/TripWishlistScreen";
import { MaterializationConflictScreen } from "@/features/plan/screens/MaterializationConflictScreen";
import { StructurePreviewScreen } from "@/features/plan/screens/StructurePreviewScreen";
import { TransitComparatorScreen } from "@/features/plan/screens/TransitComparatorScreen";
import { TripPlanScreen } from "@/features/plan/screens/TripPlanScreen";
import { tripScopeId, ZERO_CURSOR } from "@/platform/sync/cursor";
import {
  ANDROID_EXPLICIT_FONT_FAMILY,
  computeAdaptiveLayout,
  findOverflowingTokensAtScale,
  MAX_FONT_SIZE_MULTIPLIER,
} from "@/shared/ui/fontLayout";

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

function extractTextContent(children: unknown): string {
  if (typeof children === "string" || typeof children === "number") {
    return String(children);
  }
  if (Array.isArray(children)) {
    return children.map(extractTextContent).join("");
  }
  return "";
}

function assert200PercentLayoutInvariants(
  view: ReturnType<typeof render>,
  screenName: string,
  viewportWidthDp: number
): void {
  const expectedMetrics = computeAdaptiveLayout(viewportWidthDp, 2.0);

  const scrollViews = view.UNSAFE_getAllByType(ScrollView);
  expect(scrollViews.length).toBeGreaterThanOrEqual(1);
  const rootScroll = scrollViews[0]!;
  expect(rootScroll.props.overScrollMode).toBe("always");

  const contentContainer = StyleSheet.flatten(
    rootScroll.props.contentContainerStyle
  ) as ViewStyle;
  expect(contentContainer.flexGrow).toBe(1);
  expect(contentContainer.paddingHorizontal).toBe(expectedMetrics.containerPaddingHorizontal);
  expect(Number(contentContainer.paddingTop)).toBeGreaterThanOrEqual(49);
  expect(Number(contentContainer.paddingBottom)).toBeGreaterThanOrEqual(48);

  const textNodes = view.UNSAFE_getAllByType(Text);
  expect(textNodes.length).toBeGreaterThan(0);

  for (const node of textNodes) {
    const flatStyle = (StyleSheet.flatten(node.props.style) ?? {}) as TextStyle;
    const content = extractTextContent(node.props.children);

    expect({
      screenName,
      viewportWidthDp,
      content,
      allowFontScaling: node.props.allowFontScaling,
      maxFontSizeMultiplier: node.props.maxFontSizeMultiplier,
      textBreakStrategy: node.props.textBreakStrategy,
      fontFamily: flatStyle.fontFamily,
      lineHeight: flatStyle.lineHeight,
    }).toEqual({
      screenName,
      viewportWidthDp,
      content,
      allowFontScaling: true,
      maxFontSizeMultiplier: MAX_FONT_SIZE_MULTIPLIER,
      textBreakStrategy: "simple",
      fontFamily: ANDROID_EXPLICIT_FONT_FAMILY,
      lineHeight: undefined,
    });

    if (content.trim().length > 0) {
      const fontSizeSp = typeof flatStyle.fontSize === "number" ? flatStyle.fontSize : 14;
      const maxWidthDp =
        fontSizeSp >= expectedMetrics.headingFontSize
          ? viewportWidthDp - expectedMetrics.containerPaddingHorizontal * 2
          : expectedMetrics.cardInnerWidthDp;
      const overflows = findOverflowingTokensAtScale({
        displayText: content,
        fontSizeSp,
        fontScale: 2.0,
        maxWidthDp,
      });
      expect({ screenName, viewportWidthDp, content, overflows }).toEqual({
        screenName,
        viewportWidthDp,
        content,
        overflows: [],
      });
    }
  }

  const inputNodes = view.UNSAFE_queryAllByType(TextInput);
  for (const input of inputNodes) {
    const flatStyle = (StyleSheet.flatten(input.props.style) ?? {}) as ViewStyle;
    expect(input.props.allowFontScaling).toBe(true);
    expect(input.props.maxFontSizeMultiplier).toBe(MAX_FONT_SIZE_MULTIPLIER);
    expect(flatStyle.height).toBeUndefined();
    expect(flatStyle.maxHeight).toBeUndefined();
  }

  for (const container of [
    ...view.UNSAFE_getAllByType(View),
    ...view.UNSAFE_queryAllByType(Pressable),
  ]) {
    const rawStyle =
      typeof container.props.style === "function"
        ? container.props.style({ pressed: false })
        : container.props.style;
    const flatStyle = (StyleSheet.flatten(rawStyle) ?? {}) as ViewStyle;
    expect(flatStyle.height).toBeUndefined();
    expect(flatStyle.maxHeight).toBeUndefined();
    if (flatStyle.flexDirection !== "row") {
      expect(flatStyle.flexShrink).not.toBe(1);
    }
  }
}

async function seedLayoutFixture(fixture: R1TestRuntimeFixture) {
  const fresh = makeFreshAuthTokens();
  await fixture.tokenStore.setAccessToken(fresh.accessToken);
  await fixture.tokenStore.setRefreshToken(fresh.refreshToken);
  await fixture.tokenStore.setActiveAccountId("acct-r1-alpha");

  const tripId = "11111111-1111-4111-8111-111111111111";
  const scopeId = tripScopeId(tripId);
  const routeId = "22222222-2222-4222-8222-222222222221";
  const planId = "33333333-3333-4333-8333-333333333331";
  const budgetId = "44444444-4444-4444-8444-444444444441";
  const placeId = "55555555-5555-4555-8555-555555555551";

  await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
    await store.saveAccountProfile(makeDefaultBootstrapResponse({ account_id: "acct-r1-alpha" }));
    await store.applyPullBatch({
      entitlementEvents: [],
      nextControlCursor: ZERO_CURSOR,
      nextCursor: "v2:300:6",
      changes: [
        makeUpsertSyncChange(
          makeTestTripDto({
            id: tripId,
            scope_id: scopeId,
            title: "Kyoto Autumn Solo",
            base_currency: "JPY",
            status: "PLANNING",
          }),
          1
        ),
        {
          change_seq: 2,
          change_type: "UPSERT",
          cursor: "v2:300:2",
          entity_type: "candidate_route",
          entity_id: routeId,
          entity_version: 1,
          scope_id: scopeId,
          origin_operation_id: "op-l-2",
          occurred_at: "2026-12-04T00:00:00Z",
          payload: {
            id: routeId,
            trip_id: tripId,
            scope_id: scopeId,
            title: "Kansai Loop",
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
              },
              {
                stop_key: "stop-2",
                position: 1,
                city_code: "OSA",
                country_code: "JP",
                timezone: "Asia/Tokyo",
                nights: 2,
                estimated_minor: "30000",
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
                estimated_duration_minutes: 150,
                overnight_kind: "NONE",
                overnight_nights: 0,
                included_in_main_ticket: false,
              },
            ],
            day_trips: [
              {
                day_trip_key: "dt-1",
                base_stop_key: "stop-2",
                city_code: "NARA",
                country_code: "JP",
                estimated_minor: "3000",
              },
            ],
            cost_lines: [],
          },
        },
        {
          change_seq: 3,
          change_type: "UPSERT",
          cursor: "v2:300:3",
          entity_type: "trip_plan",
          entity_id: planId,
          entity_version: 1,
          scope_id: scopeId,
          origin_operation_id: "op-l-3",
          occurred_at: "2026-12-04T00:00:00Z",
          payload: {
            id: planId,
            trip_id: tripId,
            scope_id: scopeId,
            source_candidate_route_id: routeId,
            plan_revision: 1,
            rule_set_version: "route-rules/v1",
            total_days: 5,
            expected_travelers: 2,
            legs: [
              {
                leg_key: "leg-1",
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
                leg_key: "leg-2",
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
                source_stop_key: "stop-2",
              },
            ],
            inter_leg_transits: [
              {
                transit_key: "transit-1",
                position: 0,
                from_leg_key: "leg-1",
                to_leg_key: "leg-2",
                status: "SPECIFIED",
                selected_option_id: "opt-1",
                estimated_minor: "14000",
                estimated_duration_minutes: 150,
                overnight_kind: "NONE",
                overnight_nights: 0,
                departure_day: null,
                departure_minute_of_day: null,
                started: false,
                included_in_main_ticket: false,
                options: [
                  {
                    option_id: "opt-1",
                    label: "Shinkansen Rail",
                    mode: "TRAIN",
                    estimated_minor: "14000",
                    door_to_door_buffer_minutes: 25,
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
                        waypoints: [],
                      },
                    ],
                  },
                ],
              },
            ],
            boundary_transits: [],
            day_trips: [
              {
                day_trip_key: "dt-1",
                base_leg_key: "leg-2",
                city_code: "NARA",
                country_code: "JP",
                scheduled_day: null,
                return_minute_of_day: null,
                place_ids: [],
                estimated_minor: "3000",
                notes: "",
              },
            ],
            bookings: [],
            schedule_items: [],
            needs_review: [],
            wishlist_place_ids: [],
            materialized_events: [],
          },
        },
        {
          change_seq: 4,
          change_type: "UPSERT",
          cursor: "v2:300:4",
          entity_type: "trip_budget",
          entity_id: budgetId,
          entity_version: 1,
          scope_id: scopeId,
          origin_operation_id: "op-l-4",
          occurred_at: "2026-12-04T00:00:00Z",
          payload: {
            id: budgetId,
            trip_id: tripId,
            scope_id: scopeId,
            trip_currency: "JPY",
            currency_registry_version: "iso4217-subset/v1",
            version: 1,
            initial_target_budget_status: "UNSET",
            initial_target_budget_minor: null,
            forecast_revision: 1,
            current_forecast_total_minor: "0",
            actual_spending_total_minor: "0",
            estimates: [],
            revisions: [],
          },
        },
        {
          change_seq: 5,
          change_type: "UPSERT",
          cursor: "v2:300:5",
          entity_type: "place",
          entity_id: placeId,
          entity_version: 1,
          scope_id: scopeId,
          origin_operation_id: "op-l-5",
          occurred_at: "2026-12-04T00:00:00Z",
          payload: {
            id: placeId,
            display_name: "Senso-ji Temple",
            normalized_name: "senso ji temple",
            city: "Tokyo",
            city_key: "tokyo",
            country_code: "JP",
            latitude: "35.7148",
            longitude: "139.7967",
            opening_hours: { note: "Daily 06:00-17:00" },
            source_type: "PROVIDER_GEOAPIFY",
            is_verified: true,
            version: 1,
          },
        },
        {
          change_seq: 6,
          change_type: "UPSERT",
          cursor: "v2:300:6",
          entity_type: "wishlist_item",
          entity_id: "66666666-6666-4666-8666-666666666661",
          entity_version: 1,
          scope_id: scopeId,
          origin_operation_id: "op-l-6",
          occurred_at: "2026-12-04T00:00:00Z",
          payload: {
            id: "66666666-6666-4666-8666-666666666661",
            trip_id: tripId,
            scope_id: scopeId,
            place_id: placeId,
            city_key: "tokyo",
            priority: "MUST_GO",
            version: 1,
            leg_assignments: { "leg-1": "SCHEDULED" },
          },
        },
      ],
    });
  });

  const matConflictOpId = "99999999-9999-4999-8999-999999999988";
  await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
    await store.queueCommand({
      operationId: matConflictOpId,
      commandType: "plan.dates.materialize",
      entityType: "trip_plan",
      entityId: planId,
      scopeId,
      baseVersion: 1,
      payload: {
        trip_start_date: "2026-11-01",
        rule_set_version: "time-01/v1",
        preview_input_hash: "1".repeat(64),
        preview_token: "tok-layout",
        resolutions: {},
        confirm_hard_booking_needs_review: false,
      },
      clientCreatedAtIso: "2026-12-04T05:00:00Z",
      syncProtocolVersion: 2,
    });
    await store.recordConflict({
      operationId: matConflictOpId,
      conflictKind: "REPREVIEW_REQUIRED",
      entityType: "trip_plan",
      serverVersion: 2,
      serverSnapshot: null,
      ruleSetVersion: "time-01/v1",
      blockingReasons: ["REPREVIEW_REQUIRED_STALE_REVISION"],
      impactPreview: {
        plan_id: planId,
        base_plan_revision: 2,
        rule_set_version: "time-01/v1",
        trip_start_date: "2026-11-01",
        trip_end_date: "2026-11-05",
        tzdb_version: "2025b",
        can_apply_directly: false,
        preview_hash: "2".repeat(64),
        preview_input_hash: "3".repeat(64),
        preview_token: "tok-layout-2",
        expires_at_utc: "2026-12-09T00:00:00Z",
        items: [
          {
            item_id: "sched-amb-1",
            title: "Late Dinner",
            day_index: 1,
            dst_status: "AMBIGUOUS_LOCAL_TIME",
          },
        ],
        unresolved_dst_item_ids: ["sched-amb-1"],
        out_of_range_item_ids: [],
        hard_booking_conflict_ids: ["hb-1"],
      },
      detail: "Date conflict for layout verification.",
      recordedAtIso: "2026-12-04T05:05:00Z",
    });
  });

  return { tripId, routeId, planId, matConflictOpId };
}

describe("R1.1-B6 host-side mocked 200% font-scale layout invariants across all 8 screens (360dp and 407dp)", () => {
  const originalPlatformOs = Platform.OS;
  let activeFixtures: R1TestRuntimeFixture[] = [];
  let actGuard: ActWarningGuard | null = null;

  beforeEach(() => {
    Object.defineProperty(Platform, "OS", { configurable: true, value: "android" });
    actGuard = installActWarningGuard();
  });

  afterEach(async () => {
    Object.defineProperty(Platform, "OS", { configurable: true, value: originalPlatformOs });
    const toCleanup = activeFixtures;
    activeFixtures = [];
    for (const f of toCleanup) {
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

  for (const viewportWidthDp of [360, 407] as const) {
    it(`preserves 200% font-scale layout invariants on ${viewportWidthDp}dp across all 8 R1.1 screens`, async () => {
      mockedDimensions = { width: viewportWidthDp, height: 860, scale: 3, fontScale: 2.0 };
      const fixture = createR1TestFixture({ initialOffline: true });
      activeFixtures.push(fixture);
      const { tripId, routeId, planId, matConflictOpId } = await seedLayoutFixture(fixture);

      const screens: ReadonlyArray<{
        readonly name: string;
        readonly readyTestId: string;
        readonly element: React.ReactElement;
      }> = [
        {
          name: "ExploreRoutesScreen",
          readyTestId: `explore-route-card-${routeId}`,
          element: <ExploreRoutesScreen tripId={tripId} />,
        },
        {
          name: "CandidateRouteEditorScreen",
          readyTestId: "route-editor-screen",
          element: <CandidateRouteEditorScreen tripId={tripId} routeId={routeId} />,
        },
        {
          name: "RouteCompareScreen",
          readyTestId: `compare-route-card-${routeId}`,
          element: <RouteCompareScreen tripId={tripId} />,
        },
        {
          name: "TripPlanScreen",
          readyTestId: "trip-plan-screen",
          element: <TripPlanScreen tripId={tripId} />,
        },
        {
          name: "StructurePreviewScreen",
          readyTestId: "structure-preview-screen",
          element: (
            <StructurePreviewScreen
              tripId={tripId}
              draft={{
                targetKind: "trip_plan",
                tripId,
                entityId: planId,
                command: { type: "RemoveTripLeg", leg_key: "leg-2" },
                summaryLabel: "Remove Osaka leg",
              }}
            />
          ),
        },
        {
          name: "MaterializationConflictScreen",
          readyTestId: "materialization-conflict-screen",
          element: (
            <MaterializationConflictScreen
              tripId={tripId}
              repreviewOperationId={matConflictOpId}
            />
          ),
        },
        {
          name: "TransitComparatorScreen",
          readyTestId: "transit-comparator-screen",
          element: <TransitComparatorScreen tripId={tripId} transitId="transit-1" />,
        },
        {
          name: "TripWishlistScreen",
          readyTestId: "wishlist-item-card-66666666-6666-4666-8666-666666666661",
          element: <TripWishlistScreen tripId={tripId} />,
        },
        {
          name: "AddPlaceScreen",
          readyTestId: "add-place-screen",
          element: <AddPlaceScreen tripId={tripId} />,
        },
      ];

      for (const entry of screens) {
        const view = render(
          <SafeAreaInsetsContext.Provider value={{ top: 41, right: 0, bottom: 24, left: 0 }}>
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
              initialOffline
              queryClient={createTestQueryClient()}
              openAccountStorage={fixture.openAccountStorage}
              wipeAccountStorage={fixture.wipeAccountStorage}
            >
              {entry.element}
            </AppProviders>
          </SafeAreaInsetsContext.Provider>
        );

        await waitFor(() => {
          expect(view.getByTestId(entry.readyTestId)).toBeTruthy();
        });

        assert200PercentLayoutInvariants(view, entry.name, viewportWidthDp);
        view.unmount();
      }
    }, 30_000);
  }
});
