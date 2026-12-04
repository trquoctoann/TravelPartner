import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { AppState, Platform } from "react-native";
import * as Linking from "expo-linking";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { I18nextProvider } from "react-i18next";
import { PaperProvider } from "react-native-paper";

import { mobileI18n } from "../i18n";
import {
  createTravelPartnerApiClient,
  type TravelPartnerApiClient,
} from "../platform/api/client";
import type {
  AccountSessionListResponseDto,
  RevokeSessionResponseDto,
  SyncTripCommandPayloadDto,
} from "../platform/api/errors";
import {
  type AuthProviderClient,
  parseAuthCallbackUrl,
  type SignUpResult,
  SupabaseAuthClient,
} from "../platform/auth/authClient";
import {
  AuthSessionManager,
  type AuthorizedApiCallOutcome,
  type LockedSessionResolution,
  type PostReauthBootstrapResult,
  type RevokeAllOutcome,
} from "../platform/auth/sessionManager";
import { ExpoSqlCipherAdapter } from "../platform/database/sqlcipherAdapter";
import { type EncryptedSqliteAdapter, LocalShellDatabase } from "../platform/database/sqlite";
import {
  type ConnectivityMonitor,
  ExpoConnectivityMonitor,
} from "../platform/network/connectivity";
import type {
  AeadCipherPort,
  ExpoFileSystemPort,
  KeyVaultPort,
} from "../platform/security/contracts";
import { EncryptedAccountVault } from "../platform/security/encryptedVault";
import { ExpoSecureStoreKeyVault } from "../platform/security/keyVault";
import { AndroidNativeAeadCipher } from "../platform/security/nativeCrypto";
import { bytesToHex, formatUuidV4 } from "../platform/security/primitives";
import {
  createExpoFileSystemAdapter,
  type FailClosedStartupBootstrapResult,
  runFailClosedBootstrap,
} from "../platform/security/startupBootstrap";
import {
  isSessionTokenStore,
  SecureTokenStore,
  type SessionTokenStore,
  type TokenStore,
} from "../platform/security/tokenStore";
import {
  SyncCoordinator,
  type SyncCycleResult,
  type SyncOnceOptions,
} from "../platform/sync/syncCoordinator";
import {
  type LocalAccountProfile,
  type SyncAuthState,
  type SyncConflictRecord,
  type SyncProtocolState,
  SyncStore,
  type VisibleTripView,
} from "../platform/sync/syncStore";
import { travelPartnerTheme } from "../shared/ui/theme";
import { loadMobileConfig, type MobileConfig } from "./config";

export type AuthLockBootState =
  | "CHECKING"
  | "READY"
  | "LOCKED_REAUTH_REQUIRED"
  | "BOOTSTRAP_ERROR";

export type AppSessionPhase =
  | "CHECKING"
  | "LOCKED_REAUTH_REQUIRED"
  | "BOOTSTRAP_ERROR"
  | "SIGNED_OUT"
  | "AUTHENTICATED";

export type AuthNoticeKind = "REVOKED_SESSION" | "PASSWORD_UPDATED" | null;

export interface OpenedAccountStorage {
  readonly accountId: string;
  readonly vault: EncryptedAccountVault;
  readonly db: EncryptedSqliteAdapter;
  readonly store: SyncStore;
}

export interface CreateTripLocalInput {
  readonly title: string;
  readonly destinationSummary: string;
  readonly notes?: string;
  readonly baseCurrency?: string;
  readonly expectedTravelers?: number;
  readonly startTimezone?: string | null;
  readonly endTimezone?: string | null;
  readonly startAtUtc?: string | null;
  readonly endAtUtc?: string | null;
}

export interface AppRuntimeContextValue {
  // Foundation / B3 fields (preserved backward-compatible)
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

  // R1.0-B5 production runtime state (Trips strictly read from local SQLCipher SyncStore)
  readonly sessionPhase: AppSessionPhase;
  readonly authSyncState: SyncAuthState;
  readonly protocolState: SyncProtocolState;
  readonly accountProfile: LocalAccountProfile | null;
  readonly trips: readonly VisibleTripView[];
  readonly conflicts: readonly SyncConflictRecord[];
  readonly lastSyncedAt: string | null;
  readonly isSyncing: boolean;
  readonly lastSyncResult: SyncCycleResult | null;
  readonly authNotice: AuthNoticeKind;
  readonly clearAuthNotice: () => void;
  readonly recoveryAccessToken: string | null;
  readonly setRecoveryAccessToken: (token: string | null) => void;
  readonly authSessionManager: AuthSessionManager;

  // Auth lifecycle actions
  readonly signInWithPassword: (input: {
    readonly email: string;
    readonly password: string;
  }) => Promise<PostReauthBootstrapResult>;
  readonly signUpWithPassword: (input: {
    readonly email: string;
    readonly password: string;
  }) => Promise<
    | { readonly status: "AUTHENTICATED"; readonly result: PostReauthBootstrapResult }
    | Extract<SignUpResult, { readonly status: "EMAIL_CONFIRMATION_REQUIRED" }>
  >;
  readonly requestPasswordRecovery: (email: string) => Promise<void>;
  readonly completePasswordReset: (input: {
    readonly accessToken: string;
    readonly newPassword: string;
  }) => Promise<void>;
  readonly retryLockedSessionStatus: () => Promise<LockedSessionResolution>;
  readonly logoutCurrentDevice: () => Promise<void>;
  readonly revokeAllSessionsAndLogout: () => Promise<RevokeAllOutcome>;

  // Local-first Solo Trip & Sync actions
  readonly refreshLocalTrips: () => Promise<void>;
  readonly syncNow: (options?: SyncOnceOptions) => Promise<SyncCycleResult | null>;
  readonly createTripLocalFirst: (
    input: CreateTripLocalInput
  ) => Promise<{ readonly tripId: string; readonly operationId: string }>;
  readonly updateTripLocalFirst: (
    tripId: string,
    patch: SyncTripCommandPayloadDto
  ) => Promise<{ readonly operationId: string }>;
  readonly deleteTripLocalFirst: (tripId: string) => Promise<{ readonly operationId: string }>;
  readonly resolveConflictKeepServer: (operationId: string) => Promise<void>;
  readonly resolveConflictKeepLocalAsNewEdit: (
    operationId: string,
    updatedPayload?: SyncTripCommandPayloadDto
  ) => Promise<void>;

  // Online trusted-session actions
  readonly fetchAccountSessions: () => Promise<
    AuthorizedApiCallOutcome<AccountSessionListResponseDto>
  >;
  readonly revokeRemoteAccountSession: (
    sessionId: string
  ) => Promise<AuthorizedApiCallOutcome<RevokeSessionResponseDto>>;
}

const AppRuntimeContext = createContext<AppRuntimeContextValue | null>(null);

function wrapAsSessionTokenStore(store: TokenStore): SessionTokenStore {
  if (isSessionTokenStore(store)) {
    return store;
  }
  let fallbackDeviceId: string | null = null;
  return {
    getAccessToken: () => store.getAccessToken(),
    setAccessToken: (t) => store.setAccessToken(t),
    clearAccessToken: () => store.clearAccessToken(),
    getRefreshToken: async () => null,
    setRefreshToken: async () => undefined,
    clearRefreshToken: async () => undefined,
    getActiveAccountId: async () => null,
    setActiveAccountId: async () => undefined,
    clearActiveAccountId: async () => undefined,
    getDeviceId: async () => fallbackDeviceId,
    setDeviceId: async (id) => {
      fallbackDeviceId = id;
    },
    getOrCreateDeviceId: async (factory) => {
      if (!fallbackDeviceId) {
        fallbackDeviceId = await factory();
      }
      return fallbackDeviceId;
    },
    clearSessionTokens: async () => {
      await store.clearAccessToken();
    },
  };
}

function fallbackRandomBytes(length: number): Uint8Array {
  const bytes = new Uint8Array(length);
  const now = Date.now();
  for (let i = 0; i < length; i += 1) {
    bytes[i] = ((now >>> ((i % 4) * 8)) ^ Math.floor(Math.random() * 256)) & 0xff;
  }
  return bytes;
}

export interface AppProvidersProps {
  readonly children: React.ReactNode;
  readonly config?: MobileConfig;
  readonly queryClient?: QueryClient;
  readonly apiClient?: TravelPartnerApiClient;
  readonly authClient?: AuthProviderClient;
  readonly tokenStore?: TokenStore;
  readonly keyVault?: KeyVaultPort;
  readonly fileSystem?: ExpoFileSystemPort;
  readonly cipher?: AeadCipherPort;
  readonly localDb?: LocalShellDatabase;
  readonly connectivityMonitor?: ConnectivityMonitor;
  readonly initialOffline?: boolean;
  readonly openAccountStorage?: (accountId: string) => Promise<OpenedAccountStorage>;
  readonly wipeAccountStorage?: (
    accountId: string,
    reason: "LOGOUT" | "REMOTE_SESSION_REVOKED" | "ACCOUNT_SWITCH"
  ) => Promise<void>;
  readonly deviceLabel?: string;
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
  cipher: cipherOverride,
  localDb: localDbOverride,
  connectivityMonitor: connectivityMonitorOverride,
  initialOffline = false,
  openAccountStorage: openAccountStorageOverride,
  wipeAccountStorage: wipeAccountStorageOverride,
  deviceLabel,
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
  const sessionTokenStore = useMemo(() => wrapAsSessionTokenStore(tokenStore), [tokenStore]);
  const keyVault = useMemo(
    () => keyVaultOverride ?? new ExpoSecureStoreKeyVault(),
    [keyVaultOverride]
  );
  const fileSystem = useMemo(
    () => fileSystemOverride ?? createExpoFileSystemAdapter(),
    [fileSystemOverride]
  );
  const cipher = useMemo<AeadCipherPort>(
    () => cipherOverride ?? new AndroidNativeAeadCipher(),
    [cipherOverride]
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

  const [isOffline, setIsOfflineState] = useState<boolean>(initialOffline);
  const isOfflineRef = useRef<boolean>(initialOffline);
  const setIsOffline = useCallback((nextOffline: boolean): void => {
    isOfflineRef.current = nextOffline;
    setIsOfflineState(nextOffline);
  }, []);

  const [sqliteVersion, setSqliteVersion] = useState<number | null>(null);
  const [sqliteError, setSqliteError] = useState<string | null>(null);
  const [authLockState, setAuthLockState] = useState<AuthLockBootState>("CHECKING");
  const [securityBootstrap, setSecurityBootstrap] =
    useState<FailClosedStartupBootstrapResult | null>(null);
  const [securityBootstrapError, setSecurityBootstrapError] = useState<string | null>(null);

  const [sessionPhase, setSessionPhase] = useState<AppSessionPhase>("CHECKING");
  const [authSyncState, setAuthSyncState] = useState<SyncAuthState>("AUTHENTICATED");
  const [protocolState, setProtocolState] = useState<SyncProtocolState>("OK");
  const [accountProfile, setAccountProfile] = useState<LocalAccountProfile | null>(null);
  const [trips, setTrips] = useState<readonly VisibleTripView[]>([]);
  const [conflicts, setConflicts] = useState<readonly SyncConflictRecord[]>([]);
  const [lastSyncedAt, setLastSyncedAt] = useState<string | null>(null);
  const [isSyncing, setIsSyncing] = useState<boolean>(false);
  const [lastSyncResult, setLastSyncResult] = useState<SyncCycleResult | null>(null);
  const [authNotice, setAuthNotice] = useState<AuthNoticeKind>(null);
  const [recoveryAccessToken, setRecoveryAccessToken] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const activeStorageRef = useRef<OpenedAccountStorage | null>(null);
  const syncCoordinatorRef = useRef<SyncCoordinator | null>(null);
  const triggerDetachRef = useRef<{ detach(): void } | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      triggerDetachRef.current?.detach();
      triggerDetachRef.current = null;
      const active = activeStorageRef.current;
      activeStorageRef.current = null;
      syncCoordinatorRef.current = null;
      if (active) {
        active.vault.lock();
        void active.db.closeAsync().catch(() => undefined);
      }
      queryClient.clear();
    };
  }, [queryClient]);

  const mintUuidV4 = useCallback(async (): Promise<string> => {
    try {
      const bytes = await cipher.randomBytes(16);
      return formatUuidV4(bytes);
    } catch {
      return formatUuidV4(fallbackRandomBytes(16));
    }
  }, [cipher]);

  const mintNonceHex = useCallback(async (): Promise<string> => {
    try {
      const bytes = await cipher.randomBytes(8);
      return bytesToHex(bytes);
    } catch {
      return bytesToHex(fallbackRandomBytes(8));
    }
  }, [cipher]);

  const closeActiveStorage = useCallback(async (): Promise<void> => {
    triggerDetachRef.current?.detach();
    triggerDetachRef.current = null;
    syncCoordinatorRef.current = null;
    const current = activeStorageRef.current;
    activeStorageRef.current = null;
    if (current) {
      current.vault.lock();
      await current.db.closeAsync().catch(() => undefined);
    }
  }, []);

  const clearInMemoryAccountViews = useCallback((): void => {
    queryClient.clear();
    if (!mountedRef.current) {
      return;
    }
    setAccountProfile(null);
    setTrips([]);
    setConflicts([]);
    setLastSyncedAt(null);
    setLastSyncResult(null);
    setProtocolState("OK");
  }, [queryClient]);

  const refreshLocalTrips = useCallback(async (): Promise<void> => {
    const active = activeStorageRef.current;
    if (!active) {
      return;
    }
    const [visible, openConflicts, profile, storedAuthState, storedProtocol, syncedAt] =
      await Promise.all([
        active.store.listVisibleTrips(),
        active.store.listConflicts(),
        active.store.getAccountProfile(),
        active.store.getAuthState(),
        active.store.getProtocolState(),
        active.store.getLastSyncedAt(),
      ]);
    if (!mountedRef.current || activeStorageRef.current !== active) {
      return;
    }
    setTrips(visible);
    setConflicts(openConflicts);
    setAccountProfile(profile);
    if (storedAuthState) {
      setAuthSyncState(storedAuthState);
    }
    setProtocolState(storedProtocol);
    setLastSyncedAt(syncedAt);
  }, []);

  const defaultOpenAccountStorage = useCallback(
    async (accountId: string): Promise<OpenedAccountStorage> => {
      const vault = new EncryptedAccountVault(fileSystem, accountId, keyVault, cipher);
      await vault.unlock();
      const rawKeyHex = await vault.getOrCreateSqlCipherKeyHex();
      const db = await ExpoSqlCipherAdapter.openEncrypted({
        dbName: vault.dbFilename,
        rawKeyHex,
      });
      const store = new SyncStore(db);
      await store.initialize();
      return { accountId, vault, db, store };
    },
    [cipher, fileSystem, keyVault]
  );

  const openAccountStorage = openAccountStorageOverride ?? defaultOpenAccountStorage;

  const authSessionManagerRef = useRef<AuthSessionManager | null>(null);

  const applySyncCycleResult = useCallback(
    (result: SyncCycleResult): void => {
      if (!mountedRef.current) {
        return;
      }
      setLastSyncResult(result);
      if (result.status === "REAUTH_REQUIRED") {
        setAuthSyncState("REAUTH_REQUIRED");
      } else if (result.status === "UPGRADE_REQUIRED") {
        setProtocolState("UPGRADE_REQUIRED");
      } else if (result.status === "OK") {
        setAuthSyncState("AUTHENTICATED");
        setProtocolState("OK");
      }
      if (
        result.status !== "WIPED_SESSION_REVOKED" &&
        result.status !== "LOCKED_REAUTH_REQUIRED" &&
        result.status !== "STALE_SESSION"
      ) {
        void refreshLocalTrips().catch(() => undefined);
      }
    },
    [refreshLocalTrips]
  );

  const attachAccountRuntime = useCallback(
    async (opened: OpenedAccountStorage): Promise<SyncCoordinator> => {
      await closeActiveStorage();
      activeStorageRef.current = opened;

      const manager = authSessionManagerRef.current;
      if (!manager) {
        throw new Error("AuthSessionManager is not initialized.");
      }

      const coordinator = new SyncCoordinator({
        apiClient,
        authSessionManager: manager,
        store: opened.store,
        deviceId: () => sessionTokenStore.getOrCreateDeviceId(mintUuidV4),
        isOffline: () => isOfflineRef.current,
        onScopeRevoked: async (scopeId) => {
          if (opened.vault.isUnlocked()) {
            await opened.vault.wipeScope(scopeId);
          }
        },
      });
      syncCoordinatorRef.current = coordinator;

      triggerDetachRef.current = coordinator.attachSyncTriggers({
        connectivityMonitor,
        appState: AppState,
        onCycleComplete: (result) => {
          applySyncCycleResult(result);
        },
      });

      return coordinator;
    },
    [
      apiClient,
      applySyncCycleResult,
      closeActiveStorage,
      connectivityMonitor,
      mintUuidV4,
      sessionTokenStore,
    ]
  );

  const authSessionManager = useMemo(() => {
    const manager = new AuthSessionManager({
      authClient,
      apiClient,
      tokenStore: sessionTokenStore,
      fileSystem,
      isOffline: () => isOfflineRef.current,
      generateNonceHex: mintNonceHex,
      getKnownAccountContext: async () => {
        const active = activeStorageRef.current;
        if (!active) {
          return null;
        }
        const profile = await active.store.getAccountProfile();
        return profile
          ? { accountId: profile.accountId, sessionEpoch: profile.sessionEpoch }
          : null;
      },
      onLockProtectedData: async () => {
        await closeActiveStorage();
        clearInMemoryAccountViews();
        if (mountedRef.current) {
          setAuthLockState("LOCKED_REAUTH_REQUIRED");
          setAuthSyncState("LOCKED_REAUTH_REQUIRED");
          setSessionPhase("LOCKED_REAUTH_REQUIRED");
        }
      },
      onWipeAccountData: async (targetAccountId, reason) => {
        const current = activeStorageRef.current;
        const isCurrent = current?.accountId === targetAccountId;
        if (wipeAccountStorageOverride) {
          if (isCurrent) {
            await closeActiveStorage();
          }
          await wipeAccountStorageOverride(targetAccountId, reason);
          return;
        }
        const targetVault =
          isCurrent && current
            ? current.vault
            : new EncryptedAccountVault(fileSystem, targetAccountId, keyVault, cipher);
        await targetVault.wipeAccount(reason, {
          onCloseDb: async () => {
            if (isCurrent) {
              await closeActiveStorage();
            }
          },
        });
      },
      onAfterWipeCleared: async (reason) => {
        clearInMemoryAccountViews();
        if (mountedRef.current) {
          setAuthLockState("READY");
          setAuthSyncState("AUTHENTICATED");
          setSessionPhase("SIGNED_OUT");
          if (reason === "REMOTE_SESSION_REVOKED") {
            setAuthNotice("REVOKED_SESSION");
          }
        }
      },
      onAccountSessionReady: async ({ bootstrap, outcome }) => {
        queryClient.clear();
        let storage = activeStorageRef.current;
        if (
          !storage ||
          storage.accountId !== bootstrap.account_id ||
          outcome === "WIPED_EPOCH_ADVANCED" ||
          outcome === "ACCOUNT_SWITCHED_AND_WIPED" ||
          outcome === "WIPED_AND_REINITIALIZED"
        ) {
          storage = await openAccountStorage(bootstrap.account_id);
          await attachAccountRuntime(storage);
        }
        await storage.store.saveAccountProfile(bootstrap);
        await storage.store.setAuthState("AUTHENTICATED");
        if (mountedRef.current) {
          setAuthLockState("READY");
          setAuthSyncState("AUTHENTICATED");
          setSessionPhase("AUTHENTICATED");
        }
        await refreshLocalTrips();
      },
    });
    authSessionManagerRef.current = manager;
    return manager;
  }, [
    apiClient,
    attachAccountRuntime,
    authClient,
    cipher,
    clearInMemoryAccountViews,
    closeActiveStorage,
    fileSystem,
    keyVault,
    mintNonceHex,
    openAccountStorage,
    queryClient,
    refreshLocalTrips,
    sessionTokenStore,
    wipeAccountStorageOverride,
  ]);

  // Listen for travelpartner://auth/callback recovery deep links (transient RAM token only).
  useEffect(() => {
    let active = true;
    const handleUrl = (url: string | null): void => {
      if (!active || !url) {
        return;
      }
      const parsed = parseAuthCallbackUrl(url, config.authRedirectUrl);
      if (parsed.kind === "SESSION" && parsed.type === "recovery" && parsed.accessToken) {
        setRecoveryAccessToken(parsed.accessToken);
      }
    };

    if (typeof Linking.getInitialURL === "function") {
      Linking.getInitialURL()
        .then(handleUrl)
        .catch(() => undefined);
    }
    const sub =
      typeof Linking.addEventListener === "function"
        ? Linking.addEventListener("url", (event) => handleUrl(event.url))
        : null;

    return () => {
      active = false;
      sub?.remove();
    };
  }, [config.authRedirectUrl]);

  // Connectivity monitor subscription + locked-session reconnect resolution.
  useEffect(() => {
    let active = true;
    let hasSubscriptionEvent = false;

    const unsubscribe = connectivityMonitor.subscribe((nextOffline) => {
      if (!active) {
        return;
      }
      hasSubscriptionEvent = true;
      setIsOffline(nextOffline);
      if (!nextOffline) {
        void authSessionManager
          .isProtectedDataLocked()
          .then((locked) => {
            if (active && locked) {
              return authSessionManager.resolveLockedSessionStatus();
            }
            return undefined;
          })
          .catch(() => undefined);
      }
    });

    connectivityMonitor
      .isCurrentlyOffline()
      .then((offlineNow) => {
        if (active && !hasSubscriptionEvent) {
          setIsOffline(offlineNow);
        }
      })
      .catch(() => undefined);

    const appStateSub =
      typeof AppState.addEventListener === "function"
        ? AppState.addEventListener("change", (nextState) => {
            if (!active || nextState !== "active" || isOfflineRef.current) {
              return;
            }
            void authSessionManager
              .isProtectedDataLocked()
              .then((locked) => {
                if (active && locked) {
                  return authSessionManager.resolveLockedSessionStatus();
                }
                return undefined;
              })
              .catch(() => undefined);
          })
        : null;

    return () => {
      active = false;
      unsubscribe();
      appStateSub?.remove();
    };
  }, [authSessionManager, connectivityMonitor, setIsOffline]);

  // Strict fail-closed cold-launch boot order (plan v1.5 §5.1):
  // Step A (pending wipes) -> Step A.5 (pending credential cleanup) -> Step B (auth_lock_marker) -> Step C (DB open).
  useEffect(() => {
    let active = true;
    setAuthLockState("CHECKING");
    setSessionPhase("CHECKING");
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

        // Only open per-account encrypted SQLCipher storage when a persisted session account exists.
        if (isSessionTokenStore(tokenStore)) {
          const activeAccountId = await sessionTokenStore.getActiveAccountId();
          const [accessToken, refreshToken] = await Promise.all([
            sessionTokenStore.getAccessToken(),
            sessionTokenStore.getRefreshToken(),
          ]);
          if (activeAccountId && (accessToken || refreshToken)) {
            const opened = await openAccountStorage(activeAccountId);
            if (!active) {
              opened.vault.lock();
              await opened.db.closeAsync().catch(() => undefined);
              return;
            }
            const coordinator = await attachAccountRuntime(opened);
            await refreshLocalTrips();
            if (active) {
              setSessionPhase("AUTHENTICATED");
            }
            if (!isOfflineRef.current) {
              void coordinator.syncOnce({ trigger: "foreground" }).then((res) => {
                if (active) {
                  applySyncCycleResult(res);
                }
              });
            }
            return;
          }
        }
        if (active) {
          setSessionPhase("SIGNED_OUT");
        }
      },
    })
      .then((result) => {
        if (!active) {
          return;
        }
        setSecurityBootstrap(result);
        setAuthLockState(result.status);
        if (result.status === "LOCKED_REAUTH_REQUIRED") {
          clearInMemoryAccountViews();
          setAuthSyncState("LOCKED_REAUTH_REQUIRED");
          setSessionPhase("LOCKED_REAUTH_REQUIRED");
          if (result.hasExpiredAccessTokenForStatusCheck && !isOfflineRef.current) {
            void authSessionManager.resolveLockedSessionStatus().catch(() => undefined);
          }
        }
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
        setSessionPhase("BOOTSTRAP_ERROR");
      });

    return () => {
      active = false;
      void localDb.close();
    };
  }, [
    applySyncCycleResult,
    attachAccountRuntime,
    authSessionManager,
    clearInMemoryAccountViews,
    fileSystem,
    keyVault,
    localDb,
    openAccountStorage,
    refreshLocalTrips,
    sessionTokenStore,
    tokenStore,
  ]);

  const syncNow = useCallback(
    async (options: SyncOnceOptions = {}): Promise<SyncCycleResult | null> => {
      const coordinator = syncCoordinatorRef.current;
      if (!coordinator) {
        return null;
      }
      setIsSyncing(true);
      try {
        const result = await coordinator.syncOnce(options);
        if (mountedRef.current) {
          setLastSyncResult(result);
          if (result.status === "REAUTH_REQUIRED") {
            setAuthSyncState("REAUTH_REQUIRED");
          } else if (result.status === "UPGRADE_REQUIRED") {
            setProtocolState("UPGRADE_REQUIRED");
          } else if (result.status === "OK") {
            setAuthSyncState("AUTHENTICATED");
            setProtocolState("OK");
          }
        }
        if (
          result.status !== "WIPED_SESSION_REVOKED" &&
          result.status !== "LOCKED_REAUTH_REQUIRED" &&
          result.status !== "STALE_SESSION"
        ) {
          await refreshLocalTrips();
        }
        return result;
      } finally {
        if (mountedRef.current) {
          setIsSyncing(false);
        }
      }
    },
    [refreshLocalTrips]
  );

  const resolveDeviceMeta = useCallback(async () => {
    const devId = await sessionTokenStore.getOrCreateDeviceId(mintUuidV4);
    const label =
      deviceLabel ??
      (Platform.OS === "android"
        ? "Android Device"
        : Platform.OS === "ios"
          ? "iOS Device"
          : "TravelPartner Mobile");
    return { device_id: devId, device_label: label };
  }, [deviceLabel, mintUuidV4, sessionTokenStore]);

  const signInWithPassword = useCallback(
    async (input: {
      readonly email: string;
      readonly password: string;
    }): Promise<PostReauthBootstrapResult> => {
      const tokens = await authClient.signInWithPassword(input);
      const deviceMeta = await resolveDeviceMeta();
      const result = await authSessionManager.completeSignInBootstrap({
        tokens,
        requestBody: deviceMeta,
      });
      if (mountedRef.current) {
        setAuthNotice(null);
      }
      if (!isOfflineRef.current) {
        void syncNow({ force: true, trigger: "manual" }).catch(() => undefined);
      }
      return result;
    },
    [authClient, authSessionManager, resolveDeviceMeta, syncNow]
  );

  const signUpWithPassword = useCallback(
    async (input: { readonly email: string; readonly password: string }) => {
      const res = await authClient.signUp(input);
      if (res.status === "EMAIL_CONFIRMATION_REQUIRED") {
        return res;
      }
      const deviceMeta = await resolveDeviceMeta();
      const result = await authSessionManager.completeSignInBootstrap({
        tokens: res.session,
        requestBody: deviceMeta,
      });
      if (mountedRef.current) {
        setAuthNotice(null);
      }
      if (!isOfflineRef.current) {
        void syncNow({ force: true, trigger: "manual" }).catch(() => undefined);
      }
      return { status: "AUTHENTICATED" as const, result };
    },
    [authClient, authSessionManager, resolveDeviceMeta, syncNow]
  );

  const requestPasswordRecovery = useCallback(
    async (email: string): Promise<void> => {
      await authClient.recoverPassword({ email });
    },
    [authClient]
  );

  const completePasswordReset = useCallback(
    async (input: { readonly accessToken: string; readonly newPassword: string }): Promise<void> => {
      await authClient.updatePassword(input);
      if (mountedRef.current) {
        setRecoveryAccessToken(null);
        setAuthNotice("PASSWORD_UPDATED");
      }
    },
    [authClient]
  );

  const retryLockedSessionStatus = useCallback(async (): Promise<LockedSessionResolution> => {
    return authSessionManager.resolveLockedSessionStatus();
  }, [authSessionManager]);

  const logoutCurrentDevice = useCallback(async (): Promise<void> => {
    await authSessionManager.logoutCurrentDevice();
  }, [authSessionManager]);

  const revokeAllSessionsAndLogout = useCallback(async (): Promise<RevokeAllOutcome> => {
    return authSessionManager.revokeAllSessionsAndLogout();
  }, [authSessionManager]);

  const createTripLocalFirst = useCallback(
    async (
      input: CreateTripLocalInput
    ): Promise<{ readonly tripId: string; readonly operationId: string }> => {
      const active = activeStorageRef.current;
      if (!active) {
        throw new Error("Encrypted account storage is not unlocked.");
      }
      const tripId = await mintUuidV4();
      const operationId = await mintUuidV4();
      await active.store.queueCreateTrip({
        operationId,
        tripId,
        title: input.title.trim(),
        destinationSummary: input.destinationSummary.trim(),
        notes: input.notes ?? "",
        baseCurrency: input.baseCurrency?.trim().toUpperCase(),
        expectedTravelers: input.expectedTravelers,
        startTimezone: input.startTimezone ?? null,
        endTimezone: input.endTimezone ?? null,
        startAtUtc: input.startAtUtc ?? null,
        endAtUtc: input.endAtUtc ?? null,
        clientCreatedAtIso: new Date().toISOString(),
      });
      await refreshLocalTrips();
      if (!isOfflineRef.current) {
        void syncNow({ trigger: "mutation" }).catch(() => undefined);
      }
      return { tripId, operationId };
    },
    [mintUuidV4, refreshLocalTrips, syncNow]
  );

  const updateTripLocalFirst = useCallback(
    async (
      tripId: string,
      patch: SyncTripCommandPayloadDto
    ): Promise<{ readonly operationId: string }> => {
      const active = activeStorageRef.current;
      if (!active) {
        throw new Error("Encrypted account storage is not unlocked.");
      }
      const operationId = await mintUuidV4();
      await active.store.queueUpdateTrip({
        operationId,
        tripId,
        patch,
        clientCreatedAtIso: new Date().toISOString(),
      });
      await refreshLocalTrips();
      if (!isOfflineRef.current) {
        void syncNow({ trigger: "mutation" }).catch(() => undefined);
      }
      return { operationId };
    },
    [mintUuidV4, refreshLocalTrips, syncNow]
  );

  const deleteTripLocalFirst = useCallback(
    async (tripId: string): Promise<{ readonly operationId: string }> => {
      const active = activeStorageRef.current;
      if (!active) {
        throw new Error("Encrypted account storage is not unlocked.");
      }
      const operationId = await mintUuidV4();
      await active.store.queueDeleteTrip({
        operationId,
        tripId,
        clientCreatedAtIso: new Date().toISOString(),
      });
      await refreshLocalTrips();
      if (!isOfflineRef.current) {
        void syncNow({ trigger: "mutation" }).catch(() => undefined);
      }
      return { operationId };
    },
    [mintUuidV4, refreshLocalTrips, syncNow]
  );

  const resolveConflictKeepServer = useCallback(
    async (operationId: string): Promise<void> => {
      const active = activeStorageRef.current;
      if (!active) {
        throw new Error("Encrypted account storage is not unlocked.");
      }
      await active.store.resolveConflictKeepServer(operationId);
      await refreshLocalTrips();
      if (!isOfflineRef.current) {
        void syncNow({ trigger: "mutation" }).catch(() => undefined);
      }
    },
    [refreshLocalTrips, syncNow]
  );

  const resolveConflictKeepLocalAsNewEdit = useCallback(
    async (operationId: string, updatedPayload?: SyncTripCommandPayloadDto): Promise<void> => {
      const active = activeStorageRef.current;
      if (!active) {
        throw new Error("Encrypted account storage is not unlocked.");
      }
      const replacementOperationId = await mintUuidV4();
      await active.store.resolveConflictKeepLocalAsNewEdit({
        operationId,
        replacementOperationId,
        clientCreatedAtIso: new Date().toISOString(),
        updatedPayload,
      });
      await refreshLocalTrips();
      if (!isOfflineRef.current) {
        void syncNow({ trigger: "mutation" }).catch(() => undefined);
      }
    },
    [mintUuidV4, refreshLocalTrips, syncNow]
  );

  const fetchAccountSessions = useCallback(async () => {
    return authSessionManager.executeAuthorizedApiCall((accessToken) =>
      apiClient.listAccountSessions(accessToken)
    );
  }, [apiClient, authSessionManager]);

  const revokeRemoteAccountSession = useCallback(
    async (sessionId: string) => {
      return authSessionManager.executeAuthorizedApiCall((accessToken) =>
        apiClient.revokeAccountSession(sessionId, accessToken)
      );
    },
    [apiClient, authSessionManager]
  );

  const clearAuthNotice = useCallback(() => {
    setAuthNotice(null);
  }, []);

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
      sessionPhase,
      authSyncState,
      protocolState,
      accountProfile,
      trips,
      conflicts,
      lastSyncedAt,
      isSyncing,
      lastSyncResult,
      authNotice,
      clearAuthNotice,
      recoveryAccessToken,
      setRecoveryAccessToken,
      authSessionManager,
      signInWithPassword,
      signUpWithPassword,
      requestPasswordRecovery,
      completePasswordReset,
      retryLockedSessionStatus,
      logoutCurrentDevice,
      revokeAllSessionsAndLogout,
      refreshLocalTrips,
      syncNow,
      createTripLocalFirst,
      updateTripLocalFirst,
      deleteTripLocalFirst,
      resolveConflictKeepServer,
      resolveConflictKeepLocalAsNewEdit,
      fetchAccountSessions,
      revokeRemoteAccountSession,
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
      sessionPhase,
      authSyncState,
      protocolState,
      accountProfile,
      trips,
      conflicts,
      lastSyncedAt,
      isSyncing,
      lastSyncResult,
      authNotice,
      clearAuthNotice,
      recoveryAccessToken,
      authSessionManager,
      signInWithPassword,
      signUpWithPassword,
      requestPasswordRecovery,
      completePasswordReset,
      retryLockedSessionStatus,
      logoutCurrentDevice,
      revokeAllSessionsAndLogout,
      refreshLocalTrips,
      syncNow,
      createTripLocalFirst,
      updateTripLocalFirst,
      deleteTripLocalFirst,
      resolveConflictKeepServer,
      resolveConflictKeepLocalAsNewEdit,
      fetchAccountSessions,
      revokeRemoteAccountSession,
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
