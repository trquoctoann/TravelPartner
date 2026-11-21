import React from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";
import { Text } from "react-native-paper";

import { colors, radii, spacing, typography } from "./tokens";

export type SyncStatus = "unavailable" | "pending" | "synced" | "conflict" | "failed";

interface BadgeVisual {
  readonly symbol: string;
  readonly bg: string;
  readonly border: string;
  readonly text: string;
  readonly labelKey:
    | "sync.unavailable"
    | "sync.pending"
    | "sync.synced"
    | "sync.conflict"
    | "sync.failed";
}

const BADGE_VISUALS: Readonly<Record<SyncStatus, BadgeVisual>> = {
  unavailable: {
    symbol: "[--]",
    bg: colors.surfaceMuted,
    border: colors.border,
    text: colors.textSecondary,
    labelKey: "sync.unavailable",
  },
  pending: {
    symbol: "[...]",
    bg: colors.infoBg,
    border: colors.infoBorder,
    text: colors.infoText,
    labelKey: "sync.pending",
  },
  synced: {
    symbol: "[OK]",
    bg: colors.successBg,
    border: colors.successBorder,
    text: colors.successText,
    labelKey: "sync.synced",
  },
  conflict: {
    symbol: "[!]",
    bg: colors.warningBg,
    border: colors.warningBorder,
    text: colors.warningText,
    labelKey: "sync.conflict",
  },
  failed: {
    symbol: "[X]",
    bg: colors.errorBg,
    border: colors.errorBorder,
    text: colors.errorText,
    labelKey: "sync.failed",
  },
};

export interface SyncStatusBadgeProps {
  readonly status: SyncStatus;
  readonly testID?: string;
}

/**
 * Displays sync state with both a distinct prefix symbol and English text label so status is
 * never communicated by color alone.
 */
export function SyncStatusBadge({ status, testID }: SyncStatusBadgeProps): React.JSX.Element {
  const { t } = useTranslation();
  const visual = BADGE_VISUALS[status];
  const label = t(visual.labelKey);

  return (
    <View
      testID={testID}
      accessible
      accessibilityRole="text"
      accessibilityLabel={t("sync.badgeA11y", { status: label })}
      style={[
        styles.container,
        {
          backgroundColor: visual.bg,
          borderColor: visual.border,
        },
      ]}
    >
      <Text style={[styles.text, { color: visual.text }]} maxFontSizeMultiplier={2}>
        {`${visual.symbol} ${label}`}
      </Text>
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    alignSelf: "flex-start",
    borderRadius: radii.pill,
    borderWidth: 1,
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.xs,
  },
  text: {
    fontSize: typography.caption,
    fontWeight: "600",
  },
});
