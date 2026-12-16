import React, { useState } from "react";
import { notifyManager, QueryClient } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react-native";

import { AppProviders, useAppRuntime, type AppRuntimeContextValue } from "@/bootstrap/providers";
import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { CreateTripScreen } from "@/features/trips/screens/CreateTripScreen";
import { SyncConflictScreen } from "@/features/trips/screens/SyncConflictScreen";
import { TripDetailScreen } from "@/features/trips/screens/TripDetailScreen";
import { TripsListScreen } from "@/features/trips/screens/TripsListScreen";
import {
  ApiProblemError,
  type ExecuteSyncCommandRequestDto,
  type TripResponseDto,
} from "@/platform/api/errors";
import { tripScopeId, ZERO_CURSOR, ZERO_CURSOR_V3 } from "@/platform/sync/cursor";

import {
  type ActWarningGuard,
  createR1TestFixture,
  installActWarningGuard,
  makeFreshAuthTokens,
  makeTestJwt,
  makeTestTripDto,
  makeUpsertSyncChange,
  type R1TestRuntimeFixture,
  TEST_MOBILE_CONFIG,
} from "./helpers/r1TestHarness";

jest.mock("expo-router", () => ({
  useRouter: () => ({
    push: jest.fn(),
    replace: jest.fn(),
    back: jest.fn(),
  }),
}));

jest.mock("expo-linking", () => ({
  getInitialURL: jest.fn(async () => null),
  addEventListener: jest.fn(() => ({ remove: jest.fn() })),
}));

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

type MiniRoute =
  | { readonly screen: "list" }
  | { readonly screen: "create" }
  | { readonly screen: "detail"; readonly tripId: string }
  | { readonly screen: "conflict"; readonly operationId: string };

function MiniTripsApp(): React.JSX.Element {
  const [route, setRoute] = useState<MiniRoute>({ screen: "list" });

  return (
    <ProtectedRouteGate>
      {route.screen === "list" ? (
        <TripsListScreen
          onCreateTrip={() => setRoute({ screen: "create" })}
          onOpenTrip={(tripId) => setRoute({ screen: "detail", tripId })}
          onOpenConflict={(operationId) => setRoute({ screen: "conflict", operationId })}
        />
      ) : route.screen === "create" ? (
        <CreateTripScreen
          onCreated={() => setRoute({ screen: "list" })}
          onCancel={() => setRoute({ screen: "list" })}
        />
      ) : route.screen === "detail" ? (
        <TripDetailScreen
          tripId={route.tripId}
          onBack={() => setRoute({ screen: "list" })}
          onDeleted={() => setRoute({ screen: "list" })}
          onOpenConflict={(operationId) => setRoute({ screen: "conflict", operationId })}
        />
      ) : (
        <SyncConflictScreen
          operationId={route.operationId}
          onResolved={() => setRoute({ screen: "list" })}
          onBack={() => setRoute({ screen: "list" })}
        />
      )}
    </ProtectedRouteGate>
  );
}

function renderWithRuntime(
  fixture: R1TestRuntimeFixture,
  ui: React.ReactNode
): ReturnType<typeof render> {
  return render(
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
      queryClient={createTestQueryClient()}
      openAccountStorage={fixture.openAccountStorage}
      wipeAccountStorage={fixture.wipeAccountStorage}
    >
      {ui}
    </AppProviders>
  );
}

async function seedSignedInTokens(
  fixture: R1TestRuntimeFixture,
  accountId = "acct-r1-alpha",
  accessToken?: string
): Promise<void> {
  const fresh = makeFreshAuthTokens();
  await fixture.tokenStore.setAccessToken(accessToken ?? fresh.accessToken);
  await fixture.tokenStore.setRefreshToken(fresh.refreshToken);
  await fixture.tokenStore.setActiveAccountId(accountId);
}

describe("R1.0-B5 Local-First Solo Trips, Sync States, and Conflict Resolution UI", () => {
  let activeFixtures: R1TestRuntimeFixture[] = [];
  let actGuard: ActWarningGuard | null = null;

  const createTrackedFixture = (
    options?: Parameters<typeof createR1TestFixture>[0]
  ): R1TestRuntimeFixture => {
    const f = createR1TestFixture(options);
    activeFixtures.push(f);
    return f;
  };

  beforeEach(() => {
    actGuard = installActWarningGuard();
  });

  afterEach(async () => {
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

  it("creates a Unicode Solo Trip offline as Pending sync (never optimistic Synced) and converges to Synced on reconnect", async () => {
    const fixture = createTrackedFixture({ initialOffline: true });
    await seedSignedInTokens(fixture);

    fixture.apiClient.executeSyncCommand.mockImplementation(
      async (body: ExecuteSyncCommandRequestDto) => {
        const payload = body.payload ?? {};
        const serverTrip: TripResponseDto = makeTestTripDto({
          id: body.entity_id,
          title: payload.title ?? "Untitled",
          destination_summary: payload.destination_summary ?? "Unknown",
          start_timezone: payload.start_timezone ?? "Asia/Ho_Chi_Minh",
          base_currency: payload.base_currency ?? "VND",
          expected_travelers: payload.expected_travelers ?? 1,
          notes: payload.notes ?? "",
          version: 1,
          created_at: "2026-12-04T04:00:00Z",
          updated_at: "2026-12-04T04:00:00Z",
        });
        return {
          operation_id: body.operation_id,
          entity_id: body.entity_id,
          scope_id: tripScopeId(body.entity_id),
          version: 1,
          change_seq: 1,
          applied_at: "2026-12-04T04:00:00Z",
          replayed: false,
          deleted_at: null,
          server_trip: serverTrip,
        };
      }
    );

    renderWithRuntime(fixture, <MiniTripsApp />);

    await waitFor(() => {
      expect(screen.getByTestId("trips-list-screen")).toBeTruthy();
      expect(screen.getByTestId("trips-offline-banner")).toBeTruthy();
      expect(screen.getByText("No Solo Trips yet")).toBeTruthy();
    });

    // Open CreateTripScreen
    fireEvent.press(screen.getByTestId("trips-create-button"));
    await waitFor(() => {
      expect(screen.getByTestId("create-trip-screen")).toBeTruthy();
      expect(screen.getByTestId("create-trip-offline-banner")).toBeTruthy();
    });

    // Validation errors on invalid currency and empty title
    fireEvent.changeText(screen.getByTestId("create-trip-currency-input"), "ZZZ");
    fireEvent.changeText(screen.getByTestId("create-trip-travelers-input"), "0");
    fireEvent.press(screen.getByTestId("create-trip-submit-button"));
    expect(screen.getByText("Trip title is required.")).toBeTruthy();
    expect(screen.getByText("Destination is required.")).toBeTruthy();
    expect(
      screen.getByText(
        "Choose a supported 3-letter ISO-4217 currency code (e.g., USD, VND, JPY, EUR)."
      )
    ).toBeTruthy();
    expect(
      screen.getByText("Expected travelers must be an integer between 1 and 20.")
    ).toBeTruthy();

    // Enter valid Vietnamese Unicode + emoji Solo Trip
    fireEvent.changeText(screen.getByTestId("create-trip-title-input"), "Chuyến đi Đà Lạt 🏔️");
    fireEvent.changeText(
      screen.getByTestId("create-trip-destination-input"),
      "Đà Lạt, Việt Nam"
    );
    fireEvent.changeText(screen.getByTestId("create-trip-currency-input"), "VND");
    fireEvent.changeText(screen.getByTestId("create-trip-travelers-input"), "2");
    fireEvent.changeText(screen.getByTestId("create-trip-timezone-input"), "Asia/Ho_Chi_Minh");
    fireEvent.changeText(screen.getByTestId("create-trip-notes-input"), "Cà phê sáng & bánh mì");
    fireEvent.press(screen.getByTestId("create-trip-submit-button"));

    // Returned to TripsListScreen -> strictly displays "[...] Pending sync" (NEVER "[OK] Synced")
    await waitFor(() => {
      expect(screen.getByTestId("trips-list-screen")).toBeTruthy();
      expect(screen.getByText("Chuyến đi Đà Lạt 🏔️")).toBeTruthy();
      expect(screen.getByText("Đà Lạt, Việt Nam")).toBeTruthy();
      expect(screen.getByText("[...] Pending sync")).toBeTruthy();
    });
    expect(screen.queryByText("[OK] Synced")).toBeNull();
    expect(fixture.apiClient.executeSyncCommand).not.toHaveBeenCalled();

    // Reconnect -> SyncCoordinator pushes command and converges badge to "[OK] Synced"
    act(() => {
      fixture.connectivityMonitor.setOffline(false);
    });

    await waitFor(() => {
      expect(fixture.apiClient.executeSyncCommand).toHaveBeenCalledTimes(1);
      expect(screen.getByText("[OK] Synced")).toBeTruthy();
    });
    expect(screen.queryByTestId("trips-offline-banner")).toBeNull();
    expect(screen.getByText("Chuyến đi Đà Lạt 🏔️")).toBeTruthy();
  });

  it("edits and deletes PLANNING trips locally, enforces ACTIVE delete guard, and renders not-found state", async () => {
    const fixture = createTrackedFixture({ initialOffline: true });
    await seedSignedInTokens(fixture);

    await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
      const planningTrip = makeTestTripDto({
        id: "trip-planning-1",
        title: "Hanoi Weekend",
        destination_summary: "Hanoi, Vietnam",
        start_timezone: "Asia/Ho_Chi_Minh",
        base_currency: "VND",
        status: "PLANNING",
        notes: "Old note",
        version: 1,
        updated_at: "2026-12-04T03:00:00Z",
      });
      const activeTrip = makeTestTripDto({
        id: "trip-active-2",
        title: "Ongoing Kyoto Journey",
        destination_summary: "Kyoto, Japan",
        start_timezone: "Asia/Tokyo",
        base_currency: "JPY",
        status: "ACTIVE",
        notes: "Currently traveling",
        version: 2,
        updated_at: "2026-12-04T03:00:00Z",
      });
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "102:2",
        changes: [makeUpsertSyncChange(planningTrip, 1), makeUpsertSyncChange(activeTrip, 2)],
      });
    });

    const view = renderWithRuntime(fixture, <MiniTripsApp />);
    await waitFor(() => {
      expect(screen.getByTestId("trip-card-trip-planning-1")).toBeTruthy();
      expect(screen.getByTestId("trip-card-trip-active-2")).toBeTruthy();
    });

    // Open ACTIVE trip -> Delete button hidden, ACTIVE guard note displayed
    fireEvent.press(screen.getByTestId("trip-card-trip-active-2"));
    await waitFor(() => {
      expect(screen.getByTestId("trip-detail-screen")).toBeTruthy();
      expect(screen.getByTestId("trip-detail-active-delete-note")).toBeTruthy();
    });
    expect(screen.queryByTestId("trip-detail-delete-button")).toBeNull();

    // Go back, open PLANNING trip -> edit locally -> Pending sync -> then delete locally
    fireEvent.press(screen.getByTestId("trip-detail-back-button"));
    await waitFor(() => {
      expect(screen.getByTestId("trip-card-trip-planning-1")).toBeTruthy();
    });
    fireEvent.press(screen.getByTestId("trip-card-trip-planning-1"));
    await waitFor(() => {
      expect(screen.getByTestId("trip-detail-screen")).toBeTruthy();
    });

    fireEvent.changeText(screen.getByTestId("trip-detail-title-input"), "Hanoi Food Tour");
    fireEvent.press(screen.getByTestId("trip-detail-save-button"));

    await waitFor(() => {
      expect(screen.getByText("Hanoi Food Tour")).toBeTruthy();
      expect(screen.getByText("[...] Pending sync")).toBeTruthy();
    });

    fireEvent.press(screen.getByTestId("trip-detail-delete-button"));
    await waitFor(() => {
      expect(screen.getByTestId("trips-list-screen")).toBeTruthy();
      expect(screen.queryByTestId("trip-card-trip-planning-1")).toBeNull();
      expect(screen.getByTestId("trip-card-trip-active-2")).toBeTruthy();
    });
    view.unmount();

    // Direct TripDetailScreen with unknown tripId renders Not Found banner
    renderWithRuntime(fixture, <TripDetailScreen tripId="trip-missing-999" />);
    await waitFor(() => {
      expect(screen.getByTestId("trip-detail-not-found-screen")).toBeTruthy();
      expect(screen.getByText("Trip not found")).toBeTruthy();
    });
  });

  it("renders REAUTH_REQUIRED offline banner and UPGRADE_REQUIRED banner while preserving local Solo Trips", async () => {
    const fixture = createTrackedFixture({ initialOffline: true });
    // Expired JWT while offline
    await seedSignedInTokens(
      fixture,
      "acct-r1-alpha",
      makeTestJwt(Math.floor(Date.now() / 1000) - 3600)
    );

    await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
      await store.setAuthState("REAUTH_REQUIRED");
      await store.setProtocolState("UPGRADE_REQUIRED");
      await store.queueCreateTrip({
        operationId: "op-offline-draft-1",
        tripId: "trip-offline-draft-1",
        title: "Preserved Offline Draft",
        destinationSummary: "Sapa, Vietnam",
        notes: "Offline draft stays readable",
        baseCurrency: "VND",
        expectedTravelers: 2,
        clientCreatedAtIso: "2026-12-04T02:00:00Z",
      });
    });

    renderWithRuntime(fixture, <MiniTripsApp />);

    await waitFor(() => {
      expect(screen.getByTestId("trips-list-screen")).toBeTruthy();
      expect(screen.getByTestId("trips-reauth-offline-banner")).toBeTruthy();
      expect(screen.getByText("Sign in again when back online")).toBeTruthy();
      expect(screen.getByTestId("trips-upgrade-banner")).toBeTruthy();
      expect(screen.getByText("App update required")).toBeTruthy();
      expect(screen.getByText("Preserved Offline Draft")).toBeTruthy();
      expect(screen.getByText("[...] Pending sync")).toBeTruthy();
    });
  });

  it("surfaces 409 SYNC_VERSION_CONFLICT non-lossily and resolves both Keep server version and Keep my draft as new edit", async () => {
    const serverTripV2: TripResponseDto = makeTestTripDto({
      id: "trip-conflict-1",
      title: "Kyoto Server Title v2",
      destination_summary: "Kyoto, Japan",
      start_timezone: "Asia/Tokyo",
      base_currency: "JPY",
      status: "PLANNING",
      notes: "Server updated from laptop",
      version: 2,
      created_at: "2026-12-04T01:00:00Z",
      updated_at: "2026-12-04T05:00:00Z",
    });

    const seedConflictScenario = async (fixture: R1TestRuntimeFixture): Promise<void> => {
      await seedSignedInTokens(fixture);
      await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
        const initialTrip = makeTestTripDto({
          ...serverTripV2,
          title: "Kyoto Initial v1",
          notes: "Initial",
          version: 1,
          updated_at: "2026-12-04T01:00:00Z",
        });
        await store.applyPullBatch({
          entitlementEvents: [],
          nextControlCursor: ZERO_CURSOR,
          nextCursor: "101:1",
          changes: [makeUpsertSyncChange(initialTrip, 1)],
        });
        await store.queueUpdateTrip({
          operationId: "op-conflict-edit-1",
          tripId: "trip-conflict-1",
          patch: {
            title: "Kyoto Local Phone Edit — Đẹp",
            notes: "My local offline notes",
          },
          clientCreatedAtIso: "2026-12-04T04:30:00Z",
        });
      });

      fixture.apiClient.executeSyncCommand.mockRejectedValueOnce(
        new ApiProblemError({
          type: "https://travelpartner.app/problems/sync-conflict",
          title: "Version Conflict",
          status: 409,
          detail: "Trip was modified on another device.",
          instance: "urn:travel-partner:occurrence:req-409",
          code: "VERSION_CONFLICT",
          request_id: "req-409",
          server_version: 2,
          server_snapshot: { ...serverTripV2 },
        })
      );
    };

    // Branch A: Keep server version
    const fixtureServer = createTrackedFixture({ initialOffline: false });
    await seedConflictScenario(fixtureServer);

    const viewA = renderWithRuntime(fixtureServer, <MiniTripsApp />);
    await waitFor(() => {
      expect(screen.getByTestId("trips-conflict-summary-banner")).toBeTruthy();
      expect(screen.getByText("[!] Conflict")).toBeTruthy();
    });

    fireEvent.press(screen.getByLabelText("Review conflict"));
    await waitFor(() => {
      expect(screen.getByTestId("sync-conflict-screen")).toBeTruthy();
      expect(screen.getByText("Trip title: Kyoto Local Phone Edit — Đẹp")).toBeTruthy();
      expect(screen.getByText("Notes (optional): My local offline notes")).toBeTruthy();
      expect(screen.getByText("Trip title: Kyoto Server Title v2")).toBeTruthy();
      expect(screen.getByText("Server version: 2")).toBeTruthy();
    });

    fireEvent.press(screen.getByTestId("conflict-keep-server-button"));
    await waitFor(() => {
      expect(screen.getByTestId("trips-list-screen")).toBeTruthy();
      expect(screen.queryByTestId("trips-conflict-summary-banner")).toBeNull();
      expect(screen.getByText("Kyoto Server Title v2")).toBeTruthy();
      expect(screen.getByText("[OK] Synced")).toBeTruthy();
      expect(
        screen.getByTestId("trips-sync-now-button").props.accessibilityState?.disabled
      ).toBe(false);
    });
    viewA.unmount();

    // Branch B: Keep my draft as new edit -> rebases against v2 and syncs to v3
    const fixtureLocal = createTrackedFixture({ initialOffline: false });
    await seedConflictScenario(fixtureLocal);
    fixtureLocal.apiClient.executeSyncCommand.mockImplementationOnce(
      async (body: ExecuteSyncCommandRequestDto) => {
        expect(body.base_version).toBe(2);
        const updatedTrip: TripResponseDto = {
          ...serverTripV2,
          title: body.payload?.title ?? serverTripV2.title,
          notes: body.payload?.notes ?? serverTripV2.notes,
          version: 3,
        };
        return {
          operation_id: body.operation_id,
          entity_id: body.entity_id,
          scope_id: tripScopeId(body.entity_id),
          version: 3,
          change_seq: 3,
          applied_at: "2026-12-04T05:15:00Z",
          replayed: false,
          deleted_at: null,
          server_trip: updatedTrip,
        };
      }
    );

    renderWithRuntime(fixtureLocal, <MiniTripsApp />);
    await waitFor(() => {
      expect(screen.getByTestId("trips-conflict-summary-banner")).toBeTruthy();
    });

    fireEvent.press(screen.getByLabelText("Review conflict"));
    await waitFor(() => {
      expect(screen.getByTestId("sync-conflict-screen")).toBeTruthy();
    });

    fireEvent.press(screen.getByTestId("conflict-keep-local-button"));
    await waitFor(() => {
      expect(screen.getByTestId("trips-list-screen")).toBeTruthy();
      expect(screen.queryByTestId("trips-conflict-summary-banner")).toBeNull();
      expect(screen.getByText("Kyoto Local Phone Edit — Đẹp")).toBeTruthy();
      expect(screen.getByText("[OK] Synced")).toBeTruthy();
      expect(
        screen.getByTestId("trips-sync-now-button").props.accessibilityState?.disabled
      ).toBe(false);
    });
  });

  it("preserves unsaved dirty TripDetail edits when a background sync pulls a newer remote version and allows explicit reload or dirty-only save", async () => {
    const fixture = createTrackedFixture({ initialOffline: true });
    await seedSignedInTokens(fixture);

    const tripV1 = makeTestTripDto({
      id: "trip-dirty-1",
      title: "Kyoto Original v1",
      destination_summary: "Kyoto, Japan",
      notes: "Initial note",
      base_currency: "JPY",
      expected_travelers: 1,
      version: 1,
      updated_at: "2026-12-04T01:00:00Z",
    });
    const tripV2 = makeTestTripDto({
      ...tripV1,
      title: "Kyoto Remote Laptop v2",
      notes: "Laptop added Shinkansen note",
      version: 2,
      updated_at: "2026-12-04T02:00:00Z",
    });
    const tripV3 = makeTestTripDto({
      ...tripV2,
      title: "Kyoto Remote Tablet v3",
      notes: "Tablet added hotel note",
      version: 3,
      updated_at: "2026-12-04T03:00:00Z",
    });

    await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v3:101:1",
        changes: [makeUpsertSyncChange(tripV1, 1)],
      });
    });

    fixture.apiClient.pullSyncChanges
      .mockResolvedValueOnce({
        protocol_version: 3,
        changes: [makeUpsertSyncChange(tripV2, 2, "op-remote-v2")],
        next_cursor: "v3:102:2",
        entitlement_events: [],
        next_control_cursor: ZERO_CURSOR,
        has_more: false,
        server_time: "2026-12-04T02:00:00Z",
      })
      .mockResolvedValueOnce({
        protocol_version: 3,
        changes: [],
        next_cursor: "v3:102:2",
        entitlement_events: [],
        next_control_cursor: ZERO_CURSOR,
        has_more: false,
        server_time: "2026-12-04T02:00:01Z",
      })
      .mockResolvedValueOnce({
        protocol_version: 3,
        changes: [makeUpsertSyncChange(tripV3, 3, "op-remote-v3")],
        next_cursor: "v3:103:3",
        entitlement_events: [],
        next_control_cursor: ZERO_CURSOR,
        has_more: false,
        server_time: "2026-12-04T03:00:00Z",
      })
      .mockResolvedValue({
        protocol_version: 3,
        changes: [],
        next_cursor: "v3:103:3",
        entitlement_events: [],
        next_control_cursor: ZERO_CURSOR,
        has_more: false,
        server_time: "2026-12-04T03:00:01Z",
      });

    const submittedPayloads: ExecuteSyncCommandRequestDto[] = [];
    fixture.apiClient.executeSyncCommand.mockImplementation(
      async (body: ExecuteSyncCommandRequestDto) => {
        submittedPayloads.push(body);
        const mergedTrip = makeTestTripDto({
          ...tripV3,
          title: body.payload?.title ?? tripV3.title,
          notes: body.payload?.notes ?? tripV3.notes,
          version: 4,
          updated_at: "2026-12-04T04:00:00Z",
        });
        return {
          operation_id: body.operation_id,
          entity_id: body.entity_id,
          scope_id: tripScopeId(body.entity_id),
          version: 4,
          change_seq: 4,
          applied_at: "2026-12-04T04:00:00Z",
          replayed: false,
          deleted_at: null,
          server_trip: mergedTrip,
        };
      }
    );

    let currentRuntime: AppRuntimeContextValue | null = null;
    function ObservedTrips(): React.JSX.Element {
      currentRuntime = useAppRuntime();
      return <MiniTripsApp />;
    }
    renderWithRuntime(fixture, <ObservedTrips />);
    await waitFor(() => {
      expect(screen.getByTestId("trip-card-trip-dirty-1")).toBeTruthy();
    });

    fireEvent.press(screen.getByTestId("trip-card-trip-dirty-1"));
    await waitFor(() => {
      expect(screen.getByTestId("trip-detail-screen")).toBeTruthy();
      expect(screen.getByTestId("trip-detail-title-input").props.value).toBe("Kyoto Original v1");
    });

    // User begins typing an unsaved title while offline (leaving notes untouched)
    fireEvent.changeText(
      screen.getByTestId("trip-detail-title-input"),
      "Kyoto Unsaved Typing — Đang nhập"
    );

    // Background sync triggers on connectivity restoration and pulls remote v2
    act(() => {
      fixture.connectivityMonitor.setOffline(false);
    });

    await waitFor(() => {
      expect(screen.getByTestId("trip-detail-remote-update-banner")).toBeTruthy();
    });

    // Dirty title MUST be preserved verbatim; untouched notes updated cleanly to v2
    expect(screen.getByTestId("trip-detail-title-input").props.value).toBe(
      "Kyoto Unsaved Typing — Đang nhập"
    );
    expect(screen.getByTestId("trip-detail-notes-input").props.value).toBe(
      "Laptop added Shinkansen note"
    );

    // Explicit "Load latest version" adopts remote v2 and clears the banner
    fireEvent.press(screen.getByLabelText("Load latest version"));
    await waitFor(() => {
      expect(screen.queryByTestId("trip-detail-remote-update-banner")).toBeNull();
      expect(screen.getByTestId("trip-detail-title-input").props.value).toBe(
        "Kyoto Remote Laptop v2"
      );
    });

    // Second check: type a new dirty title, receive remote v3, then Save -> sends ONLY dirty title
    act(() => {
      fixture.connectivityMonitor.setOffline(true);
    });
    fireEvent.changeText(screen.getByTestId("trip-detail-title-input"), "Kyoto Keep My Draft");
    act(() => {
      fixture.connectivityMonitor.setOffline(false);
    });

    await waitFor(() => {
      expect(screen.getByTestId("trip-detail-remote-update-banner")).toBeTruthy();
    });
    expect(screen.getByTestId("trip-detail-title-input").props.value).toBe("Kyoto Keep My Draft");
    expect(screen.getByTestId("trip-detail-notes-input").props.value).toBe(
      "Tablet added hotel note"
    );

    fireEvent.press(screen.getByTestId("trip-detail-save-button"));
    await waitFor(() => {
      expect(submittedPayloads.length).toBe(1);
      expect(screen.queryByTestId("trip-detail-remote-update-banner")).toBeNull();
      expect(screen.getByText("[OK] Synced")).toBeTruthy();
      // The entity ACK precedes the coordinator's final pull/idle transition.
      expect(currentRuntime!.isSyncing).toBe(false);
      expect(currentRuntime!.lastSyncResult).not.toBeNull();
    });
    expect(submittedPayloads[0]?.payload).toEqual({ title: "Kyoto Keep My Draft" });
    expect(screen.getByTestId("trip-detail-notes-input").props.value).toBe(
      "Tablet added hotel note"
    );
  });

  it("automatically schedules and executes a backoff retry after transient 503 while online and foreground with unchanged connectivity", async () => {
    const fixture = createTrackedFixture({ initialOffline: false });
    await seedSignedInTokens(fixture);

    await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
      await store.queueCreateTrip({
        operationId: "op-retry-503-1",
        tripId: "trip-retry-503-1",
        title: "Auto Retry Trip",
        destinationSummary: "Da Nang, Vietnam",
        notes: "Should converge after 503",
        baseCurrency: "VND",
        expectedTravelers: 1,
        clientCreatedAtIso: "2026-12-04T02:00:00Z",
      });
    });

    fixture.apiClient.pullSyncChanges
      .mockRejectedValueOnce(
        new ApiProblemError({
          type: "https://travelpartner.app/problems/service-unavailable",
          title: "Service Unavailable",
          status: 503,
          detail: "Temporary backend outage.",
          instance: "urn:travel-partner:occurrence:req-503-1",
          code: "DATABASE_UNAVAILABLE",
          request_id: "req-503-1",
        })
      )
      .mockResolvedValue({
        protocol_version: 3,
        changes: [],
        next_cursor: ZERO_CURSOR_V3,
        entitlement_events: [],
        next_control_cursor: ZERO_CURSOR,
        has_more: false,
        server_time: "2026-12-04T06:00:00Z",
      });

    fixture.apiClient.executeSyncCommand.mockImplementation(
      async (body: ExecuteSyncCommandRequestDto) => {
        const serverTrip = makeTestTripDto({
          id: body.entity_id,
          title: body.payload?.title ?? "Auto Retry Trip",
          destination_summary: body.payload?.destination_summary ?? "Da Nang, Vietnam",
          notes: body.payload?.notes ?? "",
          base_currency: body.payload?.base_currency ?? "VND",
          version: 1,
        });
        return {
          operation_id: body.operation_id,
          entity_id: body.entity_id,
          scope_id: tripScopeId(body.entity_id),
          version: 1,
          change_seq: 1,
          applied_at: "2026-12-04T06:00:00Z",
          replayed: false,
          deleted_at: null,
          server_trip: serverTrip,
        };
      }
    );

    renderWithRuntime(fixture, <MiniTripsApp />);

    // First attempt hits 503 -> trip remains Pending sync while still online & foreground
    await waitFor(() => {
      expect(fixture.apiClient.pullSyncChanges).toHaveBeenCalledTimes(1);
      expect(screen.getByText("Auto Retry Trip")).toBeTruthy();
      expect(screen.getByText("[...] Pending sync")).toBeTruthy();
    });

    // Without changing connectivity or tapping Sync now, scheduled backoff retry fires (~1.6–2.4s)
    await waitFor(
      () => {
        expect(fixture.apiClient.executeSyncCommand).toHaveBeenCalledTimes(1);
        expect(screen.getByText("[OK] Synced")).toBeTruthy();
      },
      { timeout: 6000 }
    );
  });

  it("cancels scheduled backoff retries immediately when transitioning offline so no retry fires offline", async () => {
    const fixture = createTrackedFixture({ initialOffline: false });
    await seedSignedInTokens(fixture);

    fixture.apiClient.pullSyncChanges.mockRejectedValue(
      new ApiProblemError({
        type: "https://travelpartner.app/problems/service-unavailable",
        title: "Service Unavailable",
        status: 503,
        detail: "Temporary backend outage.",
        instance: "urn:travel-partner:occurrence:req-503-cancel",
        code: "DATABASE_UNAVAILABLE",
        request_id: "req-503-cancel",
      })
    );

    const view = renderWithRuntime(fixture, <MiniTripsApp />);

    await waitFor(() => {
      expect(fixture.apiClient.pullSyncChanges).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId("trips-list-screen")).toBeTruthy();
    });

    // Transition offline -> cancels scheduled retry timer immediately
    act(() => {
      fixture.connectivityMonitor.setOffline(true);
    });
    await waitFor(() => {
      expect(screen.getByTestId("trips-offline-banner")).toBeTruthy();
    });

    // Wait past the 2.4s maximum initial backoff window and verify no retry fired
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 2600));
    });
    expect(fixture.apiClient.pullSyncChanges).toHaveBeenCalledTimes(1);
    view.unmount();
  });

  it("cancels scheduled backoff retries when unmounted or locked so prior-account timers never fire", async () => {
    const fixture = createTrackedFixture({ initialOffline: false });
    await seedSignedInTokens(fixture);

    fixture.apiClient.pullSyncChanges.mockRejectedValue(
      new ApiProblemError({
        type: "https://travelpartner.app/problems/service-unavailable",
        title: "Service Unavailable",
        status: 503,
        detail: "Temporary backend outage.",
        instance: "urn:travel-partner:occurrence:req-503-unmount",
        code: "DATABASE_UNAVAILABLE",
        request_id: "req-503-unmount",
      })
    );

    const view = renderWithRuntime(fixture, <MiniTripsApp />);
    await waitFor(() => {
      expect(fixture.apiClient.pullSyncChanges).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId("trips-list-screen")).toBeTruthy();
    });

    // Unmount immediately cancels scheduled backoff timer
    view.unmount();
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 2600));
    });
    expect(fixture.apiClient.pullSyncChanges).toHaveBeenCalledTimes(1);
  });

  it("preserves edits entered in TripDetailScreen while Save is pending and submits them on the subsequent Save", async () => {
    const fixture = createTrackedFixture({ initialOffline: true });
    await seedSignedInTokens(fixture);

    const tripV1 = makeTestTripDto({
      id: "trip-save-race-1",
      title: "Hanoi Initial",
      destination_summary: "Hanoi, Vietnam",
      notes: "Original note",
      base_currency: "VND",
      expected_travelers: 1,
      version: 1,
      updated_at: "2026-12-04T01:00:00Z",
    });

    await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "101:1",
        changes: [makeUpsertSyncChange(tripV1, 1)],
      });
    });

    // Gate the first queueUpdateTrip call so Save stays asynchronously pending while user types notes
    const submittedPatches: Record<string, unknown>[] = [];
    let releaseFirstSave: (() => void) | null = null;
    let firstSaveStarted = false;

    const gatedOpenAccountStorage: typeof fixture.openAccountStorage = async (accountId) => {
      const opened = await fixture.openAccountStorage(accountId);
      const originalQueueUpdate = opened.store.queueUpdateTrip.bind(opened.store);
      opened.store.queueUpdateTrip = async (params) => {
        submittedPatches.push({ ...params.patch });
        if (!firstSaveStarted) {
          firstSaveStarted = true;
          await new Promise<void>((resolve) => {
            releaseFirstSave = resolve;
          });
        }
        return originalQueueUpdate(params);
      };
      return opened;
    };

    const view = render(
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
        queryClient={createTestQueryClient()}
        openAccountStorage={gatedOpenAccountStorage}
        wipeAccountStorage={fixture.wipeAccountStorage}
      >
        <MiniTripsApp />
      </AppProviders>
    );

    await waitFor(() => {
      expect(screen.getByTestId("trip-card-trip-save-race-1")).toBeTruthy();
    });
    fireEvent.press(screen.getByTestId("trip-card-trip-save-race-1"));
    await waitFor(() => {
      expect(screen.getByTestId("trip-detail-screen")).toBeTruthy();
      expect(screen.getByTestId("trip-detail-title-input").props.value).toBe("Hanoi Initial");
    });

    // Edit title and start asynchronous Save
    fireEvent.changeText(screen.getByTestId("trip-detail-title-input"), "Hanoi Updated Title");
    fireEvent.press(screen.getByTestId("trip-detail-save-button"));

    await waitFor(() => {
      expect(firstSaveStarted).toBe(true);
      expect(screen.getByTestId("trip-detail-save-button").props.accessibilityState?.busy).toBe(
        true
      );
    });

    // Type new notes WHILE the first Save is still pending
    fireEvent.changeText(
      screen.getByTestId("trip-detail-notes-input"),
      "Notes typed during pending Save — must survive!"
    );

    // Complete the first Save
    act(() => {
      releaseFirstSave?.();
    });

    await waitFor(() => {
      expect(screen.getByTestId("trip-detail-save-button").props.accessibilityState?.busy).toBe(
        false
      );
    });

    // First Save submitted ONLY title; notes typed while saving MUST still be preserved verbatim
    expect(submittedPatches).toEqual([{ title: "Hanoi Updated Title" }]);
    expect(screen.getByTestId("trip-detail-title-input").props.value).toBe("Hanoi Updated Title");
    expect(screen.getByTestId("trip-detail-notes-input").props.value).toBe(
      "Notes typed during pending Save — must survive!"
    );

    // Subsequent Save submits ONLY the still-dirty notes edit!
    fireEvent.press(screen.getByTestId("trip-detail-save-button"));
    await waitFor(() => {
      expect(submittedPatches.length).toBe(2);
      expect(screen.getByTestId("trip-detail-save-button").props.accessibilityState?.busy).toBe(
        false
      );
    });
    expect(submittedPatches[1]).toEqual({
      notes: "Notes typed during pending Save — must survive!",
    });
    expect(screen.getByTestId("trip-detail-notes-input").props.value).toBe(
      "Notes typed during pending Save — must survive!"
    );
    view.unmount();
  });

  it("invalidates pending Save completion when Reload latest is pressed mid-save so newer typing is never overwritten", async () => {
    const fixture = createTrackedFixture({ initialOffline: true });
    await seedSignedInTokens(fixture);

    const tripV1 = makeTestTripDto({
      id: "trip-reload-save-race-1",
      title: "Hanoi Initial",
      destination_summary: "Hanoi, Vietnam",
      notes: "Initial note",
      base_currency: "VND",
      expected_travelers: 1,
      version: 1,
      updated_at: "2026-12-04T01:00:00Z",
    });
    const tripV2 = makeTestTripDto({
      ...tripV1,
      title: "Hanoi Remote v2",
      notes: "Remote v2 note",
      version: 2,
      updated_at: "2026-12-04T02:00:00Z",
    });

    await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v3:101:1",
        changes: [makeUpsertSyncChange(tripV1, 1)],
      });
    });

    fixture.apiClient.pullSyncChanges
      .mockResolvedValueOnce({
        protocol_version: 3,
        changes: [makeUpsertSyncChange(tripV2, 2, "op-remote-reload-v2")],
        next_cursor: "v3:102:2",
        entitlement_events: [],
        next_control_cursor: ZERO_CURSOR,
        has_more: false,
        server_time: "2026-12-04T02:00:00Z",
      })
      .mockResolvedValue({
        protocol_version: 3,
        changes: [],
        next_cursor: "v3:102:2",
        entitlement_events: [],
        next_control_cursor: ZERO_CURSOR,
        has_more: false,
        server_time: "2026-12-04T02:00:01Z",
      });

    const submittedPatches: Record<string, unknown>[] = [];
    let releaseFirstSave: (() => void) | null = null;
    let firstSaveStarted = false;

    const gatedOpenAccountStorage: typeof fixture.openAccountStorage = async (accountId) => {
      const opened = await fixture.openAccountStorage(accountId);
      const originalQueueUpdate = opened.store.queueUpdateTrip.bind(opened.store);
      opened.store.queueUpdateTrip = async (params) => {
        submittedPatches.push({ ...params.patch });
        if (!firstSaveStarted) {
          firstSaveStarted = true;
          await new Promise<void>((resolve) => {
            releaseFirstSave = resolve;
          });
        }
        return originalQueueUpdate(params);
      };
      return opened;
    };

    const view = render(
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
        queryClient={createTestQueryClient()}
        openAccountStorage={gatedOpenAccountStorage}
        wipeAccountStorage={fixture.wipeAccountStorage}
      >
        <MiniTripsApp />
      </AppProviders>
    );

    await waitFor(() => {
      expect(screen.getByTestId("trip-card-trip-reload-save-race-1")).toBeTruthy();
    });
    fireEvent.press(screen.getByTestId("trip-card-trip-reload-save-race-1"));
    await waitFor(() => {
      expect(screen.getByTestId("trip-detail-screen")).toBeTruthy();
      expect(screen.getByTestId("trip-detail-title-input").props.value).toBe("Hanoi Initial");
    });

    // 1. Edit title while offline, then reconnect so remote v2 arrives and displays "Load latest version"
    fireEvent.changeText(screen.getByTestId("trip-detail-title-input"), "Hanoi Updated Title");
    act(() => {
      fixture.connectivityMonitor.setOffline(false);
    });
    await waitFor(() => {
      expect(screen.getByTestId("trip-detail-remote-update-banner")).toBeTruthy();
    });
    // Stay offline for the save so local queue completes cleanly without racing remote push
    act(() => {
      fixture.connectivityMonitor.setOffline(true);
    });

    // 2. Start Save (gated asynchronously)
    fireEvent.press(screen.getByTestId("trip-detail-save-button"));
    await waitFor(() => {
      expect(firstSaveStarted).toBe(true);
      expect(screen.getByTestId("trip-detail-save-button").props.accessibilityState?.busy).toBe(
        true
      );
    });

    // 3. Press "Load latest version" while Save is pending, then type a newer title (single edit)
    fireEvent.press(screen.getByLabelText("Load latest version"));
    await waitFor(() => {
      expect(screen.queryByTestId("trip-detail-remote-update-banner")).toBeNull();
      expect(screen.getByTestId("trip-detail-title-input").props.value).toBe("Hanoi Remote v2");
    });

    fireEvent.changeText(
      screen.getByTestId("trip-detail-title-input"),
      "New title typed after Reload"
    );
    expect(screen.getByTestId("trip-detail-title-input").props.value).toBe(
      "New title typed after Reload"
    );

    // 4. Complete the pending Save -> newer title MUST NOT be overwritten and MUST stay dirty!
    act(() => {
      releaseFirstSave?.();
    });
    await waitFor(() => {
      expect(screen.getByTestId("trip-detail-save-button").props.accessibilityState?.busy).toBe(
        false
      );
    });

    expect(screen.getByTestId("trip-detail-title-input").props.value).toBe(
      "New title typed after Reload"
    );

    // 5. Subsequent Save submits ONLY the newer title typed after Reload!
    fireEvent.press(screen.getByTestId("trip-detail-save-button"));
    await waitFor(() => {
      expect(submittedPatches.length).toBe(2);
      expect(screen.getByTestId("trip-detail-save-button").props.accessibilityState?.busy).toBe(
        false
      );
    });
    expect(submittedPatches).toEqual([
      { title: "Hanoi Updated Title" },
      { title: "New title typed after Reload" },
    ]);
    expect(screen.getByTestId("trip-detail-title-input").props.value).toBe(
      "New title typed after Reload"
    );
    view.unmount();
  });
});
