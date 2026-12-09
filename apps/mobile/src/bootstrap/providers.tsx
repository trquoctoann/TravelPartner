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

import {
  clearPendingRecoveryToken,
  getPendingRecoveryToken,
  handleAuthCallbackIntentUrl,
  setPendingRecoveryToken,
  subscribePendingRecoveryToken,
} from "../features/auth/recoveryBridge";
import { mobileI18n } from "../i18n";
import {
  createTravelPartnerApiClient,
  type SearchPlacesQuery,
  type TravelPartnerApiClient,
} from "../platform/api/client";
import type {
  AccountSessionListResponseDto,
  CandidateRouteImpactPreviewResponseDto,
  MaterializationPreviewResponseDto,
  PlaceSearchResponseDto,
  PreviewMaterializeDatesRequestDto,
  ReverseGeocodeRequestDto,
  ReverseGeocodeResponseDto,
  RevokeSessionResponseDto,
  RoutingEstimateRequestDto,
  RoutingEstimateResponseDto,
  StructureImpactPreviewResponseDto,
  SyncEntityType,
  SyncTripCommandPayloadDto,
} from "../platform/api/errors";
import {
  type AuthProviderClient,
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
import {
  AndroidNativeAeadCipher,
  type HardwareKeystoreCapabilityReport,
  inspectAndroidHardwareKeystore,
} from "../platform/security/nativeCrypto";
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
import { tripScopeId } from "../platform/sync/cursor";
import type {
  OfflineCandidateStructureResult,
  OfflineTripPlanStructureResult,
} from "../platform/sync/offlineStructure";
import {
  type LocalAccountProfile,
  type PendingOperationRecord,
  type SyncAuthState,
  type SyncCommandType,
  type SyncConflictRecord,
  type SyncProtocolState,
  SyncStore,
  TripStateGuardError,
  type VisibleEntityOverlay,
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
  readonly refreshConnectivity: () => Promise<boolean>;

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
  readonly clearRecoveryAccessToken: () => void;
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

  // R1.1 local-first SQLCipher read overlays & mutation queue (strictly local SQLCipher SSoT)
  readonly localDataRevision: number;
  readonly mintUuidV4: () => Promise<string>;
  readonly loadTripCandidateRoutes: (tripId: string) => Promise<readonly VisibleEntityOverlay[]>;
  readonly loadCandidateRoute: (routeId: string) => Promise<VisibleEntityOverlay | null>;
  readonly loadTripPlan: (tripId: string) => Promise<VisibleEntityOverlay | null>;
  readonly loadTripBudget: (tripId: string) => Promise<VisibleEntityOverlay | null>;
  readonly loadTripWishlist: (tripId: string) => Promise<readonly VisibleEntityOverlay[]>;
  readonly loadLocalPlaces: () => Promise<readonly VisibleEntityOverlay[]>;
  readonly loadPendingOperation: (operationId: string) => Promise<PendingOperationRecord | null>;
  readonly queueR11CommandLocalFirst: (params: {
    readonly commandType: SyncCommandType;
    readonly entityType?: SyncEntityType;
    readonly entityId?: string;
    readonly tripId?: string;
    readonly scopeId?: string;
    readonly baseVersion?: number | null;
    readonly payload: Record<string, unknown>;
    readonly skipAutoSync?: boolean;
  }) => Promise<{ readonly entityId: string; readonly operationId: string }>;
  readonly queueCandidateRouteStructureLocalFirst: (params: {
    readonly routeId: string;
    readonly command: Readonly<Record<string, unknown>>;
    readonly decisions?: Readonly<Record<string, unknown>>;
    readonly ruleSetVersion?: string;
    readonly onlinePreviewToken?: string | null;
  }) => Promise<{
    readonly operationId: string;
    readonly evaluation: OfflineCandidateStructureResult;
  }>;
  readonly queueTripPlanStructureLocalFirst: (params: {
    readonly planId: string;
    readonly command: Readonly<Record<string, unknown>>;
    readonly decisions?: Readonly<Record<string, unknown>>;
    readonly ruleSetVersion?: string;
    readonly onlinePreviewToken?: string | null;
    readonly expectedVersions?: Readonly<Record<string, number>>;
  }) => Promise<{
    readonly operationId: string;
    readonly evaluation: OfflineTripPlanStructureResult;
  }>;
  readonly resolveRepreviewReapplyLocalFirst: (params: {
    readonly operationId: string;
    readonly updatedCommand?: Readonly<Record<string, unknown>>;
    readonly updatedDecisions?: Readonly<Record<string, unknown>>;
    readonly updatedResolutions?: Readonly<Record<string, unknown>>;
    readonly confirmHardBookingNeedsReview?: boolean;
    readonly updatedPreviewInputHash?: string;
    readonly updatedPreviewToken?: string | null;
    readonly updatedRuleSetVersion?: string;
    readonly updatedBaseVersion?: number;
    readonly updatedExpectedVersions?: Readonly<Record<string, number>>;
  }) => Promise<void>;
  readonly resolveRepreviewDiscardLocalFirst: (operationId: string) => Promise<void>;

  // R1.1 authorized transient online endpoints (strictly non-domain-cache queries/previews)
  readonly searchPlacesOnline: (
    query: SearchPlacesQuery
  ) => Promise<AuthorizedApiCallOutcome<PlaceSearchResponseDto>>;
  readonly reverseGeocodeOnline: (
    body: ReverseGeocodeRequestDto
  ) => Promise<AuthorizedApiCallOutcome<ReverseGeocodeResponseDto>>;
  readonly estimateTransitDurationOnline: (
    body: RoutingEstimateRequestDto
  ) => Promise<AuthorizedApiCallOutcome<RoutingEstimateResponseDto>>;
  readonly previewCandidateRouteStructureOnline: (
    tripId: string,
    routeId: string,
    command: Record<string, unknown>
  ) => Promise<AuthorizedApiCallOutcome<CandidateRouteImpactPreviewResponseDto>>;
  readonly previewTripPlanStructureOnline: (
    tripId: string,
    command: Record<string, unknown>
  ) => Promise<AuthorizedApiCallOutcome<StructureImpactPreviewResponseDto>>;
  readonly previewMaterializeTripDatesOnline: (
    tripId: string,
    body: PreviewMaterializeDatesRequestDto
  ) => Promise<AuthorizedApiCallOutcome<MaterializationPreviewResponseDto>>;

  // Online trusted-session actions
  readonly fetchAccountSessions: () => Promise<
    AuthorizedApiCallOutcome<AccountSessionListResponseDto>
  >;
  readonly revokeRemoteAccountSession: (
    sessionId: string
  ) => Promise<AuthorizedApiCallOutcome<RevokeSessionResponseDto>>;
  readonly inspectHardwareKeystore: () => Promise<HardwareKeystoreCapabilityReport>;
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
  readonly inspectHardwareKeystore?: () => Promise<HardwareKeystoreCapabilityReport>;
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
  inspectHardwareKeystore: inspectHardwareKeystoreOverride,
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
  const inspectHardwareKeystore = useMemo<() => Promise<HardwareKeystoreCapabilityReport>>(
    () => inspectHardwareKeystoreOverride ?? (() => inspectAndroidHardwareKeystore()),
    [inspectHardwareKeystoreOverride]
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
  const retryTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const runtimeAttachmentSeqRef = useRef<number>(0);
  const appStateRef = useRef<string>(
    typeof AppState.currentState === "string" && AppState.currentState.length > 0
      ? AppState.currentState
      : "active"
  );

  const cancelPendingRetry = useCallback((): void => {
    if (retryTimerRef.current !== null) {
      clearTimeout(retryTimerRef.current);
      retryTimerRef.current = null;
    }
  }, []);

  const setIsOffline = useCallback(
    (nextOffline: boolean): void => {
      isOfflineRef.current = nextOffline;
      if (nextOffline) {
        cancelPendingRetry();
      }
      setIsOfflineState(nextOffline);
    },
    [cancelPendingRetry]
  );

  const refreshConnectivity = useCallback(async (): Promise<boolean> => {
    try {
      const offlineNow = await connectivityMonitor.isCurrentlyOffline();
      if (mountedRef.current) {
        setIsOffline(offlineNow);
      } else {
        isOfflineRef.current = offlineNow;
      }
      return offlineNow;
    } catch {
      return isOfflineRef.current;
    }
  }, [connectivityMonitor, setIsOffline]);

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
  const [localDataRevision, setLocalDataRevision] = useState<number>(0);
  const [lastSyncedAt, setLastSyncedAt] = useState<string | null>(null);
  const [isSyncing, setIsSyncing] = useState<boolean>(false);
  const [lastSyncResult, setLastSyncResult] = useState<SyncCycleResult | null>(null);
  const [authNotice, setAuthNotice] = useState<AuthNoticeKind>(null);
  const [recoveryAccessToken, setRecoveryAccessTokenState] = useState<string | null>(() =>
    getPendingRecoveryToken()
  );

  const setRecoveryAccessToken = useCallback((token: string | null): void => {
    setPendingRecoveryToken(token);
    if (mountedRef.current) {
      setRecoveryAccessTokenState(getPendingRecoveryToken());
    }
  }, []);

  const clearRecoveryAccessToken = useCallback((): void => {
    clearPendingRecoveryToken();
    if (mountedRef.current) {
      setRecoveryAccessTokenState(null);
    }
  }, []);

  const mountedRef = useRef(true);
  const activeStorageRef = useRef<OpenedAccountStorage | null>(null);
  const syncCoordinatorRef = useRef<SyncCoordinator | null>(null);
  const triggerDetachRef = useRef<{ detach(): void } | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      runtimeAttachmentSeqRef.current += 1;
      cancelPendingRetry();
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
  }, [cancelPendingRetry, queryClient]);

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
    runtimeAttachmentSeqRef.current += 1;
    cancelPendingRetry();
    triggerDetachRef.current?.detach();
    triggerDetachRef.current = null;
    syncCoordinatorRef.current = null;
    const current = activeStorageRef.current;
    activeStorageRef.current = null;
    if (current) {
      current.vault.lock();
      await current.db.closeAsync().catch(() => undefined);
    }
  }, [cancelPendingRetry]);

  const clearInMemoryAccountViews = useCallback((): void => {
    queryClient.clear();
    if (!mountedRef.current) {
      return;
    }
    setAccountProfile(null);
    setTrips([]);
    setConflicts([]);
    setLocalDataRevision((prev) => prev + 1);
    setLastSyncedAt(null);
    setLastSyncResult(null);
    setProtocolState("OK");
  }, [queryClient]);

  const enterLockedProtectedState = useCallback(async (): Promise<void> => {
    cancelPendingRetry();
    clearInMemoryAccountViews();
    if (mountedRef.current) {
      setAuthLockState("LOCKED_REAUTH_REQUIRED");
      setAuthSyncState("LOCKED_REAUTH_REQUIRED");
      setSessionPhase("LOCKED_REAUTH_REQUIRED");
    }
    await closeActiveStorage();
  }, [cancelPendingRetry, clearInMemoryAccountViews, closeActiveStorage]);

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
    setLocalDataRevision((prev) => prev + 1);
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

  const applySyncCycleResultRef = useRef<
    ((result: SyncCycleResult, attachmentSeq: number) => void) | null
  >(null);

  const scheduleRetryIfNeeded = useCallback(
    async (result: SyncCycleResult, attachmentSeq: number): Promise<void> => {
      cancelPendingRetry();
      const shouldSchedule =
        result.status === "RETRY_LATER" ||
        (result.status === "OFFLINE" && result.retryAfterSeconds !== undefined);
      if (
        !shouldSchedule ||
        !mountedRef.current ||
        attachmentSeq !== runtimeAttachmentSeqRef.current ||
        isOfflineRef.current ||
        appStateRef.current !== "active"
      ) {
        return;
      }

      const active = activeStorageRef.current;
      const coordinator = syncCoordinatorRef.current;
      if (!active || !coordinator) {
        return;
      }

      let delayMs = Math.max(1_000, (result.retryAfterSeconds ?? 1) * 1_000);
      try {
        const backoff = await active.store.getBackoffState();
        if (backoff.nextRetryAtMs !== null) {
          delayMs = Math.max(0, backoff.nextRetryAtMs - Date.now());
        }
      } catch {
        // Fall back to result.retryAfterSeconds when store backoff cannot be read.
      }

      if (
        !mountedRef.current ||
        attachmentSeq !== runtimeAttachmentSeqRef.current ||
        isOfflineRef.current ||
        appStateRef.current !== "active" ||
        activeStorageRef.current !== active ||
        syncCoordinatorRef.current !== coordinator
      ) {
        return;
      }

      cancelPendingRetry();
      retryTimerRef.current = setTimeout(() => {
        retryTimerRef.current = null;
        if (
          !mountedRef.current ||
          attachmentSeq !== runtimeAttachmentSeqRef.current ||
          isOfflineRef.current ||
          appStateRef.current !== "active" ||
          syncCoordinatorRef.current !== coordinator
        ) {
          return;
        }
        void coordinator
          .syncOnce({ trigger: "backoff" })
          .then((retryResult) => {
            if (mountedRef.current && attachmentSeq === runtimeAttachmentSeqRef.current) {
              applySyncCycleResultRef.current?.(retryResult, attachmentSeq);
            }
          })
          .catch(() => undefined);
      }, delayMs);
    },
    [cancelPendingRetry]
  );

  const applySyncCycleResult = useCallback(
    (result: SyncCycleResult, attachmentSeq: number): void => {
      if (!mountedRef.current || attachmentSeq !== runtimeAttachmentSeqRef.current) {
        return;
      }
      if (result.status === "LOCKED_REAUTH_REQUIRED") {
        void enterLockedProtectedState();
        return;
      }
      if (result.status === "WIPED_SESSION_REVOKED" || result.status === "STALE_SESSION") {
        cancelPendingRetry();
        return;
      }

      setLastSyncResult(result);
      if (result.status === "REAUTH_REQUIRED") {
        cancelPendingRetry();
        setAuthSyncState("REAUTH_REQUIRED");
      } else if (result.status === "UPGRADE_REQUIRED") {
        cancelPendingRetry();
        setProtocolState("UPGRADE_REQUIRED");
      } else if (result.status === "OK") {
        cancelPendingRetry();
        setAuthSyncState("AUTHENTICATED");
        setProtocolState("OK");
      } else {
        void scheduleRetryIfNeeded(result, attachmentSeq);
      }

      void refreshLocalTrips().catch(() => undefined);
    },
    [cancelPendingRetry, enterLockedProtectedState, refreshLocalTrips, scheduleRetryIfNeeded]
  );
  applySyncCycleResultRef.current = applySyncCycleResult;

  const attachAccountRuntime = useCallback(
    async (opened: OpenedAccountStorage): Promise<SyncCoordinator> => {
      await closeActiveStorage();
      const attachmentSeq = runtimeAttachmentSeqRef.current + 1;
      runtimeAttachmentSeqRef.current = attachmentSeq;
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

      // AppState foreground transitions are handled in the single AppProviders listener below
      // so connectivity refresh, locked-session checks, and syncOnce run once per resume.
      triggerDetachRef.current = coordinator.attachSyncTriggers({
        connectivityMonitor,
        onConnectivityResolved: (offlineNow) => {
          if (mountedRef.current) {
            setIsOffline(offlineNow);
          } else {
            isOfflineRef.current = offlineNow;
          }
        },
        onCycleComplete: (result) => {
          applySyncCycleResult(result, attachmentSeq);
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
      setIsOffline,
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
        await enterLockedProtectedState();
      },
      onWipeAccountData: async (targetAccountId, reason) => {
        const current = activeStorageRef.current;
        const isCurrent = current?.accountId === targetAccountId;
        // Hide protected UI and close active storage BEFORE potentially failing wipe/cleanup so
        // a revocation or logout failure can never leave cached private Trips visible.
        await enterLockedProtectedState();
        if (wipeAccountStorageOverride) {
          await wipeAccountStorageOverride(targetAccountId, reason);
          return;
        }
        const targetVault =
          isCurrent && current
            ? current.vault
            : new EncryptedAccountVault(fileSystem, targetAccountId, keyVault, cipher);
        await targetVault.wipeAccount(reason);
      },
      onAfterWipeCleared: async (reason) => {
        cancelPendingRetry();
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
    cancelPendingRetry,
    cipher,
    clearInMemoryAccountViews,
    enterLockedProtectedState,
    fileSystem,
    keyVault,
    mintNonceHex,
    openAccountStorage,
    queryClient,
    refreshLocalTrips,
    sessionTokenStore,
    wipeAccountStorageOverride,
  ]);

  // Listen for travelpartner://auth/callback recovery deep links & sync with transient RAM bridge.
  useEffect(() => {
    let active = true;
    const unsubscribeBridge = subscribePendingRecoveryToken((token) => {
      if (active) {
        setRecoveryAccessTokenState(token);
      }
    });
    setRecoveryAccessTokenState(getPendingRecoveryToken());

    const handleUrl = (url: string | null): void => {
      if (!active || !url) {
        return;
      }
      handleAuthCallbackIntentUrl(url, config.authRedirectUrl);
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
      unsubscribeBridge();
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
            appStateRef.current = nextState;
            if (nextState !== "active") {
              cancelPendingRetry();
              return;
            }
            if (!active) {
              return;
            }
            // Always re-query live connectivity on foreground resume rather than trusting a
            // potentially stale cached offline state after a missed native listener event.
            const wasOffline = isOfflineRef.current;
            void refreshConnectivity()
              .then(async (offlineNow): Promise<void> => {
                if (!active || offlineNow) {
                  return;
                }
                const locked = await authSessionManager.isProtectedDataLocked();
                if (!active) {
                  return;
                }
                if (locked) {
                  await authSessionManager.resolveLockedSessionStatus();
                  return;
                }
                const coordinator = syncCoordinatorRef.current;
                const attachmentSeq = runtimeAttachmentSeqRef.current;
                if (coordinator) {
                  const res = await coordinator.syncOnce({
                    force: wasOffline,
                    trigger: wasOffline ? "connectivity" : "foreground",
                  });
                  if (active) {
                    applySyncCycleResultRef.current?.(res, attachmentSeq);
                  }
                }
              })
              .catch(() => undefined);
          })
        : null;

    return () => {
      active = false;
      unsubscribe();
      appStateSub?.remove();
    };
  }, [
    authSessionManager,
    cancelPendingRetry,
    connectivityMonitor,
    refreshConnectivity,
    setIsOffline,
  ]);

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
            const attachmentSeq = runtimeAttachmentSeqRef.current;
            await refreshLocalTrips();
            if (active) {
              setSessionPhase("AUTHENTICATED");
            }
            if (!isOfflineRef.current) {
              void coordinator
                .syncOnce({ trigger: "foreground" })
                .then((res) => {
                  if (active) {
                    applySyncCycleResult(res, attachmentSeq);
                  }
                })
                .catch(() => undefined);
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
      if (options.trigger === "manual" || options.force || isOfflineRef.current) {
        await refreshConnectivity();
      }
      const coordinator = syncCoordinatorRef.current;
      const attachmentSeq = runtimeAttachmentSeqRef.current;
      if (!coordinator) {
        return null;
      }
      cancelPendingRetry();
      setIsSyncing(true);
      try {
        const result = await coordinator.syncOnce(options);
        if (result.status === "LOCKED_REAUTH_REQUIRED") {
          await enterLockedProtectedState();
          return result;
        }
        applySyncCycleResult(result, attachmentSeq);
        if (
          result.status !== "WIPED_SESSION_REVOKED" &&
          result.status !== "STALE_SESSION" &&
          attachmentSeq === runtimeAttachmentSeqRef.current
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
    [
      applySyncCycleResult,
      cancelPendingRetry,
      enterLockedProtectedState,
      refreshConnectivity,
      refreshLocalTrips,
    ]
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
      const offlineNow = await refreshConnectivity();
      if (!offlineNow) {
        void syncNow({ force: true, trigger: "manual" }).catch(() => undefined);
      }
      return result;
    },
    [authClient, authSessionManager, refreshConnectivity, resolveDeviceMeta, syncNow]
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
      const offlineNow = await refreshConnectivity();
      if (!offlineNow) {
        void syncNow({ force: true, trigger: "manual" }).catch(() => undefined);
      }
      return { status: "AUTHENTICATED" as const, result };
    },
    [authClient, authSessionManager, refreshConnectivity, resolveDeviceMeta, syncNow]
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
      clearRecoveryAccessToken();
      if (mountedRef.current) {
        setAuthNotice("PASSWORD_UPDATED");
      }
    },
    [authClient, clearRecoveryAccessToken]
  );

  const retryLockedSessionStatus = useCallback(async (): Promise<LockedSessionResolution> => {
    await refreshConnectivity();
    const resolution = await authSessionManager.resolveLockedSessionStatus();
    if (
      resolution.status === "LOCKED_REAUTH_REQUIRED" ||
      resolution.status === "LOCKED_STATUS_RETRY_PENDING"
    ) {
      await enterLockedProtectedState();
    }
    return resolution;
  }, [authSessionManager, enterLockedProtectedState, refreshConnectivity]);

  const logoutCurrentDevice = useCallback(async (): Promise<void> => {
    try {
      await authSessionManager.logoutCurrentDevice();
    } catch (error) {
      await enterLockedProtectedState();
      throw error;
    }
  }, [authSessionManager, enterLockedProtectedState]);

  const revokeAllSessionsAndLogout = useCallback(async (): Promise<RevokeAllOutcome> => {
    try {
      const result = await authSessionManager.revokeAllSessionsAndLogout();
      if (result.status === "LOCKED_REAUTH_REQUIRED") {
        await enterLockedProtectedState();
      }
      return result;
    } catch (error) {
      await enterLockedProtectedState();
      throw error;
    }
  }, [authSessionManager, enterLockedProtectedState]);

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

  const loadTripCandidateRoutes = useCallback(
    async (tripId: string): Promise<readonly VisibleEntityOverlay[]> => {
      const active = activeStorageRef.current;
      if (!active) {
        return [];
      }
      return active.store.listCandidateRoutesForTrip(tripId);
    },
    []
  );

  const loadCandidateRoute = useCallback(
    async (routeId: string): Promise<VisibleEntityOverlay | null> => {
      const active = activeStorageRef.current;
      if (!active) {
        return null;
      }
      return active.store.getCandidateRoute(routeId);
    },
    []
  );

  const loadTripPlan = useCallback(
    async (tripId: string): Promise<VisibleEntityOverlay | null> => {
      const active = activeStorageRef.current;
      if (!active) {
        return null;
      }
      return active.store.getTripPlanForTrip(tripId);
    },
    []
  );

  const loadTripBudget = useCallback(
    async (tripId: string): Promise<VisibleEntityOverlay | null> => {
      const active = activeStorageRef.current;
      if (!active) {
        return null;
      }
      return active.store.getTripBudgetForTrip(tripId);
    },
    []
  );

  const loadTripWishlist = useCallback(
    async (tripId: string): Promise<readonly VisibleEntityOverlay[]> => {
      const active = activeStorageRef.current;
      if (!active) {
        return [];
      }
      return active.store.listWishlistItemsForTrip(tripId);
    },
    []
  );

  const loadLocalPlaces = useCallback(async (): Promise<readonly VisibleEntityOverlay[]> => {
    const active = activeStorageRef.current;
    if (!active) {
      return [];
    }
    return active.store.listPlaces();
  }, []);

  const loadPendingOperation = useCallback(
    async (operationId: string): Promise<PendingOperationRecord | null> => {
      const active = activeStorageRef.current;
      if (!active) {
        return null;
      }
      return active.store.getPendingOperation(operationId);
    },
    []
  );

  const queueR11CommandLocalFirst = useCallback(
    async (params: {
      readonly commandType: SyncCommandType;
      readonly entityType?: SyncEntityType;
      readonly entityId?: string;
      readonly tripId?: string;
      readonly scopeId?: string;
      readonly baseVersion?: number | null;
      readonly payload: Record<string, unknown>;
      readonly skipAutoSync?: boolean;
    }): Promise<{ readonly entityId: string; readonly operationId: string }> => {
      const active = activeStorageRef.current;
      if (!active) {
        throw new Error("Encrypted account storage is not unlocked.");
      }
      const operationId = await mintUuidV4();
      const entityId = params.entityId ?? (await mintUuidV4());
      const resolvedScopeId =
        params.scopeId ??
        (params.tripId ? tripScopeId(params.tripId) : `account:${active.accountId}`);
      try {
        await active.store.queueCommand({
          operationId,
          commandType: params.commandType,
          entityType: params.entityType,
          entityId,
          scopeId: resolvedScopeId,
          baseVersion: params.baseVersion,
          payload: params.payload,
          clientCreatedAtIso: new Date().toISOString(),
          syncProtocolVersion: 2,
        });
      } catch (error) {
        if (error instanceof TripStateGuardError) {
          await refreshLocalTrips().catch(() => undefined);
        }
        throw error;
      }
      if (!params.skipAutoSync) {
        await refreshLocalTrips();
        if (!isOfflineRef.current) {
          void syncNow({ trigger: "mutation" }).catch(() => undefined);
        }
      }
      return { entityId, operationId };
    },
    [mintUuidV4, refreshLocalTrips, syncNow]
  );

  const queueCandidateRouteStructureLocalFirst = useCallback(
    async (params: {
      readonly routeId: string;
      readonly command: Readonly<Record<string, unknown>>;
      readonly decisions?: Readonly<Record<string, unknown>>;
      readonly ruleSetVersion?: string;
      readonly onlinePreviewToken?: string | null;
    }): Promise<{
      readonly operationId: string;
      readonly evaluation: OfflineCandidateStructureResult;
    }> => {
      const active = activeStorageRef.current;
      if (!active) {
        throw new Error("Encrypted account storage is not unlocked.");
      }
      const operationId = await mintUuidV4();
      let evaluation: OfflineCandidateStructureResult;
      try {
        const queued = await active.store.queueOfflineCandidateRouteStructureChange({
          operationId,
          routeId: params.routeId,
          command: params.command,
          decisions: params.decisions,
          clientCreatedAtIso: new Date().toISOString(),
          ruleSetVersion: params.ruleSetVersion,
          onlinePreviewToken: params.onlinePreviewToken,
        });
        evaluation = queued.evaluation;
      } catch (error) {
        if (error instanceof TripStateGuardError) {
          await refreshLocalTrips().catch(() => undefined);
        }
        throw error;
      }
      await refreshLocalTrips();
      if (!isOfflineRef.current) {
        void syncNow({ trigger: "mutation" }).catch(() => undefined);
      }
      return { operationId, evaluation };
    },
    [mintUuidV4, refreshLocalTrips, syncNow]
  );

  const queueTripPlanStructureLocalFirst = useCallback(
    async (params: {
      readonly planId: string;
      readonly command: Readonly<Record<string, unknown>>;
      readonly decisions?: Readonly<Record<string, unknown>>;
      readonly ruleSetVersion?: string;
      readonly onlinePreviewToken?: string | null;
      readonly expectedVersions?: Readonly<Record<string, number>>;
    }): Promise<{
      readonly operationId: string;
      readonly evaluation: OfflineTripPlanStructureResult;
    }> => {
      const active = activeStorageRef.current;
      if (!active) {
        throw new Error("Encrypted account storage is not unlocked.");
      }
      const operationId = await mintUuidV4();
      const { evaluation } = await active.store.queueOfflineTripPlanStructureChange({
        operationId,
        planId: params.planId,
        command: params.command,
        decisions: params.decisions,
        clientCreatedAtIso: new Date().toISOString(),
        ruleSetVersion: params.ruleSetVersion,
        onlinePreviewToken: params.onlinePreviewToken,
        expectedVersions: params.expectedVersions,
      });
      await refreshLocalTrips();
      if (!isOfflineRef.current) {
        void syncNow({ trigger: "mutation" }).catch(() => undefined);
      }
      return { operationId, evaluation };
    },
    [mintUuidV4, refreshLocalTrips, syncNow]
  );

  const resolveRepreviewReapplyLocalFirst = useCallback(
    async (params: {
      readonly operationId: string;
      readonly updatedCommand?: Readonly<Record<string, unknown>>;
      readonly updatedDecisions?: Readonly<Record<string, unknown>>;
      readonly updatedResolutions?: Readonly<Record<string, unknown>>;
      readonly confirmHardBookingNeedsReview?: boolean;
      readonly updatedPreviewInputHash?: string;
      readonly updatedPreviewToken?: string | null;
      readonly updatedRuleSetVersion?: string;
      readonly updatedBaseVersion?: number;
      readonly updatedExpectedVersions?: Readonly<Record<string, number>>;
    }): Promise<void> => {
      const active = activeStorageRef.current;
      if (!active) {
        throw new Error("Encrypted account storage is not unlocked.");
      }
      const replacementOperationId = await mintUuidV4();
      try {
        await active.store.resolveRepreviewReapply({
          ...params,
          replacementOperationId,
          clientCreatedAtIso: new Date().toISOString(),
        });
      } catch (error) {
        if (error instanceof TripStateGuardError) {
          await refreshLocalTrips().catch(() => undefined);
        }
        throw error;
      }
      await refreshLocalTrips();
      if (!isOfflineRef.current) {
        void syncNow({ trigger: "mutation" }).catch(() => undefined);
      }
    },
    [mintUuidV4, refreshLocalTrips, syncNow]
  );

  const resolveRepreviewDiscardLocalFirst = useCallback(
    async (operationId: string): Promise<void> => {
      const active = activeStorageRef.current;
      if (!active) {
        throw new Error("Encrypted account storage is not unlocked.");
      }
      await active.store.resolveRepreviewDiscard(operationId);
      await refreshLocalTrips();
      if (!isOfflineRef.current) {
        void syncNow({ trigger: "mutation" }).catch(() => undefined);
      }
    },
    [refreshLocalTrips, syncNow]
  );

  const searchPlacesOnline = useCallback(
    async (query: SearchPlacesQuery) => {
      const outcome = await authSessionManager.executeAuthorizedApiCall((accessToken) =>
        apiClient.searchPlaces(query, accessToken)
      );
      if (!outcome.ok && outcome.outcome === "LOCKED_REAUTH_REQUIRED") {
        await enterLockedProtectedState();
      }
      return outcome;
    },
    [apiClient, authSessionManager, enterLockedProtectedState]
  );

  const reverseGeocodeOnline = useCallback(
    async (body: ReverseGeocodeRequestDto) => {
      const outcome = await authSessionManager.executeAuthorizedApiCall((accessToken) =>
        apiClient.reverseGeocodePlace(body, accessToken)
      );
      if (!outcome.ok && outcome.outcome === "LOCKED_REAUTH_REQUIRED") {
        await enterLockedProtectedState();
      }
      return outcome;
    },
    [apiClient, authSessionManager, enterLockedProtectedState]
  );

  const estimateTransitDurationOnline = useCallback(
    async (body: RoutingEstimateRequestDto) => {
      const outcome = await authSessionManager.executeAuthorizedApiCall((accessToken) =>
        apiClient.estimateTransitDuration(body, accessToken)
      );
      if (!outcome.ok && outcome.outcome === "LOCKED_REAUTH_REQUIRED") {
        await enterLockedProtectedState();
      }
      return outcome;
    },
    [apiClient, authSessionManager, enterLockedProtectedState]
  );

  const previewCandidateRouteStructureOnline = useCallback(
    async (tripId: string, routeId: string, command: Record<string, unknown>) => {
      const outcome = await authSessionManager.executeAuthorizedApiCall((accessToken) =>
        apiClient.previewCandidateRouteStructureChange(tripId, routeId, { command }, accessToken)
      );
      if (!outcome.ok && outcome.outcome === "LOCKED_REAUTH_REQUIRED") {
        await enterLockedProtectedState();
      }
      return outcome;
    },
    [apiClient, authSessionManager, enterLockedProtectedState]
  );

  const previewTripPlanStructureOnline = useCallback(
    async (tripId: string, command: Record<string, unknown>) => {
      const outcome = await authSessionManager.executeAuthorizedApiCall((accessToken) =>
        apiClient.previewStructureChange(tripId, { command }, accessToken)
      );
      if (!outcome.ok && outcome.outcome === "LOCKED_REAUTH_REQUIRED") {
        await enterLockedProtectedState();
      }
      return outcome;
    },
    [apiClient, authSessionManager, enterLockedProtectedState]
  );

  const previewMaterializeTripDatesOnline = useCallback(
    async (tripId: string, body: PreviewMaterializeDatesRequestDto) => {
      const outcome = await authSessionManager.executeAuthorizedApiCall((accessToken) =>
        apiClient.previewMaterializeTripDates(tripId, body, accessToken)
      );
      if (!outcome.ok && outcome.outcome === "LOCKED_REAUTH_REQUIRED") {
        await enterLockedProtectedState();
      }
      return outcome;
    },
    [apiClient, authSessionManager, enterLockedProtectedState]
  );

  const fetchAccountSessions = useCallback(async () => {
    const outcome = await authSessionManager.executeAuthorizedApiCall((accessToken) =>
      apiClient.listAccountSessions(accessToken)
    );
    if (!outcome.ok && outcome.outcome === "LOCKED_REAUTH_REQUIRED") {
      await enterLockedProtectedState();
    }
    return outcome;
  }, [apiClient, authSessionManager, enterLockedProtectedState]);

  const revokeRemoteAccountSession = useCallback(
    async (sessionId: string) => {
      const outcome = await authSessionManager.executeAuthorizedApiCall((accessToken) =>
        apiClient.revokeAccountSession(sessionId, accessToken)
      );
      if (!outcome.ok && outcome.outcome === "LOCKED_REAUTH_REQUIRED") {
        await enterLockedProtectedState();
      }
      return outcome;
    },
    [apiClient, authSessionManager, enterLockedProtectedState]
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
      refreshConnectivity,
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
      clearRecoveryAccessToken,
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
      localDataRevision,
      mintUuidV4,
      loadTripCandidateRoutes,
      loadCandidateRoute,
      loadTripPlan,
      loadTripBudget,
      loadTripWishlist,
      loadLocalPlaces,
      loadPendingOperation,
      queueR11CommandLocalFirst,
      queueCandidateRouteStructureLocalFirst,
      queueTripPlanStructureLocalFirst,
      resolveRepreviewReapplyLocalFirst,
      resolveRepreviewDiscardLocalFirst,
      searchPlacesOnline,
      reverseGeocodeOnline,
      estimateTransitDurationOnline,
      previewCandidateRouteStructureOnline,
      previewTripPlanStructureOnline,
      previewMaterializeTripDatesOnline,
      fetchAccountSessions,
      revokeRemoteAccountSession,
      inspectHardwareKeystore,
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
      refreshConnectivity,
      sessionPhase,
      authSyncState,
      protocolState,
      accountProfile,
      trips,
      conflicts,
      localDataRevision,
      lastSyncedAt,
      isSyncing,
      lastSyncResult,
      authNotice,
      clearAuthNotice,
      recoveryAccessToken,
      setRecoveryAccessToken,
      clearRecoveryAccessToken,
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
      mintUuidV4,
      loadTripCandidateRoutes,
      loadCandidateRoute,
      loadTripPlan,
      loadTripBudget,
      loadTripWishlist,
      loadLocalPlaces,
      loadPendingOperation,
      queueR11CommandLocalFirst,
      queueCandidateRouteStructureLocalFirst,
      queueTripPlanStructureLocalFirst,
      resolveRepreviewReapplyLocalFirst,
      resolveRepreviewDiscardLocalFirst,
      searchPlacesOnline,
      reverseGeocodeOnline,
      estimateTransitDurationOnline,
      previewCandidateRouteStructureOnline,
      previewTripPlanStructureOnline,
      previewMaterializeTripDatesOnline,
      fetchAccountSessions,
      revokeRemoteAccountSession,
      inspectHardwareKeystore,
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
