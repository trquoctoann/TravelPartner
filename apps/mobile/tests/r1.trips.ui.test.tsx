import React, { useState } from "react";
import { notifyManager, QueryClient } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react-native";

import { AppProviders } from "@/bootstrap/providers";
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
import { tripScopeId, ZERO_CURSOR } from "@/platform/sync/cursor";

import {
  createR1TestFixture,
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

  const createTrackedFixture = (
    options?: Parameters<typeof createR1TestFixture>[0]
  ): R1TestRuntimeFixture => {
    const f = createR1TestFixture(options);
    activeFixtures.push(f);
    return f;
  };

  afterEach(async () => {
    const toCleanup = activeFixtures;
    activeFixtures = [];
    for (const f of toCleanup) {
      await f.cleanup();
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
    });
  });
});
