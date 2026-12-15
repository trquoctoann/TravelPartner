import React, { useEffect, useRef, useState } from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import {
  isMaterializationRepreviewConflict,
  MaterializationConflictScreen,
} from "@/features/plan/screens/MaterializationConflictScreen";
import { StructurePreviewScreen } from "@/features/plan/screens/StructurePreviewScreen";
import { humanizeCode } from "@/features/r1_1/shared";
import { extractTripIdFromScopeId } from "@/platform/sync/cursor";
import {
  type PendingOperationRecord,
  type SyncConflictRecord,
  V3_SYNC_COMMAND_TYPES,
} from "@/platform/sync/syncStore";
import {
  ActionButton,
  AdaptiveScreenContainer,
  ScalableText,
  SectionCard,
  useAdaptiveFontLayout,
} from "@/shared/ui/fontLayout";
import { StateBanner } from "@/shared/ui/StateBanner";
import { colors, spacing, typography } from "@/shared/ui/tokens";

const V3_ONLY_ENTITY_TYPES = new Set<string>([
  "schedule_item",
  "booking",
  "trip_lodging",
  "checklist_item",
]);

function isObviouslyV3Conflict(conflict: SyncConflictRecord): boolean {
  if (V3_ONLY_ENTITY_TYPES.has(conflict.entityType)) {
    return true;
  }
  if (conflict.conflictKind === "REPREVIEW_REQUIRED" && conflict.entityType === "trip") {
    return true;
  }
  return false;
}

function isSupportedR11StructureConflict(
  conflict: SyncConflictRecord,
  pendingOp: PendingOperationRecord | null
): boolean {
  if (pendingOp) {
    return (
      pendingOp.commandType === "route.structure.apply" ||
      pendingOp.commandType === "plan.structure.apply"
    );
  }
  // Fallback only if pending operation row was already cleaned up: require R1.1 entity & command shape.
  return (
    (conflict.entityType === "candidate_route" || conflict.entityType === "trip_plan") &&
    Boolean(conflict.rawLocalDraft && typeof conflict.rawLocalDraft.command === "object")
  );
}

export interface SyncConflictScreenProps {
  readonly operationId: string;
  readonly onResolved?: () => void;
  readonly onBack?: () => void;
}

export function SyncConflictScreen({
  operationId,
  onResolved,
  onBack,
}: SyncConflictScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const {
    sessionPhase,
    accountProfile,
    localDataRevision,
    conflicts,
    loadPendingOperation,
    resolveConflictKeepServer,
    resolveConflictKeepLocalAsNewEdit,
  } = useAppRuntime();

  const conflict = conflicts.find((c) => c.operationId === operationId) ?? null;
  const accountId = accountProfile?.accountId ?? null;
  const [resolving, setResolving] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [pendingOpState, setPendingOpState] = useState<{
    readonly operationId: string;
    readonly loaded: boolean;
    readonly operation: PendingOperationRecord | null;
  }>({
    operationId,
    loaded: false,
    operation: null,
  });
  const loadSeqRef = useRef(0);

  const hasConflict = Boolean(conflict);
  const needsPendingOpLookup = Boolean(
    conflict &&
      (conflict.conflictKind === "REPREVIEW_REQUIRED" ||
        conflict.entityType !== "trip" ||
        (!conflict.localDraft.title &&
          !conflict.localDraft.destination_summary &&
          conflict.localDraft.notes === undefined &&
          !conflict.localDraft.base_currency &&
          conflict.localDraft.expected_travelers === undefined))
  );

  useEffect(() => {
    loadSeqRef.current += 1;
    const seq = loadSeqRef.current;
    if (!hasConflict || !needsPendingOpLookup || sessionPhase !== "AUTHENTICATED" || !accountId) {
      setPendingOpState({ operationId, loaded: true, operation: null });
      return;
    }

    setPendingOpState((prev) =>
      prev.operationId === operationId
        ? prev
        : { operationId, loaded: false, operation: null }
    );

    let cancelled = false;
    void loadPendingOperation(operationId)
      .then((record) => {
        if (!cancelled && loadSeqRef.current === seq) {
          setPendingOpState({ operationId, loaded: true, operation: record });
        }
      })
      .catch(() => {
        if (!cancelled && loadSeqRef.current === seq) {
          setPendingOpState({ operationId, loaded: true, operation: null });
        }
      });

    return () => {
      cancelled = true;
    };
  }, [
    accountId,
    hasConflict,
    loadPendingOperation,
    localDataRevision,
    needsPendingOpLookup,
    operationId,
    sessionPhase,
  ]);

  if (!conflict) {
    return (
      <AdaptiveScreenContainer testID="sync-conflict-not-found-screen">
        <StateBanner
          testID="conflict-not-found-banner"
          tone="info"
          title={t("conflicts.notFoundTitle")}
          message={t("conflicts.notFoundBody")}
          actionLabel={onBack ? t("common.back") : undefined}
          onAction={onBack}
        />
      </AdaptiveScreenContainer>
    );
  }

  const resolvedOp =
    pendingOpState.operationId === operationId && pendingOpState.loaded
      ? pendingOpState.operation
      : null;
  const isOpReady = pendingOpState.operationId === operationId && pendingOpState.loaded;
  const isV3Operation =
    isObviouslyV3Conflict(conflict) ||
    Boolean(resolvedOp && V3_SYNC_COMMAND_TYPES.has(resolvedOp.commandType));

  // Guard Sync v3 conflicts so they are NEVER misrouted into R1.1 StructurePreview / Materialization
  // or trip-only Keep Local / Keep Server resolution flows.
  if (isV3Operation) {
    const commandLabel = resolvedOp
      ? humanizeCode(resolvedOp.commandType)
      : humanizeCode(conflict.entityType);
    return (
      <AdaptiveScreenContainer testID="sync-v3-conflict-screen">
        <View style={styles.headerBlock}>
          <ScalableText
            accessibilityRole="header"
            style={[
              styles.heading,
              { fontSize: metrics.isLargeFont ? metrics.headingFontSize : typography.title },
            ]}
          >
            {t("b51.syncV3UnavailableTitle")}
          </ScalableText>
          <ScalableText style={[styles.subtitle, { fontSize: metrics.subheadingFontSize }]}>
            {t("b51.syncV3UnavailableBody")}
          </ScalableText>
        </View>

        <StateBanner
          testID="sync-v3-conflict-boundary-banner"
          tone="warning"
          title="Local draft preserved safely"
          message="This Sync v3 conflict will not be sent to older R1.1 structure screens or overwritten automatically."
        />

        <SectionCard title="Preserved conflict details" testID="sync-v3-conflict-details-card">
          <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
            {`Change type: ${commandLabel}`}
          </ScalableText>
          <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
            {`Operation: ${conflict.operationId}`}
          </ScalableText>
          {conflict.serverVersion !== null ? (
            <ScalableText style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
              {`${t("conflicts.versionLabel")}: ${conflict.serverVersion}`}
            </ScalableText>
          ) : null}
          {conflict.blockingReasons.length > 0 ? (
            <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
              {`Reason: ${conflict.blockingReasons.map(humanizeCode).join(" · ")}`}
            </ScalableText>
          ) : null}
        </SectionCard>

        {onBack ? (
          <ActionButton
            testID="sync-v3-conflict-back-button"
            variant="secondary"
            label={t("common.back")}
            onPress={onBack}
          />
        ) : null}
      </AdaptiveScreenContainer>
    );
  }

  if (conflict.conflictKind === "REPREVIEW_REQUIRED") {
    const resolvedTripId = extractTripIdFromScopeId(conflict.scopeId) ?? conflict.entityId;
    if (isMaterializationRepreviewConflict(conflict)) {
      return (
        <MaterializationConflictScreen
          tripId={resolvedTripId}
          repreviewOperationId={conflict.operationId}
          onApplied={onResolved}
          onBack={onBack}
        />
      );
    }
    if (!isOpReady) {
      return (
        <AdaptiveScreenContainer testID="sync-conflict-loading-screen">
          <SectionCard>
            <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
              {t("common.loading")}
            </ScalableText>
          </SectionCard>
        </AdaptiveScreenContainer>
      );
    }
    if (isSupportedR11StructureConflict(conflict, resolvedOp)) {
      return (
        <StructurePreviewScreen
          tripId={resolvedTripId}
          repreviewOperationId={conflict.operationId}
          onApplied={onResolved}
          onBack={onBack}
        />
      );
    }
    // Fail closed for any unrecognized REPREVIEW_REQUIRED family rather than misrouting to R1.1.
    return (
      <AdaptiveScreenContainer testID="sync-v3-conflict-screen">
        <StateBanner
          testID="sync-v3-conflict-boundary-banner"
          tone="warning"
          title={t("b51.syncV3UnavailableTitle")}
          message={t("b51.syncV3UnavailableBody")}
          actionLabel={onBack ? t("common.back") : undefined}
          onAction={onBack}
        />
      </AdaptiveScreenContainer>
    );
  }

  const handleKeepServer = async (): Promise<void> => {
    setErrorMessage(null);
    setResolving(true);
    try {
      await resolveConflictKeepServer(conflict.operationId);
      onResolved?.();
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setResolving(false);
    }
  };

  const handleKeepLocal = async (): Promise<void> => {
    setErrorMessage(null);
    setResolving(true);
    try {
      await resolveConflictKeepLocalAsNewEdit(conflict.operationId);
      onResolved?.();
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setResolving(false);
    }
  };

  return (
    <AdaptiveScreenContainer testID="sync-conflict-screen">
      <View style={styles.headerBlock}>
        <ScalableText
          accessibilityRole="header"
          style={[styles.heading, { fontSize: metrics.headingFontSize }]}
        >
          {t("conflicts.heading")}
        </ScalableText>
        <ScalableText style={[styles.subtitle, { fontSize: metrics.subheadingFontSize }]}>
          {t("conflicts.subtitle")}
        </ScalableText>
      </View>

      {errorMessage ? (
        <StateBanner
          testID="conflict-error-banner"
          tone="error"
          title={t("shell.errorTitle")}
          message={errorMessage}
        />
      ) : null}

      <SectionCard title={t("conflicts.localDraftSection")} testID="conflict-local-draft-card">
        {conflict.localDraft.title ? (
          <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
            {`${t("trips.titleLabel")}: ${conflict.localDraft.title}`}
          </ScalableText>
        ) : null}
        {conflict.localDraft.destination_summary ? (
          <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
            {`${t("trips.destinationLabel")}: ${conflict.localDraft.destination_summary}`}
          </ScalableText>
        ) : null}
        {conflict.localDraft.notes !== undefined ? (
          <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
            {`${t("trips.notesLabel")}: ${conflict.localDraft.notes}`}
          </ScalableText>
        ) : null}
        {conflict.localDraft.base_currency ? (
          <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
            {`${t("trips.currencyMetaLabel")}: ${conflict.localDraft.base_currency}`}
          </ScalableText>
        ) : null}
        {conflict.localDraft.expected_travelers !== undefined ? (
          <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
            {`${t("trips.travelersMetaLabel")}: ${conflict.localDraft.expected_travelers}`}
          </ScalableText>
        ) : null}
        {!conflict.localDraft.title &&
        !conflict.localDraft.destination_summary &&
        conflict.localDraft.notes === undefined &&
        !conflict.localDraft.base_currency &&
        conflict.localDraft.expected_travelers === undefined ? (
          <ScalableText style={[styles.metaText, { fontSize: metrics.bodyFontSize }]}>
            {t("trips.deleteTrip")}
          </ScalableText>
        ) : null}
      </SectionCard>

      <SectionCard title={t("conflicts.serverVersionSection")} testID="conflict-server-card">
        {conflict.serverSnapshot ? (
          <>
            <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
              {`${t("trips.titleLabel")}: ${conflict.serverSnapshot.title}`}
            </ScalableText>
            <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
              {`${t("trips.destinationLabel")}: ${conflict.serverSnapshot.destination_summary}`}
            </ScalableText>
            <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
              {`${t("trips.notesLabel")}: ${conflict.serverSnapshot.notes}`}
            </ScalableText>
            <ScalableText style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
              {`${t("conflicts.versionLabel")}: ${conflict.serverSnapshot.version}`}
            </ScalableText>
          </>
        ) : (
          <ScalableText style={[styles.metaText, { fontSize: metrics.bodyFontSize }]}>
            {t("conflicts.noServerSnapshot")}
          </ScalableText>
        )}
      </SectionCard>

      <View style={styles.actionsBlock}>
        <ActionButton
          testID="conflict-keep-local-button"
          label={resolving ? t("conflicts.resolving") : t("conflicts.keepLocalButton")}
          busyLabel={t("conflicts.resolving")}
          loading={resolving}
          onPress={() => {
            void handleKeepLocal();
          }}
        />
        <ActionButton
          testID="conflict-keep-server-button"
          variant="secondary"
          label={resolving ? t("conflicts.resolving") : t("conflicts.keepServerButton")}
          busyLabel={t("conflicts.resolving")}
          loading={resolving}
          onPress={() => {
            void handleKeepServer();
          }}
        />
        {onBack ? (
          <ActionButton
            testID="conflict-back-button"
            variant="secondary"
            label={t("common.back")}
            disabled={resolving}
            onPress={onBack}
          />
        ) : null}
      </View>
    </AdaptiveScreenContainer>
  );
}

const styles = StyleSheet.create({
  headerBlock: {
    gap: spacing.xs,
  },
  heading: {
    fontWeight: "600",
    color: colors.textPrimary,
  },
  subtitle: {
    color: colors.textSecondary,
  },
  bodyText: {
    color: colors.textPrimary,
  },
  metaText: {
    color: colors.textSecondary,
  },
  actionsBlock: {
    gap: spacing.sm,
  },
});
