import React, { useEffect, useRef, useState } from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import { TodayFacts } from "@/features/execution/TodayFacts";
import { humanizeCode, StatusChip } from "@/features/r1_1/shared";
import {
  formatClockTrustNote,
  formatTripPhaseLabel,
  tripPhaseChipTone,
} from "@/features/trips/tripHelpers";
import type { V3ScopedReadResult } from "@/platform/sync/syncStore";
import {
  type LocalTodayOrderedItem,
  type LocalTodayProjection,
  ScopeAccessRevokedError,
  StaleTripBasisError,
} from "@/platform/time/trustedClock";
import {
  ActionButton,
  AdaptiveScreenContainer,
  ScalableText,
  SectionCard,
  useAdaptiveFontLayout,
} from "@/shared/ui/fontLayout";
import { TripNavigationBar, type TripNavDestination } from "@/shared/ui/NavigationBar";
import { StateBanner } from "@/shared/ui/StateBanner";
import { SyncStatusLine } from "@/shared/ui/SyncStatusLine";
import { colors, radii, spacing, typography } from "@/shared/ui/tokens";

export interface TripTodayScreenProps {
  readonly tripId: string;
  readonly isFocused?: boolean;
  readonly onBack?: () => void;
  readonly onOpenPlan?: () => void;
  readonly onOpenSyncDetails?: () => void;
  readonly onOpenActivity?: (itemId: string) => void;
  readonly onOpenChecklist?: () => void;
  readonly onSelectTripNav?: (destination: TripNavDestination) => void;
}

interface LoadedTodayState {
  readonly sourceKey?: string;
  readonly tripId: string;
  readonly loading: boolean;
  readonly error: string | null;
  readonly accessRevoked: boolean;
  readonly result: V3ScopedReadResult<LocalTodayProjection> | null;
}

function createEmptyTodayState(tripId: string, loading: boolean): LoadedTodayState {
  return {
    tripId,
    loading,
    error: null,
    accessRevoked: false,
    result: null,
  };
}

function formatTodayItemTiming(item: LocalTodayOrderedItem): {
  readonly primaryTime: string;
  readonly secondaryBasis: string;
} {
  const basis = item.timeBasis.trim().toUpperCase();
  const dayPrefix = item.dayIndex !== null ? `Day ${item.dayIndex}` : "Day unassigned";
  const localTime = item.localTime ?? "Time not set";

  if (basis === "RELATIVE_DAY") {
    // Strictly never fabricate UTC for RELATIVE_DAY items.
    return {
      primaryTime: `${dayPrefix} · ${localTime}`,
      secondaryBasis: `Relative day (dates not set) · ${item.ianaTimezone}`,
    };
  }

  if (basis === "FIXED_INSTANT") {
    const datePart = item.localDate ?? dayPrefix;
    const utcPart = item.startUtc
      ? item.endUtc
        ? `UTC ${item.startUtc} to ${item.endUtc}`
        : `UTC ${item.startUtc}`
      : "Fixed instant";
    return {
      primaryTime: `${datePart} · ${localTime} (${item.ianaTimezone})`,
      secondaryBasis: `Fixed instant · ${utcPart}`,
    };
  }

  const datePart = item.localDate ?? dayPrefix;
  const utcSuffix = item.startUtc ? ` · UTC ${item.startUtc}` : "";
  return {
    primaryTime: `${datePart} · ${localTime} (${item.ianaTimezone})`,
    secondaryBasis: `Local wall time${utcSuffix}`,
  };
}

function formatExecutionStatus(status: string): string {
  switch (status.trim().toUpperCase()) {
    case "DONE":
      return "Done";
    case "SKIPPED":
      return "Skipped";
    case "IN_PROGRESS":
      return "In progress";
    case "PLANNED":
    case "SCHEDULED":
    default:
      return "Planned";
  }
}

/**
 * Strictly read-only Today screen (`/trips/[tripId]/today`) backed by accepted R1.2-B4
 * `loadTripTodayLocalFirst`. Never mutates lifecycle or enqueues execution writes.
 */
export function TripTodayScreen({
  tripId,
  isFocused = true,
  onBack,
  onOpenPlan,
  onOpenSyncDetails,
  onOpenActivity,
  onOpenChecklist,
  onSelectTripNav,
}: TripTodayScreenProps): React.JSX.Element | null {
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
    loadTripTodayLocalFirst,
  } = useAppRuntime();

  const accountId = accountProfile?.accountId ?? null;
  const trip = trips.find((item) => item.id === tripId) ?? null;

  const [loaded, setLoaded] = useState<LoadedTodayState>(() =>
    createEmptyTodayState(tripId, Boolean(trip))
  );
  const loadSeqRef = useRef(0);
  const focus = useRef({ active: false, epoch: 0 });
  if (isFocused && !focus.current.active) focus.current.epoch += 1;
  focus.current.active = isFocused;
  // Provider refreshes may replace an identical trip object. That is not new saved input.
  // A real revision, changed value or focus epoch still requires the complete guarded read.
  const sourceKey = JSON.stringify([tripId, accountId, sessionPhase, localDataRevision, trip, focus.current.epoch]);
  const activeKeyRef = useRef({ tripId, accountId, sessionPhase, sourceKey });
  activeKeyRef.current = { tripId, accountId, sessionPhase, sourceKey };

  useEffect(() => {
    loadSeqRef.current += 1;
    const seq = loadSeqRef.current;

    // Native stacks retain older route instances. They must not compete for encrypted
    // reads on every unrelated revision; refocus reloads through the same guarded adapter.
    if (!isFocused) return;

    if (!trip || sessionPhase !== "AUTHENTICATED" || !accountId) {
      setLoaded({ ...createEmptyTodayState(tripId, false), sourceKey });
      return;
    }

    setLoaded((prev) =>
      prev.tripId === tripId
        ? { ...prev, sourceKey, loading: true, error: null, accessRevoked: false }
        : { ...createEmptyTodayState(tripId, true), sourceKey }
    );

    let cancelled = false;
    const isStillCurrent = (): boolean =>
      !cancelled &&
      loadSeqRef.current === seq &&
      activeKeyRef.current.tripId === tripId &&
      activeKeyRef.current.accountId === accountId &&
      activeKeyRef.current.sourceKey === sourceKey &&
      activeKeyRef.current.sessionPhase === "AUTHENTICATED";

    const runLoad = async (): Promise<void> => {
      try {
        const result = await loadTripTodayLocalFirst(
          tripId, Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"
        );
        if (!isStillCurrent()) {
          return;
        }
        setLoaded({
          sourceKey,
          tripId,
          loading: false,
          error: null,
          accessRevoked: false,
          result,
        });
      } catch (error) {
        if (!isStillCurrent()) {
          return;
        }
        if (error instanceof ScopeAccessRevokedError) {
          setLoaded({
            ...createEmptyTodayState(tripId, false),
            sourceKey,
            accessRevoked: true,
            error: "Access to this trip was revoked on this device.",
          });
          return;
        }
        if (error instanceof StaleTripBasisError) {
          setLoaded((prev) => ({
            ...prev,
            loading: false,
            error: "Trip timing changed while loading. Reopen Today to inspect the latest snapshot.",
          }));
          return;
        }
        setLoaded((prev) => ({
          ...prev,
          loading: false,
          error: error instanceof Error ? error.message : t("shell.errorTitle"),
        }));
      }
    };

    void runLoad();
    return () => {
      cancelled = true;
    };
  }, [sourceKey, isFocused, loadTripTodayLocalFirst, t]);

  // A retained native-stack route keeps state for Back, but not its full hidden item tree.
  if (!isFocused) return null;

  const currentLoaded = loaded.tripId === tripId && loaded.sourceKey === sourceKey;
  if (!trip || currentLoaded && loaded.accessRevoked) {
    return (
      <AdaptiveScreenContainer testID="trip-today-not-found-screen">
        <StateBanner
          testID="trip-today-not-found-banner"
          tone="warning"
          title={t("trips.notFoundTitle")}
          message={loaded.error ?? t("trips.notFoundBody")}
          actionLabel={onBack ? t("common.back") : undefined}
          onAction={onBack}
        />
      </AdaptiveScreenContainer>
    );
  }

  // Never briefly expose the previous actionable tree before a refocus/revision effect runs.
  const safeLoaded = currentLoaded ? loaded : createEmptyTodayState(tripId, true);
  const readResult = safeLoaded.result;
  const projection = readResult?.availability === "READY" ? readResult.data : null;
  const effectivePhase = projection?.effectiveTripState ?? trip.status;
  const storedPhase = projection?.storedTripState ?? trip.status;
  const phaseDiffers =
    effectivePhase.trim().toUpperCase() !== storedPhase.trim().toUpperCase();

  const dividersByBeforeId = new Map(
    (projection?.timezoneDividers ?? []).map((div) => [div.beforeItemId, div])
  );

  const tripConflicts = conflicts.filter(
    (c) => c.entityId === trip.id || c.scopeId === trip.scopeId
  );
  const failedCount = trip.syncBadge === "Sync failed" ? 1 : 0;

  return (
    <AdaptiveScreenContainer testID="trip-today-screen">
      <View style={[styles.mainContent, { gap: metrics.sectionGap }]}>
        <View style={styles.headerBlock}>
          <ScalableText style={[styles.eyebrow, { fontSize: metrics.captionFontSize }]}>
            {trip.title}
          </ScalableText>
          <ScalableText
            accessibilityRole="header"
            style={[
              styles.heading,
              { fontSize: metrics.isLargeFont ? metrics.headingFontSize : typography.display },
            ]}
          >
            {t("b51.todayHeadline")}
          </ScalableText>
          <View style={styles.chipRow}>
            <StatusChip
              testID="today-phase-chip"
              label={formatTripPhaseLabel(effectivePhase)}
              tone={tripPhaseChipTone(effectivePhase)}
            />
            <StatusChip testID="today-readonly-chip" label={onOpenActivity && ["PLANNING", "ACTIVE"].includes(trip.status) ? "Explicit actions only" : "Read-only"} tone="neutral" />
          </View>
        </View>

        <View testID="today-readonly-note" style={styles.softNotice}>
          <ScalableText style={[styles.noticeText, { fontSize: metrics.captionFontSize }]}>
            Opening Today never changes your trip or activity status. Saved work remains on this device until sync confirms it.
          </ScalableText>
        </View>

        {safeLoaded.error ? (
          <StateBanner
            testID="today-error-banner"
            tone="error"
            title={t("shell.errorTitle")}
            message={safeLoaded.error}
          />
        ) : null}

        {safeLoaded.loading ? (
          <SectionCard testID="today-loading-card">
            <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
              {t("common.loading")}
            </ScalableText>
          </SectionCard>
        ) : readResult?.availability === "V3_BOOTSTRAP_REQUIRED" ? (
          <StateBanner
            testID="today-bootstrap-required-banner"
            tone="info"
            title={t("b51.todayBootstrapRequiredTitle")}
            message={t("b51.todayBootstrapRequiredBody")}
          />
        ) : projection ? (
          <>
            {projection.clock.anchorState === "UNANCHORED_OFFLINE" ? (
              <StateBanner
                testID="today-unanchored-clock-banner"
                tone="warning"
                title={t("b51.todayUnanchoredTitle")}
                message={t("b51.todayUnanchoredBody")}
              />
            ) : null}

            {projection.clock.deviceClockSkewWarning ? (
              <StateBanner
                testID="today-clock-skew-banner"
                tone="warning"
                title="Device clock differs from server time"
                message="TravelPartner is using the last verified server time anchor rather than the raw device clock."
              />
            ) : null}

            <SectionCard title="Time & phase basis" testID="today-context-card">
              <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
                {phaseDiffers
                  ? `${t("b51.overviewEffectiveStateLabel")}: ${formatTripPhaseLabel(effectivePhase)} (${t("b51.overviewStoredStateLabel")}: ${formatTripPhaseLabel(storedPhase)})`
                  : `${t("b51.overviewEffectiveStateLabel")}: ${formatTripPhaseLabel(effectivePhase)}`}
              </ScalableText>
              <ScalableText
                softBreak
                style={[styles.metaText, { fontSize: metrics.captionFontSize }]}
              >
                {`Device timezone: ${projection.deviceTimezone}`}
              </ScalableText>
              <ScalableText
                softBreak
                style={[styles.metaText, { fontSize: metrics.captionFontSize }]}
              >
                {`Active leg: ${projection.activeLegKey ? humanizeCode(projection.activeLegKey) : "Not active yet"}`}
              </ScalableText>
              <ScalableText style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                {formatClockTrustNote(projection.clock)}
              </ScalableText>
            </SectionCard>

            {projection.orderedItems.length === 0 ? (
              <SectionCard
                title={t("b51.todayEmptyTitle")}
                surface="soft"
                testID="today-empty-card"
              >
                <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
                  {t("b51.todayEmptyBody")}
                </ScalableText>
                {onOpenPlan ? (
                  <ActionButton
                    testID="today-open-plan-button"
                    variant="secondary"
                    label={t("tripEntry.openPlanButton")}
                    onPress={onOpenPlan}
                  />
                ) : null}
              </SectionCard>
            ) : (
              <View style={styles.timelineList} testID="today-timeline-list">
                {(["Current and upcoming", "Needs review", "Unscheduled and deferred", "Done and skipped history"] as const).map(group => {
                  const groupFor = (item: LocalTodayOrderedItem) => ["DONE", "SKIPPED"].includes(item.executionStatus) ? "Done and skipped history" : item.planStatus === "NEEDS_REVIEW" ? "Needs review" : item.planStatus === "UNSCHEDULED" ? "Unscheduled and deferred" : "Current and upcoming";
                  const items = projection.orderedItems.filter(i => groupFor(i) === group);
                  return items.length ? <View key={group}><ScalableText accessibilityRole="header">{group}</ScalableText>{items.map((item) => {
                  const divider = dividersByBeforeId.get(item.id);
                  const timing = formatTodayItemTiming(item);
                  const fixity = item.fixity.trim().toUpperCase();
                  const isFixed = fixity === "FIXED" || fixity === "HARD_BOOKING";
                  const isPinned = fixity === "PINNED";
                  const needsReview = item.planStatus.trim().toUpperCase() === "NEEDS_REVIEW";

                  return (
                    <View key={item.id} style={styles.timelineEntryGroup}>
                      {divider ? (
                        <View
                          testID={`today-tz-divider-${item.id}`}
                          style={styles.tzDivider}
                        >
                          <ScalableText
                            softBreak
                            style={[styles.tzDividerText, { fontSize: metrics.captionFontSize }]}
                          >
                            {`Timezone transition: ${divider.fromTimezone} → ${divider.toTimezone}`}
                          </ScalableText>
                        </View>
                      ) : null}

                      <SectionCard testID={`today-item-${item.id}`}>
                        <View style={styles.chipRow}>
                          <StatusChip
                            label={isFixed ? "Fixed booking" : isPinned ? "Pinned timing" : "Flexible"}
                            tone={isFixed || isPinned ? "info" : "neutral"}
                          />
                          <StatusChip
                            label={formatExecutionStatus(item.executionStatus)}
                            tone={
                              item.executionStatus === "DONE"
                                ? "success"
                                : item.executionStatus === "SKIPPED"
                                  ? "warning"
                                  : "neutral"
                            }
                          />
                          {needsReview ? (
                            <StatusChip label="Needs review" tone="warning" />
                          ) : null}
                          {item.hasPendingSync ? (
                            <StatusChip label="Pending sync" tone="info" />
                          ) : null}
                        </View>

                        <ScalableText
                          style={[styles.itemTitle, { fontSize: metrics.cardTitleFontSize }]}
                        >
                          {item.title}
                        </ScalableText>
                        <ScalableText
                          softBreak
                          style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}
                        >
                          {timing.primaryTime}
                        </ScalableText>
                        <ScalableText
                          softBreak
                          style={[styles.metaText, { fontSize: metrics.captionFontSize }]}
                        >
                          {timing.secondaryBasis}
                        </ScalableText>
                        <ScalableText>{`Day ${item.dayIndex ?? "unassigned"} · ${item.legKey ?? "Visit unavailable"}`}</ScalableText>
                        {onOpenActivity && <ActionButton testID={`today-open-${item.id}`} label="Activity details & actions" variant="secondary" onPress={() => onOpenActivity(item.id)}/>}
                      </SectionCard>
                    </View>
                  );
                })}</View> : null; })}
              </View>
            )}
          </>
        ) : null}
      </View>

      {onOpenChecklist && <><TodayFacts tripId={tripId}/><ActionButton label="Checklist & due tasks" variant="secondary" onPress={onOpenChecklist}/></>}

      <View style={styles.footerBlock}>
        {onOpenSyncDetails ? (
          <SyncStatusLine
            testID="today-sync-status-line"
            protocolState={protocolState}
            authSyncState={authSyncState}
            conflictCount={tripConflicts.length}
            failedCount={failedCount}
            pendingCount={trip.pendingCount}
            isSyncing={isSyncing}
            isOffline={isOffline}
            lastSyncedAt={lastSyncedAt}
            onPress={onOpenSyncDetails}
          />
        ) : null}
        {onSelectTripNav ? (
          <TripNavigationBar active="plan" onSelect={onSelectTripNav} />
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
  chipRow: {
    flexDirection: "row",
    flexWrap: "wrap",
    gap: spacing.xs,
    marginTop: spacing.xs,
  },
  softNotice: {
    backgroundColor: colors.surfaceMuted,
    borderRadius: radii.md,
    borderWidth: 1,
    borderColor: colors.line,
    padding: spacing.md,
  },
  noticeText: {
    color: colors.textSecondary,
  },
  bodyText: {
    color: colors.textPrimary,
  },
  metaText: {
    color: colors.textSecondary,
  },
  timelineList: {
    gap: spacing.md,
  },
  timelineEntryGroup: {
    gap: spacing.sm,
  },
  tzDivider: {
    backgroundColor: colors.infoBg,
    borderColor: colors.infoBorder,
    borderWidth: 1,
    borderRadius: radii.md,
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.sm,
  },
  tzDividerText: {
    color: colors.infoText,
    fontWeight: "600",
  },
  itemTitle: {
    fontWeight: "600",
    color: colors.textPrimary,
  },
});
