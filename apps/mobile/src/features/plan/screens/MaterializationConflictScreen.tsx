import { withDraftAction } from "@/shared/ui/draftCheckpoint";
import React, { useEffect, useState } from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import { humanizeCode, StatusChip } from "@/features/r1_1/shared";
import type { MaterializationPreviewResponseDto } from "@/platform/api/errors";
import type { PendingOperationRecord, SyncConflictRecord } from "@/platform/sync/syncStore";
import {
  ActionButton,
  AdaptiveScreenContainer,
  ScalableText,
  SectionCard,
  useAdaptiveFontLayout,
} from "@/shared/ui/fontLayout";
import { StateBanner } from "@/shared/ui/StateBanner";
import { colors, spacing } from "@/shared/ui/tokens";

type DstResolutionChoice = Record<string, string> & {
  readonly ambiguous_policy: "EARLIER" | "LATER" | "REJECT";
  readonly nonexistent_policy: "NEXT_VALID" | "SHIFT_FORWARD" | "REJECT";
};

export interface MaterializationConflictScreenProps {
  readonly tripId: string;
  readonly repreviewOperationId: string;
  readonly onApplied?: () => void;
  readonly onBack?: () => void;
}

/**
 * Returns `true` when a `409 REPREVIEW_REQUIRED` conflict originated from
 * `plan.dates.materialize` rather than a generic route/plan structural edit.
 */
export function isMaterializationRepreviewConflict(
  conflict: SyncConflictRecord | null | undefined,
  pendingOp?: PendingOperationRecord | null
): boolean {
  if (pendingOp?.commandType === "plan.dates.materialize") {
    return true;
  }
  if (!conflict || conflict.conflictKind !== "REPREVIEW_REQUIRED") {
    return false;
  }
  if (typeof conflict.rawLocalDraft.trip_start_date === "string") {
    return true;
  }
  const impact = conflict.impactPreview;
  if (
    impact &&
    (Array.isArray(impact.unresolved_dst_item_ids) ||
      Array.isArray(impact.hard_booking_conflict_ids) ||
      typeof impact.can_apply_directly === "boolean")
  ) {
    return true;
  }
  return false;
}

function parseMaterializationImpact(
  raw: Readonly<Record<string, unknown>> | null | undefined,
  fallbackPlanId: string,
  fallbackRev: number,
  fallbackRuleSet: string,
  fallbackStartDate: string
): MaterializationPreviewResponseDto | null {
  if (!raw || typeof raw !== "object") {
    return null;
  }
  const strArr = (v: unknown): string[] =>
    Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [];
  const itemsRaw = Array.isArray(raw.items)
    ? raw.items.filter(
        (x): x is Record<string, unknown> =>
          typeof x === "object" && x !== null && !Array.isArray(x)
      )
    : [];

  return {
    plan_id: typeof raw.plan_id === "string" ? raw.plan_id : fallbackPlanId,
    base_plan_revision:
      typeof raw.base_plan_revision === "number" ? raw.base_plan_revision : fallbackRev,
    rule_set_version:
      typeof raw.rule_set_version === "string" ? raw.rule_set_version : fallbackRuleSet,
    trip_start_date:
      typeof raw.trip_start_date === "string" ? raw.trip_start_date : fallbackStartDate,
    trip_end_date:
      typeof raw.trip_end_date === "string" ? raw.trip_end_date : fallbackStartDate,
    tzdb_version: typeof raw.tzdb_version === "string" ? raw.tzdb_version : "unknown",
    items: itemsRaw,
    unresolved_dst_item_ids: strArr(raw.unresolved_dst_item_ids),
    out_of_range_item_ids: strArr(raw.out_of_range_item_ids),
    hard_booking_conflict_ids: strArr(raw.hard_booking_conflict_ids),
    can_apply_directly: raw.can_apply_directly === true,
    preview_hash: typeof raw.preview_hash === "string" ? raw.preview_hash : "",
    preview_input_hash: typeof raw.preview_input_hash === "string" ? raw.preview_input_hash : "",
    preview_token: typeof raw.preview_token === "string" ? raw.preview_token : "",
    expires_at_utc: typeof raw.expires_at_utc === "string" ? raw.expires_at_utc : "",
  };
}

function parseDraftResolutions(
  raw: unknown
): Record<string, DstResolutionChoice> {
  const out: Record<string, DstResolutionChoice> = {};
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return out;
  }
  for (const [k, v] of Object.entries(raw as Record<string, unknown>)) {
    if (!v || typeof v !== "object" || Array.isArray(v)) {
      continue;
    }
    const rec = v as Record<string, unknown>;
    const amb = rec.ambiguous_policy;
    const nonex = rec.nonexistent_policy;
    const validAmb = amb === "EARLIER" || amb === "LATER" || amb === "REJECT" ? amb : "REJECT";
    const validNonex =
      nonex === "NEXT_VALID" || nonex === "SHIFT_FORWARD" || nonex === "REJECT"
        ? nonex
        : "REJECT";
    out[k] = { ambiguous_policy: validAmb, nonexistent_policy: validNonex };
  }
  return out;
}

export function MaterializationConflictScreen({
  tripId,
  repreviewOperationId,
  onApplied,
  onBack,
}: MaterializationConflictScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const {
    sessionPhase,
    conflicts,
    isOffline,
    refreshConnectivity,
    loadPendingOperation,
    previewMaterializeTripDatesOnline,
    resolveRepreviewReapplyLocalFirst,
    resolveRepreviewDiscardLocalFirst,
  } = useAppRuntime();

  const repreviewConflict =
    conflicts.find((c) => c.operationId === repreviewOperationId) ?? null;

  const [pendingOp, setPendingOp] = useState<PendingOperationRecord | null>(null);
  const [preview, setPreview] = useState<MaterializationPreviewResponseDto | null>(null);
  const [dstResolutions, setDstResolutions] = useState<Record<string, DstResolutionChoice>>({});
  const [confirmHbNeedsReview, setConfirmHbNeedsReview] = useState(false);
  const [resolutionsDirty, setResolutionsDirty] = useState(false);
  const [loading, setLoading] = useState(true);
  const [repreviewing, setRepreviewing] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const initializedConflictKeyRef = React.useRef<string | null>(null);
  const conflictKey = repreviewConflict
    ? `${repreviewConflict.operationId}:${repreviewConflict.id}:${repreviewConflict.createdAt}`
    : null;

  useEffect(() => {
    if (sessionPhase === "CHECKING") {
      return;
    }
    if (conflictKey !== null && initializedConflictKeyRef.current === conflictKey) {
      return;
    }
    let cancelled = false;
    setLoading(true);
    setErrorMessage(null);

    const run = async (): Promise<void> => {
      if (!repreviewConflict || conflictKey === null) {
        if (!cancelled) {
          initializedConflictKeyRef.current = null;
          setPreview(null);
          setLoading(false);
        }
        return;
      }
      const op = await loadPendingOperation(repreviewOperationId);
      if (cancelled) {
        return;
      }
      setPendingOp(op);

      const draft = repreviewConflict.rawLocalDraft;
      const startDate =
        typeof draft.trip_start_date === "string" ? draft.trip_start_date : "";
      const seededResolutions = parseDraftResolutions(draft.resolutions);
      const seededConfirmHb = draft.confirm_hard_booking_needs_review === true;
      setDstResolutions(seededResolutions);
      setConfirmHbNeedsReview(seededConfirmHb);
      setResolutionsDirty(false);

      const parsedImpact = parseMaterializationImpact(
        repreviewConflict.impactPreview,
        repreviewConflict.entityId,
        repreviewConflict.serverVersion ?? 1,
        repreviewConflict.ruleSetVersion ?? "time-rules/v1",
        startDate
      );
      if (parsedImpact) {
        initializedConflictKeyRef.current = conflictKey;
        setPreview(parsedImpact);
        setLoading(false);
        return;
      }

      if (!isOffline && startDate) {
        try {
          const outcome = await previewMaterializeTripDatesOnline(tripId, {
            trip_start_date: startDate,
            ...(Object.keys(seededResolutions).length > 0
              ? { resolutions: seededResolutions }
              : {}),
          });
          if (!cancelled && outcome.ok) {
            initializedConflictKeyRef.current = conflictKey;
            setPreview(outcome.data);
          }
        } catch (error) {
          if (!cancelled) {
            setErrorMessage(error instanceof Error ? error.message : t("shell.errorTitle"));
          }
        }
      }
      if (!cancelled) {
        setLoading(false);
      }
    };

    void run();
    return () => {
      cancelled = true;
    };
  }, [
    conflictKey,
    isOffline,
    loadPendingOperation,
    previewMaterializeTripDatesOnline,
    repreviewConflict,
    repreviewOperationId,
    sessionPhase,
    t,
    tripId,
  ]);

  const handleRefreshPreview = withDraftAction(async (): Promise<void> => {
    const startDate =
      preview?.trip_start_date ??
      (typeof repreviewConflict?.rawLocalDraft.trip_start_date === "string"
        ? repreviewConflict.rawLocalDraft.trip_start_date
        : "");
    if (!startDate) {
      return;
    }
    if (await refreshConnectivity()) {
      setErrorMessage(t("plan.materializeOfflineNote"));
      return;
    }
    setErrorMessage(null);
    setRepreviewing(true);
    try {
      const outcome = await previewMaterializeTripDatesOnline(tripId, {
        trip_start_date: startDate,
        ...(Object.keys(dstResolutions).length > 0 ? { resolutions: dstResolutions } : {}),
      });
      if (outcome.ok) {
        setPreview(outcome.data);
        setResolutionsDirty(false);
      } else {
        setErrorMessage(t("shell.errorTitle"));
      }
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setRepreviewing(false);
    }
  });

  const hasOutOfRange = (preview?.out_of_range_item_ids.length ?? 0) > 0;
  const hasUnresolvedDst = (preview?.unresolved_dst_item_ids.length ?? 0) > 0;
  const hasHbConflicts = (preview?.hard_booking_conflict_ids.length ?? 0) > 0;
  const canSubmitReapply =
    preview !== null &&
    !resolutionsDirty &&
    !hasOutOfRange &&
    !hasUnresolvedDst &&
    (!hasHbConflicts || confirmHbNeedsReview) &&
    (preview.can_apply_directly || (hasHbConflicts && confirmHbNeedsReview));

  const handleReapply = withDraftAction(async (): Promise<void> => {
    if (!preview || !canSubmitReapply) {
      return;
    }
    setErrorMessage(null);
    setSubmitting(true);
    try {
      await resolveRepreviewReapplyLocalFirst({
        operationId: repreviewOperationId,
        updatedResolutions: dstResolutions,
        confirmHardBookingNeedsReview: confirmHbNeedsReview,
        updatedPreviewInputHash: preview.preview_input_hash || undefined,
        updatedPreviewToken: preview.preview_token,
        updatedRuleSetVersion: preview.rule_set_version,
        updatedBaseVersion: preview.base_plan_revision,
      });
      onApplied?.();
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setSubmitting(false);
    }
  });

  const handleDiscard = withDraftAction(async (): Promise<void> => {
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

  if (loading) {
    return (
      <AdaptiveScreenContainer testID="materialization-conflict-loading-screen">
        <SectionCard>
          <ScalableText style={[styles.metaText, { fontSize: metrics.bodyFontSize }]}>
            {t("common.loading")}
          </ScalableText>
        </SectionCard>
      </AdaptiveScreenContainer>
    );
  }

  if (!repreviewConflict || !preview) {
    return (
      <AdaptiveScreenContainer testID="materialization-conflict-empty-screen">
        <StateBanner
          testID="materialization-conflict-empty-banner"
          tone="info"
          title={t("conflicts.notFoundTitle")}
          message={errorMessage ?? t("conflicts.notFoundBody")}
          actionLabel={onBack ? t("common.back") : undefined}
          onAction={onBack}
        />
      </AdaptiveScreenContainer>
    );
  }

  const itemsById = new Map<string, Record<string, unknown>>();
  for (const rawItem of preview.items) {
    const id = typeof rawItem.item_id === "string" ? rawItem.item_id : "";
    if (id) {
      itemsById.set(id, rawItem);
    }
  }
  const dstItemIds = Array.from(
    new Set([
      ...preview.unresolved_dst_item_ids,
      ...preview.items
        .filter(
          (it) =>
            it.dst_status === "AMBIGUOUS_LOCAL_TIME" ||
            it.dst_status === "NONEXISTENT_LOCAL_TIME"
        )
        .map((it) => String(it.item_id ?? ""))
        .filter(Boolean),
    ])
  );

  return (
    <AdaptiveScreenContainer testID="materialization-conflict-screen">
      <View style={styles.headerBlock}>
        <ScalableText style={[styles.heading, { fontSize: metrics.headingFontSize }]}>
          {t("plan.materializeConflictHeading")}
        </ScalableText>
        <ScalableText style={[styles.subtitle, { fontSize: metrics.subheadingFontSize }]}>
          {t("plan.materializeConflictSubtitle")}
        </ScalableText>
        <View style={styles.chipRow}>
          <StatusChip tone="info" label={`${preview.trip_start_date} -> ${preview.trip_end_date}`} />
          <StatusChip tone="neutral" label={`Rev ${preview.base_plan_revision}`} />
        </View>
      </View>

      <StateBanner
        testID="materialization-conflict-banner"
        tone="warning"
        title={t("plan.previewRepreviewBannerTitle")}
        message={t("plan.previewRepreviewBannerBody")}
        metadataLines={[
          ...(pendingOp
            ? [`Draft op: ${humanizeCode(pendingOp.commandType.replace(/\./g, "_"))}`]
            : []),
          ...repreviewConflict.blockingReasons.map((r) => humanizeCode(r)),
        ]}
      />

      {errorMessage ? (
        <StateBanner
          testID="materialization-conflict-error-banner"
          tone="error"
          title={t("shell.errorTitle")}
          message={errorMessage}
        />
      ) : null}

      {hasOutOfRange ? (
        <StateBanner
          testID="materialization-conflict-out-of-range-banner"
          tone="error"
          title={t("plan.materializeOutOfRangeTitle")}
          message={t("plan.materializeOutOfRangeBody")}
          metadataLines={preview.out_of_range_item_ids}
        />
      ) : null}

      {dstItemIds.length > 0 ? (
        <SectionCard
          title={t("plan.materializeDstTitle")}
          testID="materialization-conflict-dst-card"
        >
          {dstItemIds.map((itemId) => {
            const itemRec = itemsById.get(itemId);
            const dstStatus = String(itemRec?.dst_status ?? "AMBIGUOUS_LOCAL_TIME");
            const isNonexistent = dstStatus === "NONEXISTENT_LOCAL_TIME";
            const chosen = dstResolutions[itemId];
            return (
              <View
                key={itemId}
                style={styles.subItem}
                testID={`mat-conflict-dst-item-${itemId}`}
              >
                <ScalableText softBreak style={[styles.itemTitle, { fontSize: metrics.bodyFontSize }]}>
                  {`${String(itemRec?.title ?? itemId)} — ${humanizeCode(dstStatus)}`}
                </ScalableText>
                <View style={styles.actionsStack}>
                  {isNonexistent
                    ? (["NEXT_VALID", "SHIFT_FORWARD"] as const).map((policy) => (
                        <ActionButton
                          key={policy}
                          testID={`mat-conflict-dst-${itemId}-${policy}`}
                          variant={chosen?.nonexistent_policy === policy ? "primary" : "secondary"}
                          label={humanizeCode(policy)}
                          onPress={() => {
                            setDstResolutions((prev) => ({
                              ...prev,
                              [itemId]: {
                                ambiguous_policy: prev[itemId]?.ambiguous_policy ?? "REJECT",
                                nonexistent_policy: policy,
                              },
                            }));
                            setResolutionsDirty(true);
                          }}
                        />
                      ))
                    : (["EARLIER", "LATER"] as const).map((policy) => (
                        <ActionButton
                          key={policy}
                          testID={`mat-conflict-dst-${itemId}-${policy}`}
                          variant={chosen?.ambiguous_policy === policy ? "primary" : "secondary"}
                          label={humanizeCode(policy)}
                          onPress={() => {
                            setDstResolutions((prev) => ({
                              ...prev,
                              [itemId]: {
                                ambiguous_policy: policy,
                                nonexistent_policy: prev[itemId]?.nonexistent_policy ?? "REJECT",
                              },
                            }));
                            setResolutionsDirty(true);
                          }}
                        />
                      ))}
                </View>
              </View>
            );
          })}

          {hasUnresolvedDst || resolutionsDirty ? (
            <ScalableText style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
              {isOffline
                ? t("plan.materializeOfflineNote")
                : t("plan.materializeRepreviewRequiredNote")}
            </ScalableText>
          ) : null}

          <ActionButton
            testID="mat-conflict-repreview-button"
            variant="secondary"
            label={t("plan.materializeRepreviewButton")}
            disabled={repreviewing}
            loading={repreviewing}
            onPress={() => {
              void handleRefreshPreview();
            }}
          />
        </SectionCard>
      ) : null}

      {hasHbConflicts ? (
        <SectionCard
          title={t("plan.materializeHbConflictsTitle")}
          testID="materialization-conflict-hb-card"
        >
          {preview.hard_booking_conflict_ids.map((hbId) => (
            <ScalableText
              key={hbId}
              softBreak
              style={[styles.warningText, { fontSize: metrics.captionFontSize }]}
            >
              {`HardBooking ${hbId} outside window`}
            </ScalableText>
          ))}
          <ActionButton
            testID="mat-conflict-hb-confirm-toggle"
            variant={confirmHbNeedsReview ? "primary" : "secondary"}
            label={
              confirmHbNeedsReview
                ? "[ON] Needs Review confirmed"
                : "[OFF] Confirm Needs Review for bookings"
            }
            onPress={() => setConfirmHbNeedsReview((prev) => !prev)}
          />
        </SectionCard>
      ) : null}

      <View style={styles.actionsStack}>
        <ActionButton
          testID="mat-conflict-reapply-button"
          label={submitting ? t("plan.previewApplying") : t("plan.previewReapplyButton")}
          disabled={!canSubmitReapply || submitting}
          loading={submitting}
          onPress={() => {
            void handleReapply();
          }}
        />
        <ActionButton
          testID="mat-conflict-discard-button"
          variant="danger"
          label={t("plan.previewDiscardButton")}
          disabled={submitting}
          onPress={() => {
            void handleDiscard();
          }}
        />
        {onBack ? (
          <ActionButton
            testID="mat-conflict-back-button"
            variant="secondary"
            label={t("common.back")}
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
    gap: 6,
    paddingTop: 8,
    borderTopWidth: 1,
    borderTopColor: colors.border,
  },
  itemTitle: {
    fontWeight: "600",
    color: colors.textPrimary,
  },
  metaText: {
    color: colors.textSecondary,
  },
  warningText: {
    color: colors.errorText,
  },
  actionsStack: {
    gap: spacing.sm,
  },
});
