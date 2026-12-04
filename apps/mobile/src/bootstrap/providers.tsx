import React, { createContext, useContext, useEffect, useMemo, useState } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { I18nextProvider } from "react-i18next";
import { PaperProvider } from "react-native-paper";

import { mobileI18n } from "../i18n";
import {
  createTravelPartnerApiClient,
  type TravelPartnerApiClient,
} from "../platform/api/client";
import { type AuthProviderClient, SupabaseAuthClient } from "../platform/auth/authClient";
import { LocalShellDatabase } from "../platform/database/sqlite";
import {
  ExpoConnectivityMonitor,
  type ConnectivityMonitor,
} from "../platform/network/connectivity";
import type { ExpoFileSystemPort, KeyVaultPort } from "../platform/security/contracts";
import { ExpoSecureStoreKeyVault } from "../platform/security/keyVault";
import {
  createExpoFileSystemAdapter,
  type FailClosedStartupBootstrapResult,
  runFailClosedBootstrap,
} from "../platform/security/startupBootstrap";
import { SecureTokenStore, type TokenStore } from "../platform/security/tokenStore";
import { travelPartnerTheme } from "../shared/ui/theme";
import { loadMobileConfig, type MobileConfig } from "./config";

export type AuthLockBootState =
  | "CHECKING"
  | "READY"
  | "LOCKED_REAUTH_REQUIRED"
  | "BOOTSTRAP_ERROR";

export interface AppRuntimeContextValue {
  readonly config: MobileConfig;
  readonly apiClient: TravelPartnerApiClient;
  readonly authClient: AuthProviderClient;
  readonly tokenStore: TokenStore;
  readonly keyVault: KeyVaultPort;
  readonly fileSystem: ExpoFileSystemPort;
  readonly localDb: LocalShellDatabase;
  readonly sqliteVersion: number | null;
  readonly sqliteError: string | null;
  readonly authLockState: AuthLockBootState;
  readonly securityBootstrap: FailClosedStartupBootstrapResult | null;
  readonly securityBootstrapError: string | null;
  readonly isOffline: boolean;
  readonly setIsOffline: (offline: boolean) => void;
}

const AppRuntimeContext = createContext<AppRuntimeContextValue | null>(null);

export interface AppProvidersProps {
  readonly children: React.ReactNode;
  readonly config?: MobileConfig;
  readonly queryClient?: QueryClient;
  readonly apiClient?: TravelPartnerApiClient;
  readonly authClient?: AuthProviderClient;
  readonly tokenStore?: TokenStore;
  readonly keyVault?: KeyVaultPort;
  readonly fileSystem?: ExpoFileSystemPort;
  readonly localDb?: LocalShellDatabase;
  readonly connectivityMonitor?: ConnectivityMonitor;
  readonly initialOffline?: boolean;
}

export function AppProviders({
  children,
  config: configOverride,
  queryClient: queryClientOverride,
  apiClient: apiClientOverride,
  authClient: authClientOverride,
  tokenStore: tokenStoreOverride,
  keyVault: keyVaultOverride,
  fileSystem: fileSystemOverride,
  localDb: localDbOverride,
  connectivityMonitor: connectivityMonitorOverride,
  initialOffline = false,
}: AppProvidersProps): React.JSX.Element {
  const [defaultQueryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            retry: false,
            staleTime: 0,
          },
        },
      })
  );
  const queryClient = queryClientOverride ?? defaultQueryClient;

  const config = useMemo(() => configOverride ?? loadMobileConfig(), [configOverride]);
  const tokenStore = useMemo(
    () => tokenStoreOverride ?? new SecureTokenStore(),
    [tokenStoreOverride]
  );
  const keyVault = useMemo(() => keyVaultOverride ?? new ExpoSecureStoreKeyVault(), [keyVaultOverride]);
  const fileSystem = useMemo(
    () => fileSystemOverride ?? createExpoFileSystemAdapter(),
    [fileSystemOverride]
  );
  const localDb = useMemo(() => localDbOverride ?? new LocalShellDatabase(), [localDbOverride]);
  const connectivityMonitor = useMemo(
    () => connectivityMonitorOverride ?? new ExpoConnectivityMonitor(),
    [connectivityMonitorOverride]
  );
  const authClient = useMemo(
    () =>
      authClientOverride ??
      new SupabaseAuthClient({
        authBaseUrl: config.authBaseUrl,
        publishableKey: config.authPublishableKey,
        redirectUrl: config.authRedirectUrl,
        environment: config.environment,
        timeoutMs: config.requestTimeoutMs,
      }),
    [
      authClientOverride,
      config.authBaseUrl,
      config.authPublishableKey,
      config.authRedirectUrl,
      config.environment,
      config.requestTimeoutMs,
    ]
  );
  const apiClient = useMemo(
    () =>
      apiClientOverride ??
      createTravelPartnerApiClient({
        baseUrl: config.apiBaseUrl,
        tokenStore,
        timeoutMs: config.requestTimeoutMs,
      }),
    [apiClientOverride, config.apiBaseUrl, config.requestTimeoutMs, tokenStore]
  );

  const [isOffline, setIsOffline] = useState<boolean>(initialOffline);
  const [sqliteVersion, setSqliteVersion] = useState<number | null>(null);
  const [sqliteError, setSqliteError] = useState<string | null>(null);
  const [authLockState, setAuthLockState] = useState<AuthLockBootState>("CHECKING");
  const [securityBootstrap, setSecurityBootstrap] =
    useState<FailClosedStartupBootstrapResult | null>(null);
  const [securityBootstrapError, setSecurityBootstrapError] = useState<string | null>(null);

  useEffect(() => {
    return () => {
      queryClient.clear();
    };
  }, [queryClient]);

  useEffect(() => {
    let active = true;
    let hasSubscriptionEvent = false;

    const unsubscribe = connectivityMonitor.subscribe((nextOffline) => {
      if (active) {
        hasSubscriptionEvent = true;
        setIsOffline(nextOffline);
      }
    });

    connectivityMonitor
      .isCurrentlyOffline()
      .then((offlineNow) => {
        // Ignore a delayed initial snapshot if a newer live connectivity event already arrived.
        if (active && !hasSubscriptionEvent) {
          setIsOffline(offlineNow);
        }
      })
      .catch(() => {
        // Keep current connectivity state if initial native query fails transiently.
      });

    return () => {
      active = false;
      unsubscribe();
    };
  }, [connectivityMonitor]);

  // Strict fail-closed cold-launch boot order (plan v1.5 §5.1):
  // Step A (pending wipes) -> Step B (durable auth_lock_marker.json) -> Step C (DB open).
  useEffect(() => {
    let active = true;
    setAuthLockState("CHECKING");
    setSecurityBootstrapError(null);

    runFailClosedBootstrap({
      fileSystem,
      keyVault,
      tokenStore,
      openProtectedStorage: async () => {
        const version = await localDb.initialize();
        if (active) {
          setSqliteVersion(version);
          setSqliteError(null);
        }
      },
    })
      .then((result) => {
        if (!active) {
          return;
        }
        setSecurityBootstrap(result);
        setAuthLockState(result.status);
      })
      .catch((error: unknown) => {
        if (!active) {
          return;
        }
        const message =
          error instanceof Error ? error.message : "Fail-closed startup bootstrap failed.";
        setSecurityBootstrapError(message);
        setSqliteError(message);
        setAuthLockState("BOOTSTRAP_ERROR");
      });

    return () => {
      active = false;
      void localDb.close();
    };
  }, [fileSystem, keyVault, tokenStore, localDb]);

  const contextValue = useMemo<AppRuntimeContextValue>(
    () => ({
      config,
      apiClient,
      authClient,
      tokenStore,
      keyVault,
      fileSystem,
      localDb,
      sqliteVersion,
      sqliteError,
      authLockState,
      securityBootstrap,
      securityBootstrapError,
      isOffline,
      setIsOffline,
    }),
    [
      config,
      apiClient,
      authClient,
      tokenStore,
      keyVault,
      fileSystem,
      localDb,
      sqliteVersion,
      sqliteError,
      authLockState,
      securityBootstrap,
      securityBootstrapError,
      isOffline,
    ]
  );

  return (
    <I18nextProvider i18n={mobileI18n}>
      <QueryClientProvider client={queryClient}>
        <PaperProvider theme={travelPartnerTheme}>
          <AppRuntimeContext.Provider value={contextValue}>{children}</AppRuntimeContext.Provider>
        </PaperProvider>
      </QueryClientProvider>
    </I18nextProvider>
  );
}

export function useAppRuntime(): AppRuntimeContextValue {
  const value = useContext(AppRuntimeContext);
  if (!value) {
    throw new Error("useAppRuntime must be used inside AppProviders.");
  }
  return value;
}
