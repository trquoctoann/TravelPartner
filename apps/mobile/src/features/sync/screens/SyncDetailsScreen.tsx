import React, { useEffect, useRef, useState } from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import { humanizeCode, StatusChip, type ChipTone } from "@/features/r1_1/shared";
import {
  type PendingOperationRecord,
  type SyncCommandType,
  V3_SYNC_COMMAND_TYPES,
} from "@/platform/sync/syncStore";
import { ScopeAccessRevokedError } from "@/platform/time/trustedClock";
import {
  ActionButton,
  AdaptiveScreenContainer,
  ScalableText,
  SectionCard,
  useAdaptiveFontLayout,
} from "@/shared/ui/fontLayout";
import {
  GlobalNavigationBar,
  type GlobalNavDestination,
  TripNavigationBar,
  type TripNavDestination,
} from "@/shared/ui/NavigationBar";
import { StateBanner } from "@/shared/ui/StateBanner";
import { resolveSyncLineSummary } from "@/shared/ui/SyncStatusLine";
import { colors, radii, spacing, typography } from "@/shared/ui/tokens";

const TRIP_WIDE_BARRIER_COMMANDS = new Set<SyncCommandType>([
  "trip.create",
  "trip.delete",
  "trip.finalize_route",
  "trip.start_known_route",
  "trip.return_to_exploring",
  "trip.activate",
  "trip.complete",
  "trip.cancel",
  "trip.archive",
  "trip.restore",
  "trip.update_boundaries",
]);

const PLAN_COUPLED_BARRIER_COMMANDS = new Set<SyncCommandType>([
  "plan.structure.apply",
  "plan.dates.materialize",
  "plan.transit.select_option",
  "plan.boundary_transit.set",
  "schedule.item.create",
  "schedule.item.update",
  "schedule.item.delete",
  "schedule.item.pin_toggle",
  "schedule.ripple_shift.apply",
  "schedule.disruption.apply",
  "schedule.transport.switch",
  "booking.upsert",
  "booking.cancel",
  "needs_review.resolve",
  "lodging.upsert",
  "lodging.delete",
  "trip.settings.update",
]);

const PLAN_COUPLED_ENTITIES = new Set<string>([
  "trip",
  "candidate_route",
  "trip_plan",
  "trip_budget",
  "wishlist_item",
  "booking",
  "schedule_item",
  "trip_lodging",
]);

function describeOperationCommand(commandType: SyncCommandType): string {
  switch (commandType) {
    case "trip.create":
      return "New trip draft";
    case "trip.update":
      return "Trip details update";
    case "trip.delete":
      return "Delete trip";
    case "route.create":
    case "route.update_meta":
    case "route.stop.update_details":
    case "route.transit.upsert":
    case "route.day_trip.upsert":
    case "route.cost_line.upsert":
    case "route.cost_line.remove":
    case "route.delete":
    case "route.set_anchor":
      return "Candidate route change";
    case "route.structure.apply":
      return "Candidate route structural edit";
    case "trip.finalize_route":
      return "Finalize candidate route";
    case "trip.start_known_route":
      return "Start known route plan";
    case "trip.return_to_exploring":
      return "Return to exploring";
    case "plan.structure.apply":
      return "Trip plan structural edit";
    case "plan.dates.materialize":
      return "Calendar date setup";
    case "plan.transit.select_option":
    case "plan.boundary_transit.set":
      return "Transit choice update";
    case "budget.confirm_initial_baseline":
    case "budget.estimate.upsert":
      return "Trip budget update";
    case "wishlist.upsert":
    case "wishlist.override_hours":
    case "wishlist.remove":
      return "Trip wishlist change";
    case "place.create_manual":
      return "Manual saved place";
    case "schedule.item.create":
    case "schedule.item.update":
    case "schedule.item.delete":
    case "schedule.item.set_status":
    case "schedule.item.pin_toggle":
      return "Day schedule update";
    case "schedule.ripple_shift.apply":
      return "Day-plan delay shift";
    case "schedule.disruption.apply":
      return "Disruption recovery change";
    case "schedule.transport.switch":
      return "Transport switch update";
    case "booking.upsert":
    case "booking.cancel":
      return "Booking update";
    case "needs_review.resolve":
      return "Needs Review resolution";
    case "lodging.upsert":
    case "lodging.delete":
      return "Lodging update";
    case "checklist.item.create":
    case "checklist.item.update":
    case "checklist.item.set_status":
    case "checklist.item.delete":
      return "Checklist item update";
    case "trip.activate":
    case "trip.complete":
    case "trip.cancel":
    case "trip.archive":
    case "trip.restore":
    case "trip.update_boundaries":
    case "trip.settings.update":
      return "Trip lifecycle or settings update";
    default:
      return humanizeCode(commandType);
  }
}

interface DescribedOperation {
  readonly op: PendingOperationRecord;
  readonly title: string;
  readonly statusLabel: string;
  readonly statusTone: ChipTone;
  readonly dependencyDetail: string;
  readonly isV3Conflict: boolean;
  readonly canOpenSupportedConflict: boolean;
}

function describeQueuedOperations(
  operations: readonly PendingOperationRecord[],
  isOffline: boolean
): readonly DescribedOperation[] {
  const ordered = [...operations].sort((a, b) => a.seq - b.seq);
  return ordered.map((op, index) => {
    const earlier = ordered.slice(0, index);
    const isV3 = V3_SYNC_COMMAND_TYPES.has(op.commandType);
    const title = describeOperationCommand(op.commandType);

    if (op.status === "CONFLICT") {
      return {
        op,
        title,
        statusLabel: "Needs review",
        statusTone: "warning",
        dependencyDetail: isV3
          ? "Saved on this device. Review this specific change against current authorized source and renew its decisions."
          : "Saved on this device. Review this conflict to keep your draft or adopt the server version.",
        isV3Conflict: isV3,
        canOpenSupportedConflict: true,
      };
    }

    if (op.status === "FAILED_TERMINAL") {
      return {
        op,
        title,
        statusLabel: "Sync failed",
        statusTone: "error",
        dependencyDetail: op.errorDetail
          ? `Server rejected this change: ${op.errorDetail}`
          : op.errorCode
            ? `Sync failed (${humanizeCode(op.errorCode)}). Review before retrying.`
            : "Sync failed. Check connection or conflict status before retrying.",
        isV3Conflict: false,
        canOpenSupportedConflict: false,
      };
    }

    // Check causal FIFO / barrier prerequisites mirroring SyncStore.getNextUploadableOperation().
    const sameEntityBlocker = earlier.find(
      (prev) => prev.entityType === op.entityType && prev.entityId === op.entityId
    );
    const tripBarrierBlocker = op.scopeId
      ? earlier.find(
          (prev) =>
            prev.scopeId === op.scopeId &&
            (TRIP_WIDE_BARRIER_COMMANDS.has(prev.commandType) ||
              TRIP_WIDE_BARRIER_COMMANDS.has(op.commandType))
        )
      : undefined;
    const planBarrierBlocker =
      op.scopeId && PLAN_COUPLED_ENTITIES.has(op.entityType)
        ? earlier.find(
            (prev) =>
              prev.scopeId === op.scopeId &&
              (PLAN_COUPLED_BARRIER_COMMANDS.has(prev.commandType) ||
                (PLAN_COUPLED_BARRIER_COMMANDS.has(op.commandType) &&
                  PLAN_COUPLED_ENTITIES.has(prev.entityType)))
          )
        : undefined;

    const blocker = sameEntityBlocker ?? tripBarrierBlocker ?? planBarrierBlocker;
    if (blocker) {
      const blockerLabel = describeOperationCommand(blocker.commandType);
      const blockerReason =
        blocker.status === "CONFLICT"
          ? `Waiting until earlier "${blockerLabel}" conflict is reviewed.`
          : `Waiting for earlier "${blockerLabel}" change in queue order.`;
      return {
        op,
        title,
        statusLabel: "Waiting in order",
        statusTone: "info",
        dependencyDetail: blockerReason,
        isV3Conflict: false,
        canOpenSupportedConflict: false,
      };
    }

    return {
      op,
      title,
      statusLabel: isOffline ? "Saved offline" : "Waiting to sync",
      statusTone: "info",
      dependencyDetail: isOffline
        ? "Saved on this device. Will sync automatically once connected."
        : "Saved on this device and queued for server confirmation.",
      isV3Conflict: false,
      canOpenSupportedConflict: false,
    };
  });
}

export interface SyncDetailsScreenProps {
  readonly tripId?: string;
  readonly onBack?: () => void;
  readonly onOpenConflict?: (operationId: string) => void;
  readonly onOpenSignIn?: () => void;
  readonly onSelectGlobalNav?: (destination: GlobalNavDestination) => void;
  readonly onSelectTripNav?: (destination: TripNavDestination) => void;
}

interface LoadedSyncQueueState {
  readonly scopeKey: string;
  readonly loading: boolean;
  readonly error: string | null;
  readonly operations: readonly PendingOperationRecord[];
}

/**
 * Truthful Offline & Sync details screen (`/more/sync` global and `/trips/[tripId]/more/sync`
 * trip-scoped). Lists all authorized queued operations without an artificial 3-item cap,
 * preserves coordinator-owned retry/backoff, and guards Sync v3 conflicts against R1.1 misrouting.
 */
export function SyncDetailsScreen({
  tripId,
  onBack,
  onOpenConflict,
  onOpenSignIn,
  onSelectGlobalNav,
  onSelectTripNav,
}: SyncDetailsScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const {
    sessionPhase,
    accountProfile,
    isOffline,
    authSyncState,
    protocolState,
    trips,
    conflicts,
    lastSyncedAt,
    isSyncing,
    localDataRevision,
    syncNow,
    loadTripPendingChanges,
    loadAllPendingChanges,
  } = useAppRuntime();

  const accountId = accountProfile?.accountId ?? null;
  const scopeKey = tripId ? `trip:${tripId}` : "global";
  const scopedTrip = tripId ? (trips.find((item) => item.id === tripId) ?? null) : null;

  const [loaded, setLoaded] = useState<LoadedSyncQueueState>({
    scopeKey,
    loading: true,
    error: null,
    operations: [],
  });
  const loadSeqRef = useRef(0);
  const activeKeyRef = useRef({ scopeKey, accountId, sessionPhase });
  activeKeyRef.current = { scopeKey, accountId, sessionPhase };

  useEffect(() => {
    loadSeqRef.current += 1;
    const seq = loadSeqRef.current;

    if (sessionPhase !== "AUTHENTICATED" || !accountId) {
      setLoaded({ scopeKey, loading: false, error: null, operations: [] });
      return;
    }

    setLoaded((prev) =>
      prev.scopeKey === scopeKey
        ? { ...prev, loading: true, error: null }
        : { scopeKey, loading: true, error: null, operations: [] }
    );

    let cancelled = false;
    const isStillCurrent = (): boolean =>
      !cancelled &&
      loadSeqRef.current === seq &&
      activeKeyRef.current.scopeKey === scopeKey &&
      activeKeyRef.current.accountId === accountId &&
      activeKeyRef.current.sessionPhase === "AUTHENTICATED";

    const runLoad = async (): Promise<void> => {
      try {
        const ops = tripId
          ? await loadTripPendingChanges(tripId)
          : await loadAllPendingChanges();
        if (!isStillCurrent()) {
          return;
        }
        setLoaded({
          scopeKey,
          loading: false,
          error: null,
          operations: ops,
        });
      } catch (error) {
        if (!isStillCurrent()) {
          return;
        }
        setLoaded({
          scopeKey,
          loading: false,
          error:
            error instanceof ScopeAccessRevokedError
              ? "Access to this trip was revoked on this device."
              : error instanceof Error
                ? error.message
                : t("shell.errorTitle"),
          operations: [],
        });
      }
    };

    void runLoad();
    return () => {
      cancelled = true;
    };
  }, [
    accountId,
    loadAllPendingChanges,
    loadTripPendingChanges,
    localDataRevision,
    scopeKey,
    sessionPhase,
    t,
    tripId,
  ]);

  const safeOperations = loaded.scopeKey === scopeKey ? loaded.operations : [];
  const described = describeQueuedOperations(safeOperations, isOffline);
  const scopedConflicts = tripId
    ? conflicts.filter(
        (c) => c.entityId === tripId || (scopedTrip && c.scopeId === scopedTrip.scopeId)
      )
    : conflicts;

  const conflictCount = Math.max(
    scopedConflicts.length,
    safeOperations.filter((op) => op.status === "CONFLICT").length
  );
  const failedCount = safeOperations.filter((op) => op.status === "FAILED_TERMINAL").length;
  const pendingCount = safeOperations.filter((op) => op.status === "PENDING").length;

  const summary = resolveSyncLineSummary({
    protocolState,
    authSyncState,
    conflictCount,
    failedCount,
    pendingCount,
    isSyncing,
    isOffline,
    lastSyncedAt,
  });

  const canSyncNow =
    !isSyncing &&
    protocolState !== "UPGRADE_REQUIRED" &&
    authSyncState !== "REAUTH_REQUIRED";

  return (
    <AdaptiveScreenContainer testID="sync-details-screen">
      <View style={[styles.mainContent, { gap: metrics.sectionGap }]}>
        <View style={styles.headerBlock}>
          {scopedTrip ? (
            <ScalableText style={[styles.eyebrow, { fontSize: metrics.captionFontSize }]}>
              {scopedTrip.title}
            </ScalableText>
          ) : null}
          <ScalableText
            accessibilityRole="header"
            style={[
              styles.heading,
              { fontSize: metrics.isLargeFont ? metrics.headingFontSize : typography.display },
            ]}
          >
            {t("b51.syncHeadline")}
          </ScalableText>
          <ScalableText style={[styles.subtitle, { fontSize: metrics.captionFontSize }]}>
            {t("b51.syncSubtitle")}
          </ScalableText>
        </View>

        {protocolState === "UPGRADE_REQUIRED" ? (
          <StateBanner
            testID="sync-details-upgrade-banner"
            tone="error"
            title={t("sync.upgradeTitle")}
            message={t("sync.upgradeBody")}
          />
        ) : null}

        {authSyncState === "REAUTH_REQUIRED" ? (
          <StateBanner
            testID="sync-details-reauth-banner"
            tone="warning"
            title={t("trips.reauthOfflineTitle")}
            message={t("trips.reauthOfflineBody")}
            actionLabel={!isOffline && onOpenSignIn ? t("trips.reauthSignInAction") : undefined}
            onAction={onOpenSignIn}
          />
        ) : null}

        {loaded.error ? (
          <StateBanner
            testID="sync-details-error-banner"
            tone="error"
            title={t("shell.errorTitle")}
            message={loaded.error}
          />
        ) : null}

        <SectionCard title="Device sync status" testID="sync-details-summary-card">
          <ScalableText
            testID="sync-details-summary-text"
            style={[styles.summaryText, { fontSize: metrics.bodyFontSize }]}
          >
            {summary.text}
          </ScalableText>
          <ScalableText
            softBreak
            testID="sync-details-last-synced"
            style={[styles.metaText, { fontSize: metrics.captionFontSize }]}
          >
            {`${t("sync.lastSyncedLabel")}: ${lastSyncedAt ?? t("sync.neverSynced")}`}
          </ScalableText>
          <ScalableText
            testID="sync-details-counts"
            style={[styles.metaText, { fontSize: metrics.captionFontSize }]}
          >
            {`Pending: ${pendingCount} · Needs review: ${conflictCount} · Failed: ${failedCount}`}
          </ScalableText>
          <ActionButton
            testID="sync-details-sync-now-button"
            variant="secondary"
            label={isSyncing ? t("sync.syncing") : t("sync.syncNow")}
            busyLabel={t("sync.syncing")}
            loading={isSyncing}
            disabled={!canSyncNow}
            unavailableReason={
              protocolState === "UPGRADE_REQUIRED"
                ? "Update TravelPartner to resume syncing."
                : authSyncState === "REAUTH_REQUIRED"
                  ? "Sign in again when connected to resume syncing."
                  : null
            }
            onPress={() => {
              void syncNow({ force: true, trigger: "manual" });
            }}
          />
        </SectionCard>

        <SectionCard
          title={`Changes on this device (${described.length})`}
          testID="sync-details-queue-card"
        >
          {loaded.loading ? (
            <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
              {t("common.loading")}
            </ScalableText>
          ) : described.length === 0 ? (
            <View style={styles.emptyBlock} testID="sync-details-empty-queue">
              <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
                {t("b51.syncEmptyQueue")}
              </ScalableText>
              <ScalableText style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                {t("b51.syncAllCaughtUp")}
              </ScalableText>
            </View>
          ) : (
            <View style={styles.operationsList} testID="sync-details-operations-list">
              {described.map((entry) => (
                <View
                  key={entry.op.operationId}
                  testID={`sync-op-row-${entry.op.operationId}`}
                  style={styles.operationCard}
                >
                  <View style={styles.opHeaderRow}>
                    <ScalableText
                      style={[styles.opTitle, { fontSize: metrics.bodyFontSize }]}
                    >
                      {entry.title}
                    </ScalableText>
                    <StatusChip label={entry.statusLabel} tone={entry.statusTone} />
                  </View>
                  <ScalableText
                    style={[styles.metaText, { fontSize: metrics.captionFontSize }]}
                  >
                    {entry.dependencyDetail}
                  </ScalableText>
                  <ScalableText
                    softBreak
                    style={[styles.opIdText, { fontSize: metrics.captionFontSize }]}
                  >
                    {`Saved change ${entry.op.seq}`}
                  </ScalableText>
                  {entry.canOpenSupportedConflict && onOpenConflict ? (
                    <ActionButton
                      testID={`sync-op-review-${entry.op.operationId}`}
                      variant="secondary"
                      label={t("trips.reviewConflictButton")}
                      onPress={() => onOpenConflict(entry.op.operationId)}
                    />
                  ) : null}
                  {entry.isV3Conflict ? (
                    <View
                      testID={`sync-op-v3-notice-${entry.op.operationId}`}
                      style={styles.v3Notice}
                    >
                      <ScalableText
                        style={[styles.v3NoticeTitle, { fontSize: metrics.captionFontSize }]}
                      >
                        Review this saved change
                      </ScalableText>
                      <ScalableText
                        style={[styles.metaText, { fontSize: metrics.captionFontSize }]}
                      >
                        Open its task editor to inspect current source, keep the draft or discard only the identified local intent. Reapply requires current authorized server data.
                      </ScalableText>
                    </View>
                  ) : null}
                </View>
              ))}
            </View>
          )}
        </SectionCard>

        {onBack ? (
          <ActionButton
            testID="sync-details-back-button"
            variant="secondary"
            label={t("common.back")}
            onPress={onBack}
          />
        ) : null}
      </View>

      <View style={styles.footerBlock}>
        {tripId && onSelectTripNav ? (
          <TripNavigationBar active="more" onSelect={onSelectTripNav} />
        ) : !tripId && onSelectGlobalNav ? (
          <GlobalNavigationBar active="profile" onSelect={onSelectGlobalNav} />
        ) : null}
      </View>
    </AdaptiveScreenContainer>
  );
}

const styles = StyleSheet.create({
  mainContent: {
    flexGrow: 1,
  },
  footerBlock: {
    gap: spacing.sm,
    marginTop: spacing.sm,
  },
  headerBlock: {
    gap: spacing.xs,
  },
  eyebrow: {
    color: colors.textSecondary,
    fontWeight: "600",
  },
  heading: {
    fontWeight: "600",
    color: colors.textPrimary,
    letterSpacing: -0.3,
  },
  subtitle: {
    color: colors.textSecondary,
  },
  summaryText: {
    fontWeight: "600",
    color: colors.textPrimary,
  },
  bodyText: {
    color: colors.textPrimary,
  },
  metaText: {
    color: colors.textSecondary,
  },
  emptyBlock: {
    gap: spacing.xs,
  },
  operationsList: {
    gap: spacing.md,
  },
  operationCard: {
    backgroundColor: colors.surfaceMuted,
    borderColor: colors.line,
    borderWidth: 1,
    borderRadius: radii.md,
    padding: spacing.md,
    gap: spacing.xs,
  },
  opHeaderRow: {
    flexDirection: "row",
    flexWrap: "wrap",
    alignItems: "center",
    justifyContent: "space-between",
    gap: spacing.sm,
  },
  opTitle: {
    fontWeight: "600",
    color: colors.textPrimary,
  },
  opIdText: {
    color: colors.textSecondary,
  },
  v3Notice: {
    backgroundColor: colors.warningBg,
    borderColor: colors.warningBorder,
    borderWidth: 1,
    borderRadius: radii.sm,
    padding: spacing.sm,
    gap: spacing.xs,
    marginTop: spacing.xs,
  },
  v3NoticeTitle: {
    color: colors.warningText,
    fontWeight: "600",
  },
});
