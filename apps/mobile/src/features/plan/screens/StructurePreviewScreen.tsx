import { withDraftAction } from "@/shared/ui/draftCheckpoint";
import React, { useEffect, useState } from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import {
  type CandidateTransitDataAction,
  type HardBookingAction,
  type PlanDayTripAction,
  previewCandidateRouteStructureChangeTs,
  previewStructureChangeTs,
  ROUTE_RULE_SET_VERSION,
} from "@/domain/route";
import {
  isMaterializationRepreviewConflict,
  MaterializationConflictScreen,
} from "@/features/plan/screens/MaterializationConflictScreen";
import { humanizeCode, StatusChip } from "@/features/r1_1/shared";
import {
  clearPendingStructureDraft,
  getPendingStructureDraft,
  type PendingStructureDraft,
} from "@/features/r1_1/structureDraftBridge";
import {
  wireCandidateCommandToDomain,
  wireCandidateRouteToDomain,
  wirePlanCommandToDomain,
  wireTripPlanToDomain,
} from "@/platform/sync/offlineStructure";
import type { PendingOperationRecord } from "@/platform/sync/syncStore";
import {
  ActionButton,
  AdaptiveScreenContainer,
  ScalableText,
  SectionCard,
  useAdaptiveFontLayout,
} from "@/shared/ui/fontLayout";
import { StateBanner } from "@/shared/ui/StateBanner";
import { colors, spacing } from "@/shared/ui/tokens";

export interface StructurePreviewScreenProps {
  readonly tripId: string;
  readonly repreviewOperationId?: string;
  readonly draft?: PendingStructureDraft | null;
  readonly onApplied?: () => void;
  readonly onBack?: () => void;
}

interface NormalizedPreviewSummary {
  readonly targetKind: "candidate_route" | "trip_plan";
  readonly entityId: string;
  readonly commandType: string;
  readonly baseRevision: number;
  readonly ruleSetVersion: string;
  readonly previewInputHash: string;
  readonly previewToken: string | null;
  readonly blockingReasons: readonly string[];
  readonly affectedHardBookingIds: readonly string[];
  readonly brokenTransitsWithDataIds: readonly string[];
  readonly reusableBrokenTransitIds: readonly string[];
  readonly orphanedDayTripIds: readonly string[];
  readonly adjacentMergePairs: readonly (readonly string[])[];
  readonly redConflictItemIds: readonly string[];
  readonly visaWarnings: readonly string[];
  readonly budgetForecastRevisionNeeded: boolean;
  readonly canProceedWithDecisions: boolean;
}

function normalizeImpactRecord(
  raw: Readonly<Record<string, unknown>>,
  targetKind: "candidate_route" | "trip_plan",
  fallbackEntityId: string
): NormalizedPreviewSummary {
  const strArr = (v: unknown): string[] =>
    Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [];
  const pairArr = (v: unknown): string[][] =>
    Array.isArray(v)
      ? v.filter((x): x is string[] => Array.isArray(x)).map((pair) => pair.map(String))
      : [];

  const mergedHardBookingIds = Array.from(
    new Set([
      ...strArr(raw.affected_hard_booking_ids),
      ...strArr(raw.affected_hard_booking_item_ids),
    ])
  );

  return {
    targetKind,
    entityId:
      typeof raw.route_id === "string"
        ? raw.route_id
        : typeof raw.plan_id === "string"
          ? raw.plan_id
          : fallbackEntityId,
    commandType: typeof raw.command_type === "string" ? raw.command_type : "StructuralChange",
    baseRevision:
      typeof raw.base_route_revision === "number"
        ? raw.base_route_revision
        : typeof raw.base_plan_revision === "number"
          ? raw.base_plan_revision
          : 1,
    ruleSetVersion:
      typeof raw.rule_set_version === "string" ? raw.rule_set_version : ROUTE_RULE_SET_VERSION,
    previewInputHash: typeof raw.preview_input_hash === "string" ? raw.preview_input_hash : "",
    previewToken: typeof raw.preview_token === "string" ? raw.preview_token : null,
    blockingReasons: strArr(raw.blocking_reasons),
    affectedHardBookingIds: mergedHardBookingIds,
    brokenTransitsWithDataIds: strArr(raw.broken_transits_with_data_ids),
    reusableBrokenTransitIds: strArr(raw.reusable_broken_transit_ids),
    orphanedDayTripIds: strArr(raw.orphaned_day_trip_ids),
    adjacentMergePairs: pairArr(raw.adjacent_merge_pairs),
    redConflictItemIds: strArr(raw.red_conflict_item_ids),
    visaWarnings: strArr(raw.visa_reentry_warnings ?? raw.country_reentry_warnings),
    budgetForecastRevisionNeeded: Boolean(raw.budget_forecast_revision_needed),
    canProceedWithDecisions: raw.can_proceed_with_decisions !== false,
  };
}

export function StructurePreviewScreen({
  tripId,
  repreviewOperationId,
  draft: draftProp,
  onApplied,
  onBack,
}: StructurePreviewScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const {
    sessionPhase,
    accountProfile,
    trips,
    conflicts,
    isOffline,
    localDataRevision,
    loadCandidateRoute,
    loadTripPlan,
    loadPendingOperation,
    previewCandidateRouteStructureOnline,
    previewTripPlanStructureOnline,
    queueCandidateRouteStructureLocalFirst,
    queueTripPlanStructureLocalFirst,
    resolveRepreviewReapplyLocalFirst,
    resolveRepreviewDiscardLocalFirst,
  } = useAppRuntime();

  const trip = trips.find((item) => item.id === tripId) ?? null;
  const activeDraft = draftProp !== undefined ? draftProp : getPendingStructureDraft(accountProfile?.accountId,tripId);
  const repreviewConflict = repreviewOperationId
    ? (conflicts.find((c) => c.operationId === repreviewOperationId) ?? null)
    : null;

  const [pendingOp, setPendingOp] = useState<PendingOperationRecord | null>(null);
  const [preview, setPreview] = useState<NormalizedPreviewSummary | null>(null);
  const [usedOfflinePreview, setUsedOfflinePreview] = useState(false);
  const [loading, setLoading] = useState(true);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const isMaterializationConflict = Boolean(
    repreviewOperationId && isMaterializationRepreviewConflict(repreviewConflict, pendingOp)
  );
  const initializedConflictKeyRef = React.useRef<string | null>(null);
  const conflictKey = repreviewConflict
    ? `${repreviewConflict.operationId}:${repreviewConflict.id}:${repreviewConflict.createdAt}`
    : null;

  // Interactive decision states
  const [hardBookingChoices, setHardBookingChoices] = useState<Record<string, HardBookingAction>>(
    {}
  );
  const [transitChoices, setTransitChoices] = useState<Record<string, CandidateTransitDataAction>>(
    {}
  );
  const [candidateDayTripChoices, setCandidateDayTripChoices] = useState<
    Record<string, "REASSIGN_STOP" | "REMOVE">
  >({});
  const [planDayTripChoices, setPlanDayTripChoices] = useState<Record<string, PlanDayTripAction>>(
    {}
  );
  const [confirmMerge, setConfirmMerge] = useState(false);
  const [confirmRedConflicts, setConfirmRedConflicts] = useState(false);

  // Compute default decision maps once preview loads
  const seedDefaultsForPreview = (
    summary: NormalizedPreviewSummary,
    preservedDecisions?: Readonly<Record<string, unknown>>
  ): void => {
    const hbMap: Record<string, HardBookingAction> = {};
    if (Array.isArray(preservedDecisions?.hard_booking_actions)) {
      for (const pair of preservedDecisions.hard_booking_actions) {
        if (Array.isArray(pair) && typeof pair[0] === "string" && typeof pair[1] === "string") {
          hbMap[pair[0]] = pair[1] as HardBookingAction;
        }
      }
    }
    for (const id of summary.affectedHardBookingIds) {
      if (!hbMap[id]) {
        hbMap[id] = "MOVE_TO_NEEDS_REVIEW";
      }
    }
    setHardBookingChoices(hbMap);

    const trMap: Record<string, CandidateTransitDataAction> = {};
    if (Array.isArray(preservedDecisions?.transit_data_actions)) {
      for (const pair of preservedDecisions.transit_data_actions) {
        if (Array.isArray(pair) && typeof pair[0] === "string" && typeof pair[1] === "string") {
          trMap[pair[0]] = pair[1] as CandidateTransitDataAction;
        }
      }
    }
    for (const id of summary.brokenTransitsWithDataIds) {
      if (!trMap[id]) {
        trMap[id] = summary.reusableBrokenTransitIds.includes(id)
          ? "REUSE"
          : "KEEP_IN_NEEDS_REVIEW";
      }
    }
    setTransitChoices(trMap);

    if (summary.targetKind === "candidate_route") {
      const dtMap: Record<string, "REASSIGN_STOP" | "REMOVE"> = {};
      for (const id of summary.orphanedDayTripIds) {
        dtMap[id] = "REMOVE";
      }
      setCandidateDayTripChoices(dtMap);
    } else {
      const dtMap: Record<string, PlanDayTripAction> = {};
      for (const id of summary.orphanedDayTripIds) {
        dtMap[id] = "REMOVE";
      }
      setPlanDayTripChoices(dtMap);
    }

    setConfirmMerge(Boolean(preservedDecisions?.confirm_adjacent_city_merge));
    setConfirmRedConflicts(Boolean(preservedDecisions?.confirm_apply_with_red_conflicts));
  };

  const lastPreviewTargetKeyRef = React.useRef<string | null>(null);

  useEffect(() => {
    if (sessionPhase === "CHECKING") {
      return;
    }
    if (
      repreviewOperationId &&
      conflictKey !== null &&
      initializedConflictKeyRef.current === conflictKey
    ) {
      return;
    }
    const targetKey = `${repreviewOperationId ?? ""}:${activeDraft?.targetKind ?? ""}:${activeDraft?.entityId ?? ""}:${activeDraft?.summaryLabel ?? ""}`;
    let cancelled = false;
    setLoading(true);
    if (lastPreviewTargetKeyRef.current !== targetKey) {
      lastPreviewTargetKeyRef.current = targetKey;
      setErrorMessage(null);
    }

    const run = async (): Promise<void> => {
      // Mode A: 409 REPREVIEW_REQUIRED resolution
      if (repreviewOperationId) {
        if (!repreviewConflict || conflictKey === null) {
          if (!cancelled) {
            initializedConflictKeyRef.current = null;
            setPreview(null);
            setLoading(false);
          }
          return;
        }
        if (isMaterializationRepreviewConflict(repreviewConflict)) {
          if (!cancelled) {
            setLoading(false);
          }
          return;
        }
        const op = await loadPendingOperation(repreviewOperationId);
        if (cancelled) {
          return;
        }
        setPendingOp(op);
        if (isMaterializationRepreviewConflict(repreviewConflict, op)) {
          setLoading(false);
          return;
        }
        const targetKind: "candidate_route" | "trip_plan" =
          repreviewConflict.entityType === "candidate_route" ? "candidate_route" : "trip_plan";
        const preservedDecisions =
          repreviewConflict.rawLocalDraft.decisions &&
          typeof repreviewConflict.rawLocalDraft.decisions === "object"
            ? (repreviewConflict.rawLocalDraft.decisions as Record<string, unknown>)
            : undefined;

        if (repreviewConflict.impactPreview) {
          const normalized = normalizeImpactRecord(
            repreviewConflict.impactPreview,
            targetKind,
            repreviewConflict.entityId
          );
          initializedConflictKeyRef.current = conflictKey;
          setPreview(normalized);
          setUsedOfflinePreview(false);
          seedDefaultsForPreview(normalized, preservedDecisions);
          setLoading(false);
          return;
        }
        // Fallback: compute locally against updated server entity
        const rawCmd =
          repreviewConflict.rawLocalDraft.command &&
          typeof repreviewConflict.rawLocalDraft.command === "object"
            ? (repreviewConflict.rawLocalDraft.command as Record<string, unknown>)
            : {};
        if (targetKind === "candidate_route") {
          const route = await loadCandidateRoute(repreviewConflict.entityId);
          if (route && !cancelled) {
            const domainRoute = wireCandidateRouteToDomain(route.data, trip?.baseCurrency ?? "USD");
            const domainCmd = wireCandidateCommandToDomain(rawCmd);
            const localPrev = previewCandidateRouteStructureChangeTs(
              domainRoute,
              domainCmd,
              { now_utc: new Date().toISOString() }
            );
            const normalized = normalizeImpactRecord(
              localPrev as unknown as Record<string, unknown>,
              "candidate_route",
              route.id
            );
            setPreview(normalized);
            setUsedOfflinePreview(true);
            seedDefaultsForPreview(normalized, preservedDecisions);
          }
        } else {
          const plan = await loadTripPlan(tripId);
          if (plan && !cancelled) {
            const domainPlan = wireTripPlanToDomain(plan.data, trip?.status ?? "PLANNING");
            const domainCmd = wirePlanCommandToDomain(rawCmd);
            const localPrev = previewStructureChangeTs(
              domainPlan,
              domainCmd,
              { now_utc: new Date().toISOString() }
            );
            const normalized = normalizeImpactRecord(
              localPrev as unknown as Record<string, unknown>,
              "trip_plan",
              plan.id
            );
            setPreview(normalized);
            setUsedOfflinePreview(true);
            seedDefaultsForPreview(normalized, preservedDecisions);
          }
        }
        if (!cancelled) {
          setLoading(false);
        }
        return;
      }

      // Mode B: Fresh two-phase structural preview
      if (!activeDraft) {
        if (!cancelled) {
          setPreview(null);
          setLoading(false);
        }
        return;
      }

      if (!isOffline) {
        try {
          if (activeDraft.targetKind === "candidate_route") {
            const outcome = await previewCandidateRouteStructureOnline(
              tripId,
              activeDraft.entityId,
              activeDraft.command
            );
            if (!cancelled && outcome.ok) {
              const normalized = normalizeImpactRecord(
                outcome.data as unknown as Record<string, unknown>,
                "candidate_route",
                activeDraft.entityId
              );
              setPreview(normalized);
              setUsedOfflinePreview(false);
              seedDefaultsForPreview(normalized);
              setLoading(false);
              return;
            }
          } else {
            const outcome = await previewTripPlanStructureOnline(tripId, activeDraft.command);
            if (!cancelled && outcome.ok) {
              const normalized = normalizeImpactRecord(
                outcome.data as unknown as Record<string, unknown>,
                "trip_plan",
                activeDraft.entityId
              );
              setPreview(normalized);
              setUsedOfflinePreview(false);
              seedDefaultsForPreview(normalized);
              setLoading(false);
              return;
            }
          }
        } catch {
          // Degrade deterministically to pure-TS offline preview below.
        }
      }

      // Pure-TS offline preview fallback (byte-identical RFC 8785 JCS hash)
      try {
        if (activeDraft.targetKind === "candidate_route") {
          const route = await loadCandidateRoute(activeDraft.entityId);
          if (!route) {
            throw new Error(t("explore.editorNotFoundBody"));
          }
          const domainRoute = wireCandidateRouteToDomain(route.data, trip?.baseCurrency ?? "USD");
          const domainCmd = wireCandidateCommandToDomain(activeDraft.command);
          const localPrev = previewCandidateRouteStructureChangeTs(
            domainRoute,
            domainCmd,
            { now_utc: new Date().toISOString() }
          );
          if (!cancelled) {
            const normalized = normalizeImpactRecord(
              localPrev as unknown as Record<string, unknown>,
              "candidate_route",
              route.id
            );
            setPreview(normalized);
            setUsedOfflinePreview(true);
            seedDefaultsForPreview(normalized);
          }
        } else {
          const plan = await loadTripPlan(tripId);
          if (!plan) {
            throw new Error(t("plan.emptyBody"));
          }
          const domainPlan = wireTripPlanToDomain(plan.data, trip?.status ?? "PLANNING");
          const domainCmd = wirePlanCommandToDomain(activeDraft.command);
          const localPrev = previewStructureChangeTs(
            domainPlan,
            domainCmd,
            { now_utc: new Date().toISOString() }
          );
          if (!cancelled) {
            const normalized = normalizeImpactRecord(
              localPrev as unknown as Record<string, unknown>,
              "trip_plan",
              plan.id
            );
            setPreview(normalized);
            setUsedOfflinePreview(true);
            seedDefaultsForPreview(normalized);
          }
        }
      } catch (error) {
        if (!cancelled) {
          setErrorMessage(error instanceof Error ? error.message : t("shell.errorTitle"));
        }
      } finally {
        if (!cancelled) {
          setLoading(false);
        }
      }
    };

    void run();
    return () => {
      cancelled = true;
    };
  }, [
    activeDraft,
    conflictKey,
    isOffline,
    loadCandidateRoute,
    loadPendingOperation,
    loadTripPlan,
    localDataRevision,
    previewCandidateRouteStructureOnline,
    previewTripPlanStructureOnline,
    repreviewConflict,
    repreviewOperationId,
    sessionPhase,
    t,
    trip?.baseCurrency,
    trip?.status,
    tripId,
  ]);

  const buildDecisionsPayload = (): Record<string, unknown> => {
    if (!preview) {
      return {};
    }
    if (preview.targetKind === "candidate_route") {
      return {
        transit_data_actions: preview.brokenTransitsWithDataIds.map((id) => [
          id,
          transitChoices[id] ?? "KEEP_IN_NEEDS_REVIEW",
        ]),
        day_trip_actions: preview.orphanedDayTripIds.map((id) => [
          id,
          { action: candidateDayTripChoices[id] ?? "REMOVE", target_stop_key: null },
        ]),
        confirm_adjacent_city_merge: confirmMerge,
      };
    }
    return {
      hard_booking_actions: preview.affectedHardBookingIds.map((id) => [
        id,
        hardBookingChoices[id] ?? "MOVE_TO_NEEDS_REVIEW",
      ]),
      transit_data_actions: preview.brokenTransitsWithDataIds.map((id) => [
        id,
        transitChoices[id] ?? "KEEP_IN_NEEDS_REVIEW",
      ]),
      day_trip_actions: preview.orphanedDayTripIds.map((id) => [
        id,
        {
          action: planDayTripChoices[id] ?? "REMOVE",
          target_leg_key: null,
          promoted_leg_key: null,
          promoted_timezone: "UTC",
        },
      ]),
      confirm_adjacent_city_merge: confirmMerge,
      confirm_pinned_swap: true,
      confirm_apply_with_red_conflicts: confirmRedConflicts,
    };
  };

  const isRouteMutationBlockedByTripState =
    preview?.targetKind === "candidate_route" && trip !== null && trip.status !== "EXPLORING";

  const canSubmitApply =
    preview !== null &&
    !isRouteMutationBlockedByTripState &&
    preview.blockingReasons.length === 0 &&
    preview.canProceedWithDecisions &&
    (preview.adjacentMergePairs.length === 0 || confirmMerge) &&
    (preview.redConflictItemIds.length === 0 || confirmRedConflicts);

  const handleConfirmApply = withDraftAction(async (): Promise<void> => {
    if (!preview || !activeDraft) {
      return;
    }
    if (isRouteMutationBlockedByTripState) {
      setErrorMessage(
        t("explore.nonExploringBody", { status: humanizeCode(trip?.status ?? "PLANNING") })
      );
      return;
    }
    setErrorMessage(null);
    setSubmitting(true);
    try {
      const decisions = buildDecisionsPayload();
      if (preview.targetKind === "candidate_route") {
        await queueCandidateRouteStructureLocalFirst({
          routeId: preview.entityId,
          command: activeDraft.command,
          decisions,
          ruleSetVersion: preview.ruleSetVersion,
          onlinePreviewToken: usedOfflinePreview ? null : preview.previewToken,
        });
      } else {
        await queueTripPlanStructureLocalFirst({
          planId: preview.entityId,
          command: activeDraft.command,
          decisions,
          ruleSetVersion: preview.ruleSetVersion,
          onlinePreviewToken: usedOfflinePreview ? null : preview.previewToken,
        });
      }
      clearPendingStructureDraft(accountProfile?.accountId,tripId);
      onApplied?.();
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setSubmitting(false);
    }
  });

  const handleRepreviewReapply = withDraftAction(async (): Promise<void> => {
    if (!repreviewOperationId || !preview) {
      return;
    }
    if (isRouteMutationBlockedByTripState) {
      setErrorMessage(
        t("explore.nonExploringBody", { status: humanizeCode(trip?.status ?? "PLANNING") })
      );
      return;
    }
    setErrorMessage(null);
    setSubmitting(true);
    try {
      await resolveRepreviewReapplyLocalFirst({
        operationId: repreviewOperationId,
        updatedDecisions: buildDecisionsPayload(),
        updatedPreviewInputHash: preview.previewInputHash || undefined,
        updatedPreviewToken: preview.previewToken,
        updatedRuleSetVersion: preview.ruleSetVersion,
        updatedBaseVersion: repreviewConflict?.serverVersion ?? preview.baseRevision,
      });
      onApplied?.();
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setSubmitting(false);
    }
  });

  const handleRepreviewDiscard = withDraftAction(async (): Promise<void> => {
    if (!repreviewOperationId) {
      return;
    }
    setErrorMessage(null);
    setSubmitting(true);
    try {
      await resolveRepreviewDiscardLocalFirst(repreviewOperationId);
      onApplied?.();
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setSubmitting(false);
    }
  });

  if (repreviewOperationId && isMaterializationConflict) {
    return (
      <MaterializationConflictScreen
        tripId={tripId}
        repreviewOperationId={repreviewOperationId}
        onApplied={onApplied}
        onBack={onBack}
      />
    );
  }

  if (loading) {
    return (
      <AdaptiveScreenContainer testID="structure-preview-loading-screen">
        <SectionCard>
          <ScalableText style={[styles.metaText, { fontSize: metrics.bodyFontSize }]}>
            {t("common.loading")}
          </ScalableText>
        </SectionCard>
      </AdaptiveScreenContainer>
    );
  }

  if (!preview) {
    return (
      <AdaptiveScreenContainer testID="structure-preview-empty-screen">
        <StateBanner
          testID="structure-preview-empty-banner"
          tone="info"
          title={t("plan.previewMissingCommandTitle")}
          message={errorMessage ?? t("plan.previewMissingCommandBody")}
          actionLabel={onBack ? t("common.back") : undefined}
          onAction={onBack}
        />
      </AdaptiveScreenContainer>
    );
  }

  return (
    <AdaptiveScreenContainer testID="structure-preview-screen">
      <View style={styles.headerBlock}>
        <ScalableText style={[styles.heading, { fontSize: metrics.headingFontSize }]}>
          {t("plan.previewHeading")}
        </ScalableText>
        <ScalableText style={[styles.subtitle, { fontSize: metrics.subheadingFontSize }]}>
          {activeDraft?.summaryLabel ?? t("plan.previewSubtitle")}
        </ScalableText>
        <View style={styles.chipRow}>
          <StatusChip tone="info" label={humanizeCode(preview.commandType)} />
          <StatusChip tone="neutral" label={`Rev ${preview.baseRevision}`} />
        </View>
      </View>

      {repreviewOperationId ? (
        <StateBanner
          testID="structure-preview-repreview-banner"
          tone="warning"
          title={t("plan.previewRepreviewBannerTitle")}
          message={t("plan.previewRepreviewBannerBody")}
          metadataLines={
            pendingOp
              ? [`Draft op: ${humanizeCode(pendingOp.commandType.replace(/\./g, "_"))}`]
              : undefined
          }
        />
      ) : null}

      {usedOfflinePreview ? (
        <StateBanner
          testID="structure-preview-offline-banner"
          tone="warning"
          title={t("plan.previewOfflineBannerTitle")}
          message={t("plan.previewOfflineBannerBody")}
        />
      ) : null}

      {isRouteMutationBlockedByTripState && trip ? (
        <StateBanner
          testID="structure-preview-non-exploring-banner"
          tone="info"
          title={t("explore.nonExploringTitle")}
          message={t("explore.nonExploringBody", { status: humanizeCode(trip.status) })}
        />
      ) : null}

      {errorMessage ? (
        <StateBanner
          testID="structure-preview-error-banner"
          tone="error"
          title={t("shell.errorTitle")}
          message={errorMessage}
        />
      ) : null}

      {preview.blockingReasons.length > 0 ? (
        <StateBanner
          testID="structure-preview-blocking-banner"
          tone="error"
          title={t("plan.previewBlockingTitle")}
          message={t("plan.previewSubtitle")}
          metadataLines={preview.blockingReasons.map((r) => humanizeCode(r))}
        />
      ) : null}

      {preview.affectedHardBookingIds.length > 0 ? (
        <SectionCard
          title={t("plan.previewHardBookingsTitle")}
          testID="structure-preview-hard-bookings-card"
        >
          {preview.affectedHardBookingIds.map((bkId) => {
            const selected = hardBookingChoices[bkId] ?? "MOVE_TO_NEEDS_REVIEW";
            return (
              <View key={bkId} style={styles.subItem} testID={`preview-hard-booking-${bkId}`}>
                <ScalableText softBreak style={[styles.itemTitle, { fontSize: metrics.bodyFontSize }]}>
                  {`Booking ${bkId} — ${humanizeCode(selected)}`}
                </ScalableText>
                <View style={styles.actionsStack}>
                  {(
                    ["MOVE_TO_NEEDS_REVIEW", "REATTACH_IF_VALID", "CANCEL_OPERATION"] as const
                  ).map((choice) => (
                    <ActionButton
                      key={choice}
                      testID={`preview-hb-choice-${bkId}-${choice}`}
                      variant={selected === choice ? "primary" : "secondary"}
                      label={humanizeCode(choice)}
                      onPress={() => {
                        setHardBookingChoices((prev) => ({ ...prev, [bkId]: choice }));
                      }}
                    />
                  ))}
                </View>
              </View>
            );
          })}
        </SectionCard>
      ) : null}

      {preview.brokenTransitsWithDataIds.length > 0 ? (
        <SectionCard
          title={t("plan.previewBrokenTransitsTitle")}
          testID="structure-preview-broken-transits-card"
        >
          {preview.brokenTransitsWithDataIds.map((trId) => {
            const selected = transitChoices[trId] ?? "KEEP_IN_NEEDS_REVIEW";
            const canReuse = preview.reusableBrokenTransitIds.includes(trId);
            const choices: readonly CandidateTransitDataAction[] = canReuse
              ? ["REUSE", "KEEP_IN_NEEDS_REVIEW", "DISCARD_WITH_CONFIRMATION"]
              : ["KEEP_IN_NEEDS_REVIEW", "DISCARD_WITH_CONFIRMATION"];
            return (
              <View key={trId} style={styles.subItem} testID={`preview-transit-${trId}`}>
                <ScalableText softBreak style={[styles.itemTitle, { fontSize: metrics.bodyFontSize }]}>
                  {`Transit ${trId} — ${humanizeCode(selected)}`}
                </ScalableText>
                <View style={styles.actionsStack}>
                  {choices.map((choice) => (
                    <ActionButton
                      key={choice}
                      testID={`preview-transit-choice-${trId}-${choice}`}
                      variant={selected === choice ? "primary" : "secondary"}
                      label={humanizeCode(choice)}
                      onPress={() => {
                        setTransitChoices((prev) => ({ ...prev, [trId]: choice }));
                      }}
                    />
                  ))}
                </View>
              </View>
            );
          })}
        </SectionCard>
      ) : null}

      {preview.orphanedDayTripIds.length > 0 ? (
        <SectionCard
          title={t("plan.previewOrphanDayTripsTitle")}
          testID="structure-preview-orphaned-daytrips-card"
        >
          {preview.orphanedDayTripIds.map((dtId) => {
            if (preview.targetKind === "candidate_route") {
              const selected = candidateDayTripChoices[dtId] ?? "REMOVE";
              return (
                <View key={dtId} style={styles.subItem}>
                  <ScalableText softBreak style={[styles.itemTitle, { fontSize: metrics.bodyFontSize }]}>
                    {`Day-trip ${dtId} — ${humanizeCode(selected)}`}
                  </ScalableText>
                  <ActionButton
                    testID={`preview-dt-choice-${dtId}-REMOVE`}
                    variant={selected === "REMOVE" ? "primary" : "secondary"}
                    label="Remove day-trip"
                    onPress={() => {
                      setCandidateDayTripChoices((prev) => ({ ...prev, [dtId]: "REMOVE" }));
                    }}
                  />
                </View>
              );
            }
            const selected = planDayTripChoices[dtId] ?? "REMOVE";
            return (
              <View key={dtId} style={styles.subItem}>
                <ScalableText softBreak style={[styles.itemTitle, { fontSize: metrics.bodyFontSize }]}>
                  {`Day-trip ${dtId} — ${humanizeCode(selected)}`}
                </ScalableText>
                <View style={styles.actionsStack}>
                  {(["MOVE_PLACES_TO_WISHLIST", "REMOVE"] as const).map((choice) => (
                    <ActionButton
                      key={choice}
                      testID={`preview-dt-choice-${dtId}-${choice}`}
                      variant={selected === choice ? "primary" : "secondary"}
                      label={humanizeCode(choice)}
                      onPress={() => {
                        setPlanDayTripChoices((prev) => ({ ...prev, [dtId]: choice }));
                      }}
                    />
                  ))}
                </View>
              </View>
            );
          })}
        </SectionCard>
      ) : null}

      {preview.adjacentMergePairs.length > 0 ? (
        <SectionCard testID="structure-preview-merge-card">
          <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
            {t("plan.previewMergeConfirmLabel")}
          </ScalableText>
          <ActionButton
            testID="structure-preview-confirm-merge-toggle"
            variant={confirmMerge ? "primary" : "secondary"}
            label={confirmMerge ? "[ON] Merge confirmed" : "[OFF] Tap to confirm merge"}
            onPress={() => setConfirmMerge((prev) => !prev)}
          />
        </SectionCard>
      ) : null}

      {preview.redConflictItemIds.length > 0 ? (
        <SectionCard testID="structure-preview-red-conflict-card">
          <ScalableText style={[styles.warningText, { fontSize: metrics.bodyFontSize }]}>
            {t("plan.previewRedConflictConfirmLabel")}
          </ScalableText>
          <ActionButton
            testID="structure-preview-confirm-red-toggle"
            variant={confirmRedConflicts ? "primary" : "secondary"}
            label={
              confirmRedConflicts
                ? "[ON] Conflict override confirmed"
                : "[OFF] Tap to confirm conflict override"
            }
            onPress={() => setConfirmRedConflicts((prev) => !prev)}
          />
        </SectionCard>
      ) : null}

      {preview.visaWarnings.length > 0 ? (
        <SectionCard title={t("explore.reentryWarningsLabel")} testID="structure-preview-visa-card">
          {preview.visaWarnings.map((warn) => (
            <ScalableText
              key={warn}
              softBreak
              style={[styles.warningText, { fontSize: metrics.captionFontSize }]}
            >
              {humanizeCode(warn)}
            </ScalableText>
          ))}
        </SectionCard>
      ) : null}

      <View style={styles.actionsStack}>
        {repreviewOperationId ? (
          <>
            <ActionButton
              testID="structure-preview-reapply-button"
              label={submitting ? t("plan.previewApplying") : t("plan.previewReapplyButton")}
              disabled={!canSubmitApply || submitting}
              loading={submitting}
              onPress={() => {
                void handleRepreviewReapply();
              }}
            />
            <ActionButton
              testID="structure-preview-discard-button"
              variant="danger"
              label={t("plan.previewDiscardButton")}
              disabled={submitting}
              onPress={() => {
                void handleRepreviewDiscard();
              }}
            />
          </>
        ) : (
          <ActionButton
            testID="structure-preview-apply-button"
            label={submitting ? t("plan.previewApplying") : t("plan.previewApplyButton")}
            disabled={!canSubmitApply || submitting}
            loading={submitting}
            onPress={() => {
              void handleConfirmApply();
            }}
          />
        )}
        {onBack ? (
          <ActionButton
            testID="structure-preview-back-button"
            variant="secondary"
            label={t("common.cancel")}
            disabled={submitting}
            onPress={onBack}
          />
        ) : null}
      </View>
    </AdaptiveScreenContainer>
  );
}

const styles = StyleSheet.create({
  headerBlock: {
    gap: 8,
  },
  heading: {
    fontWeight: "700",
    color: colors.textPrimary,
  },
  subtitle: {
    color: colors.textSecondary,
  },
  chipRow: {
    flexDirection: "row",
    flexWrap: "wrap",
    gap: spacing.sm,
  },
  subItem: {
    borderTopWidth: 1,
    borderTopColor: colors.border,
    paddingTop: spacing.sm,
    gap: spacing.xs,
  },
  itemTitle: {
    fontWeight: "600",
    color: colors.textPrimary,
  },
  bodyText: {
    color: colors.textPrimary,
  },
  metaText: {
    color: colors.textSecondary,
  },
  warningText: {
    color: colors.warningText,
  },
  actionsStack: {
    gap: spacing.sm,
  },
});
