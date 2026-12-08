import React, { useState } from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import {
  isMaterializationRepreviewConflict,
  MaterializationConflictScreen,
} from "@/features/plan/screens/MaterializationConflictScreen";
import { StructurePreviewScreen } from "@/features/plan/screens/StructurePreviewScreen";
import { extractTripIdFromScopeId } from "@/platform/sync/cursor";
import {
  ActionButton,
  AdaptiveScreenContainer,
  ScalableText,
  SectionCard,
  useAdaptiveFontLayout,
} from "@/shared/ui/fontLayout";
import { StateBanner } from "@/shared/ui/StateBanner";
import { colors } from "@/shared/ui/tokens";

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
  const { conflicts, resolveConflictKeepServer, resolveConflictKeepLocalAsNewEdit } =
    useAppRuntime();

  const conflict = conflicts.find((c) => c.operationId === operationId) ?? null;
  const [resolving, setResolving] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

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
    return (
      <StructurePreviewScreen
        tripId={resolvedTripId}
        repreviewOperationId={conflict.operationId}
        onApplied={onResolved}
        onBack={onBack}
      />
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
        <ScalableText style={[styles.heading, { fontSize: metrics.headingFontSize }]}>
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
          loading={resolving}
          onPress={() => {
            void handleKeepLocal();
          }}
        />
        <ActionButton
          testID="conflict-keep-server-button"
          variant="secondary"
          label={resolving ? t("conflicts.resolving") : t("conflicts.keepServerButton")}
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
    gap: 6,
  },
  heading: {
    fontWeight: "700",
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
    gap: 10,
  },
});
