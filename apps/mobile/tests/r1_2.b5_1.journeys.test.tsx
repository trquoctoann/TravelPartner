/**
 * R1.2-B5.1 Production Route-Wrapper & Real-Runtime Journeys, Async-Race Guards,
 * Lock/Account-Switch Draft Isolation, Sync v3 Conflict Non-Misrouting, Read-Only
 * Today/Money Verification, and 360dp/407dp @ 100%/145%/200% Layout Invariants.
 *
 * Mounts REAL production Expo Router wrappers (`app/**`) inside real `ExpoRoot` +
 * `AppProviders` + SQLite `SyncStore` (`createR1TestFixture`).
 *
 * Scope note: host-side Jest/RNTL + mocked-dimension verification; does not substitute for
 * native Android 16 / HyperOS glyph/IME/device certification (deferred to B6).
 */

import React from "react";
import {
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  type TextStyle,
  View,
  type ViewStyle,
} from "react-native";
import { Stack } from "expo-router";
import { ExpoRoot } from "expo-router/build/ExpoRoot";
import { store as routerStore } from "expo-router/build/global-state/router-store";
import { getMockContext } from "expo-router/build/testing-library/mock-config";
import { SafeAreaProvider } from "react-native-safe-area-context";
import { notifyManager, QueryClient } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react-native";

let mockedDimensions = { width: 360, height: 800, scale: 3, fontScale: 1.0 };

jest.mock("react-native/Libraries/Utilities/useWindowDimensions", () => ({
  __esModule: true,
  default: () => mockedDimensions,
}));

jest.mock("expo-linking", () => ({
  createURL: jest.fn((p: string) => `travelpartner://${p.replace(/^\/+/, "")}`),
  getInitialURL: jest.fn(async () => null),
  addEventListener: jest.fn(() => ({ remove: jest.fn() })),
}));

import * as NativeIntent from "../app/+native-intent";
import AccountSessionsRoute from "../app/account/sessions";
import DiagnosticsRoute from "../app/diagnostics";
import HomeRoute from "../app/index";
import LockedReauthRoute from "../app/locked-reauth";
import GlobalSyncDetailsRoute from "../app/more/sync";
import ProfileRoute from "../app/profile";
import GlobalSavedRoute from "../app/saved";
import SignInRoute from "../app/sign-in";
import TripDetailsRoute from "../app/trips/[tripId]/details";
import ExploreRoutesRoute from "../app/trips/[tripId]/explore/index";
import TripOverviewRoute from "../app/trips/[tripId]/index";
import TripMoneyRoute from "../app/trips/[tripId]/money";
import TripMoreRoute from "../app/trips/[tripId]/more/index";
import TripSyncDetailsRoute from "../app/trips/[tripId]/more/sync";
import TripPlanRoute from "../app/trips/[tripId]/plan/index";
import TripTodayRoute from "../app/trips/[tripId]/today";
import WishlistRoute from "../app/trips/[tripId]/wishlist/index";
import SyncConflictRoute from "../app/trips/conflict/[operationId]";
import CreateTripRoute from "../app/trips/create";
import TripsIndexRoute from "../app/trips/index";

import {
  AppProviders,
  type AppRuntimeContextValue,
  useAppRuntime,
} from "@/bootstrap/providers";
import { ProfileScreen } from "@/features/account/screens/ProfileScreen";
import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { GlobalSavedScreen } from "@/features/places/screens/GlobalSavedScreen";
import { SyncDetailsScreen } from "@/features/sync/screens/SyncDetailsScreen";
import { CreateTripScreen } from "@/features/trips/screens/CreateTripScreen";
import { SyncConflictScreen } from "@/features/trips/screens/SyncConflictScreen";
import { TripDetailScreen } from "@/features/trips/screens/TripDetailScreen";
import { TripMoneyScreen } from "@/features/trips/screens/TripMoneyScreen";
import { TripMoreScreen } from "@/features/trips/screens/TripMoreScreen";
import { TripOverviewScreen } from "@/features/trips/screens/TripOverviewScreen";
import { TripsListScreen } from "@/features/trips/screens/TripsListScreen";
import { TripTodayScreen } from "@/features/trips/screens/TripTodayScreen";
import { en } from "@/i18n/en";
import type { SyncSnapshotResponseDto, TripResponseDto } from "@/platform/api/errors";
import { persistAuthLockMarkerAtomically } from "@/platform/security/startupBootstrap";
import {
  computeSnapshotChecksumV2,
  computeSnapshotChecksumV3,
  DEFAULT_TRIP_ALERT_SETTINGS,
  tripScopeId,
} from "@/platform/sync/cursor";
import { SyncStore } from "@/platform/sync/syncStore";
import type { RuntimeClockPort, RuntimeClockSample } from "@/platform/time/nativeClockBridge";
import {
  ScopeAccessRevokedError,
  StaleTripBasisError,
} from "@/platform/time/trustedClock";
import { clearAllAccountDrafts, readAccountDraft } from "@/shared/ui/accountDraftStore";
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

class StaticClockPort implements RuntimeClockPort {
  public sample: RuntimeClockSample;

  constructor(sample: RuntimeClockSample) {
    this.sample = sample;
  }

  async readSample(): Promise<RuntimeClockSample> {
    return { ...this.sample };
  }
}

const ACCOUNT_ALPHA = "acct-b51-alpha";
const ACCOUNT_BETA = "acct-b51-beta";
const TRIP_A = "11111111-1111-4111-8111-111111111101";
const TRIP_B = "11111111-1111-4111-8111-111111111102";
const TRIP_ARCHIVED = "11111111-1111-4111-8111-111111111103";
const ROUTE_ANCHOR_ID = "22222222-2222-4222-8222-222222222201";
const ROUTE_CHOSEN_ID = "22222222-2222-4222-8222-222222222202";
const ROUTE_MISSING_ID = "22222222-2222-4222-8222-222222222299";
const PLAN_A_ID = "33333333-3333-4333-8333-333333333301";
const PLAN_B_ID = "33333333-3333-4333-8333-333333333302";
const BUDGET_A_ID = "44444444-4444-4444-8444-444444444401";
const BUDGET_B_ID = "44444444-4444-4444-8444-444444444402";

function buildV3Snapshot(options?: {
  readonly accountId?: string;
  readonly tripAStatus?: TripResponseDto["status"];
  readonly tripAStartUtc?: string | null;
  readonly tripAEndUtc?: string | null;
  readonly tripAStartTimezone?: string | null;
  readonly tripAEndTimezone?: string | null;
  readonly tripBStartUtc?: string | null;
  readonly tripBEndUtc?: string | null;
  readonly tripBStartTimezone?: string | null;
  readonly tripBEndTimezone?: string | null;
  readonly sourceRouteIdA?: string | null;
  readonly baselineStatusA?: "SET" | "UNSET";
  readonly baselineMinorA?: string | null;
  readonly forecastMinorA?: string | null;
  readonly forecastIncompleteA?: boolean;
  readonly includeScheduleItems?: boolean;
  readonly includeArchivedTrip?: boolean;
  readonly extraTrips?: readonly Record<string, unknown>[];
}): SyncSnapshotResponseDto {
  const accountId = options?.accountId ?? ACCOUNT_ALPHA;
  const scopeA = tripScopeId(TRIP_A);
  const scopeB = tripScopeId(TRIP_B);
  const scopeArch = tripScopeId(TRIP_ARCHIVED);

  const items: Record<string, unknown>[] = [
    {
      ...makeTestTripDto({
        id: TRIP_A,
        scope_id: scopeA,
        title: "Autumn Kansai Journey",
        destination_summary: "Kyoto & Osaka",
        status: options?.tripAStatus ?? "PLANNING",
        base_currency: "JPY",
        expected_travelers: 2,
        start_timezone:
          options?.tripAStartTimezone !== undefined ? options.tripAStartTimezone : "Asia/Tokyo",
        end_timezone:
          options?.tripAEndTimezone !== undefined ? options.tripAEndTimezone : "Asia/Seoul",
        start_at_utc:
          options?.tripAStartUtc !== undefined ? options.tripAStartUtc : "2026-10-10T00:00:00Z",
        end_at_utc:
          options?.tripAEndUtc !== undefined ? options.tripAEndUtc : "2026-10-18T00:00:00Z",
        version: 2,
      }),
      previous_status: null,
      alert_settings: { ...DEFAULT_TRIP_ALERT_SETTINGS },
    },
    {
      ...makeTestTripDto({
        id: TRIP_B,
        scope_id: scopeB,
        title: "Hanoi Coffee Week",
        destination_summary: "Hà Nội, Vietnam",
        status: "EXPLORING",
        base_currency: "VND",
        expected_travelers: 1,
        start_timezone:
          options?.tripBStartTimezone !== undefined
            ? options.tripBStartTimezone
            : "Asia/Ho_Chi_Minh",
        end_timezone:
          options?.tripBEndTimezone !== undefined ? options.tripBEndTimezone : null,
        start_at_utc:
          options?.tripBStartUtc !== undefined ? options.tripBStartUtc : null,
        end_at_utc:
          options?.tripBEndUtc !== undefined ? options.tripBEndUtc : null,
        version: 1,
      }),
      previous_status: null,
      alert_settings: { ...DEFAULT_TRIP_ALERT_SETTINGS },
    },
  ];

  const authorizedScopes = [
    { scope_id: `account:${accountId}`, key_epoch: 1, scope_version: 1 },
    { scope_id: scopeA, key_epoch: 1, scope_version: 1 },
    { scope_id: scopeB, key_epoch: 1, scope_version: 1 },
  ];

  if (options?.includeArchivedTrip) {
    items.push({
      ...makeTestTripDto({
        id: TRIP_ARCHIVED,
        scope_id: scopeArch,
        title: "Old Lisbon Trip",
        destination_summary: "Lisbon, Portugal",
        status: "ARCHIVED",
        base_currency: "EUR",
        expected_travelers: 1,
        start_timezone: "Europe/Lisbon",
        end_timezone: "Europe/Lisbon",
        start_at_utc: "2025-05-01T00:00:00Z",
        end_at_utc: "2025-05-05T00:00:00Z",
        version: 4,
      }),
      previous_status: "COMPLETED",
      alert_settings: { ...DEFAULT_TRIP_ALERT_SETTINGS },
    });
    authorizedScopes.push({ scope_id: scopeArch, key_epoch: 1, scope_version: 1 });
  }

  for (const extra of options?.extraTrips ?? []) {
    items.push(extra);
    if (typeof extra.scope_id === "string") {
      authorizedScopes.push({ scope_id: extra.scope_id, key_epoch: 1, scope_version: 1 });
    }
  }

  const base = {
    protocol_version: 3 as const,
    snapshot_cursor: "v3:80:1",
    latest_control_cursor: "8:1",
    generated_at: "2026-10-11T02:00:00Z",
    authorized_scopes: authorizedScopes,
    items,
    tombstones: [],
    candidate_routes: [
      {
        id: ROUTE_ANCHOR_ID,
        trip_id: TRIP_A,
        scope_id: scopeA,
        title: "Anchor First Idea (Not Chosen)",
        is_anchor: true,
        expected_travelers: 2,
        total_days: 7,
        main_stops: [
          { stop_key: "s-1", position: 0, city_code: "tokyo", city_name: "Tokyo", country_code: "JP", timezone: "Asia/Tokyo", nights: 6 },
        ],
        transits: [],
        day_trips: [],
        cost_lines: [],
        version: 1,
        created_at: "2026-09-01T00:00:00Z",
        updated_at: "2026-09-02T00:00:00Z",
        deleted_at: null,
      },
      {
        id: ROUTE_CHOSEN_ID,
        trip_id: TRIP_A,
        scope_id: scopeA,
        title: "Cities & Mountain Loop",
        is_anchor: false,
        expected_travelers: 2,
        total_days: 8,
        main_stops: [
          { stop_key: "c-1", position: 0, city_code: "kyoto", city_name: "Kyoto", country_code: "JP", timezone: "Asia/Tokyo", nights: 4 },
          { stop_key: "c-2", position: 1, city_code: "osaka", city_name: "Osaka", country_code: "JP", timezone: "Asia/Tokyo", nights: 3 },
        ],
        transits: [],
        day_trips: [],
        cost_lines: [],
        version: 1,
        created_at: "2026-09-01T00:00:00Z",
        updated_at: "2026-09-03T00:00:00Z",
        deleted_at: null,
      },
    ],
    candidate_route_tombstones: [],
    trip_plans: [
      {
        id: PLAN_A_ID,
        trip_id: TRIP_A,
        scope_id: scopeA,
        source_candidate_route_id:
          options?.sourceRouteIdA !== undefined ? options.sourceRouteIdA : ROUTE_CHOSEN_ID,
        active_route_label: "Cities & Mountain Loop",
        plan_revision: 2,
        total_days: 8,
        start_boundary: { location_code: "KIX", country_code: "JP", timezone: "Asia/Tokyo" },
        end_boundary: { location_code: "ICN", country_code: "KR", timezone: "Asia/Seoul" },
        legs: [
          {
            id: "00000000-0000-4000-8000-000000000101",
            leg_key: "leg-kyoto",
            position: 0,
            city_code: "kyoto",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            start_day: 1,
            end_day: 5,
            nights: 4,
          },
          {
            id: "00000000-0000-4000-8000-000000000102",
            leg_key: "leg-seoul",
            position: 1,
            city_code: "seoul",
            country_code: "KR",
            timezone: "Asia/Seoul",
            start_day: 6,
            end_day: 8,
            nights: 3,
          },
        ],
        inter_leg_transits: [],
        boundary_transits: [],
        day_trips: [],
        materialized_events: [],
        needs_review: [
          {
            entry_key: "nr-hotel-1",
            source_kind: "BOOKING",
            source_id: "bk-hotel-1",
            reason: "DISPLACED_BY_ROUTE_EDIT",
            resolution_status: "OPEN",
          },
          {
            entry_key: "nr-resolved-1",
            source_kind: "BOOKING",
            source_id: "bk-old",
            reason: "OLD",
            resolution_status: "RESOLVED",
          },
        ],
        created_at: "2026-09-01T00:00:00Z",
        updated_at: "2026-09-05T00:00:00Z",
        deleted_at: null,
      },
      {
        id: PLAN_B_ID,
        trip_id: TRIP_B,
        scope_id: scopeB,
        source_candidate_route_id: null,
        active_route_label: "Direct Hanoi Plan",
        plan_revision: 1,
        total_days: 5,
        legs: [
          {
            id: "00000000-0000-4000-8000-000000000201",
            leg_key: "leg-hanoi",
            position: 0,
            city_code: "hanoi",
            country_code: "VN",
            timezone: "Asia/Ho_Chi_Minh",
            start_day: 1,
            end_day: 5,
            nights: 4,
          },
        ],
        inter_leg_transits: [],
        boundary_transits: [],
        day_trips: [],
        materialized_events: [],
        needs_review: [],
        created_at: "2026-09-01T00:00:00Z",
        updated_at: "2026-09-05T00:00:00Z",
        deleted_at: null,
      },
    ],
    trip_budgets: [
      {
        id: BUDGET_A_ID,
        trip_id: TRIP_A,
        scope_id: scopeA,
        currency: "JPY",
        initial_target_budget_status: options?.baselineStatusA ?? "SET",
        initial_target_budget_minor:
          options?.baselineMinorA !== undefined ? options.baselineMinorA : "186000",
        forecast_revision: 3,
        current_forecast_total_minor:
          options?.forecastMinorA !== undefined ? options.forecastMinorA : "9007199254740993",
        is_incomplete: Boolean(options?.forecastIncompleteA),
        estimates: [],
        version: 2,
        created_at: "2026-09-01T00:00:00Z",
        updated_at: "2026-09-05T00:00:00Z",
        deleted_at: null,
      },
      {
        id: BUDGET_B_ID,
        trip_id: TRIP_B,
        scope_id: scopeB,
        currency: "VND",
        initial_target_budget_status: "UNSET",
        initial_target_budget_minor: null,
        forecast_revision: 1,
        current_forecast_total_minor: null,
        is_incomplete: true,
        estimates: [],
        version: 1,
        created_at: "2026-09-01T00:00:00Z",
        updated_at: "2026-09-05T00:00:00Z",
        deleted_at: null,
      },
    ],
    places: [],
    wishlist_items: [],
    wishlist_item_tombstones: [],
    bookings: [],
    booking_tombstones: [],
    schedule_items:
      options?.includeScheduleItems !== false
        ? [
            {
              id: "77777777-7777-4777-8777-777777777701",
              plan_id: PLAN_A_ID,
              trip_id: TRIP_A,
              scope_id: scopeA,
              item_key: "item-kyoto-temple",
              sort_order: 0,
              title: "Kiyomizu-dera Morning",
              kind: "SINGLE_PLACE",
              fixity: "FIXED",
              execution_status: "PLANNED",
              plan_status: "SCHEDULED",
              leg_key: "leg-kyoto",
              day_index: 2,
              time_basis: "FIXED_INSTANT",
              start_utc: "2026-10-11T00:30:00Z",
              end_utc: "2026-10-11T02:00:00Z",
              local_date: "2026-10-11",
              local_time: "09:30",
              iana_timezone: "Asia/Tokyo",
              version: 1,
              created_at: "2026-09-05T00:00:00Z",
              updated_at: "2026-09-05T00:00:00Z",
              deleted_at: null,
            },
            {
              id: "77777777-7777-4777-8777-777777777702",
              plan_id: PLAN_A_ID,
              trip_id: TRIP_A,
              scope_id: scopeA,
              item_key: "item-seoul-dinner",
              sort_order: 1,
              title: "Seoul Arrival Dinner",
              kind: "SINGLE_PLACE",
              fixity: "FLEXIBLE",
              execution_status: "SKIPPED",
              plan_status: "NEEDS_REVIEW",
              leg_key: "leg-seoul",
              day_index: 6,
              time_basis: "FIXED_INSTANT",
              start_utc: "2026-10-15T10:00:00Z",
              end_utc: "2026-10-15T11:30:00Z",
              local_date: "2026-10-15",
              local_time: "19:00",
              iana_timezone: "Asia/Seoul",
              version: 1,
              created_at: "2026-09-05T00:00:00Z",
              updated_at: "2026-09-05T00:00:00Z",
              deleted_at: null,
            },
            {
              id: "77777777-7777-4777-8777-777777777703",
              plan_id: PLAN_B_ID,
              trip_id: TRIP_B,
              scope_id: scopeB,
              item_key: "item-hanoi-coffee",
              sort_order: 0,
              title: "Cà phê trứng Old Quarter",
              kind: "SINGLE_PLACE",
              fixity: "FLEXIBLE",
              execution_status: "PLANNED",
              plan_status: "SCHEDULED",
              leg_key: "leg-hanoi",
              day_index: 1,
              time_basis: "RELATIVE_DAY",
              start_utc: null,
              end_utc: null,
              local_date: null,
              local_time: "08:30",
              iana_timezone: "Asia/Ho_Chi_Minh",
              version: 1,
              created_at: "2026-09-05T00:00:00Z",
              updated_at: "2026-09-05T00:00:00Z",
              deleted_at: null,
            },
          ]
        : [],
    schedule_item_tombstones: [],
    trip_lodgings: [],
    trip_lodging_tombstones: [],
    checklist_items: [],
    checklist_item_tombstones: [],
  };

  const checksum = computeSnapshotChecksumV3(
    base as unknown as Parameters<typeof computeSnapshotChecksumV3>[0]
  );
  return {
    ...base,
    checksum_sha256: checksum,
  } as unknown as SyncSnapshotResponseDto;
}

function buildV2LegacySnapshot(accountId: string): SyncSnapshotResponseDto {
  const scopeA = tripScopeId(TRIP_A);
  const base = {
    protocol_version: 2 as const,
    snapshot_cursor: "v2:10:1",
    latest_control_cursor: "2:1",
    generated_at: "2026-10-01T00:00:00Z",
    authorized_scopes: [
      { scope_id: `account:${accountId}`, key_epoch: 1, scope_version: 1 },
      { scope_id: scopeA, key_epoch: 1, scope_version: 1 },
    ],
    items: [
      makeTestTripDto({
        id: TRIP_A,
        scope_id: scopeA,
        title: "Unbootstrapped Trip",
        destination_summary: "Tokyo",
        status: "PLANNING",
        base_currency: "JPY",
        expected_travelers: 1,
        version: 1,
      }),
    ],
    tombstones: [],
    candidate_routes: [],
    candidate_route_tombstones: [],
    trip_plans: [],
    trip_budgets: [],
    places: [],
    wishlist_items: [],
    wishlist_item_tombstones: [],
  };
  const checksum = computeSnapshotChecksumV2(
    base as unknown as Parameters<typeof computeSnapshotChecksumV2>[0]
  );
  return {
    ...base,
    checksum_sha256: checksum,
  } as unknown as SyncSnapshotResponseDto;
}

async function seedAuthenticatedUser(
  fixture: R1TestRuntimeFixture,
  options?: {
    readonly accountId?: string;
    readonly snapshot?: SyncSnapshotResponseDto | null;
    readonly seedExtra?: (store: SyncStore) => Promise<void>;
    readonly anchorClockUtc?: string | null;
  }
): Promise<void> {
  const accountId = options?.accountId ?? ACCOUNT_ALPHA;
  const fresh = makeFreshAuthTokens({
    user: { id: `sub-${accountId}`, email: `${accountId}@example.com` },
  });
  await fixture.tokenStore.setAccessToken(fresh.accessToken);
  await fixture.tokenStore.setRefreshToken(fresh.refreshToken);
  await fixture.tokenStore.setActiveAccountId(accountId);

  await fixture.seedLocalAccountData(accountId, async (store) => {
    await store.saveAccountProfile(
      makeDefaultBootstrapResponse({
        account_id: accountId,
        display_name: accountId === ACCOUNT_ALPHA ? "Linh Nguyen" : "Minh Tran",
        preferred_currency: "JPY",
        home_timezone: "Asia/Ho_Chi_Minh",
        session_epoch: 1,
      })
    );
    if (options?.snapshot) {
      await store.applySnapshotResync(options.snapshot);
    }
    if (options?.anchorClockUtc) {
      await store.saveTrustedClockAnchor({
        serverTimeUtc: options.anchorClockUtc,
        monotonicMs: 1_000,
        clockEpochId: "boot:1",
        wallClockAtAnchorUtc: options.anchorClockUtc,
        anchorState: "ANCHORED",
        clockSource: "ANDROID_BOOT_ELAPSED_REALTIME",
        updatedAt: options.anchorClockUtc,
      });
    }
    if (options?.seedExtra) {
      await options.seedExtra(store);
    }
  });
}

function buildProductionRouterContext(
  fixture: R1TestRuntimeFixture,
  options?: {
    readonly initialOffline?: boolean;
    readonly clockPort?: RuntimeClockPort;
    readonly onRuntime?: (rt: AppRuntimeContextValue) => void;
  }
) {
  function RuntimeSpy(): null {
    const rt = useAppRuntime();
    options?.onRuntime?.(rt);
    return null;
  }

  function TestRootLayout(): React.JSX.Element {
    return (
      <SafeAreaProvider
        initialMetrics={{
          frame: { x: 0, y: 0, width: mockedDimensions.width, height: mockedDimensions.height },
          insets: { top: 41, left: 0, right: 0, bottom: 24 },
        }}
      >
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
          clockPort={options?.clockPort}
          initialOffline={options?.initialOffline ?? true}
          queryClient={createTestQueryClient()}
          openAccountStorage={fixture.openAccountStorage}
          wipeAccountStorage={fixture.wipeAccountStorage}
        >
          <RuntimeSpy />
          <Stack>
            <Stack.Screen name="index" options={{ title: en.navigation.homeTitle }} />
            <Stack.Screen name="saved" options={{ title: en.navigation.savedTitle }} />
            <Stack.Screen name="profile" options={{ title: en.navigation.profileTitle }} />
            <Stack.Screen name="more/sync" options={{ title: en.navigation.syncDetailsTitle }} />
            <Stack.Screen name="sign-in" options={{ title: en.navigation.signInTitle }} />
            <Stack.Screen
              name="locked-reauth"
              options={{ title: en.navigation.lockedReauthTitle }}
            />
            <Stack.Screen name="trips/index" options={{ title: en.navigation.tripsTitle }} />
            <Stack.Screen name="trips/create" options={{ title: en.navigation.createTripTitle }} />
            <Stack.Screen
              name="trips/[tripId]/index"
              options={{ title: en.navigation.tripOverviewTitle }}
            />
            <Stack.Screen
              name="trips/[tripId]/details"
              options={{ title: en.navigation.tripDetailTitle }}
            />
            <Stack.Screen
              name="trips/[tripId]/today"
              options={{ title: en.navigation.tripTodayTitle }}
            />
            <Stack.Screen
              name="trips/[tripId]/money"
              options={{ title: en.navigation.tripMoneyTitle }}
            />
            <Stack.Screen
              name="trips/[tripId]/more/index"
              options={{ title: en.navigation.tripMoreTitle }}
            />
            <Stack.Screen
              name="trips/[tripId]/more/sync"
              options={{ title: en.navigation.syncDetailsTitle }}
            />
            <Stack.Screen
              name="trips/[tripId]/explore/index"
              options={{ title: en.navigation.exploreRoutesTitle }}
            />
            <Stack.Screen
              name="trips/[tripId]/plan/index"
              options={{ title: en.navigation.tripPlanTitle }}
            />
            <Stack.Screen
              name="trips/[tripId]/wishlist/index"
              options={{ title: en.navigation.wishlistTitle }}
            />
            <Stack.Screen
              name="trips/conflict/[operationId]"
              options={{ title: en.navigation.syncConflictTitle }}
            />
            <Stack.Screen
              name="account/sessions"
              options={{ title: en.navigation.accountSessionsTitle }}
            />
            <Stack.Screen name="diagnostics" options={{ title: en.navigation.diagnosticsTitle }} />
          </Stack>
        </AppProviders>
      </SafeAreaProvider>
    );
  }

  return getMockContext({
    "+native-intent": NativeIntent,
    _layout: TestRootLayout,
    index: HomeRoute,
    saved: GlobalSavedRoute,
    profile: ProfileRoute,
    "more/sync": GlobalSyncDetailsRoute,
    "sign-in": SignInRoute,
    "locked-reauth": LockedReauthRoute,
    "trips/index": TripsIndexRoute,
    "trips/create": CreateTripRoute,
    "trips/[tripId]/index": TripOverviewRoute,
    "trips/[tripId]/details": TripDetailsRoute,
    "trips/[tripId]/today": TripTodayRoute,
    "trips/[tripId]/money": TripMoneyRoute,
    "trips/[tripId]/more/index": TripMoreRoute,
    "trips/[tripId]/more/sync": TripSyncDetailsRoute,
    "trips/[tripId]/explore/index": ExploreRoutesRoute,
    "trips/[tripId]/plan/index": TripPlanRoute,
    "trips/[tripId]/wishlist/index": WishlistRoute,
    "trips/conflict/[operationId]": SyncConflictRoute,
    "account/sessions": AccountSessionsRoute,
    diagnostics: DiagnosticsRoute,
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
  viewportWidthDp: number,
  fontScale: number
): void {
  const expectedMetrics = computeAdaptiveLayout(viewportWidthDp, fontScale);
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
      fontScale,
      content,
      allowFontScaling: node.props.allowFontScaling,
      maxFontSizeMultiplier: node.props.maxFontSizeMultiplier,
      textBreakStrategy: node.props.textBreakStrategy,
      fontFamily: flatStyle.fontFamily,
      lineHeight: flatStyle.lineHeight,
    }).toEqual({
      screenName,
      viewportWidthDp,
      fontScale,
      content,
      allowFontScaling: true,
      maxFontSizeMultiplier: MAX_FONT_SIZE_MULTIPLIER,
      textBreakStrategy: "simple",
      fontFamily: ANDROID_EXPLICIT_FONT_FAMILY,
      lineHeight: undefined,
    });

    if (fontScale >= 2.0 && content.trim().length > 0) {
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

  for (const input of view.UNSAFE_queryAllByType(TextInput)) {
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

describe("R1.2-B5.1 end-to-end production journeys, async guards, security, and 200% layout", () => {
  let activeFixtures: R1TestRuntimeFixture[] = [];
  let actGuard: ActWarningGuard | null = null;

  const trackFixture = (): R1TestRuntimeFixture => {
    const f = createR1TestFixture({ initialOffline: true });
    activeFixtures.push(f);
    return f;
  };

  beforeEach(() => {
    mockedDimensions = { width: 360, height: 800, scale: 3, fontScale: 1.0 };
    clearAllAccountDrafts();
    routerStore.cleanup();
    actGuard = installActWarningGuard();
  });

  afterEach(async () => {
    clearAllAccountDrafts();
    routerStore.cleanup();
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

  it("B51-TRIPS-01, B51-CREATE-01, B51-DETAILS-01, B51-JOURNEY-01: real router empty Trips -> Cancel zero writes -> single-flight Create -> replace into Overview -> Back cannot resubmit -> Details edit -> return", async () => {
    const fixture = trackFixture();
    await seedAuthenticatedUser(fixture, { snapshot: null });
    let runtimeRef: AppRuntimeContextValue | null = null;

    render(
      <ExpoRoot
        context={buildProductionRouterContext(fixture, {
          initialOffline: true,
          onRuntime: (rt) => {
            runtimeRef = rt;
          },
        })}
      />
    );

    // Genuine empty state on Trips with Wayfold header and Global bar (no duplicated Account/Diagnostics body buttons)
    await waitFor(
      () => {
        expect(screen.getByTestId("trips-list-screen")).toBeTruthy();
        expect(screen.getByTestId("trips-empty-card")).toBeTruthy();
        expect(screen.getByTestId("wayfold-brand-mark")).toBeTruthy();
        expect(screen.getByTestId("global-navigation-bar")).toBeTruthy();
        expect(screen.queryByTestId("trip-navigation-bar")).toBeNull();
        expect(screen.queryByTestId("trips-account-button")).toBeNull();
        expect(screen.queryByTestId("trips-diagnostics-button")).toBeNull();
      },
      { timeout: 10_000 }
    );

    // Open Create Trip, type input, then Cancel -> ZERO trips and ZERO pending ops
    fireEvent.press(screen.getByTestId("trips-create-button"));
    await waitFor(
      () => {
        expect(screen.getByTestId("create-trip-screen")).toBeTruthy();
      },
      { timeout: 10_000 }
    );
    fireEvent.changeText(screen.getByTestId("create-trip-title-input"), "Cancelled Draft");
    fireEvent.changeText(screen.getByTestId("create-trip-destination-input"), "Osaka");
    fireEvent.press(screen.getByTestId("create-trip-cancel-button"));

    await waitFor(() => {
      expect(screen.getByTestId("trips-list-screen")).toBeTruthy();
      expect(screen.getByTestId("trips-empty-card")).toBeTruthy();
    });
    const opsAfterCancel = await runtimeRef!.loadAllPendingChanges();
    expect(opsAfterCancel).toHaveLength(0);
    expect(runtimeRef!.trips).toHaveLength(0);

    // Open Create Trip again, validate error retains input, then rapid double-press submits strictly ONCE
    fireEvent.press(screen.getByTestId("trips-create-button"));
    await waitFor(
      () => {
        expect(screen.getByTestId("create-trip-screen")).toBeTruthy();
      },
      { timeout: 10_000 }
    );
    fireEvent.changeText(screen.getByTestId("create-trip-title-input"), "Kyoto Solo");
    fireEvent.changeText(screen.getByTestId("create-trip-currency-input"), "ZZZ");
    fireEvent.press(screen.getByTestId("create-trip-submit-button"));

    await waitFor(() => {
      expect(screen.getByTestId("create-trip-destination-input-error")).toBeTruthy();
      expect(screen.getByTestId("create-trip-currency-input-error")).toBeTruthy();
    });
    // Failed validation retains entered title verbatim
    expect(screen.getByTestId("create-trip-title-input").props.value).toBe("Kyoto Solo");

    fireEvent.changeText(screen.getByTestId("create-trip-destination-input"), "Kyoto, Japan");
    fireEvent.changeText(screen.getByTestId("create-trip-currency-input"), "JPY");
    const submitBtn = screen.getByTestId("create-trip-submit-button");
    fireEvent.press(submitBtn);
    fireEvent.press(submitBtn);

    // Creation replaces into returned new trip's Overview (zero invented route/dates/budget)
    await waitFor(
      () => {
        expect(screen.getByTestId("trip-overview-screen")).toBeTruthy();
        expect(screen.getByTestId("trip-overview-title").props.children).toBe("Kyoto Solo");
        expect(screen.getByTestId("trip-overview-no-route")).toBeTruthy();
        expect(screen.getByTestId("trip-overview-dates").props.children).toBe("Dates not set");
        expect(screen.getByTestId("trip-overview-needs-review-count").props.children).toBe("0 open");
        expect(screen.getByTestId("trip-overview-clock-provenance")).toBeTruthy();
        expect(screen.getByTestId("trip-navigation-bar")).toBeTruthy();
        expect(screen.queryByTestId("global-navigation-bar")).toBeNull();
      },
      { timeout: 10_000 }
    );

    const opsAfterCreate = await runtimeRef!.loadAllPendingChanges();
    expect(runtimeRef!.trips).toHaveLength(1);
    expect(opsAfterCreate).toHaveLength(1);
    expect(opsAfterCreate[0]!.commandType).toBe("trip.create");

    // Back from Overview returns to Trips (NOT CreateTrip — cannot resubmit the completed form)
    act(() => {
      routerStore.goBack();
    });
    await waitFor(
      () => {
        expect(screen.getByTestId("trips-list-screen")).toBeTruthy();
        expect(screen.queryByTestId("create-trip-screen")).toBeNull();
      },
      { timeout: 10_000 }
    );
    expect(runtimeRef!.trips).toHaveLength(1);

    // Re-open trip Overview -> reach Details metadata editor -> update title -> Save -> Back to Overview
    const createdTripId = runtimeRef!.trips[0]!.id;
    fireEvent.press(screen.getByTestId(`trip-card-${createdTripId}`));
    await waitFor(
      () => {
        expect(screen.getByTestId("trip-overview-screen")).toBeTruthy();
        expect(screen.getByTestId("trip-overview-needs-review-count").props.children).toBe("0 open");
        expect(screen.getByTestId("trip-overview-clock-provenance")).toBeTruthy();
      },
      { timeout: 10_000 }
    );

    fireEvent.press(screen.getByTestId("trip-overview-row-details"));
    await waitFor(
      () => {
        expect(screen.getByTestId("trip-detail-screen")).toBeTruthy();
      },
      { timeout: 10_000 }
    );

    fireEvent.changeText(screen.getByTestId("trip-detail-title-input"), "Kyoto Solo Revised");
    fireEvent.press(screen.getByTestId("trip-detail-save-button"));
    await waitFor(
      () => {
        expect(runtimeRef!.trips[0]!.title).toBe("Kyoto Solo Revised");
      },
      { timeout: 10_000 }
    );

    fireEvent.press(screen.getByTestId("trip-detail-back-button"));
    await waitFor(
      () => {
        expect(screen.getByTestId("trip-overview-screen")).toBeTruthy();
        expect(screen.getByTestId("trip-overview-title").props.children).toBe("Kyoto Solo Revised");
        expect(screen.getByTestId("trip-overview-needs-review-count").props.children).toBe("0 open");
        expect(screen.getByTestId("trip-overview-clock-provenance")).toBeTruthy();
      },
      { timeout: 10_000 }
    );
  });

  it("B51-OVERVIEW-01: resolves real chosen candidate strictly by source_candidate_route_id (never anchor/first), handles missing candidate, distinguishes Needs Review vs Sync Conflicts, and never offers Resume travel for ARCHIVED", async () => {
    const fixture = trackFixture();
    const clockPort = new StaticClockPort({
      wallClockMs: Date.parse("2026-10-11T02:00:00Z"),
      monotonicMs: 1_000,
      clockEpochId: "boot:1",
      source: "ANDROID_BOOT_ELAPSED_REALTIME",
      bootCount: 1,
      hasNativeBootEpoch: true,
    });

    await seedAuthenticatedUser(fixture, {
      snapshot: buildV3Snapshot({
        tripAStatus: "PLANNING",
        sourceRouteIdA: ROUTE_CHOSEN_ID,
        includeArchivedTrip: true,
      }),
      anchorClockUtc: "2026-10-11T02:00:00Z",
    });

    let runtimeRef: AppRuntimeContextValue | null = null;
    const onOpenToday = jest.fn();
    const onOpenDetails = jest.fn();

    function Wrapper({ tripId }: { readonly tripId: string }): React.JSX.Element {
      const rt = useAppRuntime();
      runtimeRef = rt;
      return (
        <TripOverviewScreen
          tripId={tripId}
          onOpenToday={onOpenToday}
          onOpenDetails={onOpenDetails}
        />
      );
    }

    const sharedQc = createTestQueryClient();
    const view = render(
      <SafeAreaProvider
        initialMetrics={{
          frame: { x: 0, y: 0, width: 360, height: 800 },
          insets: { top: 41, left: 0, right: 0, bottom: 24 },
        }}
      >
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
          clockPort={clockPort}
          initialOffline
          queryClient={sharedQc}
          openAccountStorage={fixture.openAccountStorage}
          wipeAccountStorage={fixture.wipeAccountStorage}
        >
          <Wrapper tripId={TRIP_A} />
        </AppProviders>
      </SafeAreaProvider>
    );

    // 1. Chosen candidate route is "Cities & Mountain Loop" (NOT first/anchor "Anchor First Idea")
    //    Effective state is ACTIVE (Oct 11 inside Oct 10..18) while Stored state is PLANNING.
    //    Open Needs Review count = 2 (1 open plan entry + 1 NEEDS_REVIEW schedule item), Sync conflicts = 0!
    await waitFor(
      () => {
        expect(screen.getByTestId("trip-overview-chosen-route-name").props.children).toBe(
          "Cities & Mountain Loop"
        );
        expect(screen.getByTestId("trip-overview-chosen-route-path").props.children).toBe(
          "Kyoto → Osaka"
        );
        expect(screen.getByTestId("trip-overview-duration").props.children).toBe("8 days · 7 nights");
        expect(screen.getByTestId("trip-overview-needs-review-count").props.children).toBe("2 open");
        expect(screen.getByTestId("trip-overview-sync-conflict-count").props.children).toBe("0 open");
        expect(screen.getByTestId("trip-overview-stored-phase-note")).toBeTruthy();
        expect(screen.getByText("Open Today")).toBeTruthy();
      },
      { timeout: 10_000 }
    );
    expect(screen.queryByText("Anchor First Idea (Not Chosen)")).toBeNull();

    // Pressing phase CTA navigates without writing any lifecycle mutation
    fireEvent.press(screen.getByTestId("trip-overview-primary-cta"));
    expect(onOpenToday).toHaveBeenCalledTimes(1);
    expect(await runtimeRef!.loadAllPendingChanges()).toHaveLength(0);

    // 2. ARCHIVED trip NEVER offers "Resume travel"
    view.rerender(
      <SafeAreaProvider
        initialMetrics={{
          frame: { x: 0, y: 0, width: 360, height: 800 },
          insets: { top: 41, left: 0, right: 0, bottom: 24 },
        }}
      >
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
          clockPort={clockPort}
          initialOffline
          queryClient={sharedQc}
          openAccountStorage={fixture.openAccountStorage}
          wipeAccountStorage={fixture.wipeAccountStorage}
        >
          <Wrapper tripId={TRIP_ARCHIVED} />
        </AppProviders>
      </SafeAreaProvider>
    );
    await waitFor(() => {
      expect(screen.getByTestId("trip-overview-title").props.children).toBe("Old Lisbon Trip");
      expect(screen.getByTestId("trip-overview-needs-review-count").props.children).toBe("0 open");
      expect(screen.getByText("Review archived summary")).toBeTruthy();
    });
    expect(screen.queryByText(/Resume travel/i)).toBeNull();
    expect(await runtimeRef!.loadAllPendingChanges()).toHaveLength(0);

    // 3. Unavailable/missing source_candidate_route_id retains plan facts & explains unavailability without picking anchor
    const fixtureMissing = trackFixture();
    await seedAuthenticatedUser(fixtureMissing, {
      snapshot: buildV3Snapshot({ sourceRouteIdA: ROUTE_MISSING_ID }),
      anchorClockUtc: "2026-10-11T02:00:00Z",
    });
    view.unmount();
    render(
      <SafeAreaProvider
        initialMetrics={{
          frame: { x: 0, y: 0, width: 360, height: 800 },
          insets: { top: 41, left: 0, right: 0, bottom: 24 },
        }}
      >
        <AppProviders
          config={TEST_MOBILE_CONFIG}
          apiClient={fixtureMissing.apiClient}
          authClient={fixtureMissing.authClient}
          tokenStore={fixtureMissing.tokenStore}
          keyVault={fixtureMissing.keyVault}
          fileSystem={fixtureMissing.fileSystem}
          cipher={fixtureMissing.cipher}
          localDb={fixtureMissing.localDb}
          connectivityMonitor={fixtureMissing.connectivityMonitor}
          clockPort={clockPort}
          initialOffline
          queryClient={createTestQueryClient()}
          openAccountStorage={fixtureMissing.openAccountStorage}
          wipeAccountStorage={fixtureMissing.wipeAccountStorage}
        >
          <TripOverviewScreen tripId={TRIP_A} />
        </AppProviders>
      </SafeAreaProvider>
    );

    await waitFor(
      () => {
        expect(screen.getByTestId("trip-overview-chosen-route-unavailable")).toBeTruthy();
        expect(screen.getByTestId("trip-overview-duration").props.children).toBe("8 days · 7 nights");
        expect(screen.getByTestId("trip-overview-needs-review-count").props.children).toBe("2 open");
      },
      { timeout: 10_000 }
    );
    expect(screen.queryByText("Anchor First Idea (Not Chosen)")).toBeNull();
  });

  it("B51-TODAY-01 & B51-MONEY-01: verifies read-only Today (V3_BOOTSTRAP_REQUIRED, UNANCHORED_OFFLINE, READY with timezone divider & RELATIVE_DAY) and read-only Money (exact BigInt > MAX_SAFE_INTEGER, UNSET baseline, zero writes)", async () => {
    // 1. V3_BOOTSTRAP_REQUIRED state on Today (upgraded from v2 snapshot before Sync v3 bootstrap)
    const fixtureUnbootstrapped = trackFixture();
    await seedAuthenticatedUser(fixtureUnbootstrapped, {
      snapshot: buildV2LegacySnapshot(ACCOUNT_ALPHA),
    });

    const v1 = render(
      <SafeAreaProvider
        initialMetrics={{
          frame: { x: 0, y: 0, width: 360, height: 800 },
          insets: { top: 41, left: 0, right: 0, bottom: 24 },
        }}
      >
        <AppProviders
          config={TEST_MOBILE_CONFIG}
          apiClient={fixtureUnbootstrapped.apiClient}
          authClient={fixtureUnbootstrapped.authClient}
          tokenStore={fixtureUnbootstrapped.tokenStore}
          keyVault={fixtureUnbootstrapped.keyVault}
          fileSystem={fixtureUnbootstrapped.fileSystem}
          cipher={fixtureUnbootstrapped.cipher}
          localDb={fixtureUnbootstrapped.localDb}
          connectivityMonitor={fixtureUnbootstrapped.connectivityMonitor}
          initialOffline
          queryClient={createTestQueryClient()}
          openAccountStorage={fixtureUnbootstrapped.openAccountStorage}
          wipeAccountStorage={fixtureUnbootstrapped.wipeAccountStorage}
        >
          <TripTodayScreen tripId={TRIP_A} />
        </AppProviders>
      </SafeAreaProvider>
    );

    await waitFor(
      () => {
        expect(screen.getByTestId("today-bootstrap-required-banner")).toBeTruthy();
        expect(screen.getByTestId("today-readonly-chip")).toBeTruthy();
      },
      { timeout: 10_000 }
    );
    v1.unmount();

    // 2. READY + UNANCHORED_OFFLINE on Today with FIXED_INSTANT + timezone transition + RELATIVE_DAY + zero writes
    const fixtureReady = trackFixture();
    await seedAuthenticatedUser(fixtureReady, {
      snapshot: buildV3Snapshot({
        tripAStatus: "ACTIVE",
        baselineStatusA: "SET",
        baselineMinorA: "186000",
        forecastMinorA: "9007199254740993",
      }),
      anchorClockUtc: null, // Unanchored offline clock
    });

    let rtReady: AppRuntimeContextValue | null = null;
    function TodayAndMoneyHarness({
      mode,
      tripId,
    }: {
      readonly mode: "today" | "money";
      readonly tripId: string;
    }): React.JSX.Element {
      rtReady = useAppRuntime();
      return mode === "today" ? (
        <TripTodayScreen tripId={tripId} />
      ) : (
        <TripMoneyScreen tripId={tripId} />
      );
    }

    const readyQc = createTestQueryClient();
    const v2 = render(
      <SafeAreaProvider
        initialMetrics={{
          frame: { x: 0, y: 0, width: 360, height: 800 },
          insets: { top: 41, left: 0, right: 0, bottom: 24 },
        }}
      >
        <AppProviders
          config={TEST_MOBILE_CONFIG}
          apiClient={fixtureReady.apiClient}
          authClient={fixtureReady.authClient}
          tokenStore={fixtureReady.tokenStore}
          keyVault={fixtureReady.keyVault}
          fileSystem={fixtureReady.fileSystem}
          cipher={fixtureReady.cipher}
          localDb={fixtureReady.localDb}
          connectivityMonitor={fixtureReady.connectivityMonitor}
          initialOffline
          queryClient={readyQc}
          openAccountStorage={fixtureReady.openAccountStorage}
          wipeAccountStorage={fixtureReady.wipeAccountStorage}
        >
          <TodayAndMoneyHarness mode="today" tripId={TRIP_A} />
        </AppProviders>
      </SafeAreaProvider>
    );

    await waitFor(
      () => {
        expect(screen.getByTestId("today-unanchored-clock-banner")).toBeTruthy();
        expect(screen.getByTestId("today-item-77777777-7777-4777-8777-777777777701")).toBeTruthy();
        expect(screen.getByTestId("today-tz-divider-77777777-7777-4777-8777-777777777702")).toBeTruthy();
        expect(screen.getByText(/Asia\/\u200B?Tokyo → Asia\/\u200B?Seoul/)).toBeTruthy();
      },
      { timeout: 10_000 }
    );
    // Zero mutation controls or writes on Today
    expect(screen.queryByText(/Mark done/i)).toBeNull();
    expect(screen.queryByText(/Make room for a delay/i)).toBeNull();
    expect(await rtReady!.loadAllPendingChanges()).toHaveLength(0);

    // RELATIVE_DAY item on Trip B never fabricates UTC
    v2.rerender(
      <SafeAreaProvider
        initialMetrics={{
          frame: { x: 0, y: 0, width: 360, height: 800 },
          insets: { top: 41, left: 0, right: 0, bottom: 24 },
        }}
      >
        <AppProviders
          config={TEST_MOBILE_CONFIG}
          apiClient={fixtureReady.apiClient}
          authClient={fixtureReady.authClient}
          tokenStore={fixtureReady.tokenStore}
          keyVault={fixtureReady.keyVault}
          fileSystem={fixtureReady.fileSystem}
          cipher={fixtureReady.cipher}
          localDb={fixtureReady.localDb}
          connectivityMonitor={fixtureReady.connectivityMonitor}
          initialOffline
          queryClient={readyQc}
          openAccountStorage={fixtureReady.openAccountStorage}
          wipeAccountStorage={fixtureReady.wipeAccountStorage}
        >
          <TodayAndMoneyHarness mode="today" tripId={TRIP_B} />
        </AppProviders>
      </SafeAreaProvider>
    );
    await waitFor(() => {
      expect(screen.getByText("Cà phê trứng Old Quarter")).toBeTruthy();
      expect(screen.getByText(/Relative day \(dates not set\)/)).toBeTruthy();
    });
    expect(screen.queryByText(/UTC 20/)).toBeNull();

    // Money on Trip A: exact BigInt > MAX_SAFE_INTEGER ("9,007,199,254,740,993" ends with 993, NOT 992!)
    v2.rerender(
      <SafeAreaProvider
        initialMetrics={{
          frame: { x: 0, y: 0, width: 360, height: 800 },
          insets: { top: 41, left: 0, right: 0, bottom: 24 },
        }}
      >
        <AppProviders
          config={TEST_MOBILE_CONFIG}
          apiClient={fixtureReady.apiClient}
          authClient={fixtureReady.authClient}
          tokenStore={fixtureReady.tokenStore}
          keyVault={fixtureReady.keyVault}
          fileSystem={fixtureReady.fileSystem}
          cipher={fixtureReady.cipher}
          localDb={fixtureReady.localDb}
          connectivityMonitor={fixtureReady.connectivityMonitor}
          initialOffline
          queryClient={readyQc}
          openAccountStorage={fixtureReady.openAccountStorage}
          wipeAccountStorage={fixtureReady.wipeAccountStorage}
        >
          <TodayAndMoneyHarness mode="money" tripId={TRIP_A} />
        </AppProviders>
      </SafeAreaProvider>
    );
    await waitFor(() => {
      const stripZws = (s: unknown) => String(s ?? "").replace(/\u200B/g, "");
      expect(stripZws(screen.getByTestId("money-baseline-amount").props.children)).toBe(
        "186,000 JPY"
      );
      expect(stripZws(screen.getByTestId("money-forecast-amount").props.children)).toBe(
        "9,007,199,254,740,993 JPY"
      );
      expect(screen.getByTestId("money-actual-boundary-card")).toBeTruthy();
    });
    expect(screen.queryByText(/Add expense/i)).toBeNull();

    // Money on Trip B: UNSET baseline + null forecast -> NEVER shows synthetic % or zero total
    v2.rerender(
      <SafeAreaProvider
        initialMetrics={{
          frame: { x: 0, y: 0, width: 360, height: 800 },
          insets: { top: 41, left: 0, right: 0, bottom: 24 },
        }}
      >
        <AppProviders
          config={TEST_MOBILE_CONFIG}
          apiClient={fixtureReady.apiClient}
          authClient={fixtureReady.authClient}
          tokenStore={fixtureReady.tokenStore}
          keyVault={fixtureReady.keyVault}
          fileSystem={fixtureReady.fileSystem}
          cipher={fixtureReady.cipher}
          localDb={fixtureReady.localDb}
          connectivityMonitor={fixtureReady.connectivityMonitor}
          initialOffline
          queryClient={readyQc}
          openAccountStorage={fixtureReady.openAccountStorage}
          wipeAccountStorage={fixtureReady.wipeAccountStorage}
        >
          <TodayAndMoneyHarness mode="money" tripId={TRIP_B} />
        </AppProviders>
      </SafeAreaProvider>
    );
    await waitFor(() => {
      expect(screen.getByTestId("money-baseline-unset-note")).toBeTruthy();
      expect(screen.getByTestId("money-forecast-amount").props.children).toBe(
        "Unknown / incomplete"
      );
    });
    expect(await rtReady!.loadAllPendingChanges()).toHaveLength(0);
  });

  it("B51-NAV-01 & B51-CONTINUE-01: navigates Global Trips/Saved/Profile (choose-trip -> Places, read-only Profile) and Trip Overview/Plan/Places/Money/More with strictly one bar at a time", async () => {
    const fixture = trackFixture();
    await seedAuthenticatedUser(fixture, { snapshot: buildV3Snapshot() });

    render(<ExpoRoot context={buildProductionRouterContext(fixture, { initialOffline: true })} />);

    await waitFor(
      () => {
        expect(screen.getByTestId("trips-list-screen")).toBeTruthy();
        expect(screen.getByTestId("global-navigation-bar")).toBeTruthy();
        expect(screen.queryByTestId("trip-navigation-bar")).toBeNull();
      },
      { timeout: 10_000 }
    );

    // Global Saved: truthful unavailable notice + choose-trip -> opens trip Places/Wishlist
    fireEvent.press(screen.getByTestId("global-nav-saved"));
    await waitFor(() => {
      expect(screen.getByTestId("global-saved-screen")).toBeTruthy();
      expect(screen.getByTestId("global-saved-unavailable-banner")).toBeTruthy();
      expect(screen.getByTestId("global-navigation-bar")).toBeTruthy();
      expect(screen.queryByTestId("trip-navigation-bar")).toBeNull();
    });
    fireEvent.press(screen.getByTestId(`saved-open-trip-places-${TRIP_A}`));
    await waitFor(() => {
      expect(screen.getByTestId("wishlist-empty-card")).toBeTruthy();
      expect(screen.getByTestId("wishlist-back-button")).toBeTruthy();
    });

    // Return to Saved -> switch to Profile -> open Diagnostics & Account Sessions
    act(() => {
      routerStore.goBack();
    });
    await waitFor(() => {
      expect(screen.getByTestId("global-saved-screen")).toBeTruthy();
    });

    fireEvent.press(screen.getByTestId("global-nav-profile"));
    await waitFor(() => {
      expect(screen.getByTestId("profile-screen")).toBeTruthy();
      expect(screen.getByTestId("profile-display-name").props.children).toBe("Linh Nguyen");
      expect(screen.getByTestId("profile-currency").props.children).toBe("JPY");
    });

    // Return to Trips -> open Trip A -> navigate Trip bar Money -> More -> Details -> Plan
    fireEvent.press(screen.getByTestId("global-nav-trips"));
    await waitFor(() => {
      expect(screen.getByTestId("trips-list-screen")).toBeTruthy();
    });
    fireEvent.press(screen.getByTestId(`trip-card-${TRIP_A}`));
    await waitFor(() => {
      expect(screen.getByTestId("trip-overview-screen")).toBeTruthy();
      expect(screen.getByTestId("trip-overview-needs-review-count").props.children).toBe("2 open");
      expect(screen.getByTestId("trip-navigation-bar")).toBeTruthy();
      expect(screen.queryByTestId("global-navigation-bar")).toBeNull();
    });

    fireEvent.press(screen.getByTestId("trip-nav-money"));
    await waitFor(() => {
      expect(screen.getByTestId("trip-money-screen")).toBeTruthy();
      expect(screen.getByTestId("money-baseline-amount")).toBeTruthy();
      expect(screen.getByTestId("trip-navigation-bar")).toBeTruthy();
      expect(screen.queryByTestId("global-navigation-bar")).toBeNull();
    });

    fireEvent.press(screen.getByTestId("trip-nav-more"));
    await waitFor(() => {
      expect(screen.getByTestId("trip-more-screen")).toBeTruthy();
      expect(screen.getByTestId("more-row-details")).toBeTruthy();
      expect(screen.getByTestId("more-row-sync")).toBeTruthy();
      expect(screen.getByTestId("more-row-today")).toBeTruthy();
      expect(screen.getByTestId("more-row-ideas")).toBeTruthy();
      expect(screen.queryByText(/Vault/i)).toBeNull();
      expect(screen.queryByText(/Export PDF/i)).toBeNull();
    });

    fireEvent.press(screen.getByTestId("trip-nav-plan"));
    await waitFor(() => {
      expect(screen.getByTestId("trip-plan-screen")).toBeTruthy();
      expect(screen.getByTestId("trip-plan-screen").props.accessibilityState?.busy).toBe(false);
      expect(screen.getByTestId("day-heading")).toBeTruthy();
    });
  });

  it("B51-SYNC-01: lists 5+ queued operations without a 3-item cap, shows exact barrier vs independent checklist status, and guards Sync v3 REPREVIEW_REQUIRED from R1.1 misrouting", async () => {
    const fixture = trackFixture();
    await seedAuthenticatedUser(fixture, {
      snapshot: buildV3Snapshot(),
      seedExtra: async (store) => {
        const scopeA = tripScopeId(TRIP_A);
        const scopeB = tripScopeId(TRIP_B);
        // 1. Sync v3 REPREVIEW_REQUIRED conflict (schedule.ripple_shift.apply)
        await store.queueCommand({
          operationId: "op-v3-ripple-conflict",
          entityType: "trip_plan",
          entityId: PLAN_A_ID,
          scopeId: scopeA,
          commandType: "schedule.ripple_shift.apply",
          syncProtocolVersion: 3,
          baseVersion: 2,
          payload: { delta_minutes: 60 },
          clientCreatedAtIso: "2026-10-11T01:00:00Z",
        });
        await store.recordConflict({
          operationId: "op-v3-ripple-conflict",
          conflictKind: "REPREVIEW_REQUIRED",
          entityType: "trip_plan",
          serverSnapshot: null,
          serverVersion: 3,
          blockingReasons: ["REPREVIEW_REQUIRED_STALE_REVISION"],
          detail: "Server plan revision changed before ripple shift applied.",
          recordedAtIso: "2026-10-11T01:01:00Z",
        });
        // 2. Dependent plan-coupled op on same scopeA -> waiting for earlier conflict
        await store.queueCommand({
          operationId: "op-plan-dependent-2",
          entityType: "schedule_item",
          entityId: "77777777-7777-4777-8777-777777777701",
          scopeId: scopeA,
          commandType: "schedule.item.update",
          syncProtocolVersion: 3,
          baseVersion: 1,
          payload: { title: "Updated visit" },
          clientCreatedAtIso: "2026-10-11T01:02:00Z",
        });
        // 3. Independent checklist op on scopeA -> NOT blocked by plan barrier!
        await store.queueCommand({
          operationId: "op-checklist-indep-3",
          entityType: "checklist_item",
          entityId: "88888888-8888-4888-8888-888888888801",
          scopeId: scopeA,
          commandType: "checklist.item.create",
          syncProtocolVersion: 3,
          baseVersion: null,
          payload: { label: "Pack passport" },
          clientCreatedAtIso: "2026-10-11T01:03:00Z",
        });
        // 4. Supported R1.0 trip.update conflict on Trip B
        await store.queueUpdateTrip({
          operationId: "op-r10-trip-conflict-4",
          tripId: TRIP_B,
          patch: { title: "Hanoi Draft" },
          clientCreatedAtIso: "2026-10-11T01:04:00Z",
        });
        await store.recordConflict({
          operationId: "op-r10-trip-conflict-4",
          conflictKind: "VERSION_CONFLICT",
          entityType: "trip",
          serverSnapshot: makeTestTripDto({ id: TRIP_B, title: "Hanoi Server", version: 2 }),
          serverVersion: 2,
          detail: "Server trip version changed.",
          recordedAtIso: "2026-10-11T01:05:00Z",
        });
        // 5. Fifth operation so >3 uncapped queue is proven
        await store.queueCommand({
          operationId: "op-checklist-indep-5",
          entityType: "checklist_item",
          entityId: "88888888-8888-4888-8888-888888888802",
          scopeId: scopeB,
          commandType: "checklist.item.create",
          syncProtocolVersion: 3,
          baseVersion: null,
          payload: { label: "Adapter plug" },
          clientCreatedAtIso: "2026-10-11T01:06:00Z",
        });
      },
    });

    const onOpenConflict = jest.fn();
    const view = render(
      <SafeAreaProvider
        initialMetrics={{
          frame: { x: 0, y: 0, width: 360, height: 800 },
          insets: { top: 41, left: 0, right: 0, bottom: 24 },
        }}
      >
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
          <SyncDetailsScreen onOpenConflict={onOpenConflict} />
        </AppProviders>
      </SafeAreaProvider>
    );

    // All 5 operations rendered (no 3-item cap!)
    await waitFor(
      () => {
        expect(screen.getByTestId("sync-op-row-op-v3-ripple-conflict")).toBeTruthy();
        expect(screen.getByTestId("sync-op-row-op-plan-dependent-2")).toBeTruthy();
        expect(screen.getByTestId("sync-op-row-op-checklist-indep-3")).toBeTruthy();
        expect(screen.getByTestId("sync-op-row-op-r10-trip-conflict-4")).toBeTruthy();
        expect(screen.getByTestId("sync-op-row-op-checklist-indep-5")).toBeTruthy();
      },
      { timeout: 10_000 }
    );

    // Offline retains conflicts; B5.3 now dispatches the identified v3 task editor, never R1.1 recovery.
    expect(screen.getByTestId("sync-details-summary-text").props.children).toContain(
      "2 changes need review"
    );
    expect(screen.getByTestId("sync-op-v3-notice-op-v3-ripple-conflict")).toBeTruthy();
    fireEvent.press(screen.getByTestId("sync-op-review-op-v3-ripple-conflict"));
    expect(onOpenConflict).toHaveBeenCalledWith("op-v3-ripple-conflict");
    // Supported R1.0 conflict retains working Review button
    fireEvent.press(screen.getByTestId("sync-op-review-op-r10-trip-conflict-4"));
    expect(onOpenConflict).toHaveBeenCalledWith("op-r10-trip-conflict-4");

    // Independent checklist row is NOT marked "Waiting in order", whereas dependent plan row IS
    expect(
      screen.getByTestId("sync-op-row-op-plan-dependent-2")
    ).toBeTruthy();
    expect(screen.getByText(/Waiting until earlier "Day-plan delay shift" conflict is reviewed/)).toBeTruthy();

    // Direct entry into SyncConflictScreen with a Sync v3 REPREVIEW_REQUIRED conflict NEVER mounts R1.1 StructurePreviewScreen
    view.unmount();
    // B5.3 mounts the real task editor, which needs the real navigation context.
    // Retain the original no-R1.1-misrouting assertions below against its production wrapper.
    let recoveryRuntime!: AppRuntimeContextValue;
    const recoveryView = render(<ExpoRoot context={buildProductionRouterContext(fixture, { initialOffline: true, onRuntime: value => { recoveryRuntime = value; } })} location="http://localhost/trips/conflict/op-v3-ripple-conflict" />);
    await waitFor(() => {
      expect(screen.getByTestId("sync-v3-conflict-screen")).toBeTruthy();
      expect(screen.getByTestId("sync-v3-conflict-boundary-banner")).toBeTruthy();
      expect(screen.getByTestId("sync-v3-conflict-details-card")).toBeTruthy();
    }, { timeout: 10_000 });
    // Wait for the real serialized recovery reads inside act, then flush draft effects.
    // This historical queue fixture has no anchor/request, so no delay preview can run.
    await act(async () => {
      await recoveryRuntime.loadExecutionRecoveryEditorLocalFirst("op-v3-ripple-conflict");
    });
    expect(screen.getByTestId("delay-screen")).toBeTruthy();
    expect(screen.queryByText("Loading saved trip data…")).toBeNull();
    expect(readAccountDraft(ACCOUNT_ALPHA, `b53:${TRIP_A}:delay:op-v3-ripple-conflict`)).toMatchObject({ minutes: "0", decisions: {}, dst: {} });
    expect(screen.queryByTestId("structure-preview-screen")).toBeNull();
    expect(screen.queryByTestId("materialization-conflict-screen")).toBeNull();
    await act(async () => { recoveryView.unmount(); });
  });

  it("B51-ASYNC-01: slow trip A async reads cannot overwrite trip B, and ScopeAccessRevokedError / StaleTripBasisError are handled cleanly", async () => {
    const fixture = trackFixture();
    await seedAuthenticatedUser(fixture, { snapshot: buildV3Snapshot() });

    let resolveSlowPlanA!: (value: Awaited<ReturnType<SyncStore["getTripPlanForTrip"]>>) => void;
    let delayTripA = true;
    let injectErrorOnTripA: Error | null = null;

    const origOpen = fixture.openAccountStorage;
    const wrappedOpen: typeof origOpen = async (accountId) => {
      const opened = await origOpen(accountId);
      const origGetPlan = opened.store.getTripPlanForTrip.bind(opened.store);
      opened.store.getTripPlanForTrip = async (tripId: string) => {
        if (tripId === TRIP_A && injectErrorOnTripA) {
          throw injectErrorOnTripA;
        }
        const real = await origGetPlan(tripId);
        if (tripId === TRIP_A && delayTripA) {
          return new Promise((resolve) => {
            resolveSlowPlanA = () => resolve(real);
          });
        }
        return real;
      };
      return opened;
    };

    const view = render(
      <SafeAreaProvider
        initialMetrics={{
          frame: { x: 0, y: 0, width: 360, height: 800 },
          insets: { top: 41, left: 0, right: 0, bottom: 24 },
        }}
      >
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
          openAccountStorage={wrappedOpen}
          wipeAccountStorage={fixture.wipeAccountStorage}
        >
          <TripOverviewScreen tripId={TRIP_A} />
        </AppProviders>
      </SafeAreaProvider>
    );

    await waitFor(
      () => {
        expect(screen.getByTestId("trip-overview-title").props.children).toBe(
          "Autumn Kansai Journey"
        );
        expect(typeof resolveSlowPlanA).toBe("function");
      },
      { timeout: 10_000 }
    );

    // Switch immediately to Trip B before Trip A's slow promise resolves
    view.rerender(
      <SafeAreaProvider
        initialMetrics={{
          frame: { x: 0, y: 0, width: 360, height: 800 },
          insets: { top: 41, left: 0, right: 0, bottom: 24 },
        }}
      >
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
          openAccountStorage={wrappedOpen}
          wipeAccountStorage={fixture.wipeAccountStorage}
        >
          <TripOverviewScreen tripId={TRIP_B} />
        </AppProviders>
      </SafeAreaProvider>
    );

    await waitFor(() => {
      expect(screen.getByTestId("trip-overview-title").props.children).toBe("Hanoi Coffee Week");
      expect(screen.getByTestId("trip-overview-known-route-label")).toBeTruthy();
      expect(screen.getByTestId("trip-overview-duration").props.children).toBe("5 days · 4 nights");
    });

    // Now resolve the stale slow Trip A read -> MUST NOT overwrite Trip B!
    await act(async () => {
      resolveSlowPlanA(null);
      await Promise.resolve();
    });
    expect(screen.getByTestId("trip-overview-title").props.children).toBe("Hanoi Coffee Week");
    expect(screen.getByTestId("trip-overview-duration").props.children).toBe("5 days · 4 nights");
    expect(screen.queryByText("Cities & Mountain Loop")).toBeNull();

    // Verify ScopeAccessRevokedError hides revoked content cleanly
    delayTripA = false;
    injectErrorOnTripA = new ScopeAccessRevokedError("scope revoked");
    view.rerender(
      <SafeAreaProvider
        initialMetrics={{
          frame: { x: 0, y: 0, width: 360, height: 800 },
          insets: { top: 41, left: 0, right: 0, bottom: 24 },
        }}
      >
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
          openAccountStorage={wrappedOpen}
          wipeAccountStorage={fixture.wipeAccountStorage}
        >
          <TripOverviewScreen tripId={TRIP_A} />
        </AppProviders>
      </SafeAreaProvider>
    );
    await waitFor(() => {
      expect(screen.getByTestId("trip-overview-not-found-screen")).toBeTruthy();
      expect(screen.getByText(/Access to this trip was revoked/)).toBeTruthy();
    });

    // Verify StaleTripBasisError shows explicit error banner instead of fake empty state
    injectErrorOnTripA = new StaleTripBasisError("basis changed");
    view.rerender(
      <SafeAreaProvider
        initialMetrics={{
          frame: { x: 0, y: 0, width: 360, height: 800 },
          insets: { top: 41, left: 0, right: 0, bottom: 24 },
        }}
      >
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
          openAccountStorage={wrappedOpen}
          wipeAccountStorage={fixture.wipeAccountStorage}
        >
          <TripOverviewScreen tripId={TRIP_A} />
        </AppProviders>
      </SafeAreaProvider>
    );
    await waitFor(() => {
      expect(screen.getByTestId("trip-overview-error-banner")).toBeTruthy();
      expect(screen.getByText(/Trip data updated while loading/)).toBeTruthy();
    });
  });

  it("B51-SEC-01 & B51-FORM-01: hides protected content and navigation immediately on lock, preserves draft for same-account unlock, and wipes drafts on logout / account switch (zero cross-account leak)", async () => {
    const fixture = trackFixture();
    await seedAuthenticatedUser(fixture, {
      accountId: ACCOUNT_ALPHA,
      snapshot: buildV3Snapshot({ accountId: ACCOUNT_ALPHA }),
    });

    let runtimeRef: AppRuntimeContextValue | null = null;
    function GuardedCreateHarness(): React.JSX.Element {
      runtimeRef = useAppRuntime();
      return (
        <ProtectedRouteGate>
          <CreateTripScreen />
        </ProtectedRouteGate>
      );
    }

    render(
      <SafeAreaProvider
        initialMetrics={{
          frame: { x: 0, y: 0, width: 360, height: 800 },
          insets: { top: 41, left: 0, right: 0, bottom: 24 },
        }}
      >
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
          <GuardedCreateHarness />
        </AppProviders>
      </SafeAreaProvider>
    );

    await waitFor(
      () => {
        expect(screen.getByTestId("create-trip-screen")).toBeTruthy();
      },
      { timeout: 10_000 }
    );
    fireEvent.changeText(screen.getByTestId("create-trip-title-input"), "Secret Alpha Draft");
    fireEvent.changeText(screen.getByTestId("create-trip-notes-input"), "Passport note");

    // 1. Temporary lock via real persisted auth-lock marker + retryLockedSessionStatus immediately hides protected content
    await persistAuthLockMarkerAtomically({
      fileSystem: fixture.fileSystem,
      nonceHex: "deadbeef01020304",
      marker: {
        state: "LOCKED_REAUTH_REQUIRED",
        account_id: ACCOUNT_ALPHA,
        session_epoch: 1,
        locked_at_utc: "2026-10-11T02:05:00Z",
      },
    });
    await act(async () => {
      await runtimeRef!.retryLockedSessionStatus();
    });
    await waitFor(() => {
      expect(screen.getByTestId("locked-reauth-screen")).toBeTruthy();
      expect(screen.queryByTestId("create-trip-screen")).toBeNull();
      expect(screen.queryByText("Secret Alpha Draft")).toBeNull();
    });

    // 2. Same account unlocks -> lawful RAM draft is restored verbatim!
    await act(async () => {
      fixture.connectivityMonitor.setOffline(false);
    });
    fixture.authClient.signInWithPassword.mockImplementation(async () =>
      makeFreshAuthTokens({
        user: { id: `sub-${ACCOUNT_ALPHA}`, email: "alpha@example.com" },
      })
    );
    fixture.apiClient.bootstrapAccount.mockImplementation(async () =>
      makeDefaultBootstrapResponse({
        account_id: ACCOUNT_ALPHA,
        display_name: "Linh Nguyen",
        session_epoch: 1,
      })
    );

    await act(async () => {
      await runtimeRef!.signInWithPassword({
        email: "alpha@example.com",
        password: "valid-password-123",
      });
    });

    await waitFor(
      () => {
        expect(screen.getByTestId("create-trip-screen")).toBeTruthy();
        expect(screen.getByTestId("create-trip-title-input").props.value).toBe(
          "Secret Alpha Draft"
        );
        expect(screen.getByTestId("create-trip-notes-input").props.value).toBe("Passport note");
        expect(runtimeRef!.lastSyncResult).not.toBeNull();
        expect(runtimeRef!.isSyncing).toBe(false);
      },
      { timeout: 10_000 }
    );

    // 3. Account switch to Account Beta MUST wipe Alpha's draft completely (zero cross-account leak!)
    await act(async () => {
      await runtimeRef!.logoutCurrentDevice();
    });
    await waitFor(
      () => {
        expect(screen.queryByTestId("create-trip-screen")).toBeNull();
        expect(runtimeRef!.lastSyncResult).toBeNull();
      },
      { timeout: 10_000 }
    );

    fixture.authClient.signInWithPassword.mockImplementation(async () =>
      makeFreshAuthTokens({
        user: { id: `sub-${ACCOUNT_BETA}`, email: "beta@example.com" },
      })
    );
    fixture.apiClient.bootstrapAccount.mockImplementation(async () =>
      makeDefaultBootstrapResponse({
        account_id: ACCOUNT_BETA,
        display_name: "Minh Tran",
        session_epoch: 1,
      })
    );

    await act(async () => {
      await runtimeRef!.signInWithPassword({
        email: "beta@example.com",
        password: "beta-password-123",
      });
    });

    await waitFor(
      () => {
        expect(screen.getByTestId("create-trip-screen")).toBeTruthy();
        expect(screen.getByTestId("create-trip-title-input").props.value).toBe("");
        expect(screen.getByTestId("create-trip-notes-input").props.value).toBe("");
        expect(runtimeRef!.lastSyncResult).not.toBeNull();
        expect(runtimeRef!.isSyncing).toBe(false);
      },
      { timeout: 10_000 }
    );
  });

  it("B51-F1 & B51-F2: renders boundary-local trip dates across positive/negative midnight offsets, differing zones, and partial/unset dates on Trips & Overview, and preserves approved Monochrome Journeys Overview section order & neutral cover at normal and 200% scale", async () => {
    const fixture = trackFixture();
    const TRIP_C_PARTIAL = "33333333-3333-4333-8333-333333333333";
    const TRIP_D_UNSET = "44444444-4444-4444-8444-444444444444";
    // Positive-offset midnight boundaries (2026-10-09T15:00:00Z Tokyo -> 2026-10-10; 2026-10-17T15:00:00Z Seoul -> 2026-10-18),
    // negative-offset / differing zones on Trip B (2026-10-10T02:30:00Z New York -> 2026-10-09; 2026-10-15T15:30:00Z Tokyo -> 2026-10-16),
    // plus start-only partial (Trip C -> Starts 2026-10-10) and unset dates (Trip D -> Dates not set).
    const scopeC = tripScopeId(TRIP_C_PARTIAL);
    const scopeD = tripScopeId(TRIP_D_UNSET);
    const snapshotWithPartialAndUnset = buildV3Snapshot({
      tripAStatus: "PLANNING",
      tripAStartUtc: "2026-10-09T15:00:00Z",
      tripAEndUtc: "2026-10-17T15:00:00Z",
      tripAStartTimezone: "Asia/Tokyo",
      tripAEndTimezone: "Asia/Seoul",
      tripBStartUtc: "2026-10-10T02:30:00Z",
      tripBEndUtc: "2026-10-15T15:30:00Z",
      tripBStartTimezone: "America/New_York",
      tripBEndTimezone: "Asia/Tokyo",
      extraTrips: [
        {
          ...makeTestTripDto({
            id: TRIP_C_PARTIAL,
            scope_id: scopeC,
            title: "Start-only Kyoto check",
            destination_summary: "Kyoto",
            status: "PLANNING",
            base_currency: "JPY",
            expected_travelers: 1,
            start_timezone: "Asia/Tokyo",
            end_timezone: null,
            start_at_utc: "2026-10-09T15:00:00Z",
            end_at_utc: null,
            version: 1,
          }),
          previous_status: null,
          alert_settings: { ...DEFAULT_TRIP_ALERT_SETTINGS },
        },
        {
          ...makeTestTripDto({
            id: TRIP_D_UNSET,
            scope_id: scopeD,
            title: "Open-dates Hanoi sketch",
            destination_summary: "Hanoi",
            status: "EXPLORING",
            base_currency: "VND",
            expected_travelers: 1,
            start_timezone: null,
            end_timezone: null,
            start_at_utc: null,
            end_at_utc: null,
            version: 1,
          }),
          previous_status: null,
          alert_settings: { ...DEFAULT_TRIP_ALERT_SETTINGS },
        },
      ],
    });
    await seedAuthenticatedUser(fixture, {
      snapshot: snapshotWithPartialAndUnset,
      anchorClockUtc: "2026-10-05T12:00:00Z",
    });

    const planningClockPort = new StaticClockPort({
      wallClockMs: Date.parse("2026-10-05T12:00:00Z"),
      monotonicMs: 1_000,
      clockEpochId: "boot:1",
      source: "ANDROID_BOOT_ELAPSED_REALTIME",
      bootCount: 1,
      hasNativeBootEpoch: true,
    });

    const view = render(
      <ExpoRoot
        context={buildProductionRouterContext(fixture, {
          initialOffline: true,
          clockPort: planningClockPort,
        })}
      />
    );

    // 1. Verify boundary-local date spans on TripsListScreen (never UTC-sliced!), including partial & unset dates
    await waitFor(
      () => {
        expect(screen.getByTestId("trips-list-screen")).toBeTruthy();
        expect(screen.getByTestId(`trip-card-dates-${TRIP_A}`).props.children).toBe(
          "2026-10-10 to 2026-10-18"
        );
        expect(screen.getByTestId(`trip-card-dates-${TRIP_B}`).props.children).toBe(
          "2026-10-09 to 2026-10-16"
        );
        expect(screen.getByTestId(`trip-card-dates-${TRIP_C_PARTIAL}`).props.children).toBe(
          "Starts 2026-10-10"
        );
        expect(screen.getByTestId(`trip-card-dates-${TRIP_D_UNSET}`).props.children).toBe(
          "Dates not set"
        );
      },
      { timeout: 10_000 }
    );

    // 2. Open Trip A Overview via real production route wrapper
    fireEvent.press(screen.getByTestId(`trip-card-${TRIP_A}`));
    await waitFor(
      () => {
        expect(screen.getByTestId("trip-overview-screen")).toBeTruthy();
        expect(screen.getByTestId("trip-overview-dates").props.children).toBe(
          "2026-10-10 to 2026-10-18"
        );
        expect(screen.getByTestId("trip-overview-subtitle").props.children).toBe(
          "Planning · 2026-10-10 to 2026-10-18"
        );
        expect(screen.getByTestId("trip-overview-needs-review-count").props.children).toBe("2 open");
        expect(screen.getByTestId("trip-overview-needs-review-notice")).toBeTruthy();
        expect(screen.getByTestId("trip-overview-clock-provenance")).toBeTruthy();
      },
      { timeout: 10_000 }
    );

    // 3. Collect exact pre-order testID sequence from production render tree and assert approved
    //    DUX-01 / DUX-03 / DUX-04 hierarchy: header -> cover -> facts -> route -> budget -> notices -> primary CTA -> secondary links -> sync line -> trip nav
    const collectPreOrderTestIds = (node: unknown, out: string[] = []): string[] => {
      if (!node || typeof node !== "object") {
        return out;
      }
      if (Array.isArray(node)) {
        for (const child of node) {
          collectPreOrderTestIds(child, out);
        }
        return out;
      }
      const rec = node as { props?: { testID?: string }; children?: unknown };
      if (typeof rec.props?.testID === "string") {
        out.push(rec.props.testID);
      }
      if (rec.children) {
        collectPreOrderTestIds(rec.children, out);
      }
      return out;
    };

    const assertApprovedOverviewOrder = (ids: readonly string[]): void => {
      const expectedSequence = [
        "trip-overview-header",
        "trip-overview-cover",
        "trip-overview-facts-section",
        "trip-overview-route-section",
        "trip-overview-budget-summary",
        "trip-overview-needs-review-notice",
        "trip-overview-primary-cta",
        "trip-overview-secondary-links",
        "trip-overview-sync-status-line",
        "trip-navigation-bar",
      ];
      let prevIdx = -1;
      for (const testId of expectedSequence) {
        const idx = ids.indexOf(testId);
        expect({ testId, idx }).toEqual({ testId, idx: expect.any(Number) });
        expect(idx).toBeGreaterThan(prevIdx);
        prevIdx = idx;
      }
    };

    // Normal scale (360dp @ 100%)
    const normalOrder = collectPreOrderTestIds(view.toJSON());
    assertApprovedOverviewOrder(normalOrder);

    const coverNode = screen.getByTestId("trip-overview-cover");
    expect(coverNode.props.accessibilityRole).toBe("image");
    const coverStyle = StyleSheet.flatten(coverNode.props.style) as ViewStyle;
    expect(coverStyle.minHeight).toBeGreaterThanOrEqual(100);
    expect(coverStyle.height).toBeUndefined();

    // Tapping compact budget strip opens read-only Money cleanly
    fireEvent.press(screen.getByTestId("trip-overview-budget-strip"));
    await waitFor(
      () => {
        expect(screen.getByTestId("trip-money-screen")).toBeTruthy();
        expect(screen.getByTestId("money-baseline-amount")).toBeTruthy();
      },
      { timeout: 10_000 }
    );

    // Return to Trips -> open Trip B -> verify negative-offset & differing boundary zones on Overview too
    act(() => {
      routerStore.goBack();
    });
    await waitFor(
      () => {
        expect(screen.getByTestId("trip-overview-screen")).toBeTruthy();
        expect(screen.getByTestId("trip-overview-clock-provenance")).toBeTruthy();
      },
      { timeout: 10_000 }
    );
    act(() => {
      routerStore.goBack();
    });
    await waitFor(
      () => {
        expect(screen.getByTestId("trips-list-screen")).toBeTruthy();
      },
      { timeout: 10_000 }
    );
    fireEvent.press(screen.getByTestId(`trip-card-${TRIP_B}`));
    await waitFor(
      () => {
        expect(screen.getByTestId("trip-overview-screen")).toBeTruthy();
        expect(screen.getByTestId("trip-overview-dates").props.children).toBe(
          "2026-10-09 to 2026-10-16"
        );
        expect(screen.getByTestId("trip-overview-needs-review-count").props.children).toBe("0 open");
        expect(screen.getByTestId("trip-overview-clock-provenance")).toBeTruthy();
      },
      { timeout: 10_000 }
    );

    // Verify partial start-only date (Trip C) and unset date (Trip D) on Overview + ordinary Details control
    act(() => {
      routerStore.goBack();
    });
    await waitFor(
      () => {
        expect(screen.getByTestId("trips-list-screen")).toBeTruthy();
      },
      { timeout: 10_000 }
    );
    fireEvent.press(screen.getByTestId(`trip-card-${TRIP_C_PARTIAL}`));
    await waitFor(
      () => {
        expect(screen.getByTestId("trip-overview-screen")).toBeTruthy();
        expect(screen.getByTestId("trip-overview-dates").props.children).toBe("Starts 2026-10-10");
        expect(screen.getByTestId("trip-overview-subtitle").props.children).toBe(
          "Planning · Starts 2026-10-10"
        );
        expect(screen.getByTestId("trip-overview-clock-provenance")).toBeTruthy();
      },
      { timeout: 10_000 }
    );

    act(() => {
      routerStore.goBack();
    });
    await waitFor(
      () => {
        expect(screen.getByTestId("trips-list-screen")).toBeTruthy();
      },
      { timeout: 10_000 }
    );
    fireEvent.press(screen.getByTestId(`trip-card-${TRIP_D_UNSET}`));
    await waitFor(
      () => {
        expect(screen.getByTestId("trip-overview-screen")).toBeTruthy();
        expect(screen.getByTestId("trip-overview-dates").props.children).toBe("Dates not set");
        expect(screen.getByTestId("trip-overview-subtitle").props.children).toBe(
          "Exploring · Dates not set"
        );
        expect(screen.getByTestId("trip-overview-clock-provenance")).toBeTruthy();
      },
      { timeout: 10_000 }
    );
    fireEvent.press(screen.getByTestId("trip-overview-row-details"));
    await waitFor(
      () => {
        expect(screen.getByTestId("trip-detail-screen")).toBeTruthy();
      },
      { timeout: 10_000 }
    );
    view.unmount();

    // 4. Verify approved Overview section order ALSO holds at 200% font scale (360dp @ 2.0)
    mockedDimensions = { width: 360, height: 800, scale: 3, fontScale: 2.0 };
    const largeView = render(
      <SafeAreaProvider
        initialMetrics={{
          frame: { x: 0, y: 0, width: 360, height: 800 },
          insets: { top: 41, left: 0, right: 0, bottom: 24 },
        }}
      >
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
          clockPort={planningClockPort}
          initialOffline
          queryClient={createTestQueryClient()}
          openAccountStorage={fixture.openAccountStorage}
          wipeAccountStorage={fixture.wipeAccountStorage}
        >
          <TripOverviewScreen
            tripId={TRIP_A}
            onOpenExplore={() => undefined}
            onOpenToday={() => undefined}
            onOpenDetails={() => undefined}
            onOpenMoney={() => undefined}
            onOpenSyncDetails={() => undefined}
          />
        </AppProviders>
      </SafeAreaProvider>
    );

    await waitFor(
      () => {
        expect(screen.getByTestId("trip-overview-screen")).toBeTruthy();
        expect(screen.getByTestId("trip-overview-subtitle").props.children).toBe(
          "Planning · 2026-10-10 to 2026-10-18"
        );
        expect(screen.getByTestId("trip-overview-needs-review-count").props.children).toBe("2 open");
        expect(screen.getByTestId("trip-overview-clock-provenance")).toBeTruthy();
      },
      { timeout: 10_000 }
    );
    assertApprovedOverviewOrder(collectPreOrderTestIds(largeView.toJSON()));
    assert200PercentLayoutInvariants(largeView, "TripOverviewScreen-200-F2", 360, 2.0);
    largeView.unmount();
  });

  it("B51-LAYOUT-01: verifies all 10 B5.1 migrated/new screens across 360dp and 407dp at 100%, 145%, and 200% font scales with long Unicode and BigInt money strings", async () => {
    const fixture = trackFixture();
    await seedAuthenticatedUser(fixture, {
      snapshot: buildV3Snapshot({
        tripAStatus: "ACTIVE",
        baselineStatusA: "SET",
        baselineMinorA: "186000",
        forecastMinorA: "9007199254740993",
      }),
      anchorClockUtc: "2026-10-11T02:00:00Z",
    });

    const cases: readonly { readonly width: number; readonly fontScale: number }[] = [
      { width: 360, fontScale: 1.0 },
      { width: 360, fontScale: 1.45 },
      { width: 360, fontScale: 2.0 },
      { width: 407, fontScale: 1.0 },
      { width: 407, fontScale: 1.45 },
      { width: 407, fontScale: 2.0 },
    ];

    const screenFactories: readonly {
      readonly name: string;
      readonly readyTestId: string;
      readonly renderNode: () => React.JSX.Element;
    }[] = [
      {
        name: "TripsListScreen",
        readyTestId: "trips-list-screen",
        renderNode: () => (
          <TripsListScreen
            onCreateTrip={() => undefined}
            onOpenTrip={() => undefined}
            onOpenSyncDetails={() => undefined}
            onSelectGlobalNav={() => undefined}
          />
        ),
      },
      {
        name: "CreateTripScreen",
        readyTestId: "create-trip-screen",
        renderNode: () => (
          <CreateTripScreen onCancel={() => undefined} onOpenSyncDetails={() => undefined} />
        ),
      },
      {
        name: "TripOverviewScreen",
        readyTestId: "trip-overview-clock-provenance",
        renderNode: () => (
          <TripOverviewScreen
            tripId={TRIP_A}
            onOpenDetails={() => undefined}
            onOpenExplore={() => undefined}
            onOpenToday={() => undefined}
            onOpenSyncDetails={() => undefined}
            onSelectTripNav={() => undefined}
          />
        ),
      },
      {
        name: "TripDetailScreen",
        readyTestId: "trip-detail-screen",
        renderNode: () => (
          <TripDetailScreen
            tripId={TRIP_A}
            onBack={() => undefined}
            onOpenSyncDetails={() => undefined}
          />
        ),
      },
      {
        name: "TripTodayScreen",
        readyTestId: "today-context-card",
        renderNode: () => (
          <TripTodayScreen
            tripId={TRIP_A}
            onOpenSyncDetails={() => undefined}
            onSelectTripNav={() => undefined}
          />
        ),
      },
      {
        name: "TripMoneyScreen",
        readyTestId: "money-baseline-card",
        renderNode: () => (
          <TripMoneyScreen
            tripId={TRIP_A}
            onOpenPlan={() => undefined}
            onOpenSyncDetails={() => undefined}
            onSelectTripNav={() => undefined}
          />
        ),
      },
      {
        name: "TripMoreScreen",
        readyTestId: "trip-more-screen",
        renderNode: () => (
          <TripMoreScreen
            tripId={TRIP_A}
            onOpenDetails={() => undefined}
            onOpenSyncDetails={() => undefined}
            onOpenToday={() => undefined}
            onOpenExplore={() => undefined}
            onOpenAccountSessions={() => undefined}
            onOpenDiagnostics={() => undefined}
            onSelectTripNav={() => undefined}
          />
        ),
      },
      {
        name: "GlobalSavedScreen",
        readyTestId: "global-saved-screen",
        renderNode: () => (
          <GlobalSavedScreen
            onOpenTripPlaces={() => undefined}
            onOpenSyncDetails={() => undefined}
            onSelectGlobalNav={() => undefined}
          />
        ),
      },
      {
        name: "ProfileScreen",
        readyTestId: "profile-screen",
        renderNode: () => (
          <ProfileScreen
            onOpenAccountSessions={() => undefined}
            onOpenSyncDetails={() => undefined}
            onOpenDiagnostics={() => undefined}
            onSelectGlobalNav={() => undefined}
          />
        ),
      },
      {
        name: "SyncDetailsScreen",
        readyTestId: "sync-details-empty-queue",
        renderNode: () => (
          <SyncDetailsScreen
            tripId={TRIP_A}
            onBack={() => undefined}
            onSelectTripNav={() => undefined}
          />
        ),
      },
    ];

    for (const entry of screenFactories) {
      for (const dims of cases) {
        mockedDimensions = { width: dims.width, height: 800, scale: 3, fontScale: dims.fontScale };
        const view = render(
          <SafeAreaProvider
            initialMetrics={{
              frame: { x: 0, y: 0, width: dims.width, height: 800 },
              insets: { top: 41, left: 0, right: 0, bottom: 24 },
            }}
          >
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
              {entry.renderNode()}
            </AppProviders>
          </SafeAreaProvider>
        );

        await waitFor(
          () => {
            expect(screen.getByTestId(entry.readyTestId)).toBeTruthy();
          },
          { timeout: 10_000 }
        );

        assert200PercentLayoutInvariants(view, entry.name, dims.width, dims.fontScale);
        view.unmount();
      }
    }
  }, 60_000);
});
