import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react-native";
import { I18nextProvider } from "react-i18next";
import { PaperProvider } from "react-native-paper";

import HomeRoute from "../app/index";
import { AppProviders } from "@/bootstrap/providers";
import { DiagnosticsScreen } from "@/features/shell/screens/DiagnosticsScreen";
import {
  FoundationShellView,
  type FoundationShellViewProps,
} from "@/features/shell/screens/FoundationShellScreen";
import { mobileI18n } from "@/i18n";
import type { BackendStatusSnapshot, TravelPartnerApiClient, VerifiedPrincipal } from "@/platform/api/client";
import { ApiProblemError } from "@/platform/api/errors";
import { LocalShellDatabase, type SqliteAdapter } from "@/platform/database/sqlite";
import { ControllableConnectivityMonitor } from "@/platform/network/connectivity";
import { InMemoryTokenStore } from "@/platform/security/tokenStore";
import { SyncStatusBadge } from "@/shared/ui/SyncStatusBadge";
import { travelPartnerTheme } from "@/shared/ui/theme";

jest.mock("expo-router", () => ({
  useRouter: () => ({
    push: jest.fn(),
    back: jest.fn(),
  }),
}));

function makeFakeLocalDb(): LocalShellDatabase {
  const adapter: SqliteAdapter = {
    execAsync: async () => undefined,
    getFirstAsync: async <T,>() => ({ user_version: 1 }) as T,
    runAsync: async () => ({ changes: 1 }),
    closeAsync: async () => undefined,
  };
  return new LocalShellDatabase(async () => adapter);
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
    renderWithShellProviders(<FoundationShellView {...makeBaseProps({ loading: true })} />);
    expect(screen.getByTestId("shell-loading-card")).toBeTruthy();
    expect(
      screen.getByText("Checking backend liveness, readiness, and local database...")
    ).toBeTruthy();
    expect(screen.getByText("No trips on this device yet")).toBeTruthy();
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
  function makeMockClient(opts: {
    status: () => Promise<BackendStatusSnapshot>;
    me: () => Promise<VerifiedPrincipal>;
  }): TravelPartnerApiClient {
    return {
      checkLiveness: async () => ({ status: "alive" }),
      checkReadiness: async () => ({ status: "ready" }),
      checkBackendStatus: jest.fn(opts.status),
      getCurrentPrincipal: jest.fn(opts.me),
    };
  }

  it("clears stale principal on HomeRoute after 200 -> 401 refetch and never marks readiness as Synced", async () => {
    let shouldRejectAuth = false;
    const tokenStore = new InMemoryTokenStore("eyJ.live.token");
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

    render(
      <AppProviders
        config={{
          environment: "local",
          apiBaseUrl: "http://127.0.0.1:8000",
          requestTimeoutMs: 2000,
        }}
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

    // Backend readiness must remain separate from synchronization status.
    expect(screen.getByText("[--] Sync unavailable")).toBeTruthy();
    expect(screen.queryByText("[OK] Synced")).toBeNull();

    // Simulate expired/revoked session on refetch: stale identity must vanish immediately.
    shouldRejectAuth = true;
    fireEvent.press(screen.getByLabelText("Refresh status"));

    await waitFor(() => {
      expect(screen.getByText("Session rejected — sign in required")).toBeTruthy();
      expect(screen.getByText("Error code: UNAUTHENTICATED")).toBeTruthy();
    });
    expect(screen.queryByText("Verified identity")).toBeNull();
    expect(screen.queryByText("Subject: acct-live-1")).toBeNull();
    expect(await tokenStore.getAccessToken()).toBeNull();
  });

  it("clears stale principal on DiagnosticsScreen after 200 -> 401 refetch", async () => {
    let shouldRejectAuth = false;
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

    render(
      <AppProviders
        config={{
          environment: "local",
          apiBaseUrl: "http://127.0.0.1:8000",
          requestTimeoutMs: 2000,
        }}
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
    expect(screen.queryByTestId("diagnostics-auth-authenticated")).toBeNull();
    expect(screen.queryByText("acct-diag-9")).toBeNull();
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

    render(
      <AppProviders
        config={{
          environment: "local",
          apiBaseUrl: "http://127.0.0.1:8000",
          requestTimeoutMs: 2000,
        }}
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
  });
});
