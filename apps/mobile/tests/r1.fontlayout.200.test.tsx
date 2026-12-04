/**
 * Host-side mocked 200% font-scale layout-invariant regression checks across all 11 R1.0 screens
 * on both 360dp and 407dp viewports (plan v1.5 §5.5 & §7).
 *
 * IMPORTANT: These are host-side Jest/RNTL mocked-dimension and tree-invariant regression checks,
 * NOT native Android 16 / HyperOS Fabric glyph/pixel rendering proof (native 200% rendering remains
 * explicitly deferred until AOSP/Pixel emulator or 200%-capable hardware verification).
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
}));

jest.mock("expo-linking", () => ({
  getInitialURL: jest.fn(async () => null),
  addEventListener: jest.fn(() => ({ remove: jest.fn() })),
}));

import {
  AppProviders,
  type AppRuntimeContextValue,
  useAppRuntime,
} from "@/bootstrap/providers";
import { AccountSessionsScreen } from "@/features/account/screens/AccountSessionsScreen";
import { LockedReauthScreen } from "@/features/auth/screens/LockedReauthScreen";
import { RecoverPasswordScreen } from "@/features/auth/screens/RecoverPasswordScreen";
import { ResetPasswordScreen } from "@/features/auth/screens/ResetPasswordScreen";
import { SignInScreen } from "@/features/auth/screens/SignInScreen";
import { SignUpScreen } from "@/features/auth/screens/SignUpScreen";
import { DiagnosticsScreen } from "@/features/shell/screens/DiagnosticsScreen";
import { CreateTripScreen } from "@/features/trips/screens/CreateTripScreen";
import { SyncConflictScreen } from "@/features/trips/screens/SyncConflictScreen";
import { TripDetailScreen } from "@/features/trips/screens/TripDetailScreen";
import { TripsListScreen } from "@/features/trips/screens/TripsListScreen";
import { ApiProblemError } from "@/platform/api/errors";
import { persistAuthLockMarkerAtomically } from "@/platform/security/startupBootstrap";
import { ZERO_CURSOR } from "@/platform/sync/cursor";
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

  // 1. Root ScrollView must be adaptive, overScrollMode="always", and safe-area aware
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

  // 2. Every Text node must enforce Android sans-serif, allowFontScaling, maxFontSizeMultiplier<=2,
  //    textBreakStrategy="simple", omitted fixed lineHeight, and zero overflowing unbreakable tokens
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

  // 3. Every TextInput must support font scaling up to 2x and omit fixed height
  const inputNodes = view.UNSAFE_queryAllByType(TextInput);
  for (const input of inputNodes) {
    const flatStyle = (StyleSheet.flatten(input.props.style) ?? {}) as ViewStyle;
    expect(input.props.allowFontScaling).toBe(true);
    expect(input.props.maxFontSizeMultiplier).toBe(MAX_FONT_SIZE_MULTIPLIER);
    expect(flatStyle.height).toBeUndefined();
    expect(flatStyle.maxHeight).toBeUndefined();
  }

  // 4. Zero column-axis flexShrink: 1 and zero fixed height/maxHeight on View/Pressable containers
  for (const container of [...view.UNSAFE_getAllByType(View), ...view.UNSAFE_queryAllByType(Pressable)]) {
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

async function seedPopulatedAuthenticatedFixture(
  fixture: R1TestRuntimeFixture
): Promise<{ readonly tripId: string; readonly conflictOpId: string }> {
  const fresh = makeFreshAuthTokens();
  await fixture.tokenStore.setAccessToken(fresh.accessToken);
  await fixture.tokenStore.setRefreshToken(fresh.refreshToken);
  await fixture.tokenStore.setActiveAccountId("acct-r1-alpha");

  const tripId = "trip-layout-1";
  const conflictOpId = "op-layout-conflict-1";

  await fixture.seedLocalAccountData("acct-r1-alpha", async (store) => {
    await store.saveAccountProfile(
      makeDefaultBootstrapResponse({
        account_id: "acct-r1-alpha",
        display_name: "Linh Nguyen",
        session_epoch: 2,
      })
    );
    await store.setAuthState("REAUTH_REQUIRED");
    await store.setProtocolState("UPGRADE_REQUIRED");
    const seededTrip = makeTestTripDto({
      id: tripId,
      title: "Kyoto Autumn Solo",
      destination_summary: "Kyoto, Japan",
      start_timezone: "Asia/Tokyo",
      base_currency: "JPY",
      status: "ACTIVE",
      notes: "Pack rail pass and rain jacket",
      version: 1,
      updated_at: "2026-12-04T01:00:00Z",
    });
    await store.applyPullBatch({
      entitlementEvents: [],
      nextControlCursor: ZERO_CURSOR,
      nextCursor: "101:1",
      changes: [makeUpsertSyncChange(seededTrip, 1)],
    });
    await store.queueUpdateTrip({
      operationId: conflictOpId,
      tripId,
      patch: {
        title: "Kyoto Local Draft",
        notes: "Updated offline note for train times",
      },
      clientCreatedAtIso: "2026-12-04T02:00:00Z",
    });
    await store.recordConflict({
      operationId: conflictOpId,
      serverVersion: 2,
      serverSnapshot: makeTestTripDto({
        ...seededTrip,
        title: "Kyoto Server Draft",
        notes: "Updated from web browser",
        version: 2,
        updated_at: "2026-12-04T03:00:00Z",
      }),
      detail: "Version conflict during sync.",
      recordedAtIso: "2026-12-04T03:05:00Z",
    });
  });

  fixture.apiClient.listAccountSessions.mockResolvedValue({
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
        device_label: "Tablet Backup",
        status: "ACTIVE",
        created_at: "2026-12-04T02:00:00Z",
        last_seen_at: "2026-12-04T05:00:00Z",
        revoked_at: null,
        is_current: false,
      },
    ],
  });
  fixture.apiClient.getCurrentPrincipal.mockRejectedValue(
    new ApiProblemError({
      type: "https://travelpartner.app/problems/auth-not-configured",
      title: "Authentication Not Configured",
      status: 503,
      detail: "OIDC verification is disabled in this environment.",
      instance: "urn:travel-partner:occurrence:req-503",
      code: "AUTH_NOT_CONFIGURED",
      request_id: "req-503",
    })
  );

  return { tripId, conflictOpId };
}

function LayoutRuntimeObserver({
  onUpdate,
}: {
  readonly onUpdate: (runtime: AppRuntimeContextValue) => void;
}): null {
  const runtime = useAppRuntime();
  onUpdate(runtime);
  return null;
}

describe("R1.0-B5 host-side mocked 200% font-scale layout invariants across all 11 screens (360dp and 407dp)", () => {
  const originalPlatformOs = Platform.OS;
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
    Object.defineProperty(Platform, "OS", { configurable: true, value: "android" });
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

  afterAll(() => {
    Object.defineProperty(Platform, "OS", { configurable: true, value: originalPlatformOs });
  });

  const viewports = [
    { width: 360, height: 800, label: "360dp @ 200%" },
    { width: 407, height: 904, label: "407dp @ 200%" },
  ] as const;

  for (const vp of viewports) {
    it(`verifies all 11 R1.0 native screens satisfy mocked 200% layout invariants on ${vp.label}`, async () => {
      mockedDimensions = { width: vp.width, height: vp.height, scale: 3, fontScale: 2.0 };

      const renderWrapped = (fixture: R1TestRuntimeFixture, element: React.ReactNode) => {
        let latestRuntime: AppRuntimeContextValue | null = null;
        const rendered = render(
          <SafeAreaInsetsContext.Provider value={{ top: 41, bottom: 16, left: 0, right: 0 }}>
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
              <LayoutRuntimeObserver
                onUpdate={(runtime) => {
                  latestRuntime = runtime;
                }}
              />
              {element}
            </AppProviders>
          </SafeAreaInsetsContext.Provider>
        );
        return Object.assign(rendered, {
          getRuntime: () => latestRuntime,
        });
      };

      // 1-4: Signed-out Auth screens (SignIn, SignUp, RecoverPassword, ResetPassword)
      const authFixture = createTrackedFixture({ initialOffline: true });
      const authCases: readonly {
        readonly name: string;
        readonly testId: string;
        readonly node: React.ReactNode;
      }[] = [
        {
          name: "SignInScreen",
          testId: "sign-in-screen",
          node: (
            <SignInScreen
              onNavigateSignUp={() => undefined}
              onNavigateRecover={() => undefined}
              onNavigateDiagnostics={() => undefined}
            />
          ),
        },
        {
          name: "SignUpScreen",
          testId: "sign-up-screen",
          node: <SignUpScreen onNavigateSignIn={() => undefined} />,
        },
        {
          name: "RecoverPasswordScreen",
          testId: "recover-password-screen",
          node: <RecoverPasswordScreen onNavigateSignIn={() => undefined} />,
        },
        {
          name: "ResetPasswordScreen",
          testId: "reset-password-screen",
          node: (
            <ResetPasswordScreen
              accessTokenOverride="transient-recovery-token"
              onNavigateSignIn={() => undefined}
            />
          ),
        },
      ];

      for (const c of authCases) {
        const view = renderWrapped(authFixture, c.node);
        await waitFor(() => {
          expect(view.getByTestId(c.testId)).toBeTruthy();
          expect(view.getRuntime()?.authLockState).toBe("READY");
        });
        assert200PercentLayoutInvariants(view, c.name, vp.width);
        view.unmount();
      }

      // 5 & 11: LockedReauthScreen + DiagnosticsScreen (in LOCKED_REAUTH_REQUIRED state)
      const lockedFixture = createTrackedFixture({ initialOffline: true });
      await persistAuthLockMarkerAtomically({
        fileSystem: lockedFixture.fileSystem,
        nonceHex: "c3d4e5f6",
        marker: {
          state: "LOCKED_REAUTH_REQUIRED",
          account_id: "acct-r1-alpha",
          session_epoch: 1,
          locked_at_utc: "2026-12-04T03:00:00Z",
        },
      });

      const lockedView = renderWrapped(
        lockedFixture,
        <LockedReauthScreen onNavigateDiagnostics={() => undefined} />
      );
      await waitFor(() => {
        expect(lockedView.getByTestId("locked-reauth-screen")).toBeTruthy();
        expect(lockedView.getRuntime()?.authLockState).toBe("LOCKED_REAUTH_REQUIRED");
      });
      assert200PercentLayoutInvariants(lockedView, "LockedReauthScreen", vp.width);
      lockedView.unmount();

      const diagView = renderWrapped(
        lockedFixture,
        <DiagnosticsScreen onBack={() => undefined} />
      );
      await waitFor(() => {
        expect(diagView.getByTestId("diagnostics-auth-locked")).toBeTruthy();
        expect(diagView.getByTestId("diagnostics-keystore-unavailable")).toBeTruthy();
      });
      assert200PercentLayoutInvariants(diagView, "DiagnosticsScreen", vp.width);
      diagView.unmount();

      // 6-10: Authenticated Solo Trips & Account Sessions screens (all populated states)
      const appFixture = createTrackedFixture({ initialOffline: true });
      const { tripId, conflictOpId } = await seedPopulatedAuthenticatedFixture(appFixture);

      const authenticatedCases: readonly {
        readonly name: string;
        readonly waitForTestId: string;
        readonly node: React.ReactNode;
      }[] = [
        {
          name: "TripsListScreen",
          waitForTestId: `trip-card-${tripId}`,
          node: (
            <TripsListScreen
              onCreateTrip={() => undefined}
              onOpenTrip={() => undefined}
              onOpenConflict={() => undefined}
              onOpenAccountSessions={() => undefined}
              onOpenDiagnostics={() => undefined}
              onOpenSignIn={() => undefined}
            />
          ),
        },
        {
          name: "CreateTripScreen",
          waitForTestId: "create-trip-screen",
          node: <CreateTripScreen onCancel={() => undefined} />,
        },
        {
          name: "TripDetailScreen",
          waitForTestId: "trip-detail-active-delete-note",
          node: (
            <TripDetailScreen
              tripId={tripId}
              onBack={() => undefined}
              onOpenConflict={() => undefined}
            />
          ),
        },
        {
          name: "SyncConflictScreen",
          waitForTestId: "conflict-server-card",
          node: <SyncConflictScreen operationId={conflictOpId} onBack={() => undefined} />,
        },
        {
          name: "AccountSessionsScreen",
          waitForTestId: "account-profile-card",
          node: (
            <AccountSessionsScreen
              onBack={() => undefined}
              onOpenDiagnostics={() => undefined}
            />
          ),
        },
      ];

      for (const c of authenticatedCases) {
        const view = renderWrapped(appFixture, c.node);
        await waitFor(() => {
          expect(view.getByTestId(c.waitForTestId)).toBeTruthy();
          expect(view.getRuntime()?.sessionPhase).toBe("AUTHENTICATED");
        });
        assert200PercentLayoutInvariants(view, c.name, vp.width);
        view.unmount();
      }
    });
  }
});
