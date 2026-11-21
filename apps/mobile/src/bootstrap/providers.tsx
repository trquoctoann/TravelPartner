import React, { createContext, useContext, useEffect, useMemo, useState } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { I18nextProvider } from "react-i18next";
import { PaperProvider } from "react-native-paper";

import { mobileI18n } from "../i18n";
import {
  createTravelPartnerApiClient,
  type TravelPartnerApiClient,
} from "../platform/api/client";
import { LocalShellDatabase } from "../platform/database/sqlite";
import {
  ExpoConnectivityMonitor,
  type ConnectivityMonitor,
} from "../platform/network/connectivity";
import { SecureTokenStore, type TokenStore } from "../platform/security/tokenStore";
import { travelPartnerTheme } from "../shared/ui/theme";
import { loadMobileConfig, type MobileConfig } from "./config";

export interface AppRuntimeContextValue {
  readonly config: MobileConfig;
  readonly apiClient: TravelPartnerApiClient;
  readonly tokenStore: TokenStore;
  readonly localDb: LocalShellDatabase;
  readonly sqliteVersion: number | null;
  readonly sqliteError: string | null;
  readonly isOffline: boolean;
  readonly setIsOffline: (offline: boolean) => void;
}

const AppRuntimeContext = createContext<AppRuntimeContextValue | null>(null);

export interface AppProvidersProps {
  readonly children: React.ReactNode;
  readonly config?: MobileConfig;
  readonly queryClient?: QueryClient;
  readonly apiClient?: TravelPartnerApiClient;
  readonly tokenStore?: TokenStore;
  readonly localDb?: LocalShellDatabase;
  readonly connectivityMonitor?: ConnectivityMonitor;
  readonly initialOffline?: boolean;
}

export function AppProviders({
  children,
  config: configOverride,
  queryClient: queryClientOverride,
  apiClient: apiClientOverride,
  tokenStore: tokenStoreOverride,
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
  const tokenStore = useMemo(() => tokenStoreOverride ?? new SecureTokenStore(), [tokenStoreOverride]);
  const localDb = useMemo(() => localDbOverride ?? new LocalShellDatabase(), [localDbOverride]);
  const connectivityMonitor = useMemo(
    () => connectivityMonitorOverride ?? new ExpoConnectivityMonitor(),
    [connectivityMonitorOverride]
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

  useEffect(() => {
    let active = true;
    localDb
      .initialize()
      .then((version) => {
        if (active) {
          setSqliteVersion(version);
          setSqliteError(null);
        }
      })
      .catch((error: unknown) => {
        if (active) {
          setSqliteError(error instanceof Error ? error.message : "Database initialization failed.");
        }
      });

    return () => {
      active = false;
      void localDb.close();
    };
  }, [localDb]);

  const contextValue = useMemo<AppRuntimeContextValue>(
    () => ({
      config,
      apiClient,
      tokenStore,
      localDb,
      sqliteVersion,
      sqliteError,
      isOffline,
      setIsOffline,
    }),
    [config, apiClient, tokenStore, localDb, sqliteVersion, sqliteError, isOffline]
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
