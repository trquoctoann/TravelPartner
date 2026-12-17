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
  DisruptionRecoveryPreviewResponseDto,
  ExecutionPreviewRequestDto,
  MaterializationPreviewResponseDto,
  PlaceSearchResponseDto,
  PreviewMaterializeDatesRequestDto,
  ReverseGeocodeRequestDto,
  ReverseGeocodeResponseDto,
  RevokeSessionResponseDto,
  RippleShiftPreviewResponseDto,
  RoutingEstimateRequestDto,
  RoutingEstimateResponseDto,
  StructureImpactPreviewResponseDto,
  SyncEntityType,
  SyncTripCommandPayloadDto,
  TransportSwitchPreviewResponseDto,
  TripBoundariesPreviewRequestDto,
  TripBoundariesPreviewResponseDto,
  TripCancelPreviewResponseDto,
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
import {
  createNativeRuntimeClockPort,
  type RuntimeClockPort,
} from "../platform/time/nativeClockBridge";
import {
  type LocalTodayProjection,
  type OfflineEffectiveTripStateResult,
  loadConsistentTripEffectiveState,
  loadConsistentTripTodayProjection,
  ScopeAccessRevokedError,
  type TrustedClockEvaluation,
  TrustedClockService,
} from "../platform/time/trustedClock";
import type {
  DisruptionRecoveryPreviewDto,
  DisruptionRecoveryRequestDto,
  PlaceAvailabilityDto,
  PlaceOpeningOverrideDto,
  RippleShiftPreviewDto,
  RippleShiftRequestDto,
  ScheduleConflictEvaluationDto,
  TransportSwitchPreviewDto,
  TransportSwitchRequestDto,
  TravelEstimateDto,
} from "../domain/schedule";
import { type CanonicalTripAlertSettings, tripScopeId } from "../platform/sync/cursor";
import {
  type ClockTrustSnapshot,
  type LocalAtomicQueueResult,
  type LocalTripBoundariesImpact,
  type LocalTripCancelImpact,
  evaluateTripConflictsLocal,
  loadExecutionRecoveryEditor,
  previewExecutionEditorIntent,
  reapplyExecutionEditorIntent,
  type ExecutionEditorIntent,
  previewDisruptionRecoveryLocal,
  previewRippleShiftLocal,
  previewTransportSwitchLocal,
  previewTripBoundariesLocal,
  previewTripCancelLocal,
  queueBookingCancelOffline,
  queueBookingUpsertOffline,
  queueChecklistItemCreateOffline,
  queueChecklistItemDeleteOffline,
  queueChecklistItemSetStatusOffline,
  queueChecklistItemUpdateOffline,
  queueDisruptionApplyOffline,
  queueLodgingDeleteOffline,
  queueLodgingUpsertOffline,
  queueNeedsReviewResolveOffline,
  queueRippleShiftApplyOffline,
  queueScheduleItemCreateOffline,
  previewScheduleItemCreateOffline,
  ExecutionAdapterError,
  previewScheduleItemUpdateOffline,
  queueScheduleItemDeleteOffline,
  queueScheduleItemPinToggleOffline,
  queueScheduleItemSetStatusOffline,
  queueScheduleItemUpdateOffline,
  queueTransportSwitchOffline,
  queueTripActivateOffline,
  queueTripArchiveOffline,
  queueTripCancelOffline,
  queueTripCompleteOffline,
  queueTripRestoreOffline,
  queueTripSettingsUpdateOffline,
  queueTripUpdateBoundariesOffline,
} from "../platform/sync/offlineExecution";
import type {
  OfflineCandidateStructureResult,
  OfflineTripPlanStructureResult,
} from "../platform/sync/offlineStructure";
import {
  type ExecutionOptimisticEffects,
  type LocalAccountProfile,
  type PendingOperationRecord,
  type SyncAuthState,
  type SyncCommandType,
  type SyncConflictRecord,
  type SyncProtocolState,
  SyncStore,
  TripStateGuardError,
  type V3BootstrapStatus,
  type V3ScopedReadResult,
  type VisibleEntityOverlay,
  type VisibleTripView,
} from "../platform/sync/syncStore";
import {
  clearAccountDrafts,
  clearTripPlanningDrafts,
  clearAllAccountDrafts,
  clearDraftsExceptAccount,
} from "../shared/ui/accountDraftStore";
import { travelPartnerTheme } from "../shared/ui/theme";
import {detachDraftRuntime,hydrateDraftCheckpoint,installDraftCheckpoint} from "../shared/ui/draftCheckpoint";
import type { NativeDraftPort } from "../platform/drafts/nativeDraftCheckpoint";
import {DraftUpdateNotice} from "../shared/ui/DraftUpdateNotice";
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
    readonly expectedRouteSelection?: { readonly candidateId:string; readonly candidateData:Readonly<Record<string,unknown>>; readonly planData:Readonly<Record<string,unknown>> | null };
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
    readonly updatedPayload?: Readonly<Record<string, unknown>>;
    readonly updatedExecutionPreImage?: Readonly<Record<string, unknown>>;
    readonly updatedExecutionOptimisticEffects?: ExecutionOptimisticEffects;
  }) => Promise<void>;
  readonly resolveRepreviewDiscardLocalFirst: (operationId: string) => Promise<void>;

  readonly loadExecutionRecoveryEditorLocalFirst: (operationId: string) => ReturnType<typeof loadExecutionRecoveryEditor>;
  readonly previewExecutionEditorLocalFirst: (params: { tripId: string; intent: ExecutionEditorIntent; operationId?: string }) => ReturnType<typeof previewExecutionEditorIntent>;
  readonly queueReviewedRecordLocalFirst: (params: { tripId: string; intent: ExecutionEditorIntent; expectedSourceKey: string; onLocalCommit?: () => void }) => Promise<unknown>;
  readonly reapplyExecutionEditorLocalFirst: (params: { tripId: string; operationId: string; intent: ExecutionEditorIntent; expectedSourceKey: string; onLocalCommit?: () => void }) => Promise<void>;

  // R1.2-B4 single-authority normalized local reads, local/online previews & atomic adapters
  readonly getV3BootstrapStatus: () => Promise<V3BootstrapStatus>;
  readonly loadTripScheduleItems: (
    tripId: string
  ) => Promise<V3ScopedReadResult<readonly VisibleEntityOverlay[]>>;
  readonly loadTripBookings: (
    tripId: string
  ) => Promise<V3ScopedReadResult<readonly VisibleEntityOverlay[]>>;
  readonly loadTripLodgings: (
    tripId: string
  ) => Promise<V3ScopedReadResult<readonly VisibleEntityOverlay[]>>;
  readonly loadTripChecklist: (
    tripId: string
  ) => Promise<V3ScopedReadResult<readonly VisibleEntityOverlay[]>>;
  readonly loadTrashedTrips: () => Promise<readonly VisibleTripView[]>;
  readonly loadTripPendingChanges: (tripId: string) => Promise<readonly PendingOperationRecord[]>;
  readonly loadAllPendingChanges: () => Promise<readonly PendingOperationRecord[]>;
  readonly evaluateTripConflictsLocalFirst: (
    tripId: string,
    deviceTimezone?: string
  ) => Promise<ScheduleConflictEvaluationDto>;
  readonly previewRippleShiftLocalFirst: (params: {
    readonly tripId: string;
    readonly recoveryOperationId?: string;
    readonly request: RippleShiftRequestDto;
    readonly manualTravelEstimates?: readonly TravelEstimateDto[];
    readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
    readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
    readonly deviceTimezone?: string;
  }) => Promise<{ readonly stale: boolean; readonly preview: RippleShiftPreviewDto }>;
  readonly previewDisruptionRecoveryLocalFirst: (params: {
    readonly tripId: string;
    readonly recoveryOperationId?: string;
    readonly request: DisruptionRecoveryRequestDto;
    readonly manualTravelEstimates?: readonly TravelEstimateDto[];
    readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
    readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
    readonly deviceTimezone?: string;
  }) => Promise<{ readonly stale: boolean; readonly preview: DisruptionRecoveryPreviewDto }>;
  readonly previewTransportSwitchLocalFirst: (params: {
    readonly tripId: string;
    readonly recoveryOperationId?: string;
    readonly request: TransportSwitchRequestDto;
    readonly manualTravelEstimates?: readonly TravelEstimateDto[];
    readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
    readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
    readonly deviceTimezone?: string;
  }) => Promise<{ readonly stale: boolean; readonly preview: TransportSwitchPreviewDto }>;
  readonly previewTripCancelLocalFirst: (
    tripId: string,
    nowUtcIso?: string,
    recoveryOperationId?: string
  ) => Promise<{ readonly stale: boolean; readonly impact: LocalTripCancelImpact }>;
  readonly previewTripBoundariesLocalFirst: (
    tripId: string,
    proposed: {
      readonly start_at_utc?: string | null;
      readonly end_at_utc?: string | null;
      readonly start_timezone?: string | null;
      readonly end_timezone?: string | null;
    },
    nowUtcIso?: string,
    recoveryOperationId?: string
  ) => Promise<{ readonly stale: boolean; readonly impact: LocalTripBoundariesImpact }>;
  readonly previewRippleShiftOnline: (
    tripId: string,
    body: ExecutionPreviewRequestDto
  ) => Promise<{ readonly stale: boolean; readonly outcome: AuthorizedApiCallOutcome<RippleShiftPreviewResponseDto> }>;
  readonly previewDisruptionRecoveryOnline: (
    tripId: string,
    body: ExecutionPreviewRequestDto
  ) => Promise<{ readonly stale: boolean; readonly outcome: AuthorizedApiCallOutcome<DisruptionRecoveryPreviewResponseDto> }>;
  readonly previewTransportSwitchOnline: (
    tripId: string,
    body: ExecutionPreviewRequestDto
  ) => Promise<{ readonly stale: boolean; readonly outcome: AuthorizedApiCallOutcome<TransportSwitchPreviewResponseDto> }>;
  readonly previewTripCancelOnline: (
    tripId: string
  ) => Promise<{ readonly stale: boolean; readonly outcome: AuthorizedApiCallOutcome<TripCancelPreviewResponseDto> }>;
  readonly previewTripBoundariesOnline: (
    tripId: string,
    body: TripBoundariesPreviewRequestDto
  ) => Promise<{ readonly stale: boolean; readonly outcome: AuthorizedApiCallOutcome<TripBoundariesPreviewResponseDto> }>;
  readonly previewScheduleItemCreateLocalFirst: (params: {
    readonly tripId: string; readonly itemId: string; readonly payload: Readonly<Record<string, unknown>>;
  }) => ReturnType<typeof previewScheduleItemCreateOffline>;
  readonly queueScheduleItemCreateLocalFirst: (params: {
    readonly tripId: string;
    readonly itemId?: string;
    readonly expectedSourceKey?: string;
    readonly payload: Readonly<Record<string, unknown>>;
    readonly skipAutoSync?: boolean;
    readonly onLocalCommit?: () => void;
  }) => Promise<LocalAtomicQueueResult<{ readonly conflicts: ScheduleConflictEvaluationDto }>>;
  readonly previewScheduleItemUpdateLocalFirst: (params: {
    readonly tripId: string; readonly itemId: string; readonly patch: Readonly<Record<string, unknown>>;
  }) => ReturnType<typeof previewScheduleItemUpdateOffline>;
  readonly queueScheduleItemUpdateLocalFirst: (params: {
    readonly tripId: string;
    readonly itemId: string;
    readonly patch: Readonly<Record<string, unknown>>;
    readonly allowNeedsReview?: boolean;
    readonly expectedSourceKey?: string;
    readonly skipAutoSync?: boolean;
  }) => Promise<LocalAtomicQueueResult<{ readonly conflicts: ScheduleConflictEvaluationDto }>>;
  readonly queueScheduleItemDeleteLocalFirst: (params: {
    readonly tripId: string;
    readonly itemId: string;
    readonly expectedItemData?: Readonly<Record<string,unknown>>;
    readonly returnToBackup?: boolean;
    readonly skipAutoSync?: boolean;
  }) => Promise<LocalAtomicQueueResult>;
  readonly queueScheduleItemSetStatusLocalFirst: (params: {
    readonly tripId: string;
    readonly itemId: string;
    readonly executionStatus: "PLANNED" | "DONE" | "SKIPPED";
    readonly returnToBackup?: boolean;
    readonly skipAutoSync?: boolean;
  }) => Promise<LocalAtomicQueueResult>;
  readonly queueScheduleItemPinToggleLocalFirst: (params: {
    readonly tripId: string;
    readonly itemId: string;
    readonly expectedItemData?: Readonly<Record<string,unknown>>;
    readonly pinned: boolean;
    readonly skipAutoSync?: boolean;
  }) => Promise<LocalAtomicQueueResult>;
  readonly queueRippleShiftApplyLocalFirst: (params: {
    readonly tripId: string;
    readonly request: RippleShiftRequestDto;
    readonly expectedPreviewInputHash?: string;
    readonly previewToken?: string | null;
    readonly manualTravelEstimates?: readonly TravelEstimateDto[];
    readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
    readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
    readonly skipAutoSync?: boolean;
    readonly onLocalCommit?: () => void;
  }) => Promise<LocalAtomicQueueResult<{ readonly preview: RippleShiftPreviewDto }>>;
  readonly queueDisruptionApplyLocalFirst: (params: {
    readonly tripId: string;
    readonly request: DisruptionRecoveryRequestDto;
    readonly expectedPreviewInputHash?: string;
    readonly previewToken?: string | null;
    readonly manualTravelEstimates?: readonly TravelEstimateDto[];
    readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
    readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
    readonly skipAutoSync?: boolean;
    readonly onLocalCommit?: () => void;
  }) => Promise<LocalAtomicQueueResult<{ readonly preview: DisruptionRecoveryPreviewDto }>>;
  readonly queueTransportSwitchLocalFirst: (params: {
    readonly tripId: string;
    readonly request: TransportSwitchRequestDto;
    readonly expectedPreviewInputHash?: string;
    readonly previewToken?: string | null;
    readonly manualTravelEstimates?: readonly TravelEstimateDto[];
    readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
    readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
    readonly skipAutoSync?: boolean;
    readonly onLocalCommit?: () => void;
  }) => Promise<LocalAtomicQueueResult<{ readonly preview: TransportSwitchPreviewDto }>>;
  readonly queueBookingUpsertLocalFirst: (params: {
    readonly tripId: string;
    readonly bookingId?: string;
    readonly payload: Readonly<Record<string, unknown>>;
    readonly skipAutoSync?: boolean;
  }) => Promise<LocalAtomicQueueResult>;
  readonly queueBookingCancelLocalFirst: (params: {
    readonly tripId: string;
    readonly bookingId: string;
    readonly reason?: string;
    readonly removeLinkedScheduleItems?: boolean;
    readonly skipAutoSync?: boolean;
  }) => Promise<LocalAtomicQueueResult>;
  readonly queueNeedsReviewResolveLocalFirst: (params: {
    readonly tripId: string;
    readonly entryKey: string;
    readonly resolutionAction: "REATTACH" | "EDIT" | "MARK_CANCELLED";
    readonly targetKind?: "LEG" | "TRANSIT" | "BOUNDARY_TRANSIT" | "DAY_TRIP";
    readonly targetId?: string;
    readonly scheduledDay?: number | null;
    readonly bookingUpdates?: Readonly<Record<string, unknown>>;
    readonly skipAutoSync?: boolean;
  }) => Promise<LocalAtomicQueueResult>;
  readonly queueLodgingUpsertLocalFirst: (params: {
    readonly tripId: string;
    readonly lodgingId?: string;
    readonly payload: Readonly<Record<string, unknown>>;
    readonly skipAutoSync?: boolean;
  }) => Promise<LocalAtomicQueueResult>;
  readonly queueLodgingDeleteLocalFirst: (params: {
    readonly tripId: string;
    readonly lodgingId: string;
    readonly skipAutoSync?: boolean;
  }) => Promise<LocalAtomicQueueResult>;
  readonly queueChecklistItemCreateLocalFirst: (params: {
    readonly tripId: string;
    readonly checklistItemId?: string;
    readonly title: string;
    readonly phase?: "BEFORE_DEPARTURE" | "PACKING" | "DOCUMENTS" | "ON_TRIP" | "OTHER";
    readonly dueDate?: string | null;
    readonly notes?: string;
    readonly linkedPlaceId?: string | null;
    readonly linkedBookingId?: string | null;
    readonly skipAutoSync?: boolean;
  }) => Promise<LocalAtomicQueueResult>;
  readonly queueChecklistItemUpdateLocalFirst: (params: {
    readonly tripId: string;
    readonly checklistItemId: string;
    readonly patch: Readonly<Record<string, unknown>>;
    readonly skipAutoSync?: boolean;
  }) => Promise<LocalAtomicQueueResult>;
  readonly queueChecklistItemSetStatusLocalFirst: (params: {
    readonly tripId: string;
    readonly checklistItemId: string;
    readonly status: "NOT_STARTED" | "IN_PROGRESS" | "DONE" | "SKIPPED";
    readonly skipAutoSync?: boolean;
  }) => Promise<LocalAtomicQueueResult>;
  readonly queueChecklistItemDeleteLocalFirst: (params: {
    readonly tripId: string;
    readonly checklistItemId: string;
    readonly skipAutoSync?: boolean;
  }) => Promise<LocalAtomicQueueResult>;
  readonly queueTripActivateLocalFirst: (params: {
    readonly tripId: string;
    readonly clock?: ClockTrustSnapshot;
    readonly skipAutoSync?: boolean;
  }) => Promise<LocalAtomicQueueResult>;
  readonly queueTripCompleteLocalFirst: (params: {
    readonly tripId: string;
    readonly confirmComplete: boolean;
    readonly skipAutoSync?: boolean;
  }) => Promise<LocalAtomicQueueResult>;
  readonly queueTripCancelLocalFirst: (params: {
    readonly tripId: string;
    readonly confirmCancel: boolean;
    readonly acknowledgeActiveHardBookings?: boolean;
    readonly expectedPreviewInputHash?: string;
    readonly previewToken?: string | null;
    readonly nowUtcIso?: string;
    readonly skipAutoSync?: boolean;
  }) => Promise<LocalAtomicQueueResult<{ readonly impact: LocalTripCancelImpact }>>;
  readonly queueTripArchiveLocalFirst: (params: {
    readonly tripId: string;
    readonly skipAutoSync?: boolean;
  }) => Promise<LocalAtomicQueueResult>;
  readonly queueTripRestoreLocalFirst: (params: {
    readonly tripId: string;
    readonly restoreKind: "ARCHIVE" | "TRASH";
    readonly nowUtcIso?: string;
    readonly skipAutoSync?: boolean;
  }) => Promise<LocalAtomicQueueResult>;
  readonly queueTripUpdateBoundariesLocalFirst: (params: {
    readonly tripId: string;
    readonly proposed: {
      readonly start_at_utc?: string | null;
      readonly end_at_utc?: string | null;
      readonly start_timezone?: string | null;
      readonly end_timezone?: string | null;
    };
    readonly confirmHardBookingImpact?: boolean;
    readonly outOfRangeScheduleDecision?: "PARK_NEEDS_REVIEW" | null;
    readonly expectedPreviewInputHash?: string;
    readonly previewToken?: string | null;
    readonly nowUtcIso?: string;
    readonly skipAutoSync?: boolean;
  }) => Promise<LocalAtomicQueueResult<{ readonly impact: LocalTripBoundariesImpact }>>;
  readonly queueTripSettingsUpdateLocalFirst: (params: {
    readonly tripId: string;
    readonly patch: Readonly<Record<string, unknown>>;
    readonly resetToDefaults?: boolean;
    readonly skipAutoSync?: boolean;
  }) => Promise<LocalAtomicQueueResult<{ readonly alertSettings: CanonicalTripAlertSettings }>>;

  // R1.2-B4 trusted clock & read-only offline effective state / Today projection
  readonly evaluateTrustedClockNow: () => Promise<TrustedClockEvaluation | null>;
  readonly evaluateTripEffectiveStateLocalFirst: (
    tripId: string,
    deviceTimezone?: string
  ) => Promise<OfflineEffectiveTripStateResult>;
  readonly loadTripTodayLocalFirst: (
    tripId: string,
    deviceTimezone?: string
  ) => Promise<V3ScopedReadResult<LocalTodayProjection>>;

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
  readonly clockPort?: RuntimeClockPort;
  readonly nativeDraftCheckpoint?:NativeDraftPort|null;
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
  clockPort: clockPortOverride,
  nativeDraftCheckpoint,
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
  const clockPort = useMemo<RuntimeClockPort>(
    () => clockPortOverride ?? createNativeRuntimeClockPort(),
    [clockPortOverride]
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
  const previewSeqRef = useRef<number>(0);
  const localDataRevisionRef = useRef<number>(0);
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
  const trustedClockRef = useRef<TrustedClockService | null>(null);
  const triggerDetachRef = useRef<{ detach(): void } | null>(null);
  useEffect(()=>installDraftCheckpoint(nativeDraftCheckpoint),[nativeDraftCheckpoint]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      runtimeAttachmentSeqRef.current += 1;
      cancelPendingRetry();
      triggerDetachRef.current?.detach();
      triggerDetachRef.current = null;
      trustedClockRef.current?.dispose();
      trustedClockRef.current = null;
      const active = activeStorageRef.current;
      activeStorageRef.current = null;
      syncCoordinatorRef.current = null;
      if (active) {
        active.vault.lock();
        void active.db.closeAsync().catch(() => undefined);
      }
      detachDraftRuntime();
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
    trustedClockRef.current?.dispose();
    trustedClockRef.current = null;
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
    localDataRevisionRef.current += 1;
    setLocalDataRevision(localDataRevisionRef.current);
    setLastSyncedAt(null);
    setLastSyncResult(null);
    setIsSyncing(false);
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
    localDataRevisionRef.current += 1;
    setLocalDataRevision(localDataRevisionRef.current);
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

      const clockService = new TrustedClockService({
        store: opened.store,
        clockPort,
        accountId: opened.accountId,
      });
      trustedClockRef.current = clockService;

      const coordinator = new SyncCoordinator({
        apiClient,
        authSessionManager: manager,
        store: opened.store,
        deviceId: () => sessionTokenStore.getOrCreateDeviceId(mintUuidV4),
        isOffline: () => isOfflineRef.current,
        onScopeRevoked: async (scopeId) => {
          // Hide revoked trip surfaces and clear their RAM intent before awaiting key erasure.
          // An old coordinator must never alter a newer account attachment's visible state.
          if(activeStorageRef.current === opened && scopeId.startsWith("trip:")) {
            const revokedTripId=scopeId.slice(5);
            clearTripPlanningDrafts(opened.accountId,revokedTripId);
            setTrips(current=>current.filter(trip=>trip.scopeId!==scopeId));
            setConflicts(current=>current.filter(conflict=>conflict.scopeId!==scopeId));
            localDataRevisionRef.current+=1;
            setLocalDataRevision(localDataRevisionRef.current);
          }
          if (opened.vault.isUnlocked()) {
            await opened.vault.wipeScope(scopeId);
          }
        },
        onAuthoritativeServerTime: async ({ serverTimeUtc, source }) => {
          if (
            attachmentSeq !== runtimeAttachmentSeqRef.current ||
            clockService.isDisposed() ||
            activeStorageRef.current !== opened
          ) {
            return;
          }
          await clockService.recordAuthoritativeServerTime({ serverTimeUtc, source });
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
      clockPort,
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
        clearAccountDrafts(targetAccountId);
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
        clearAllAccountDrafts();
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
        if (
          outcome === "WIPED_EPOCH_ADVANCED" ||
          outcome === "ACCOUNT_SWITCHED_AND_WIPED" ||
          outcome === "WIPED_AND_REINITIALIZED"
        ) {
          clearAllAccountDrafts();
        } else {
          clearDraftsExceptAccount(bootstrap.account_id);
        }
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
        await hydrateDraftCheckpoint(bootstrap.account_id,bootstrap.session_epoch,(await storage.store.listVisibleTrips()).map(t=>t.id));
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
            clearDraftsExceptAccount(activeAccountId);
            const opened = await openAccountStorage(activeAccountId);
            if (!active) {
              opened.vault.lock();
              await opened.db.closeAsync().catch(() => undefined);
              return;
            }
            const coordinator = await attachAccountRuntime(opened);
            const attachmentSeq = runtimeAttachmentSeqRef.current;
            await refreshLocalTrips();
            const draftProfile=await opened.store.getAccountProfile();
            if(draftProfile)await hydrateDraftCheckpoint(opened.accountId,draftProfile.sessionEpoch,(await opened.store.listVisibleTrips()).map(t=>t.id));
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
        if (mountedRef.current && attachmentSeq === runtimeAttachmentSeqRef.current) {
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
    clearAllAccountDrafts();
    try {
      await authSessionManager.logoutCurrentDevice();
    } catch (error) {
      await enterLockedProtectedState();
      throw error;
    }
  }, [authSessionManager, enterLockedProtectedState]);

  const revokeAllSessionsAndLogout = useCallback(async (): Promise<RevokeAllOutcome> => {
    clearAllAccountDrafts();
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
    readonly expectedRouteSelection?: { readonly candidateId:string; readonly candidateData:Readonly<Record<string,unknown>>; readonly planData:Readonly<Record<string,unknown>> | null };
      readonly payload: Record<string, unknown>;
      readonly skipAutoSync?: boolean;
    }): Promise<{ readonly entityId: string; readonly operationId: string }> => {
      const active = activeStorageRef.current;
      if (!active) {
        throw new Error("Encrypted account storage is not unlocked.");
      }
      const operationId = await mintUuidV4();
      const entityId = params.entityId ?? (await mintUuidV4());
      if (activeStorageRef.current !== active) throw new Error("Protected session changed. Draft kept.");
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
          expectedRouteSelection: params.expectedRouteSelection,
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
      readonly updatedPayload?: Readonly<Record<string, unknown>>;
      readonly updatedExecutionPreImage?: Readonly<Record<string, unknown>>;
      readonly updatedExecutionOptimisticEffects?: ExecutionOptimisticEffects;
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
      await active.store.resolveRepreviewDiscard(operationId, { onBeforeCommitInTx: async () => {
        if (activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Discard session changed before commit.");
      } });
      if (activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Discard attachment changed.");
      await refreshLocalTrips();
      if (!isOfflineRef.current) {
        void syncNow({ trigger: "mutation" }).catch(() => undefined);
      }
    },
    [refreshLocalTrips, syncNow]
  );

  // R1.2-B4 single-authority normalized reads, stale-guarded previews & atomic execution adapters
  const getV3BootstrapStatus = useCallback(async (): Promise<V3BootstrapStatus> => {
    const active = activeStorageRef.current;
    if (!active) {
      return {
        state: "V3_BOOTSTRAP_REQUIRED",
        syncedProtocolVersion: 0,
        protocolUpgradeResyncRequired: true,
        cursor: "",
      };
    }
    return active.store.getV3BootstrapStatus();
  }, []);

  const loadTripScheduleItems = useCallback(
    async (tripId: string): Promise<V3ScopedReadResult<readonly VisibleEntityOverlay[]>> => {
      const active = activeStorageRef.current;
      if (!active) {
        return {
          availability: "V3_BOOTSTRAP_REQUIRED",
          data: null,
        };
      }
      return active.store.listScheduleItemsForTrip(tripId);
    },
    []
  );

  const loadTripBookings = useCallback(
    async (tripId: string): Promise<V3ScopedReadResult<readonly VisibleEntityOverlay[]>> => {
      const active = activeStorageRef.current;
      if (!active) {
        return {
          availability: "V3_BOOTSTRAP_REQUIRED",
          data: null,
        };
      }
      return active.store.listBookingsForTrip(tripId);
    },
    []
  );

  const loadTripLodgings = useCallback(
    async (tripId: string): Promise<V3ScopedReadResult<readonly VisibleEntityOverlay[]>> => {
      const active = activeStorageRef.current;
      if (!active) {
        return {
          availability: "V3_BOOTSTRAP_REQUIRED",
          data: null,
        };
      }
      return active.store.listTripLodgingsForTrip(tripId);
    },
    []
  );

  const loadTripChecklist = useCallback(
    async (tripId: string): Promise<V3ScopedReadResult<readonly VisibleEntityOverlay[]>> => {
      const active = activeStorageRef.current;
      if (!active) {
        return {
          availability: "V3_BOOTSTRAP_REQUIRED",
          data: null,
        };
      }
      return active.store.listChecklistItemsForTrip(tripId);
    },
    []
  );

  const loadTrashedTrips = useCallback(async (): Promise<readonly VisibleTripView[]> => {
    const active = activeStorageRef.current;
    if (!active) {
      return [];
    }
    return active.store.listTrashedTrips();
  }, []);

  const loadTripPendingChanges = useCallback(
    async (tripId: string): Promise<readonly PendingOperationRecord[]> => {
      const active = activeStorageRef.current;
      if (!active) {
        return [];
      }
      return active.store.listTripPendingChanges(tripId);
    },
    []
  );

  const loadAllPendingChanges = useCallback(async (): Promise<
    readonly PendingOperationRecord[]
  > => {
    const active = activeStorageRef.current;
    if (!active) {
      return [];
    }
    const [allOps, scopes] = await Promise.all([
      active.store.listAllPendingOperations(),
      active.store.listScopes(),
    ]);
    if (activeStorageRef.current !== active) {
      return [];
    }
    const revokedScopes = new Set(
      scopes.filter((s) => s.status === "REVOKED" || s.key_locked === 1).map((s) => s.scope_id)
    );
    return allOps.filter((op) => !op.scopeId || !revokedScopes.has(op.scopeId));
  }, []);

  const requireUnlockedStorage = useCallback((): OpenedAccountStorage => {
    const active = activeStorageRef.current;
    if (!active) {
      throw new Error("Encrypted account storage is not unlocked.");
    }
    return active;
  }, []);

  const executionCommitGuard = useCallback((active: OpenedAccountStorage, tripId: string) => async (tx: Parameters<SyncStore["assertV3ReadyInTx"]>[0]) => {
    const accessible = await active.store.isScopeAccessible(tripScopeId(tripId), tx);
    if (!accessible || activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Execution access or session changed before final commit.");
  }, []);

  const finalizeExecutionMutation = useCallback(
    async (skipAutoSync?: boolean): Promise<void> => {
      await refreshLocalTrips();
      if (!skipAutoSync && !isOfflineRef.current) {
        void syncNow({ trigger: "mutation" }).catch(() => undefined);
      }
    },
    [refreshLocalTrips, syncNow]
  );

  const evaluateTripConflictsLocalFirst = useCallback(
    async (tripId: string, deviceTimezone?: string): Promise<ScheduleConflictEvaluationDto> => {
      const active = requireUnlockedStorage();
      return evaluateTripConflictsLocal({
        store: active.store,
        tripId,
        deviceTimezone,
      });
    },
    [requireUnlockedStorage]
  );

  const previewRippleShiftLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly recoveryOperationId?: string;
      readonly request: RippleShiftRequestDto;
      readonly manualTravelEstimates?: readonly TravelEstimateDto[];
      readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
      readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
      readonly deviceTimezone?: string;
    }): Promise<{ readonly stale: boolean; readonly preview: RippleShiftPreviewDto }> => {
      const active = requireUnlockedStorage();
      const previewSeq = (previewSeqRef.current += 1);
      const attachSeq = runtimeAttachmentSeqRef.current;
      const revStart = localDataRevisionRef.current;
      const evaluate = (tx?: Parameters<SyncStore["assertV3ReadyInTx"]>[0]) => previewRippleShiftLocal({
        tx,
        store: active.store,
        ...params,
      });
      const preview = params.recoveryOperationId ? await active.store.withExecutionRecoveryBasis(params.recoveryOperationId, async (op, tx) => {
        if (op.scopeId !== tripScopeId(params.tripId)) throw new ScopeAccessRevokedError("Recovery trip scope changed.");
        return evaluate(tx);
      }) : await evaluate();
      const stale =
        previewSeq !== previewSeqRef.current ||
        attachSeq !== runtimeAttachmentSeqRef.current ||
        revStart !== localDataRevisionRef.current;
      return { stale, preview };
    },
    [requireUnlockedStorage]
  );

  const previewDisruptionRecoveryLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly recoveryOperationId?: string;
      readonly request: DisruptionRecoveryRequestDto;
      readonly manualTravelEstimates?: readonly TravelEstimateDto[];
      readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
      readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
      readonly deviceTimezone?: string;
    }): Promise<{ readonly stale: boolean; readonly preview: DisruptionRecoveryPreviewDto }> => {
      const active = requireUnlockedStorage();
      const previewSeq = (previewSeqRef.current += 1);
      const attachSeq = runtimeAttachmentSeqRef.current;
      const revStart = localDataRevisionRef.current;
      const evaluate = (tx?: Parameters<SyncStore["assertV3ReadyInTx"]>[0]) => previewDisruptionRecoveryLocal({
        tx,
        store: active.store,
        ...params,
      });
      const preview = params.recoveryOperationId ? await active.store.withExecutionRecoveryBasis(params.recoveryOperationId, async (op, tx) => {
        if (op.scopeId !== tripScopeId(params.tripId)) throw new ScopeAccessRevokedError("Recovery trip scope changed.");
        return evaluate(tx);
      }) : await evaluate();
      const stale =
        previewSeq !== previewSeqRef.current ||
        attachSeq !== runtimeAttachmentSeqRef.current ||
        revStart !== localDataRevisionRef.current;
      return { stale, preview };
    },
    [requireUnlockedStorage]
  );

  const previewTransportSwitchLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly recoveryOperationId?: string;
      readonly request: TransportSwitchRequestDto;
      readonly manualTravelEstimates?: readonly TravelEstimateDto[];
      readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
      readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
      readonly deviceTimezone?: string;
    }): Promise<{ readonly stale: boolean; readonly preview: TransportSwitchPreviewDto }> => {
      const active = requireUnlockedStorage();
      const previewSeq = (previewSeqRef.current += 1);
      const attachSeq = runtimeAttachmentSeqRef.current;
      const revStart = localDataRevisionRef.current;
      const evaluate = (tx?: Parameters<SyncStore["assertV3ReadyInTx"]>[0]) => previewTransportSwitchLocal({
        tx,
        store: active.store,
        ...params,
      });
      const preview = params.recoveryOperationId ? await active.store.withExecutionRecoveryBasis(params.recoveryOperationId, async (op, tx) => {
        if (op.scopeId !== tripScopeId(params.tripId)) throw new ScopeAccessRevokedError("Recovery trip scope changed.");
        return evaluate(tx);
      }) : await evaluate();
      const stale =
        previewSeq !== previewSeqRef.current ||
        attachSeq !== runtimeAttachmentSeqRef.current ||
        revStart !== localDataRevisionRef.current;
      return { stale, preview };
    },
    [requireUnlockedStorage]
  );

  const requireTrustedTripNow = useCallback(async () => {
    const service = trustedClockRef.current;
    if (!service || service.isDisposed()) throw new ExecutionAdapterError("TRUSTED_TIME_REQUIRED", "Reconnect for current trusted trip time.");
    const snapshot = await service.getClockTrustSnapshot();
    if (snapshot.anchorState !== "ANCHORED") throw new ExecutionAdapterError("TRUSTED_TIME_REQUIRED", "Reconnect for current trusted trip time. Saved data remains available.");
    return snapshot.trustedNowUtcIso;
  }, []);

  const previewTripCancelLocalFirst = useCallback(
    async (
      tripId: string,
      nowUtcIso?: string,
      recoveryOperationId?: string
    ): Promise<{ readonly stale: boolean; readonly impact: LocalTripCancelImpact }> => {
      const active = requireUnlockedStorage();
      const previewSeq = (previewSeqRef.current += 1);
      const attachSeq = runtimeAttachmentSeqRef.current;
      const revStart = localDataRevisionRef.current;
      const currentNow = nowUtcIso ?? await requireTrustedTripNow();
      const evaluate = (tx?: Parameters<SyncStore["assertV3ReadyInTx"]>[0]) => previewTripCancelLocal({
        tx,
        store: active.store,
        tripId,
        nowUtcIso: currentNow,
      });
      const impact = recoveryOperationId ? await active.store.withExecutionRecoveryBasis(recoveryOperationId, (op, tx) => {
        if (op.scopeId !== tripScopeId(tripId) || op.commandType !== "trip.cancel") throw new ScopeAccessRevokedError("This identified change no longer matches the lifecycle editor.");
        return evaluate(tx);
      }) : await evaluate();
      const stale =
        previewSeq !== previewSeqRef.current ||
        attachSeq !== runtimeAttachmentSeqRef.current ||
        revStart !== localDataRevisionRef.current;
      return { stale, impact };
    },
    [requireUnlockedStorage, requireTrustedTripNow]
  );

  const previewTripBoundariesLocalFirst = useCallback(
    async (
      tripId: string,
      proposed: {
        readonly start_at_utc?: string | null;
        readonly end_at_utc?: string | null;
        readonly start_timezone?: string | null;
        readonly end_timezone?: string | null;
      },
      nowUtcIso?: string,
      recoveryOperationId?: string
    ): Promise<{ readonly stale: boolean; readonly impact: LocalTripBoundariesImpact }> => {
      const active = requireUnlockedStorage();
      const previewSeq = (previewSeqRef.current += 1);
      const attachSeq = runtimeAttachmentSeqRef.current;
      const revStart = localDataRevisionRef.current;
      const currentNow = nowUtcIso ?? await requireTrustedTripNow();
      const evaluate = (tx?: Parameters<SyncStore["assertV3ReadyInTx"]>[0]) => previewTripBoundariesLocal({
        tx,
        store: active.store,
        tripId,
        proposed,
        nowUtcIso: currentNow,
      });
      const impact = recoveryOperationId ? await active.store.withExecutionRecoveryBasis(recoveryOperationId, (op, tx) => {
        if (op.scopeId !== tripScopeId(tripId) || op.commandType !== "trip.update_boundaries") throw new ScopeAccessRevokedError("This identified change no longer matches the lifecycle editor.");
        return evaluate(tx);
      }) : await evaluate();
      const stale =
        previewSeq !== previewSeqRef.current ||
        attachSeq !== runtimeAttachmentSeqRef.current ||
        revStart !== localDataRevisionRef.current;
      return { stale, impact };
    },
    [requireUnlockedStorage, requireTrustedTripNow]
  );

  const previewRippleShiftOnline = useCallback(
    async (tripId: string, body: ExecutionPreviewRequestDto) => {
      const previewSeq = (previewSeqRef.current += 1);
      const attachSeq = runtimeAttachmentSeqRef.current;
      const revStart = localDataRevisionRef.current;
      const outcome = await authSessionManager.executeAuthorizedApiCall((accessToken) =>
        apiClient.previewRippleShift(tripId, body, accessToken)
      );
      if (!outcome.ok && outcome.outcome === "LOCKED_REAUTH_REQUIRED") {
        await enterLockedProtectedState();
      } else if (
        outcome.ok &&
        attachSeq === runtimeAttachmentSeqRef.current &&
        activeStorageRef.current &&
        typeof (outcome.data as unknown as Record<string, unknown>)?.tzdb_version === "string"
      ) {
        await activeStorageRef.current.store.setServerTzdbVersion(
          String((outcome.data as unknown as Record<string, unknown>).tzdb_version)
        );
      }
      const stale =
        previewSeq !== previewSeqRef.current ||
        attachSeq !== runtimeAttachmentSeqRef.current ||
        revStart !== localDataRevisionRef.current;
      return { stale, outcome };
    },
    [apiClient, authSessionManager, enterLockedProtectedState]
  );

  const previewDisruptionRecoveryOnline = useCallback(
    async (tripId: string, body: ExecutionPreviewRequestDto) => {
      const previewSeq = (previewSeqRef.current += 1);
      const attachSeq = runtimeAttachmentSeqRef.current;
      const revStart = localDataRevisionRef.current;
      const outcome = await authSessionManager.executeAuthorizedApiCall((accessToken) =>
        apiClient.previewDisruptionRecovery(tripId, body, accessToken)
      );
      if (!outcome.ok && outcome.outcome === "LOCKED_REAUTH_REQUIRED") {
        await enterLockedProtectedState();
      } else if (
        outcome.ok &&
        attachSeq === runtimeAttachmentSeqRef.current &&
        activeStorageRef.current &&
        typeof (outcome.data as unknown as Record<string, unknown>)?.tzdb_version === "string"
      ) {
        await activeStorageRef.current.store.setServerTzdbVersion(
          String((outcome.data as unknown as Record<string, unknown>).tzdb_version)
        );
      }
      const stale =
        previewSeq !== previewSeqRef.current ||
        attachSeq !== runtimeAttachmentSeqRef.current ||
        revStart !== localDataRevisionRef.current;
      return { stale, outcome };
    },
    [apiClient, authSessionManager, enterLockedProtectedState]
  );

  const previewTransportSwitchOnline = useCallback(
    async (tripId: string, body: ExecutionPreviewRequestDto) => {
      const previewSeq = (previewSeqRef.current += 1);
      const attachSeq = runtimeAttachmentSeqRef.current;
      const revStart = localDataRevisionRef.current;
      const outcome = await authSessionManager.executeAuthorizedApiCall((accessToken) =>
        apiClient.previewTransportSwitch(tripId, body, accessToken)
      );
      if (!outcome.ok && outcome.outcome === "LOCKED_REAUTH_REQUIRED") {
        await enterLockedProtectedState();
      } else if (
        outcome.ok &&
        attachSeq === runtimeAttachmentSeqRef.current &&
        activeStorageRef.current &&
        typeof (outcome.data as unknown as Record<string, unknown>)?.tzdb_version === "string"
      ) {
        await activeStorageRef.current.store.setServerTzdbVersion(
          String((outcome.data as unknown as Record<string, unknown>).tzdb_version)
        );
      }
      const stale =
        previewSeq !== previewSeqRef.current ||
        attachSeq !== runtimeAttachmentSeqRef.current ||
        revStart !== localDataRevisionRef.current;
      return { stale, outcome };
    },
    [apiClient, authSessionManager, enterLockedProtectedState]
  );

  const previewTripCancelOnline = useCallback(
    async (tripId: string) => {
      const previewSeq = (previewSeqRef.current += 1);
      const attachSeq = runtimeAttachmentSeqRef.current;
      const revStart = localDataRevisionRef.current;
      const outcome = await authSessionManager.executeAuthorizedApiCall((accessToken) =>
        apiClient.previewTripCancel(tripId, {}, accessToken)
      );
      if (!outcome.ok && outcome.outcome === "LOCKED_REAUTH_REQUIRED") {
        await enterLockedProtectedState();
      }
      const stale =
        previewSeq !== previewSeqRef.current ||
        attachSeq !== runtimeAttachmentSeqRef.current ||
        revStart !== localDataRevisionRef.current;
      return { stale, outcome };
    },
    [apiClient, authSessionManager, enterLockedProtectedState]
  );

  const previewTripBoundariesOnline = useCallback(
    async (tripId: string, body: TripBoundariesPreviewRequestDto) => {
      const previewSeq = (previewSeqRef.current += 1);
      const attachSeq = runtimeAttachmentSeqRef.current;
      const revStart = localDataRevisionRef.current;
      const outcome = await authSessionManager.executeAuthorizedApiCall((accessToken) =>
        apiClient.previewTripBoundaries(tripId, body, accessToken)
      );
      if (!outcome.ok && outcome.outcome === "LOCKED_REAUTH_REQUIRED") {
        await enterLockedProtectedState();
      }
      const stale =
        previewSeq !== previewSeqRef.current ||
        attachSeq !== runtimeAttachmentSeqRef.current ||
        revStart !== localDataRevisionRef.current;
      return { stale, outcome };
    },
    [apiClient, authSessionManager, enterLockedProtectedState]
  );

  const previewScheduleItemCreateLocalFirst = useCallback(async (params: {
    readonly tripId: string; readonly itemId: string; readonly payload: Readonly<Record<string, unknown>>;
  }) => {
    const active = requireUnlockedStorage();
    const revision=localDataRevisionRef.current;
    const result = await previewScheduleItemCreateOffline({ ...params, store: active.store });
    const accessible=await active.store.isScopeAccessible(tripScopeId(params.tripId));
    if (!accessible || activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Planning access changed while validating.");
    if (revision !== localDataRevisionRef.current) throw new ExecutionAdapterError("STALE_SCHEDULE_DRAFT", "Planning data changed while validating.");
    return result;
  }, [requireUnlockedStorage]);

  const queueScheduleItemCreateLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly itemId?: string;
    readonly expectedSourceKey?: string;
      readonly payload: Readonly<Record<string, unknown>>;
      readonly skipAutoSync?: boolean;
      readonly onLocalCommit?: () => void;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      const itemId = params.itemId ?? (await mintUuidV4());
      if (activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Planning session changed before save.");
      const res = await queueScheduleItemCreateOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        itemId,
        payload: params.payload,
        expectedSourceKey: params.expectedSourceKey,
        clientCreatedAtIso: new Date().toISOString(),
        onBeforeCommitInTx: executionCommitGuard(active, params.tripId),
      });
      params.onLocalCommit?.();
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [executionCommitGuard, finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const previewScheduleItemUpdateLocalFirst = useCallback(async (params: {
    readonly tripId: string; readonly itemId: string; readonly patch: Readonly<Record<string, unknown>>;
  }) => {
    const active = requireUnlockedStorage();
    const revision=localDataRevisionRef.current;
    const result = await previewScheduleItemUpdateOffline({ ...params, store: active.store });
    const accessible=await active.store.isScopeAccessible(tripScopeId(params.tripId));
    if (!accessible || activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Planning access changed while validating.");
    if (revision !== localDataRevisionRef.current) throw new ExecutionAdapterError("STALE_SCHEDULE_DRAFT", "Planning data changed while validating.");
    return result;
  }, [requireUnlockedStorage]);

  const queueScheduleItemUpdateLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly itemId: string;
      readonly patch: Readonly<Record<string, unknown>>;
      readonly allowNeedsReview?: boolean;
    readonly expectedSourceKey?: string;
      readonly skipAutoSync?: boolean;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      if (activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Planning session changed before save.");
      const res = await queueScheduleItemUpdateOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        itemId: params.itemId,
        patch: params.patch,
        expectedSourceKey: params.expectedSourceKey,
        allowNeedsReview: params.allowNeedsReview,
        clientCreatedAtIso: new Date().toISOString(),
      });
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const queueScheduleItemDeleteLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly itemId: string;
    readonly expectedItemData?: Readonly<Record<string,unknown>>;
      readonly returnToBackup?: boolean;
      readonly skipAutoSync?: boolean;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      const res = await queueScheduleItemDeleteOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        itemId: params.itemId,
        expectedItemData: params.expectedItemData,
        returnToBackup: params.returnToBackup,
        clientCreatedAtIso: new Date().toISOString(),
      });
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const queueScheduleItemSetStatusLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly itemId: string;
      readonly executionStatus: "PLANNED" | "DONE" | "SKIPPED";
      readonly returnToBackup?: boolean;
      readonly skipAutoSync?: boolean;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      if (activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Execution attachment changed before save.");
      const res = await queueScheduleItemSetStatusOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        itemId: params.itemId,
        executionStatus: params.executionStatus,
        returnToBackup: params.returnToBackup,
        clientCreatedAtIso: new Date().toISOString(),
        onBeforeCommitInTx: executionCommitGuard(active, params.tripId),
      });
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [executionCommitGuard, finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const queueScheduleItemPinToggleLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly itemId: string;
    readonly expectedItemData?: Readonly<Record<string,unknown>>;
      readonly pinned: boolean;
      readonly skipAutoSync?: boolean;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      if (activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Execution attachment changed before save.");
      const res = await queueScheduleItemPinToggleOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        itemId: params.itemId,
        expectedItemData: params.expectedItemData,
        pinned: params.pinned,
        clientCreatedAtIso: new Date().toISOString(),
        onBeforeCommitInTx: executionCommitGuard(active, params.tripId),
      });
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [executionCommitGuard, finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const queueRippleShiftApplyLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly request: RippleShiftRequestDto;
      readonly expectedPreviewInputHash?: string;
      readonly previewToken?: string | null;
      readonly manualTravelEstimates?: readonly TravelEstimateDto[];
      readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
      readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
      readonly skipAutoSync?: boolean;
      readonly onLocalCommit?: () => void;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      if (activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Execution attachment changed before save.");
      const res = await queueRippleShiftApplyOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        request: params.request,
        expectedPreviewInputHash: params.expectedPreviewInputHash,
        previewToken: params.previewToken,
        manualTravelEstimates: params.manualTravelEstimates,
        manualPlaceAvailabilities: params.manualPlaceAvailabilities,
        manualOpeningOverrides: params.manualOpeningOverrides,
        clientCreatedAtIso: new Date().toISOString(),
        onBeforeCommitInTx: executionCommitGuard(active, params.tripId),
      });
      params.onLocalCommit?.();
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [executionCommitGuard, finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const queueDisruptionApplyLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly request: DisruptionRecoveryRequestDto;
      readonly expectedPreviewInputHash?: string;
      readonly previewToken?: string | null;
      readonly manualTravelEstimates?: readonly TravelEstimateDto[];
      readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
      readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
      readonly skipAutoSync?: boolean;
      readonly onLocalCommit?: () => void;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      if (activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Execution attachment changed before save.");
      const res = await queueDisruptionApplyOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        request: params.request,
        expectedPreviewInputHash: params.expectedPreviewInputHash,
        previewToken: params.previewToken,
        manualTravelEstimates: params.manualTravelEstimates,
        manualPlaceAvailabilities: params.manualPlaceAvailabilities,
        manualOpeningOverrides: params.manualOpeningOverrides,
        clientCreatedAtIso: new Date().toISOString(),
        onBeforeCommitInTx: executionCommitGuard(active, params.tripId),
      });
      params.onLocalCommit?.();
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [executionCommitGuard, finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const queueTransportSwitchLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly request: TransportSwitchRequestDto;
      readonly expectedPreviewInputHash?: string;
      readonly previewToken?: string | null;
      readonly manualTravelEstimates?: readonly TravelEstimateDto[];
      readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
      readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
      readonly skipAutoSync?: boolean;
      readonly onLocalCommit?: () => void;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      if (activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Execution attachment changed before save.");
      const res = await queueTransportSwitchOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        request: params.request,
        expectedPreviewInputHash: params.expectedPreviewInputHash,
        previewToken: params.previewToken,
        manualTravelEstimates: params.manualTravelEstimates,
        manualPlaceAvailabilities: params.manualPlaceAvailabilities,
        manualOpeningOverrides: params.manualOpeningOverrides,
        clientCreatedAtIso: new Date().toISOString(),
        onBeforeCommitInTx: executionCommitGuard(active, params.tripId),
      });
      params.onLocalCommit?.();
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [executionCommitGuard, finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const queueBookingUpsertLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly bookingId?: string;
      readonly payload: Readonly<Record<string, unknown>>;
      readonly skipAutoSync?: boolean;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      const bookingId = params.bookingId ?? (await mintUuidV4());
      const res = await queueBookingUpsertOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        bookingId,
        payload: params.payload,
        clientCreatedAtIso: new Date().toISOString(),
      });
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const queueBookingCancelLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly bookingId: string;
      readonly reason?: string;
      readonly removeLinkedScheduleItems?: boolean;
      readonly skipAutoSync?: boolean;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      const res = await queueBookingCancelOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        bookingId: params.bookingId,
        reason: params.reason,
        removeLinkedScheduleItems: params.removeLinkedScheduleItems,
        clientCreatedAtIso: new Date().toISOString(),
      });
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const queueNeedsReviewResolveLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly entryKey: string;
      readonly resolutionAction: "REATTACH" | "EDIT" | "MARK_CANCELLED";
      readonly targetKind?: "LEG" | "TRANSIT" | "BOUNDARY_TRANSIT" | "DAY_TRIP";
      readonly targetId?: string;
      readonly scheduledDay?: number | null;
      readonly bookingUpdates?: Readonly<Record<string, unknown>>;
      readonly skipAutoSync?: boolean;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      const res = await queueNeedsReviewResolveOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        entryKey: params.entryKey,
        resolutionAction: params.resolutionAction,
        targetKind: params.targetKind,
        targetId: params.targetId,
        scheduledDay: params.scheduledDay,
        bookingUpdates: params.bookingUpdates,
        clientCreatedAtIso: new Date().toISOString(),
      });
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const queueLodgingUpsertLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly lodgingId?: string;
      readonly payload: Readonly<Record<string, unknown>>;
      readonly skipAutoSync?: boolean;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      const lodgingId = params.lodgingId ?? (await mintUuidV4());
      const res = await queueLodgingUpsertOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        lodgingId,
        payload: params.payload,
        clientCreatedAtIso: new Date().toISOString(),
      });
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const queueLodgingDeleteLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly lodgingId: string;
      readonly skipAutoSync?: boolean;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      const res = await queueLodgingDeleteOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        lodgingId: params.lodgingId,
        clientCreatedAtIso: new Date().toISOString(),
      });
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const queueChecklistItemCreateLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly checklistItemId?: string;
      readonly title: string;
      readonly phase?: "BEFORE_DEPARTURE" | "PACKING" | "DOCUMENTS" | "ON_TRIP" | "OTHER";
      readonly dueDate?: string | null;
      readonly notes?: string;
      readonly linkedPlaceId?: string | null;
      readonly linkedBookingId?: string | null;
      readonly skipAutoSync?: boolean;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      const checklistItemId = params.checklistItemId ?? (await mintUuidV4());
      const res = await queueChecklistItemCreateOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        checklistItemId,
        title: params.title,
        phase: params.phase,
        dueDate: params.dueDate,
        notes: params.notes,
        linkedPlaceId: params.linkedPlaceId,
        linkedBookingId: params.linkedBookingId,
        clientCreatedAtIso: new Date().toISOString(),
      });
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const queueChecklistItemUpdateLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly checklistItemId: string;
      readonly patch: Readonly<Record<string, unknown>>;
      readonly skipAutoSync?: boolean;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      const res = await queueChecklistItemUpdateOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        checklistItemId: params.checklistItemId,
        patch: params.patch,
        clientCreatedAtIso: new Date().toISOString(),
      });
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const queueChecklistItemSetStatusLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly checklistItemId: string;
      readonly status: "NOT_STARTED" | "IN_PROGRESS" | "DONE" | "SKIPPED";
      readonly skipAutoSync?: boolean;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      if (activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Execution attachment changed before save.");
      const res = await queueChecklistItemSetStatusOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        checklistItemId: params.checklistItemId,
        status: params.status,
        clientCreatedAtIso: new Date().toISOString(),
        onBeforeCommitInTx: executionCommitGuard(active, params.tripId),
      });
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [executionCommitGuard, finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const queueChecklistItemDeleteLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly checklistItemId: string;
      readonly skipAutoSync?: boolean;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      const res = await queueChecklistItemDeleteOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        checklistItemId: params.checklistItemId,
        clientCreatedAtIso: new Date().toISOString(),
      });
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const queueTripActivateLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly clock?: ClockTrustSnapshot;
      readonly skipAutoSync?: boolean;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      const clockService = trustedClockRef.current;
      const effectiveClock: ClockTrustSnapshot =
        params.clock ??
        (clockService
          ? await clockService.getClockTrustSnapshot()
          : {
              anchorState: "UNANCHORED_OFFLINE",
              trustedNowUtcIso: new Date().toISOString(),
            });
      const res = await queueTripActivateOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        clock: effectiveClock,
        clientCreatedAtIso: new Date().toISOString(),
      });
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const queueTripCompleteLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly confirmComplete: boolean;
      readonly skipAutoSync?: boolean;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      const res = await queueTripCompleteOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        confirmComplete: params.confirmComplete,
        clientCreatedAtIso: new Date().toISOString(),
      });
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const queueTripCancelLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly confirmCancel: boolean;
      readonly acknowledgeActiveHardBookings?: boolean;
      readonly expectedPreviewInputHash?: string;
      readonly previewToken?: string | null;
      readonly nowUtcIso?: string;
      readonly skipAutoSync?: boolean;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      const res = await queueTripCancelOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        confirmCancel: params.confirmCancel,
        acknowledgeActiveHardBookings: params.acknowledgeActiveHardBookings,
        expectedPreviewInputHash: params.expectedPreviewInputHash,
        previewToken: params.previewToken,
        nowUtcIso: params.nowUtcIso ?? await requireTrustedTripNow(),
        clientCreatedAtIso: new Date().toISOString(),
      });
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const queueTripArchiveLocalFirst = useCallback(
    async (params: { readonly tripId: string; readonly skipAutoSync?: boolean }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      const res = await queueTripArchiveOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        clientCreatedAtIso: new Date().toISOString(),
      });
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const queueTripRestoreLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly restoreKind: "ARCHIVE" | "TRASH";
      readonly nowUtcIso?: string;
      readonly skipAutoSync?: boolean;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      if (activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Execution attachment changed before save.");
      const res = await queueTripRestoreOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        restoreKind: params.restoreKind,
        nowUtcIso: params.nowUtcIso ?? (params.restoreKind === "TRASH" ? await requireTrustedTripNow() : undefined),
        clientCreatedAtIso: new Date().toISOString(),
        onBeforeCommitInTx: executionCommitGuard(active, params.tripId),
      });
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [executionCommitGuard, finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const queueTripUpdateBoundariesLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly proposed: {
        readonly start_at_utc?: string | null;
        readonly end_at_utc?: string | null;
        readonly start_timezone?: string | null;
        readonly end_timezone?: string | null;
      };
      readonly confirmHardBookingImpact?: boolean;
      readonly outOfRangeScheduleDecision?: "PARK_NEEDS_REVIEW" | null;
      readonly expectedPreviewInputHash?: string;
      readonly previewToken?: string | null;
      readonly nowUtcIso?: string;
      readonly skipAutoSync?: boolean;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      const res = await queueTripUpdateBoundariesOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        proposed: params.proposed,
        confirmHardBookingImpact: params.confirmHardBookingImpact,
        outOfRangeScheduleDecision: params.outOfRangeScheduleDecision,
        expectedPreviewInputHash: params.expectedPreviewInputHash,
        previewToken: params.previewToken,
        nowUtcIso: params.nowUtcIso ?? await requireTrustedTripNow(),
        clientCreatedAtIso: new Date().toISOString(),
      });
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const queueTripSettingsUpdateLocalFirst = useCallback(
    async (params: {
      readonly tripId: string;
      readonly patch: Readonly<Record<string, unknown>>;
      readonly resetToDefaults?: boolean;
      readonly skipAutoSync?: boolean;
    }) => {
      const active = requireUnlockedStorage();
      const operationId = await mintUuidV4();
      const res = await queueTripSettingsUpdateOffline({
        store: active.store,
        operationId,
        tripId: params.tripId,
        patch: params.patch,
        resetToDefaults: params.resetToDefaults,
        clientCreatedAtIso: new Date().toISOString(),
      });
      await finalizeExecutionMutation(params.skipAutoSync);
      return res;
    },
    [finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]
  );

  const loadExecutionRecoveryEditorLocalFirst = useCallback(async (operationId: string) => {
    const active = requireUnlockedStorage(); const revision = localDataRevisionRef.current;
    const result = await loadExecutionRecoveryEditor(active.store, operationId);
    const accessible = await active.store.isScopeAccessible(result.operation.scopeId!);
    if (!accessible || activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Recovery access changed while loading.");
    if (revision !== localDataRevisionRef.current) throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Current recovery source changed. Reopen this change.");
    return result;
  }, [requireUnlockedStorage]);
  const editorClock = useCallback(async (commandType: string, payload?: Readonly<Record<string, unknown>>) => {
    if (commandType === "trip.restore" && payload?.restore_kind === "ARCHIVE") return undefined;
    if (!["trip.activate", "trip.cancel", "trip.restore", "trip.update_boundaries"].includes(commandType)) return undefined;
    const service = trustedClockRef.current;
    if (!service || service.isDisposed()) throw new ExecutionAdapterError("TRUSTED_TIME_REQUIRED", "Reconnect for current trusted trip time.");
    const clock = await service.getClockTrustSnapshot();
    if (clock.anchorState !== "ANCHORED") throw new ExecutionAdapterError("TRUSTED_TIME_REQUIRED", "Reconnect for current trusted trip time. Your draft is retained.");
    return clock;
  }, []);
  const previewExecutionEditorLocalFirst = useCallback(async (params: { tripId: string; intent: ExecutionEditorIntent; operationId?: string }) => {
    const active = requireUnlockedStorage(); const revision = localDataRevisionRef.current;
    const clock = await editorClock(params.intent.commandType, params.intent.payload);
    if (activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Session changed while preparing this editor.");
    const result = await previewExecutionEditorIntent({ ...params, store: active.store, clock, clientCreatedAtIso: new Date().toISOString() });
    const accessible = await active.store.isScopeAccessible(tripScopeId(params.tripId));
    if (!accessible || activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Access changed while preparing this editor.");
    if (revision !== localDataRevisionRef.current) throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved source changed. Review again.");
    return result;
  }, [editorClock, requireUnlockedStorage]);
  const queueReviewedRecordLocalFirst = useCallback(async (params: { tripId: string; intent: ExecutionEditorIntent; expectedSourceKey: string; onLocalCommit?: () => void }) => {
    const active = requireUnlockedStorage(); const operationId = await mintUuidV4(); const clock = await editorClock(params.intent.commandType, params.intent.payload);
    if (activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Session changed before saving this record.");
    const onBeforeCommitInTx = async (tx: Parameters<SyncStore["assertV3ReadyInTx"]>[0]) => {
      const accessible = await active.store.isScopeAccessible(tripScopeId(params.tripId), tx);
      if (!accessible || activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Access or attachment changed before record commit.");
    };
    const common = { store: active.store, tripId: params.tripId, operationId, expectedSourceKey: params.expectedSourceKey, clientCreatedAtIso: new Date().toISOString(), onBeforeCommitInTx };
    const p = params.intent.payload; const id = params.intent.entityId;
    let result: unknown;
    switch (params.intent.commandType) {
      case "booking.upsert": result = await queueBookingUpsertOffline({ ...common, bookingId: id, payload: p }); break;
      case "booking.cancel": result = await queueBookingCancelOffline({ ...common, bookingId: id, reason: typeof p.reason === "string" ? p.reason : undefined, removeLinkedScheduleItems: p.remove_linked_schedule_items === true }); break;
      case "lodging.upsert": result = await queueLodgingUpsertOffline({ ...common, lodgingId: id, payload: p }); break;
      case "lodging.delete": result = await queueLodgingDeleteOffline({ ...common, lodgingId: id }); break;
      case "needs_review.resolve": result = await queueNeedsReviewResolveOffline({ ...common, entryKey: String(p.entry_key), resolutionAction: p.resolution_action as "REATTACH" | "EDIT" | "MARK_CANCELLED", targetKind: p.target_kind as "LEG", targetId: p.target_id as string | undefined, scheduledDay: p.scheduled_day as number | null | undefined, bookingUpdates: p.booking_updates as Record<string, unknown> | undefined }); break;
      case "checklist.item.create": result = await queueChecklistItemCreateOffline({ ...common, checklistItemId: id, title: String(p.title), phase: p.phase as "OTHER", dueDate: p.due_date as string | null, notes: p.notes as string, linkedPlaceId: p.linked_place_id as string | null, linkedBookingId: p.linked_booking_id as string | null }); break;
      case "checklist.item.delete": result = await queueChecklistItemDeleteOffline({ ...common, checklistItemId: id }); break;
      case "checklist.item.update": result = await queueChecklistItemUpdateOffline({ ...common, checklistItemId: id, patch: p }); break;
      case "trip.settings.update": result = await queueTripSettingsUpdateOffline({ ...common, patch: Object.fromEntries(Object.entries(p).filter(([k]) => k !== "reset_to_defaults")), resetToDefaults: p.reset_to_defaults === true }); break;
      case "trip.activate": { if (!clock) throw new Error("Current trusted time unavailable."); result = await queueTripActivateOffline({ ...common, clock }); break; }
      case "trip.complete": result = await queueTripCompleteOffline({ ...common, confirmComplete: p.confirm_complete === true }); break;
      case "trip.cancel": { if (!clock) throw new Error("Current trusted time unavailable."); result = await queueTripCancelOffline({ ...common, confirmCancel: p.confirm_cancel === true, acknowledgeActiveHardBookings: p.acknowledge_active_hard_bookings === true, nowUtcIso: clock.trustedNowUtcIso }); break; }
      case "trip.archive": result = await queueTripArchiveOffline(common); break;
      case "trip.restore": { if (!clock && p.restore_kind === "TRASH") throw new Error("Current trusted time unavailable."); result = await queueTripRestoreOffline({ ...common, restoreKind: p.restore_kind as "ARCHIVE" | "TRASH", nowUtcIso: clock?.trustedNowUtcIso }); break; }
      case "trip.update_boundaries": { if (!clock) throw new Error("Current trusted time unavailable."); result = await queueTripUpdateBoundariesOffline({ ...common, proposed: p, confirmHardBookingImpact: p.confirm_hard_booking_impact === true, outOfRangeScheduleDecision: p.out_of_range_schedule_decision as "PARK_NEEDS_REVIEW" | null, nowUtcIso: clock.trustedNowUtcIso }); break; }
      default: throw new ExecutionAdapterError("EDITOR_NOT_SUPPORTED", "Use the dedicated execution adapter for this task.");
    }
    params.onLocalCommit?.();
    if (activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Session changed while saving.");
    await finalizeExecutionMutation(); return result;
  }, [editorClock, finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage]);
  const reapplyExecutionEditorLocalFirst = useCallback(async (params: { tripId: string; operationId: string; intent: ExecutionEditorIntent; expectedSourceKey: string; onLocalCommit?: () => void }) => {
    const active = requireUnlockedStorage();
    if (isOfflineRef.current) throw new ExecutionAdapterError("LATEST_SOURCE_UNAVAILABLE", "Reconnect to obtain current authorized server data. Keep this draft while offline.");
    const refreshed = await syncNow({ force: true, trigger: "manual" });
    if (activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Session changed while refreshing recovery.");
    if (!refreshed || refreshed.status !== "OK" || refreshed.hasMore) throw new ExecutionAdapterError("LATEST_SOURCE_UNAVAILABLE", "Current authorized server data could not finish loading. Keep the draft and try again.");
    const replacementOperationId = await mintUuidV4(); const clock = await editorClock(params.intent.commandType, params.intent.payload);
    if (activeStorageRef.current !== active || isOfflineRef.current) throw new ScopeAccessRevokedError("Recovery access or connection changed.");
    await reapplyExecutionEditorIntent({ ...params, store: active.store, replacementOperationId, clock, clientCreatedAtIso: new Date().toISOString(), onBeforeCommitInTx: async tx => {
      const accessible = await active.store.isScopeAccessible(tripScopeId(params.tripId), tx);
      if (!accessible || activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Recovery access changed before commit.");
    } });
    params.onLocalCommit?.();
    if (activeStorageRef.current !== active) throw new ScopeAccessRevokedError("Recovery session changed.");
    await finalizeExecutionMutation();
  }, [editorClock, finalizeExecutionMutation, mintUuidV4, requireUnlockedStorage, syncNow]);

  const evaluateTrustedClockNow = useCallback(async (): Promise<TrustedClockEvaluation | null> => {
    const attachSeq = runtimeAttachmentSeqRef.current;
    const clockService = trustedClockRef.current;
    if (!clockService || clockService.isDisposed()) {
      return null;
    }
    try {
      const result = await clockService.evaluateClockNow();
      if (
        attachSeq !== runtimeAttachmentSeqRef.current ||
        trustedClockRef.current !== clockService ||
        clockService.isDisposed()
      ) {
        return null;
      }
      return result;
    } catch (err) {
      if (
        attachSeq !== runtimeAttachmentSeqRef.current ||
        trustedClockRef.current !== clockService ||
        clockService.isDisposed()
      ) {
        return null;
      }
      throw err;
    }
  }, []);

  const evaluateTripEffectiveStateLocalFirst = useCallback(
    async (
      tripId: string,
      deviceTimezone?: string
    ): Promise<OfflineEffectiveTripStateResult> => {
      const attachSeq = runtimeAttachmentSeqRef.current;
      const active = requireUnlockedStorage();
      const clockService = trustedClockRef.current;
      if (!clockService || clockService.isDisposed()) {
        throw new ScopeAccessRevokedError("Trusted clock service is not initialized or disposed.");
      }
      return loadConsistentTripEffectiveState({
        store: active.store,
        clockService,
        tripId,
        deviceTimezone,
        isSessionAttached: () =>
          attachSeq === runtimeAttachmentSeqRef.current &&
          activeStorageRef.current === active &&
          trustedClockRef.current === clockService &&
          !clockService.isDisposed(),
      });
    },
    [requireUnlockedStorage]
  );

  const loadTripTodayLocalFirst = useCallback(
    async (
      tripId: string,
      deviceTimezone?: string
    ): Promise<V3ScopedReadResult<LocalTodayProjection>> => {
      const attachSeq = runtimeAttachmentSeqRef.current;
      const active = requireUnlockedStorage();
      const clockService = trustedClockRef.current;
      if (!clockService || clockService.isDisposed()) {
        return { availability: "V3_BOOTSTRAP_REQUIRED", data: null };
      }
      return loadConsistentTripTodayProjection({
        store: active.store,
        clockService,
        tripId,
        deviceTimezone,
        isSessionAttached: () =>
          attachSeq === runtimeAttachmentSeqRef.current &&
          activeStorageRef.current === active &&
          trustedClockRef.current === clockService &&
          !clockService.isDisposed(),
      });
    },
    [requireUnlockedStorage]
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
      const attachSeq = runtimeAttachmentSeqRef.current;
      const outcome = await authSessionManager.executeAuthorizedApiCall((accessToken) =>
        apiClient.previewMaterializeTripDates(tripId, body, accessToken)
      );
      if (!outcome.ok && outcome.outcome === "LOCKED_REAUTH_REQUIRED") {
        await enterLockedProtectedState();
      } else if (
        outcome.ok &&
        attachSeq === runtimeAttachmentSeqRef.current &&
        activeStorageRef.current &&
        typeof (outcome.data as unknown as Record<string, unknown>)?.tzdb_version === "string"
      ) {
        await activeStorageRef.current.store.setServerTzdbVersion(
          String((outcome.data as unknown as Record<string, unknown>).tzdb_version)
        );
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
      getV3BootstrapStatus,
      loadTripScheduleItems,
      loadTripBookings,
      loadTripLodgings,
      loadTripChecklist,
      loadTrashedTrips,
      loadTripPendingChanges,
      loadAllPendingChanges,
      evaluateTripConflictsLocalFirst,
      previewRippleShiftLocalFirst,
      previewDisruptionRecoveryLocalFirst,
      previewTransportSwitchLocalFirst,
      previewTripCancelLocalFirst,
      previewTripBoundariesLocalFirst,
      previewRippleShiftOnline,
      previewDisruptionRecoveryOnline,
      previewTransportSwitchOnline,
      previewTripCancelOnline,
      previewTripBoundariesOnline,
      queueScheduleItemCreateLocalFirst,
      previewScheduleItemCreateLocalFirst,
      previewScheduleItemUpdateLocalFirst,
      queueScheduleItemUpdateLocalFirst,
      queueScheduleItemDeleteLocalFirst,
      queueScheduleItemSetStatusLocalFirst,
      queueScheduleItemPinToggleLocalFirst,
      queueRippleShiftApplyLocalFirst,
      queueDisruptionApplyLocalFirst,
      queueTransportSwitchLocalFirst,
      queueBookingUpsertLocalFirst,
      queueBookingCancelLocalFirst,
      queueNeedsReviewResolveLocalFirst,
      queueLodgingUpsertLocalFirst,
      queueLodgingDeleteLocalFirst,
      queueChecklistItemCreateLocalFirst,
      queueChecklistItemUpdateLocalFirst,
      queueChecklistItemSetStatusLocalFirst,
      queueChecklistItemDeleteLocalFirst,
      queueTripActivateLocalFirst,
      queueTripCompleteLocalFirst,
      queueTripCancelLocalFirst,
      queueTripArchiveLocalFirst,
      queueTripRestoreLocalFirst,
      queueTripUpdateBoundariesLocalFirst,
      queueTripSettingsUpdateLocalFirst,
      loadExecutionRecoveryEditorLocalFirst,
      previewExecutionEditorLocalFirst,
      queueReviewedRecordLocalFirst,
      reapplyExecutionEditorLocalFirst,
      evaluateTrustedClockNow,
      evaluateTripEffectiveStateLocalFirst,
      loadTripTodayLocalFirst,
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
      getV3BootstrapStatus,
      loadTripScheduleItems,
      loadTripBookings,
      loadTripLodgings,
      loadTripChecklist,
      loadTrashedTrips,
      loadTripPendingChanges,
      loadAllPendingChanges,
      evaluateTripConflictsLocalFirst,
      previewRippleShiftLocalFirst,
      previewDisruptionRecoveryLocalFirst,
      previewTransportSwitchLocalFirst,
      previewTripCancelLocalFirst,
      previewTripBoundariesLocalFirst,
      previewRippleShiftOnline,
      previewDisruptionRecoveryOnline,
      previewTransportSwitchOnline,
      previewTripCancelOnline,
      previewTripBoundariesOnline,
      queueScheduleItemCreateLocalFirst,
      previewScheduleItemCreateLocalFirst,
      previewScheduleItemUpdateLocalFirst,
      queueScheduleItemUpdateLocalFirst,
      queueScheduleItemDeleteLocalFirst,
      queueScheduleItemSetStatusLocalFirst,
      queueScheduleItemPinToggleLocalFirst,
      queueRippleShiftApplyLocalFirst,
      queueDisruptionApplyLocalFirst,
      queueTransportSwitchLocalFirst,
      queueBookingUpsertLocalFirst,
      queueBookingCancelLocalFirst,
      queueNeedsReviewResolveLocalFirst,
      queueLodgingUpsertLocalFirst,
      queueLodgingDeleteLocalFirst,
      queueChecklistItemCreateLocalFirst,
      queueChecklistItemUpdateLocalFirst,
      queueChecklistItemSetStatusLocalFirst,
      queueChecklistItemDeleteLocalFirst,
      queueTripActivateLocalFirst,
      queueTripCompleteLocalFirst,
      queueTripCancelLocalFirst,
      queueTripArchiveLocalFirst,
      queueTripRestoreLocalFirst,
      queueTripUpdateBoundariesLocalFirst,
      queueTripSettingsUpdateLocalFirst,
      loadExecutionRecoveryEditorLocalFirst,
      previewExecutionEditorLocalFirst,
      queueReviewedRecordLocalFirst,
      reapplyExecutionEditorLocalFirst,
      evaluateTrustedClockNow,
      evaluateTripEffectiveStateLocalFirst,
      loadTripTodayLocalFirst,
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
          <AppRuntimeContext.Provider value={contextValue}>{children}<DraftUpdateNotice/></AppRuntimeContext.Provider>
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
