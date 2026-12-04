/**
 * Real Expo Router cold and warm deep-link routing tests for `travelpartner://auth/callback`
 * and recovery cancellation (plan v1.5 §2.5 & §5.5).
 *
 * Mounts real `ExpoRoot` with `getMockContext(...)` containing the real `app/+native-intent.ts`,
 * `app/auth/callback.tsx`, `app/reset-password.tsx`, `app/recover-password.tsx`, `app/sign-in.tsx`,
 * and `app/index.tsx` modules (NO mocked `useRouter`), exercising the exact native cold-start
 * `Linking.getInitialURL() -> redirectSystemPath` and warm-start `Linking.addEventListener("url")`
 * pipelines.
 */

import React from "react";
import { Stack } from "expo-router";
import { ExpoRoot } from "expo-router/build/ExpoRoot";
import { store as routerStore } from "expo-router/build/global-state/router-store";
import { getMockContext } from "expo-router/build/testing-library/mock-config";
import { SafeAreaProvider } from "react-native-safe-area-context";
import { notifyManager, QueryClient } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react-native";

let mockInitialLinkingUrl: string | null = null;
const mockUrlListeners = new Set<(event: { url: string }) => void>();

jest.mock("expo-linking", () => ({
  createURL: jest.fn((path: string) => `travelpartner://${path.replace(/^\/+/, "")}`),
  getInitialURL: jest.fn(async () => mockInitialLinkingUrl),
  addEventListener: jest.fn((_event: string, listener: (event: { url: string }) => void) => {
    mockUrlListeners.add(listener);
    return {
      remove: () => {
        mockUrlListeners.delete(listener);
      },
    };
  }),
}));

import * as NativeIntent from "../app/+native-intent";
import AuthCallbackRoute from "../app/auth/callback";
import HomeRoute from "../app/index";
import RecoverPasswordRoute from "../app/recover-password";
import ResetPasswordRoute from "../app/reset-password";
import SignInRoute from "../app/sign-in";
import { AppProviders } from "@/bootstrap/providers";
import {
  clearPendingRecoveryToken,
  getPendingRecoveryToken,
} from "@/features/auth/recoveryBridge";
import { en } from "@/i18n/en";

import {
  type ActWarningGuard,
  createR1TestFixture,
  installActWarningGuard,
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

function buildRealRouterContext(fixture: R1TestRuntimeFixture) {
  function TestRootLayout(): React.JSX.Element {
    return (
      <SafeAreaProvider
        initialMetrics={{
          frame: { x: 0, y: 0, width: 390, height: 844 },
          insets: { top: 0, left: 0, right: 0, bottom: 0 },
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
          queryClient={createTestQueryClient()}
          openAccountStorage={fixture.openAccountStorage}
          wipeAccountStorage={fixture.wipeAccountStorage}
        >
          <Stack>
            <Stack.Screen name="index" options={{ title: en.navigation.homeTitle }} />
            <Stack.Screen name="sign-in" options={{ title: en.navigation.signInTitle }} />
            <Stack.Screen
              name="recover-password"
              options={{ title: en.navigation.recoverPasswordTitle }}
            />
            <Stack.Screen
              name="reset-password"
              options={{ title: en.navigation.resetPasswordTitle }}
            />
            <Stack.Screen
              name="auth/callback"
              options={{ title: en.navigation.resetPasswordTitle }}
            />
          </Stack>
        </AppProviders>
      </SafeAreaProvider>
    );
  }

  return getMockContext({
    "+native-intent": NativeIntent,
    _layout: TestRootLayout,
    index: HomeRoute,
    "sign-in": SignInRoute,
    "recover-password": RecoverPasswordRoute,
    "reset-password": ResetPasswordRoute,
    "auth/callback": AuthCallbackRoute,
  });
}

describe("R1.0-B5 real Expo Router recovery deep-link and cancellation routing", () => {
  let activeFixtures: R1TestRuntimeFixture[] = [];
  let actGuard: ActWarningGuard | null = null;

  const createTrackedFixture = (): R1TestRuntimeFixture => {
    const f = createR1TestFixture();
    activeFixtures.push(f);
    return f;
  };

  beforeEach(() => {
    mockInitialLinkingUrl = null;
    mockUrlListeners.clear();
    clearPendingRecoveryToken();
    routerStore.cleanup();
    actGuard = installActWarningGuard();
  });

  afterEach(async () => {
    clearPendingRecoveryToken();
    routerStore.cleanup();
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

  it("handles a cold travelpartner://auth/callback recovery deep link via real +native-intent without an unmatched route or token in router params, and exits cleanly on cancel", async () => {
    const fixture = createTrackedFixture();
    mockInitialLinkingUrl =
      "travelpartner://auth/callback#access_token=cold-secret-jwt&type=recovery";

    const view = render(<ExpoRoot context={buildRealRouterContext(fixture)} />);

    await waitFor(() => {
      expect(screen.getByTestId("reset-password-screen")).toBeTruthy();
      expect(screen.getByTestId("reset-form-card")).toBeTruthy();
    });

    // Matched /reset-password route (never Unmatched Route) and token kept strictly in RAM
    const routeInfo = routerStore.routeInfoSnapshot();
    expect(routeInfo.pathname).toBe("/reset-password");
    expect(JSON.stringify(routeInfo.params)).not.toContain("cold-secret-jwt");
    expect(screen.queryByText("Unmatched Route")).toBeNull();
    expect(getPendingRecoveryToken()).toBe("cold-secret-jwt");

    // Cancel recovery -> clears token and lands cleanly on "/" (SignInScreen), never reopening ResetPasswordScreen
    fireEvent.press(screen.getByTestId("reset-goto-signin"));

    await waitFor(() => {
      expect(routerStore.routeInfoSnapshot().pathname).toBe("/");
      expect(screen.getByTestId("sign-in-screen")).toBeTruthy();
    });
    expect(screen.queryByTestId("reset-password-screen")).toBeNull();
    expect(screen.queryByTestId("sign-in-password-updated-banner")).toBeNull();
    expect(getPendingRecoveryToken()).toBeNull();
    expect(fixture.authClient.updatePassword).not.toHaveBeenCalled();

    view.unmount();
  });

  it("handles a warm travelpartner://auth/callback recovery deep link while running on /, navigates to /reset-password, and supports clean cancel", async () => {
    const fixture = createTrackedFixture();
    mockInitialLinkingUrl = null;

    const view = render(<ExpoRoot context={buildRealRouterContext(fixture)} />);

    await waitFor(() => {
      expect(routerStore.routeInfoSnapshot().pathname).toBe("/");
      expect(screen.getByTestId("sign-in-screen")).toBeTruthy();
    });

    // Emit warm deep link through Expo Router's real Linking subscription
    await act(async () => {
      for (const listener of [...mockUrlListeners]) {
        listener({
          url: "travelpartner://auth/callback#access_token=warm-secret-jwt&type=recovery",
        });
      }
      await Promise.resolve();
    });

    await waitFor(() => {
      expect(routerStore.routeInfoSnapshot().pathname).toBe("/reset-password");
      expect(screen.getByTestId("reset-password-screen")).toBeTruthy();
      expect(screen.getByTestId("reset-form-card")).toBeTruthy();
    });
    expect(JSON.stringify(routerStore.routeInfoSnapshot().params)).not.toContain("warm-secret-jwt");
    expect(screen.queryByText("Unmatched Route")).toBeNull();
    expect(getPendingRecoveryToken()).toBe("warm-secret-jwt");

    // Cancel returns cleanly to "/" without reopening ResetPasswordScreen
    fireEvent.press(screen.getByTestId("reset-goto-signin"));

    await waitFor(() => {
      expect(routerStore.routeInfoSnapshot().pathname).toBe("/");
      expect(screen.getByTestId("sign-in-screen")).toBeTruthy();
    });
    expect(screen.queryByTestId("reset-password-screen")).toBeNull();
    expect(getPendingRecoveryToken()).toBeNull();

    view.unmount();
  });

  it("matches /auth/callback directly and handles error callback deep links cleanly without an unmatched route", async () => {
    const fixture = createTrackedFixture();
    mockInitialLinkingUrl =
      "travelpartner://auth/callback#error=access_denied&error_description=Link+expired";

    const errView = render(<ExpoRoot context={buildRealRouterContext(fixture)} />);
    await waitFor(() => {
      expect(routerStore.routeInfoSnapshot().pathname).toBe("/reset-password");
      expect(screen.getByTestId("reset-password-screen")).toBeTruthy();
      expect(screen.getByTestId("reset-missing-token-banner")).toBeTruthy();
    });
    expect(screen.queryByText("Unmatched Route")).toBeNull();
    expect(getPendingRecoveryToken()).toBeNull();
    errView.unmount();
    routerStore.cleanup();

    // Relative /auth/callback path rewrites cleanly to /reset-password via +native-intent.ts
    const directFixture = createTrackedFixture();
    const directView = render(
      <ExpoRoot context={buildRealRouterContext(directFixture)} location="/auth/callback" />
    );
    await waitFor(() => {
      expect(routerStore.routeInfoSnapshot().pathname).toBe("/reset-password");
      expect(screen.getByTestId("reset-password-screen")).toBeTruthy();
      expect(screen.getByTestId("reset-missing-token-banner")).toBeTruthy();
    });
    expect(screen.queryByText("Unmatched Route")).toBeNull();
    directView.unmount();
    routerStore.cleanup();

    // Even without +native-intent rewrite (e.g. direct route resolution), app/auth/callback.tsx matches explicitly
    const fallbackFixture = createTrackedFixture();
    const fallbackContext = getMockContext({
      _layout: () => (
        <SafeAreaProvider
          initialMetrics={{
            frame: { x: 0, y: 0, width: 390, height: 844 },
            insets: { top: 0, left: 0, right: 0, bottom: 0 },
          }}
        >
          <AppProviders
            config={TEST_MOBILE_CONFIG}
            apiClient={fallbackFixture.apiClient}
            authClient={fallbackFixture.authClient}
            tokenStore={fallbackFixture.tokenStore}
            keyVault={fallbackFixture.keyVault}
            fileSystem={fallbackFixture.fileSystem}
            cipher={fallbackFixture.cipher}
            localDb={fallbackFixture.localDb}
            connectivityMonitor={fallbackFixture.connectivityMonitor}
            queryClient={createTestQueryClient()}
            openAccountStorage={fallbackFixture.openAccountStorage}
            wipeAccountStorage={fallbackFixture.wipeAccountStorage}
          >
            <Stack />
          </AppProviders>
        </SafeAreaProvider>
      ),
      index: HomeRoute,
      "auth/callback": AuthCallbackRoute,
      "reset-password": ResetPasswordRoute,
      "recover-password": RecoverPasswordRoute,
    });
    const fallbackView = render(<ExpoRoot context={fallbackContext} location="/auth/callback" />);
    await waitFor(() => {
      expect(routerStore.routeInfoSnapshot().pathname).toBe("/auth/callback");
      expect(screen.getByTestId("reset-password-screen")).toBeTruthy();
      expect(screen.getByTestId("reset-missing-token-banner")).toBeTruthy();
    });
    expect(screen.queryByText("Unmatched Route")).toBeNull();
    fallbackView.unmount();
  });
});
