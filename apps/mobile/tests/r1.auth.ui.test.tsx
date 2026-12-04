import React from "react";
import { notifyManager, QueryClient } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react-native";

import HomeRoute from "../app/index";
import {
  AppProviders,
  type AppRuntimeContextValue,
  useAppRuntime,
} from "@/bootstrap/providers";
import { AccountSessionsScreen } from "@/features/account/screens/AccountSessionsScreen";
import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import {
  clearPendingRecoveryToken,
  getPendingRecoveryToken,
} from "@/features/auth/recoveryBridge";
import { RecoverPasswordScreen } from "@/features/auth/screens/RecoverPasswordScreen";
import { ResetPasswordScreen } from "@/features/auth/screens/ResetPasswordScreen";
import { SignInScreen } from "@/features/auth/screens/SignInScreen";
import { SignUpScreen } from "@/features/auth/screens/SignUpScreen";
import { DiagnosticsScreen } from "@/features/shell/screens/DiagnosticsScreen";
import { ApiProblemError } from "@/platform/api/errors";
import { AuthProviderError } from "@/platform/auth/authClient";
import {
  getAuthLockMarkerUri,
  persistAuthLockMarkerAtomically,
} from "@/platform/security/startupBootstrap";

import {
  type ActWarningGuard,
  createR1TestFixture,
  installActWarningGuard,
  makeDefaultBootstrapResponse,
  makeFreshAuthTokens,
  makeTestJwt,
  makeTestTripDto,
  type R1TestRuntimeFixture,
  TEST_MOBILE_CONFIG,
} from "./helpers/r1TestHarness";
import { tripScopeId } from "@/platform/sync/cursor";

const mockRouterPush = jest.fn();
const mockRouterReplace = jest.fn();
const mockRouterBack = jest.fn();

jest.mock("expo-router", () => ({
  useRouter: () => ({
    push: mockRouterPush,
    replace: mockRouterReplace,
    back: mockRouterBack,
  }),
}));

let mockLinkingInitialUrl: string | null = null;
const mockLinkingListeners = new Set<(event: { url: string }) => void>();

jest.mock("expo-linking", () => ({
  getInitialURL: jest.fn(async () => mockLinkingInitialUrl),
  addEventListener: jest.fn((_event: string, listener: (event: { url: string }) => void) => {
    mockLinkingListeners.add(listener);
    return {
      remove: () => {
        mockLinkingListeners.delete(listener);
      },
    };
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

function createTestQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0 },
      mutations: { retry: false },
    },
  });
}

function RuntimeObserver({
  onUpdate,
}: {
  readonly onUpdate: (runtime: AppRuntimeContextValue) => void;
}): null {
  const runtime = useAppRuntime();
  onUpdate(runtime);
  return null;
}

function renderWithRuntime(
  fixture: R1TestRuntimeFixture,
  ui: React.ReactNode
): ReturnType<typeof render> & { readonly getRuntime: () => AppRuntimeContextValue } {
  let latestRuntime: AppRuntimeContextValue | null = null;
  const rendered = render(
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
      <RuntimeObserver
        onUpdate={(runtime) => {
          latestRuntime = runtime;
        }}
      />
      {ui}
    </AppProviders>
  );
  return Object.assign(rendered, {
    getRuntime: () => {
      if (!latestRuntime) {
        throw new Error("AppRuntimeContext has not been observed yet.");
      }
      return latestRuntime;
    },
  });
}

describe("R1.0-B5 Auth, Recovery Deep Link, Locked-Reauth, and Account Sessions UI", () => {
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
    mockRouterPush.mockClear();
    mockRouterReplace.mockClear();
    mockRouterBack.mockClear();
    mockLinkingInitialUrl = null;
    mockLinkingListeners.clear();
    clearPendingRecoveryToken();
    actGuard = installActWarningGuard();
  });

  afterEach(async () => {
    clearPendingRecoveryToken();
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

  it("validates SignInScreen inputs, maps invalid credentials, guards offline submit, and signs in into TripsListScreen", async () => {
    const fixture = createTrackedFixture();
    fixture.authClient.signInWithPassword.mockRejectedValueOnce(
      new AuthProviderError("INVALID_CREDENTIALS", "Invalid login credentials", { status: 400 })
    );

    const view = renderWithRuntime(fixture, <HomeRoute />);

    await waitFor(() => {
      expect(screen.getByTestId("sign-in-screen")).toBeTruthy();
      expect(view.getRuntime().authLockState).toBe("READY");
    });

    // Empty form validation
    fireEvent.press(screen.getByTestId("sign-in-submit-button"));
    expect(screen.getByText("Enter a valid email address.")).toBeTruthy();
    expect(screen.getByText("Password must be at least 8 characters.")).toBeTruthy();
    expect(fixture.authClient.signInWithPassword).not.toHaveBeenCalled();

    // Invalid credentials mapping
    fireEvent.changeText(screen.getByTestId("sign-in-email-input"), "linh@example.com");
    fireEvent.changeText(screen.getByTestId("sign-in-password-input"), "wrongpass123");
    fireEvent.press(screen.getByTestId("sign-in-submit-button"));

    await waitFor(() => {
      expect(screen.getByTestId("sign-in-error-banner")).toBeTruthy();
      expect(screen.getByText("Incorrect email address or password.")).toBeTruthy();
    });

    // Offline banner & offline submit guard
    act(() => {
      fixture.connectivityMonitor.setOffline(true);
    });
    await waitFor(() => {
      expect(screen.getByTestId("sign-in-offline-banner")).toBeTruthy();
    });
    fireEvent.press(screen.getByTestId("sign-in-submit-button"));
    await waitFor(() => {
      expect(
        screen.getAllByText("You are offline. Connect to the internet to complete authentication.")
          .length
      ).toBeGreaterThanOrEqual(2);
    });
    expect(fixture.authClient.signInWithPassword).toHaveBeenCalledTimes(1);

    // Go back online and sign in successfully -> ProtectedRouteGate unlocks TripsListScreen
    act(() => {
      fixture.connectivityMonitor.setOffline(false);
    });
    fireEvent.changeText(screen.getByTestId("sign-in-password-input"), "StrongPass!2026");
    fireEvent.press(screen.getByTestId("sign-in-submit-button"));

    await waitFor(() => {
      expect(screen.getByTestId("trips-list-screen")).toBeTruthy();
      expect(fixture.apiClient.pullSyncChanges).toHaveBeenCalled();
      expect(view.getRuntime().lastSyncResult?.status).toBe("OK");
      expect(view.getRuntime().isSyncing).toBe(false);
    });
    expect(fixture.apiClient.bootstrapAccount).toHaveBeenCalledTimes(1);
    expect(screen.getByText("No Solo Trips yet")).toBeTruthy();
    view.unmount();
  });

  it("handles SignUpScreen validation, duplicate email, weak password, email-confirmation-pending, and immediate sign-up", async () => {
    const fixture = createTrackedFixture();
    const onSignedUp = jest.fn();

    fixture.authClient.signUp
      .mockRejectedValueOnce(
        new AuthProviderError("USER_ALREADY_EXISTS", "User already registered", { status: 422 })
      )
      .mockRejectedValueOnce(
        new AuthProviderError("WEAK_PASSWORD", "Password too weak", { status: 422 })
      )
      .mockResolvedValueOnce({
        status: "EMAIL_CONFIRMATION_REQUIRED",
        userId: "sub-pending-1",
        email: "newuser@example.com",
      });

    const view = renderWithRuntime(fixture, <SignUpScreen onSignedUp={onSignedUp} />);

    await waitFor(() => {
      expect(screen.getByTestId("sign-up-screen")).toBeTruthy();
      expect(view.getRuntime().authLockState).toBe("READY");
    });

    fireEvent.changeText(screen.getByTestId("sign-up-email-input"), "existing@example.com");
    fireEvent.changeText(screen.getByTestId("sign-up-password-input"), "StrongPass!2026");
    fireEvent.press(screen.getByTestId("sign-up-submit-button"));
    await waitFor(() => {
      expect(screen.getByText("An account with this email address already exists.")).toBeTruthy();
    });

    fireEvent.press(screen.getByTestId("sign-up-submit-button"));
    await waitFor(() => {
      expect(
        screen.getByText("Choose a stronger password of at least 8 characters.")
      ).toBeTruthy();
    });

    fireEvent.changeText(screen.getByTestId("sign-up-email-input"), "newuser@example.com");
    fireEvent.press(screen.getByTestId("sign-up-submit-button"));
    await waitFor(() => {
      expect(screen.getByTestId("sign-up-confirmation-banner")).toBeTruthy();
      expect(screen.getByText("Confirm your email")).toBeTruthy();
    });
    expect(fixture.getOpenCallCount()).toBe(0);
    expect(onSignedUp).not.toHaveBeenCalled();
  });

  it("runs RecoverPasswordScreen and handles travelpartner://auth/callback recovery deep link into ResetPasswordScreen", async () => {
    const fixture = createTrackedFixture();

    const recoverView = renderWithRuntime(fixture, <RecoverPasswordScreen />);
    await waitFor(() => {
      expect(screen.getByTestId("recover-password-screen")).toBeTruthy();
      expect(recoverView.getRuntime().authLockState).toBe("READY");
    });
    fireEvent.changeText(screen.getByTestId("recover-email-input"), "linh@example.com");
    fireEvent.press(screen.getByTestId("recover-submit-button"));

    await waitFor(() => {
      expect(screen.getByTestId("recover-sent-banner")).toBeTruthy();
      expect(screen.getByText("Check your email")).toBeTruthy();
    });
    expect(fixture.authClient.recoverPassword).toHaveBeenCalledWith({ email: "linh@example.com" });
    recoverView.unmount();

    // Direct ResetPasswordScreen with no token shows missing-token banner
    const missingTokenView = renderWithRuntime(fixture, <ResetPasswordScreen />);
    await waitFor(() => {
      expect(screen.getByTestId("reset-missing-token-banner")).toBeTruthy();
      expect(screen.getByText("Recovery link required")).toBeTruthy();
      expect(missingTokenView.getRuntime().authLockState).toBe("READY");
    });
    missingTokenView.unmount();

    // Full deep-link flow through HomeRoute (ProtectedRouteGate)
    const homeView = renderWithRuntime(fixture, <HomeRoute />);
    await waitFor(() => {
      expect(screen.getByTestId("sign-in-screen")).toBeTruthy();
      expect(homeView.getRuntime().authLockState).toBe("READY");
    });

    // Deliver travelpartner://auth/callback recovery URL via expo-linking
    act(() => {
      for (const listener of mockLinkingListeners) {
        listener({
          url: "travelpartner://auth/callback#access_token=transient-recovery-jwt&type=recovery",
        });
      }
    });

    await waitFor(() => {
      expect(screen.getByTestId("reset-password-screen")).toBeTruthy();
      expect(screen.getByTestId("reset-form-card")).toBeTruthy();
    });

    // Mismatch check
    fireEvent.changeText(screen.getByTestId("reset-new-password-input"), "NewStrongPass!99");
    fireEvent.changeText(screen.getByTestId("reset-confirm-password-input"), "DifferentPass!99");
    fireEvent.press(screen.getByTestId("reset-submit-button"));
    expect(screen.getByText("Passwords do not match.")).toBeTruthy();
    expect(fixture.authClient.updatePassword).not.toHaveBeenCalled();

    // Matching passwords -> updates password, clears recovery token, returns to SignInScreen with notice
    fireEvent.changeText(screen.getByTestId("reset-confirm-password-input"), "NewStrongPass!99");
    fireEvent.press(screen.getByTestId("reset-submit-button"));

    await waitFor(() => {
      expect(fixture.authClient.updatePassword).toHaveBeenCalledWith({
        accessToken: "transient-recovery-jwt",
        newPassword: "NewStrongPass!99",
      });
      expect(screen.getByTestId("sign-in-screen")).toBeTruthy();
      expect(screen.getByTestId("sign-in-password-updated-banner")).toBeTruthy();
    });
  });

  it("boots fail-closed into LockedReauthScreen with ZERO Trip/Account PII, never opens SQLCipher, and unlocks same-epoch draft after fresh sign-in", async () => {
    const fixture = createTrackedFixture({ initialOffline: true });
    const accountId = "acct-r1-alpha";

    // Pre-seed real SQLite account data containing private Trip & Account PII
    await fixture.seedLocalAccountData(accountId, async (store) => {
      await store.saveAccountProfile(
        makeDefaultBootstrapResponse({
          account_id: accountId,
          display_name: "Linh Nguyen Secret PII",
          current_session_id: "sess-old",
        })
      );
      await store.queueCreateTrip({
        operationId: "op-secret-draft-1",
        tripId: "trip-secret-1",
        title: "Top Secret Kyoto Draft",
        destinationSummary: "Private Gion Ryokan",
        notes: "Confidential confirmation code XY-999",
        baseCurrency: "JPY",
        expectedTravelers: 1,
        clientCreatedAtIso: "2026-12-04T02:00:00Z",
      });
    });

    // Persist durable auth_lock_marker.json + active account & expired token
    await fixture.tokenStore.setActiveAccountId(accountId);
    await fixture.tokenStore.setAccessToken(makeTestJwt(Math.floor(Date.now() / 1000) - 3600));
    await persistAuthLockMarkerAtomically({
      fileSystem: fixture.fileSystem,
      nonceHex: "a1b2c3d4",
      marker: {
        state: "LOCKED_REAUTH_REQUIRED",
        account_id: accountId,
        session_epoch: 1,
        locked_at_utc: "2026-12-04T03:00:00Z",
      },
    });

    fixture.apiClient.executeSyncCommand.mockImplementation(async (body) => ({
      operation_id: body.operation_id,
      entity_id: body.entity_id,
      scope_id: tripScopeId(body.entity_id),
      version: 1,
      change_seq: 1,
      applied_at: "2026-12-04T04:00:00Z",
      replayed: false,
      deleted_at: null,
      server_trip: makeTestTripDto({
        id: body.entity_id,
        title: body.payload?.title ?? "Top Secret Kyoto Draft",
        destination_summary: body.payload?.destination_summary ?? "Private Gion Ryokan",
        notes: body.payload?.notes ?? "",
        base_currency: body.payload?.base_currency ?? "JPY",
        version: 1,
      }),
    }));

    const view = renderWithRuntime(fixture, <HomeRoute />);

    await waitFor(() => {
      expect(screen.getByTestId("locked-reauth-screen")).toBeTruthy();
      expect(view.getRuntime().authLockState).toBe("LOCKED_REAUTH_REQUIRED");
    });

    // SQLCipher/SQLite MUST NOT have been opened while locked
    expect(fixture.getOpenCallCount()).toBe(0);

    // Strictly ZERO cached Trip titles/notes or Account PII rendered
    const renderedTreeJson = JSON.stringify(screen.toJSON());
    expect(renderedTreeJson).not.toContain("Top Secret Kyoto Draft");
    expect(renderedTreeJson).not.toContain("Private Gion Ryokan");
    expect(renderedTreeJson).not.toContain("Confidential confirmation code");
    expect(renderedTreeJson).not.toContain("Linh Nguyen Secret PII");
    expect(renderedTreeJson).not.toContain(accountId);
    expect(screen.getByText("Wipe Local Data & Sign Out")).toBeTruthy();

    // Reconnect and sign in with same account & same session_epoch=1 -> unlocks preserved draft!
    act(() => {
      fixture.connectivityMonitor.setOffline(false);
    });
    await waitFor(() => {
      expect(view.getRuntime().isOffline).toBe(false);
    });
    fireEvent.changeText(screen.getByTestId("locked-reauth-email-input"), "linh@example.com");
    fireEvent.changeText(screen.getByTestId("locked-reauth-password-input"), "StrongPass!2026");
    fireEvent.press(screen.getByTestId("locked-reauth-submit-button"));

    await waitFor(() => {
      expect(screen.getByTestId("trips-list-screen")).toBeTruthy();
      expect(screen.getByText("Top Secret Kyoto Draft")).toBeTruthy();
      expect(view.getRuntime().lastSyncResult?.status).toBe("OK");
      expect(view.getRuntime().isSyncing).toBe(false);
    });
    expect(fixture.getOpenCallCount()).toBe(1);
    view.unmount();
  });

  it("handles corrupt auth_lock_marker.json fail-closed and allows unconditional offline Wipe Local Data & Sign Out", async () => {
    const fixture = createTrackedFixture({ initialOffline: true });
    const accountId = "acct-r1-alpha";

    await fixture.seedLocalAccountData(accountId, async (store) => {
      await store.queueCreateTrip({
        operationId: "op-corrupt-secret",
        tripId: "trip-corrupt-secret",
        title: "Must Never Render When Corrupt",
        destinationSummary: "Hidden City",
        notes: "Secret",
        baseCurrency: "USD",
        expectedTravelers: 1,
        clientCreatedAtIso: "2026-12-04T02:00:00Z",
      });
    });
    await fixture.tokenStore.setActiveAccountId(accountId);
    await fixture.fileSystem.writeAsStringAsync(
      getAuthLockMarkerUri(fixture.fileSystem),
      "{corrupt-not-json"
    );

    renderWithRuntime(fixture, <HomeRoute />);

    await waitFor(() => {
      expect(screen.getByTestId("locked-reauth-screen")).toBeTruthy();
      expect(
        screen.getByText(
          "Security state could not be verified. Sign in to re-verify your account or wipe local data."
        )
      ).toBeTruthy();
    });

    expect(fixture.getOpenCallCount()).toBe(0);
    expect(JSON.stringify(screen.toJSON())).not.toContain("Must Never Render When Corrupt");

    // Unconditional offline escape hatch wipes local data, clears lock marker, and returns to SignInScreen
    fireEvent.press(screen.getByTestId("locked-reauth-wipe-button"));

    await waitFor(() => {
      expect(screen.getByTestId("sign-in-screen")).toBeTruthy();
    });
    expect(await fixture.tokenStore.getActiveAccountId()).toBeNull();
    const lockInfo = await fixture.fileSystem.getInfoAsync(
      getAuthLockMarkerUri(fixture.fileSystem)
    );
    expect(lockInfo.exists).toBe(false);
  });

  it("blocks protected child routes and skips /api/v1/me on DiagnosticsScreen while LOCKED_REAUTH_REQUIRED", async () => {
    const fixture = createTrackedFixture({ initialOffline: false });
    await persistAuthLockMarkerAtomically({
      fileSystem: fixture.fileSystem,
      nonceHex: "b2c3d4e5",
      marker: {
        state: "LOCKED_REAUTH_REQUIRED",
        account_id: "acct-r1-alpha",
        session_epoch: 1,
        locked_at_utc: "2026-12-04T03:00:00Z",
      },
    });

    const gatedView = renderWithRuntime(
      fixture,
      <ProtectedRouteGate>
        <AccountSessionsScreen />
      </ProtectedRouteGate>
    );
    await waitFor(() => {
      expect(screen.getByTestId("locked-reauth-screen")).toBeTruthy();
    });
    expect(screen.queryByTestId("account-sessions-screen")).toBeNull();
    gatedView.unmount();

    // DiagnosticsScreen must skip /api/v1/me and show locked SQLite + Auth notices
    const diagView = renderWithRuntime(fixture, <DiagnosticsScreen />);
    await waitFor(() => {
      expect(screen.getByTestId("diagnostics-auth-locked")).toBeTruthy();
      expect(screen.getByTestId("diagnostics-sqlite-locked")).toBeTruthy();
      expect(fixture.apiClient.checkBackendStatus).toHaveBeenCalled();
    });
    expect(fixture.apiClient.getCurrentPrincipal).not.toHaveBeenCalled();
    diagView.unmount();
  });

  it("renders AccountSessionsScreen online/error/offline states, revokes another device, and supports offline logout & revoke-all", async () => {
    const fixture = createTrackedFixture({ initialOffline: false });
    const fresh = makeFreshAuthTokens();
    await fixture.tokenStore.setAccessToken(fresh.accessToken);
    await fixture.tokenStore.setRefreshToken(fresh.refreshToken);
    await fixture.tokenStore.setActiveAccountId("acct-r1-alpha");

    await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
      await store.saveAccountProfile(
        makeDefaultBootstrapResponse({
          account_id: "acct-r1-alpha",
          display_name: "Linh Nguyen",
          session_epoch: 3,
        })
      );
    });

    fixture.apiClient.listAccountSessions
      .mockRejectedValueOnce(
        new ApiProblemError({
          type: "https://travelpartner.app/problems/unavailable",
          title: "Service Unavailable",
          status: 503,
          detail: "Temporary database outage.",
          instance: "urn:travel-partner:occurrence:req-sess-503",
          code: "DATABASE_UNAVAILABLE",
          request_id: "req-sess-503",
        })
      )
      .mockResolvedValueOnce({
        sessions: [
          {
            id: "sess-current-1",
            device_id: "dev-1",
            device_label: "Pixel 9 Pro",
            status: "ACTIVE",
            created_at: "2026-12-04T01:00:00Z",
            last_seen_at: "2026-12-04T06:00:00Z",
            revoked_at: null,
            is_current: true,
          },
          {
            id: "sess-other-2",
            device_id: "dev-2",
            device_label: "iPad Travel Mini",
            status: "ACTIVE",
            created_at: "2026-12-04T02:00:00Z",
            last_seen_at: "2026-12-04T05:30:00Z",
            revoked_at: null,
            is_current: false,
          },
        ],
      })
      .mockResolvedValue({
        sessions: [
          {
            id: "sess-current-1",
            device_id: "dev-1",
            device_label: "Pixel 9 Pro",
            status: "ACTIVE",
            created_at: "2026-12-04T01:00:00Z",
            last_seen_at: "2026-12-04T06:00:00Z",
            revoked_at: null,
            is_current: true,
          },
          {
            id: "sess-other-2",
            device_id: "dev-2",
            device_label: "iPad Travel Mini",
            status: "REVOKED",
            created_at: "2026-12-04T02:00:00Z",
            last_seen_at: "2026-12-04T05:30:00Z",
            revoked_at: "2026-12-04T06:10:00Z",
            is_current: false,
          },
        ],
      });

    const onSignedOut = jest.fn();
    const sessionsView = renderWithRuntime(
      fixture,
      <ProtectedRouteGate>
        <AccountSessionsScreen onSignedOut={onSignedOut} />
      </ProtectedRouteGate>
    );

    // Cached profile + error state with Retry (and wait for initial foreground sync to settle)
    await waitFor(() => {
      expect(screen.getByTestId("account-sessions-screen")).toBeTruthy();
      expect(screen.getByText("Display name: Linh Nguyen")).toBeTruthy();
      expect(screen.getByTestId("sessions-load-error-banner")).toBeTruthy();
      expect(sessionsView.getRuntime().lastSyncResult).not.toBeNull();
    });

    // Retry loads active sessions
    fireEvent.press(screen.getByLabelText("Retry"));
    await waitFor(() => {
      expect(screen.getByTestId("session-row-sess-current-1")).toBeTruthy();
      expect(screen.getByTestId("session-row-sess-other-2")).toBeTruthy();
    });

    // Revoke other device session -> invalidates query and transitions row to Revoked
    fireEvent.press(screen.getByTestId("revoke-session-sess-other-2"));
    await waitFor(() => {
      expect(fixture.apiClient.revokeAccountSession).toHaveBeenCalledWith(
        "sess-other-2",
        expect.any(String)
      );
      expect(screen.getByText("Revoked")).toBeTruthy();
    });

    // Offline disables revoke-all while keeping current-device logout enabled
    act(() => {
      fixture.connectivityMonitor.setOffline(true);
    });
    await waitFor(() => {
      expect(screen.getByTestId("sessions-offline-banner")).toBeTruthy();
    });
    expect(screen.getByTestId("sessions-revoke-all-button").props.accessibilityState?.disabled).toBe(
      true
    );
    expect(
      screen.getByTestId("sessions-logout-current-button").props.accessibilityState?.disabled
    ).toBe(false);

    // Back online -> wait for reconnect sync to settle, then Sign out all devices
    const pullCountBeforeOnline = fixture.apiClient.pullSyncChanges.mock.calls.length;
    act(() => {
      fixture.connectivityMonitor.setOffline(false);
    });
    await waitFor(() => {
      expect(
        screen.getByTestId("sessions-revoke-all-button").props.accessibilityState?.disabled
      ).toBe(false);
      expect(fixture.apiClient.pullSyncChanges.mock.calls.length).toBeGreaterThan(
        pullCountBeforeOnline
      );
    });
    fireEvent.press(screen.getByTestId("sessions-revoke-all-button"));

    await waitFor(() => {
      expect(fixture.apiClient.revokeAllAccountSessions).toHaveBeenCalledTimes(1);
      expect(onSignedOut).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId("sign-in-screen")).toBeTruthy();
      expect(sessionsView.getRuntime().sessionPhase).toBe("SIGNED_OUT");
    });
    sessionsView.unmount();
  });

  it("displays revoked-session notice on SignInScreen when remote sync detects SESSION_REVOKED", async () => {
    const fixture = createTrackedFixture({ initialOffline: false });
    const fresh = makeFreshAuthTokens();
    await fixture.tokenStore.setAccessToken(fresh.accessToken);
    await fixture.tokenStore.setRefreshToken(fresh.refreshToken);
    await fixture.tokenStore.setActiveAccountId("acct-r1-alpha");

    fixture.apiClient.pullSyncChanges.mockRejectedValueOnce(
      new ApiProblemError({
        type: "https://travelpartner.app/problems/session-revoked",
        title: "Session Revoked",
        status: 401,
        detail: "This session was revoked remotely.",
        instance: "urn:travel-partner:occurrence:req-revoked",
        code: "SESSION_REVOKED",
        request_id: "req-revoked",
        session_revoked: true,
      })
    );

    const revokedView = renderWithRuntime(fixture, <HomeRoute />);

    await waitFor(() => {
      expect(screen.getByTestId("sign-in-screen")).toBeTruthy();
      expect(screen.getByTestId("sign-in-revoked-banner")).toBeTruthy();
      expect(screen.getByText("Session ended remotely")).toBeTruthy();
    });

    // Dismissing notice removes banner
    fireEvent.press(screen.getByLabelText("Dismiss"));
    expect(screen.queryByTestId("sign-in-revoked-banner")).toBeNull();
    revokedView.unmount();
  });

  it("locks and hides all private Trips and Account PII when SESSION_REVOKED cleanup fails (wipe error or SecureStore delete failure)", async () => {
    // Case A: wipeAccountStorage fails after SESSION_REVOKED during sync
    const fixtureWipeFail = createTrackedFixture({ initialOffline: false });
    const fresh = makeFreshAuthTokens();
    await fixtureWipeFail.tokenStore.setAccessToken(fresh.accessToken);
    await fixtureWipeFail.tokenStore.setRefreshToken(fresh.refreshToken);
    await fixtureWipeFail.tokenStore.setActiveAccountId("acct-r1-alpha");

    await fixtureWipeFail.seedLocalAccountData("acct-r1-alpha", async (store) => {
      await store.saveAccountProfile(
        makeDefaultBootstrapResponse({
          account_id: "acct-r1-alpha",
          display_name: "Private Owner PII",
        })
      );
      await store.queueCreateTrip({
        operationId: "op-private-1",
        tripId: "trip-private-1",
        title: "Private Tokyo Itinerary Secret",
        destinationSummary: "Shinjuku Secret Address",
        notes: "Passport ref 999888",
        baseCurrency: "JPY",
        expectedTravelers: 1,
        clientCreatedAtIso: "2026-12-04T02:00:00Z",
      });
    });

    fixtureWipeFail.apiClient.pullSyncChanges.mockRejectedValueOnce(
      new ApiProblemError({
        type: "https://travelpartner.app/problems/session-revoked",
        title: "Session Revoked",
        status: 401,
        detail: "Session revoked remotely.",
        instance: "urn:travel-partner:occurrence:req-revoked-wipe-fail",
        code: "SESSION_REVOKED",
        request_id: "req-revoked-wipe-fail",
        session_revoked: true,
      })
    );

    const failingWipeView = render(
      <AppProviders
        config={TEST_MOBILE_CONFIG}
        apiClient={fixtureWipeFail.apiClient}
        authClient={fixtureWipeFail.authClient}
        tokenStore={fixtureWipeFail.tokenStore}
        keyVault={fixtureWipeFail.keyVault}
        fileSystem={fixtureWipeFail.fileSystem}
        cipher={fixtureWipeFail.cipher}
        localDb={fixtureWipeFail.localDb}
        connectivityMonitor={fixtureWipeFail.connectivityMonitor}
        queryClient={createTestQueryClient()}
        openAccountStorage={fixtureWipeFail.openAccountStorage}
        wipeAccountStorage={async () => {
          throw new Error("Simulated disk I/O error during wipe");
        }}
      >
        <HomeRoute />
      </AppProviders>
    );

    await waitFor(() => {
      expect(screen.getByTestId("locked-reauth-screen")).toBeTruthy();
    });
    expect(screen.queryByTestId("trips-list-screen")).toBeNull();
    const wipeFailTree = JSON.stringify(screen.toJSON());
    expect(wipeFailTree).not.toContain("Private Tokyo Itinerary Secret");
    expect(wipeFailTree).not.toContain("Shinjuku Secret Address");
    expect(wipeFailTree).not.toContain("Private Owner PII");
    failingWipeView.unmount();

    // Case B: SecureStore.deleteItemAsync fails during SESSION_REVOKED on AccountSessionsScreen
    const fixtureCredFail = createTrackedFixture({ initialOffline: false });
    await fixtureCredFail.tokenStore.setAccessToken(fresh.accessToken);
    await fixtureCredFail.tokenStore.setRefreshToken(fresh.refreshToken);
    await fixtureCredFail.tokenStore.setActiveAccountId("acct-r1-alpha");

    await fixtureCredFail.seedLocalAccountData("acct-r1-alpha", async (store) => {
      await store.saveAccountProfile(
        makeDefaultBootstrapResponse({
          account_id: "acct-r1-alpha",
          display_name: "Secret Sessions Profile PII",
        })
      );
    });

    fixtureCredFail.secureStore.failOnDelete = true;
    fixtureCredFail.apiClient.listAccountSessions.mockRejectedValueOnce(
      new ApiProblemError({
        type: "https://travelpartner.app/problems/session-revoked",
        title: "Session Revoked",
        status: 401,
        detail: "Session revoked remotely.",
        instance: "urn:travel-partner:occurrence:req-revoked-cred-fail",
        code: "SESSION_REVOKED",
        request_id: "req-revoked-cred-fail",
        session_revoked: true,
      })
    );

    const credFailView = renderWithRuntime(
      fixtureCredFail,
      <ProtectedRouteGate>
        <AccountSessionsScreen />
      </ProtectedRouteGate>
    );

    await waitFor(() => {
      expect(screen.getByTestId("locked-reauth-screen")).toBeTruthy();
    });
    expect(screen.queryByTestId("account-sessions-screen")).toBeNull();
    expect(JSON.stringify(screen.toJSON())).not.toContain("Secret Sessions Profile PII");
    credFailView.unmount();
  });

  it("clears recoveryAccessToken when cancelling password reset so ProtectedRouteGate returns to SignInScreen instead of reopening ResetPasswordScreen", async () => {
    const fixture = createTrackedFixture();
    const view = renderWithRuntime(fixture, <HomeRoute />);

    await waitFor(() => {
      expect(screen.getByTestId("sign-in-screen")).toBeTruthy();
      expect(view.getRuntime().authLockState).toBe("READY");
    });

    // Receive recovery deep link
    act(() => {
      for (const listener of mockLinkingListeners) {
        listener({
          url: "travelpartner://auth/callback#access_token=cancel-recovery-jwt&type=recovery",
        });
      }
    });

    await waitFor(() => {
      expect(screen.getByTestId("reset-password-screen")).toBeTruthy();
      expect(screen.getByTestId("reset-form-card")).toBeTruthy();
    });
    expect(getPendingRecoveryToken()).toBe("cancel-recovery-jwt");

    // Cancel recovery via "Back to sign in" WITHOUT updating password
    fireEvent.press(screen.getByTestId("reset-goto-signin"));

    await waitFor(() => {
      expect(screen.getByTestId("sign-in-screen")).toBeTruthy();
    });
    expect(screen.queryByTestId("reset-password-screen")).toBeNull();
    expect(screen.queryByTestId("sign-in-password-updated-banner")).toBeNull();
    expect(getPendingRecoveryToken()).toBeNull();
    expect(fixture.authClient.updatePassword).not.toHaveBeenCalled();
  });
});
