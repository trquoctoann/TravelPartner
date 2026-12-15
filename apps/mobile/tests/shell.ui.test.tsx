import React from "react";
import { notifyManager, QueryClient } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react-native";
import { I18nextProvider } from "react-i18next";
import { PaperProvider } from "react-native-paper";

import HomeRoute from "../app/shell";
import { AppProviders } from "@/bootstrap/providers";
import { PRINCIPAL_QUERY_KEY } from "@/features/shell/authState";
import { DiagnosticsScreen } from "@/features/shell/screens/DiagnosticsScreen";
import {
  FoundationShellView,
  type FoundationShellViewProps,
} from "@/features/shell/screens/FoundationShellScreen";
import { mobileI18n } from "@/i18n";
import type {
  BackendStatusSnapshot,
  TravelPartnerApiClient,
  VerifiedPrincipal,
} from "@/platform/api/client";
import { ApiProblemError } from "@/platform/api/errors";
import { LocalShellDatabase, type SqliteAdapter } from "@/platform/database/sqlite";
import {
  ControllableConnectivityMonitor,
  type ConnectivityMonitor,
  type OfflineListener,
} from "@/platform/network/connectivity";
import { InMemoryTokenStore, type TokenStore } from "@/platform/security/tokenStore";
import { SyncStatusBadge } from "@/shared/ui/SyncStatusBadge";
import { travelPartnerTheme } from "@/shared/ui/theme";

jest.mock("expo-router", () => ({
  useRouter: () => ({
    push: jest.fn(),
    back: jest.fn(),
  }),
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

function makeFakeLocalDb(): LocalShellDatabase {
  const adapter: SqliteAdapter = {
    execAsync: async () => undefined,
    getFirstAsync: async <T,>() => ({ user_version: 1 }) as T,
    runAsync: async () => ({ changes: 1 }),
    closeAsync: async () => undefined,
  };
  return new LocalShellDatabase(async () => adapter);
}

class DeferredClearTokenStore implements TokenStore {
  private token: string | null;
  clearStarted = false;
  clearCompleted = false;
  private resolveClear: (() => void) | null = null;

  constructor(initialToken: string) {
    this.token = initialToken;
  }

  async getAccessToken(): Promise<string | null> {
    return this.token;
  }

  async setAccessToken(token: string): Promise<void> {
    this.token = token;
  }

  async clearAccessToken(): Promise<void> {
    this.clearStarted = true;
    await new Promise<void>((resolve) => {
      this.resolveClear = () => {
        this.token = null;
        this.clearCompleted = true;
        resolve();
      };
    });
  }

  finishClear(): void {
    this.resolveClear?.();
  }
}

class DelayedInitialConnectivityMonitor implements ConnectivityMonitor {
  private readonly listeners = new Set<OfflineListener>();
  private resolveInitial: ((offline: boolean) => void) | null = null;

  isCurrentlyOffline(): Promise<boolean> {
    return new Promise<boolean>((resolve) => {
      this.resolveInitial = resolve;
    });
  }

  subscribe(listener: OfflineListener): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  emitLiveEvent(offline: boolean): void {
    for (const listener of this.listeners) {
      listener(offline);
    }
  }

  finishInitialSnapshot(offline: boolean): void {
    this.resolveInitial?.(offline);
  }
}

function renderWithShellProviders(ui: React.ReactElement): ReturnType<typeof render> {
  return render(
    <I18nextProvider i18n={mobileI18n}>
      <PaperProvider theme={travelPartnerTheme}>{ui}</PaperProvider>
    </I18nextProvider>
  );
}

function makeBaseProps(overrides: Partial<FoundationShellViewProps> = {}): FoundationShellViewProps {
  return {
    loading: false,
    isOffline: false,
    syncStatus: "unavailable",
    backendStatus: {
      live: true,
      dataReady: true,
      livenessRequestId: "req-live-ok",
      readinessRequestId: "req-ready-ok",
    },
    authState: { kind: "signed_out" },
    error: null,
    onRetry: jest.fn(),
    onOpenDiagnostics: jest.fn(),
    ...overrides,
  };
}

describe("FoundationShellView English shell states", () => {
  it("renders loading and empty foundation states cleanly in English", () => {
    const view = renderWithShellProviders(<FoundationShellView {...makeBaseProps({ loading: true })} />);
    expect(screen.getByTestId("shell-loading-card")).toBeTruthy();
    expect(
      screen.getByText("Checking backend liveness, readiness, and local database...")
    ).toBeTruthy();
    expect(screen.getByText("No trips on this device yet")).toBeTruthy();
    view.unmount();
  });

  it("renders offline mode and preserves pending local drafts when session expires offline", () => {
    renderWithShellProviders(
      <FoundationShellView
        {...makeBaseProps({
          isOffline: true,
          syncStatus: "pending",
          backendStatus: null,
          authState: { kind: "expired_offline", pendingDraftCount: 2 },
        })}
      />
    );

    expect(screen.getByTestId("shell-offline-banner")).toBeTruthy();
    expect(screen.getByText("Offline mode")).toBeTruthy();
    expect(screen.getByText("[...] Pending sync")).toBeTruthy();
    expect(screen.getByText("Session expired while offline")).toBeTruthy();
    expect(screen.getByText("Pending local drafts preserved: 2")).toBeTruthy();
  });

  it("distinguishes liveness 200 from unwired readiness 503 and never claims data ready", () => {
    const readinessProblem = new ApiProblemError({
      type: "urn:travel-partner:problem:readiness-unwired",
      title: "Readiness Unwired",
      status: 503,
      detail: "Database readiness checks are disabled.",
      instance: "urn:travel-partner:occurrence:req-503",
      code: "READINESS_UNWIRED",
      request_id: "req-503",
    });

    renderWithShellProviders(
      <FoundationShellView
        {...makeBaseProps({
          syncStatus: "unavailable",
          backendStatus: {
            live: true,
            dataReady: false,
            livenessRequestId: "req-live",
            readinessRequestId: "req-503",
            readinessProblem,
          },
        })}
      />
    );

    expect(screen.getByText("API process alive (/health/live)")).toBeTruthy();
    expect(
      screen.getByText("Backend data not ready — liveness passed, but readiness returned 503.")
    ).toBeTruthy();
    expect(screen.queryByTestId("shell-readiness-ready")).toBeNull();
    expect(screen.getByText("Error code: READINESS_UNWIRED")).toBeTruthy();
  });

  it("renders fail-closed auth 503, exposes metadata in banner a11y summary, and keeps Retry independent", () => {
    const onRetry = jest.fn();
    const authProblem = new ApiProblemError({
      type: "urn:travel-partner:problem:auth-not-configured",
      title: "Authentication Not Configured",
      status: 503,
      detail: "Authentication is disabled.",
      instance: "urn:travel-partner:occurrence:req-auth",
      code: "AUTH_NOT_CONFIGURED",
      request_id: "req-auth",
    });
    const validationProblem = new ApiProblemError({
      type: "urn:travel-partner:problem:validation-error",
      title: "Validation Error",
      status: 422,
      detail: "Request validation failed.",
      instance: "urn:travel-partner:occurrence:req-422",
      code: "VALIDATION_ERROR",
      request_id: "req-422",
      errors: [{ field: "amount_minor", code: "string_type", message: "Input should be a string." }],
    });

    renderWithShellProviders(
      <FoundationShellView
        {...makeBaseProps({
          authState: { kind: "unavailable", problem: authProblem },
          error: validationProblem,
          onRetry,
        })}
      />
    );

    expect(screen.getByText("Authentication not configured")).toBeTruthy();
    expect(screen.getByText("Error code: AUTH_NOT_CONFIGURED")).toBeTruthy();
    expect(screen.getByText("Request could not be completed")).toBeTruthy();

    // Outer error banner must not trap the sibling Retry button inside an accessible group.
    const outerBanner = screen.getByTestId("shell-error-banner");
    expect(outerBanner.props.accessible).toBeFalsy();

    // Non-interactive summary group must include diagnostic metadata in its accessibilityLabel.
    const summaryGroup = screen.getByTestId("shell-error-banner-summary");
    expect(summaryGroup.props.accessible).toBe(true);
    expect(String(summaryGroup.props.accessibilityLabel)).toContain("Error code: VALIDATION_ERROR");
    expect(String(summaryGroup.props.accessibilityLabel)).toContain("Request ID: req-422");
    expect(String(summaryGroup.props.accessibilityLabel)).toContain("amount_minor");

    const retryButton = screen.getByLabelText("Retry");
    expect(retryButton).toBeTruthy();
    fireEvent.press(retryButton);
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("renders authenticated principal and preserves Unicode user/place content verbatim", () => {
    renderWithShellProviders(
      <FoundationShellView
        {...makeBaseProps({
          authState: {
            kind: "authenticated",
            principal: {
              issuer: "https://auth.travelpartner.example",
              subject: "acct-789",
              scopes: ["trips:read"],
            },
            displayLabel: "Nguyễn Minh — Đà Nẵng / 京都",
          },
        })}
      />
    );

    expect(screen.getByText("Verified identity")).toBeTruthy();
    expect(screen.getByText("Nguyễn Minh — Đà Nẵng / 京都")).toBeTruthy();
    expect(screen.getByText("Issuer: https://auth.travelpartner.example")).toBeTruthy();
    expect(screen.getByText("Subject: acct-789")).toBeTruthy();
  });

  it("renders all five accessible SyncStatusBadge labels without relying on color alone", () => {
    renderWithShellProviders(
      <>
        <SyncStatusBadge status="unavailable" />
        <SyncStatusBadge status="pending" />
        <SyncStatusBadge status="synced" />
        <SyncStatusBadge status="conflict" />
        <SyncStatusBadge status="failed" />
      </>
    );

    expect(screen.getByText("[--] Sync unavailable")).toBeTruthy();
    expect(screen.getByText("[...] Pending sync")).toBeTruthy();
    expect(screen.getByText("[OK] Synced")).toBeTruthy();
    expect(screen.getByText("[!] Conflict")).toBeTruthy();
    expect(screen.getByText("[X] Sync failed")).toBeTruthy();
  });
});

describe("HomeRoute and DiagnosticsScreen runtime state transitions", () => {
  function makeTestQueryClient(): QueryClient {
    return new QueryClient({
      defaultOptions: {
        queries: {
          retry: false,
          staleTime: 0,
        },
      },
    });
  }

  function makeTestConfig(): {
    environment: "local";
    apiBaseUrl: string;
    authBaseUrl: string;
    authPublishableKey: string;
    authRedirectUrl: string;
    requestTimeoutMs: number;
  } {
    return {
      environment: "local",
      apiBaseUrl: "http://127.0.0.1:8000",
      authBaseUrl: "http://127.0.0.1:8001/auth/v1",
      authPublishableKey: "local-dev-publishable-key",
      authRedirectUrl: "travelpartner://auth/callback",
      requestTimeoutMs: 2000,
    };
  }

  function makeMockClient(opts: {
    status: () => Promise<BackendStatusSnapshot>;
    me: () => Promise<VerifiedPrincipal>;
  }): TravelPartnerApiClient {
    const notUsed = async (): Promise<never> => {
      throw new Error("Unexpected API call in shell UI test.");
    };
    return {
      checkLiveness: async () => ({ status: "alive" }),
      checkReadiness: async () => ({ status: "ready" }),
      checkBackendStatus: jest.fn(opts.status),
      getCurrentPrincipal: jest.fn(opts.me),
      bootstrapAccount: notUsed,
      checkAccountSessionStatus: notUsed,
      getCurrentAccount: notUsed,
      updateCurrentAccount: notUsed,
      listAccountSessions: notUsed,
      revokeCurrentAccountSession: notUsed,
      revokeAccountSession: notUsed,
      revokeAllAccountSessions: notUsed,
      listTrips: notUsed,
      getTrip: notUsed,
      executeSyncCommand: notUsed,
      pullSyncChanges: notUsed,
      getSyncSnapshot: notUsed,
      searchPlaces: notUsed,
      reverseGeocodePlace: notUsed,
      estimateTransitDuration: notUsed,
      previewCandidateRouteStructureChange: notUsed,
      previewStructureChange: notUsed,
      previewMaterializeTripDates: notUsed,
      getTripSchedule: notUsed,
      getTripBookings: notUsed,
      getTripLodgings: notUsed,
      getTripChecklist: notUsed,
      getTripConflicts: notUsed,
      getTripToday: notUsed,
      previewRippleShift: notUsed,
      previewDisruptionRecovery: notUsed,
      previewTransportSwitch: notUsed,
      previewTripCancel: notUsed,
      previewTripBoundaries: notUsed,
    };
  }

  it("clears cached principal and publishes 401 rejection before deferred token deletion completes", async () => {
    let shouldRejectAuth = false;
    const queryClient = makeTestQueryClient();
    const tokenStore = new DeferredClearTokenStore("eyJ.live.token");
    const apiClient = makeMockClient({
      status: async () => ({
        live: true,
        dataReady: true,
        livenessRequestId: "req-l",
        readinessRequestId: "req-r",
      }),
      me: async () => {
        if (shouldRejectAuth) {
          throw new ApiProblemError({
            type: "urn:travel-partner:problem:unauthenticated",
            title: "Unauthenticated",
            status: 401,
            detail: "Access token expired or revoked.",
            instance: "urn:travel-partner:occurrence:req-401",
            code: "UNAUTHENTICATED",
            request_id: "req-401",
          });
        }
        return {
          issuer: "https://auth.travelpartner.example",
          subject: "acct-live-1",
          scopes: ["trips:read"],
        };
      },
    });

    const view = render(
      <AppProviders
        config={makeTestConfig()}
        queryClient={queryClient}
        apiClient={apiClient}
        tokenStore={tokenStore}
        localDb={makeFakeLocalDb()}
        connectivityMonitor={new ControllableConnectivityMonitor(false)}
      >
        <HomeRoute />
      </AppProviders>
    );

    await waitFor(() => {
      expect(screen.getByText("Verified identity")).toBeTruthy();
      expect(screen.getByText("Subject: acct-live-1")).toBeTruthy();
      expect(screen.getByTestId("shell-readiness-ready")).toBeTruthy();
    });
    expect(queryClient.getQueryData(PRINCIPAL_QUERY_KEY)).toMatchObject({ subject: "acct-live-1" });

    // Backend readiness must remain separate from synchronization status.
    expect(screen.getByText("[--] Sync unavailable")).toBeTruthy();
    expect(screen.queryByText("[OK] Synced")).toBeNull();

    // Trigger 401 rejection while async token deletion remains pending.
    shouldRejectAuth = true;
    fireEvent.press(screen.getByLabelText("Refresh status"));

    await waitFor(() => {
      expect(screen.getByText("Session rejected — sign in required")).toBeTruthy();
      expect(screen.getByText("Error code: UNAUTHENTICATED")).toBeTruthy();
    });

    // Cached identity must ALREADY be cleared (null) while deferred deletion is still in flight.
    expect(tokenStore.clearStarted).toBe(true);
    expect(tokenStore.clearCompleted).toBe(false);
    expect(queryClient.getQueryData(PRINCIPAL_QUERY_KEY)).toBeNull();
    expect(screen.queryByText("Verified identity")).toBeNull();
    expect(screen.queryByText("Subject: acct-live-1")).toBeNull();

    // Complete deferred token deletion and verify token + cache stay cleared.
    await act(async () => {
      tokenStore.finishClear();
      await Promise.resolve();
    });
    expect(tokenStore.clearCompleted).toBe(true);
    expect(await tokenStore.getAccessToken()).toBeNull();
    expect(queryClient.getQueryData(PRINCIPAL_QUERY_KEY)).toBeNull();
    view.unmount();
  });

  it("clears cached principal on DiagnosticsScreen after 200 -> 401 refetch", async () => {
    let shouldRejectAuth = false;
    const queryClient = makeTestQueryClient();
    const tokenStore = new InMemoryTokenStore("eyJ.diag.token");
    const apiClient = makeMockClient({
      status: async () => ({ live: true, dataReady: true }),
      me: async () => {
        if (shouldRejectAuth) {
          throw new ApiProblemError({
            type: "urn:travel-partner:problem:unauthenticated",
            title: "Unauthenticated",
            status: 401,
            detail: "Bearer token revoked.",
            instance: "urn:travel-partner:occurrence:req-diag-401",
            code: "UNAUTHENTICATED",
            request_id: "req-diag-401",
          });
        }
        return {
          issuer: "https://auth.travelpartner.example",
          subject: "acct-diag-9",
          scopes: ["trips:write"],
        };
      },
    });

    const view = render(
      <AppProviders
        config={makeTestConfig()}
        queryClient={queryClient}
        apiClient={apiClient}
        tokenStore={tokenStore}
        localDb={makeFakeLocalDb()}
        connectivityMonitor={new ControllableConnectivityMonitor(false)}
      >
        <DiagnosticsScreen />
      </AppProviders>
    );

    await waitFor(() => {
      expect(screen.getByTestId("diagnostics-auth-authenticated")).toBeTruthy();
      expect(screen.getByText("acct-diag-9")).toBeTruthy();
    });

    shouldRejectAuth = true;
    fireEvent.press(screen.getByLabelText("Refresh status"));

    await waitFor(() => {
      expect(screen.getByTestId("diagnostics-auth-rejected")).toBeTruthy();
      expect(screen.getByText("Error code: UNAUTHENTICATED")).toBeTruthy();
    });
    expect(queryClient.getQueryData(PRINCIPAL_QUERY_KEY)).toBeNull();
    expect(screen.queryByTestId("diagnostics-auth-authenticated")).toBeNull();
    expect(screen.queryByText("acct-diag-9")).toBeNull();
    view.unmount();
  });

  it("transitions HomeRoute live between Connected and Offline mode on connectivity changes", async () => {
    const monitor = new ControllableConnectivityMonitor(false);
    const apiClient = makeMockClient({
      status: async () => ({ live: true, dataReady: true }),
      me: async () => {
        throw new ApiProblemError({
          type: "urn:travel-partner:problem:auth-not-configured",
          title: "Authentication Not Configured",
          status: 503,
          detail: "Auth disabled.",
          instance: "urn:travel-partner:occurrence:req-503",
          code: "AUTH_NOT_CONFIGURED",
          request_id: "req-503",
        });
      },
    });

    const view = render(
      <AppProviders
        config={makeTestConfig()}
        apiClient={apiClient}
        tokenStore={new InMemoryTokenStore()}
        localDb={makeFakeLocalDb()}
        connectivityMonitor={monitor}
      >
        <HomeRoute />
      </AppProviders>
    );

    await waitFor(() => {
      expect(screen.getByTestId("shell-online-banner")).toBeTruthy();
      expect(screen.getByTestId("shell-auth-unavailable")).toBeTruthy();
    });

    act(() => {
      monitor.setOffline(true);
    });

    await waitFor(() => {
      expect(screen.getByTestId("shell-offline-banner")).toBeTruthy();
      expect(screen.getByText("Offline mode")).toBeTruthy();
    });

    act(() => {
      monitor.setOffline(false);
    });

    await waitFor(() => {
      expect(screen.getByTestId("shell-online-banner")).toBeTruthy();
      expect(screen.getByText("Connected")).toBeTruthy();
    });
    view.unmount();
  });

  it("ignores a delayed initial Connected snapshot once a newer Offline event has arrived", async () => {
    const monitor = new DelayedInitialConnectivityMonitor();
    const apiClient = makeMockClient({
      status: async () => ({ live: true, dataReady: true }),
      me: async () => {
        throw new ApiProblemError({
          type: "urn:travel-partner:problem:auth-not-configured",
          title: "Authentication Not Configured",
          status: 503,
          detail: "Auth disabled.",
          instance: "urn:travel-partner:occurrence:req-delay-503",
          code: "AUTH_NOT_CONFIGURED",
          request_id: "req-delay-503",
        });
      },
    });

    const view = render(
      <AppProviders
        config={makeTestConfig()}
        apiClient={apiClient}
        tokenStore={new InMemoryTokenStore()}
        localDb={makeFakeLocalDb()}
        connectivityMonitor={monitor}
      >
        <HomeRoute />
      </AppProviders>
    );

    // Wait for initial mount queries to settle before firing the out-of-order connectivity race.
    await waitFor(() => {
      expect(screen.getByTestId("shell-online-banner")).toBeTruthy();
      expect(screen.getByTestId("shell-auth-unavailable")).toBeTruthy();
    });

    // Live subscription event reports offline BEFORE the initial snapshot promise resolves.
    act(() => {
      monitor.emitLiveEvent(true);
    });

    await waitFor(() => {
      expect(screen.getByTestId("shell-offline-banner")).toBeTruthy();
    });

    // Now the stale initial snapshot resolves as online (false); it must be ignored.
    await act(async () => {
      monitor.finishInitialSnapshot(false);
      await Promise.resolve();
    });

    expect(screen.getByTestId("shell-offline-banner")).toBeTruthy();
    expect(screen.queryByTestId("shell-online-banner")).toBeNull();
    view.unmount();
  });

  it("displays native Android hardware keystore capabilities in Diagnostics and falls back cleanly when unavailable", async () => {
    const apiClient = makeMockClient({
      status: async () => ({ live: true, dataReady: true }),
      me: async () => {
        throw new ApiProblemError({
          type: "urn:travel-partner:problem:auth-not-configured",
          title: "Authentication Not Configured",
          status: 503,
          detail: "Auth disabled.",
          instance: "urn:travel-partner:occurrence:req-ks-503",
          code: "AUTH_NOT_CONFIGURED",
          request_id: "req-ks-503",
        });
      },
    });

    const view = render(
      <AppProviders
        config={makeTestConfig()}
        apiClient={apiClient}
        tokenStore={new InMemoryTokenStore()}
        localDb={makeFakeLocalDb()}
        initialOffline={true}
        inspectHardwareKeystore={async () => ({
          apiLevel: 36,
          deviceBootCount: 14,
          hasHardwareKeystoreFeature: true,
          hasStrongBoxFeature: false,
          probeKeyAlias: "tp.security.v1.hw_probe_key",
          probeKeyExistedBeforeCall: true,
          probeSecurityLevel: "TRUSTED_ENVIRONMENT",
          probeInsideSecureHardware: true,
          secureStoreKeyAliasCount: 2,
          secureStoreKeySecurityLevel: "TRUSTED_ENVIRONMENT",
          secureStoreKeyInsideSecureHardware: true,
          flagSecureEnabledOnWindow: true,
        })}
      >
        <DiagnosticsScreen />
      </AppProviders>
    );

    await waitFor(() => {
      expect(screen.getByTestId("diagnostics-keystore-probe-level")).toBeTruthy();
    });
    expect(screen.getByText(/Probe security level: TRUSTED_/)).toBeTruthy();
    expect(screen.getByText(/StrongBox feature: false/)).toBeTruthy();
    expect(screen.getByText(/FLAG_/)).toBeTruthy();
    expect(screen.getByText(/API 36 \/ boot 14/)).toBeTruthy();
    view.unmount();

    const hostFallbackView = render(
      <AppProviders
        config={makeTestConfig()}
        apiClient={apiClient}
        tokenStore={new InMemoryTokenStore()}
        localDb={makeFakeLocalDb()}
        initialOffline={true}
      >
        <DiagnosticsScreen />
      </AppProviders>
    );

    await waitFor(() => {
      expect(screen.getByTestId("diagnostics-keystore-unavailable")).toBeTruthy();
    });
    hostFallbackView.unmount();
  });
});
