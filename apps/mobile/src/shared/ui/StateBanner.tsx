import React from "react";
import { StyleSheet, View } from "react-native";

import { ActionButton, ScalableText } from "./fontLayout";
import { colors, radii, spacing, typography } from "./tokens";

export type StateBannerTone = "info" | "success" | "warning" | "error";

interface TonePalette {
  readonly prefix: string;
  readonly symbol: string;
  readonly bg: string;
  readonly border: string;
  readonly accent: string;
  readonly text: string;
}

const TONE_PALETTES: Readonly<Record<StateBannerTone, TonePalette>> = {
  info: {
    prefix: "INFO",
    symbol: "•",
    bg: colors.infoBg,
    border: colors.infoBorder,
    accent: colors.infoText,
    text: colors.infoText,
  },
  success: {
    prefix: "READY",
    symbol: "✓",
    bg: colors.successBg,
    border: colors.successBorder,
    accent: colors.successText,
    text: colors.successText,
  },
  warning: {
    prefix: "NOTICE",
    symbol: "△",
    bg: colors.warningBg,
    border: colors.warningBorder,
    accent: colors.warningAccent,
    text: colors.warningText,
  },
  error: {
    prefix: "ERROR",
    symbol: "!",
    bg: colors.errorBg,
    border: colors.errorBorder,
    accent: colors.errorText,
    text: colors.errorText,
  },
};

export interface StateBannerProps {
  readonly tone: StateBannerTone;
  readonly title: string;
  readonly message: string;
  readonly metadataLines?: readonly string[];
  readonly actionLabel?: string;
  readonly onAction?: () => void;
  readonly testID?: string;
}

export function StateBanner({
  tone,
  title,
  message,
  metadataLines,
  actionLabel,
  onAction,
  testID,
}: StateBannerProps): React.JSX.Element {
  const palette = TONE_PALETTES[tone];
  const summaryLabel = [palette.prefix, title, message, ...(metadataLines ?? [])].join(". ");

  return (
    <View
      testID={testID}
      style={[
        styles.container,
        {
          backgroundColor: palette.bg,
          borderColor: palette.border,
        },
      ]}
    >
      {/* Keep non-interactive summary text in its own accessible group so VoiceOver/TalkBack reads
          diagnostic metadata while still navigating independently to sibling action buttons. */}
      <View
        testID={testID ? `${testID}-summary` : undefined}
        accessible
        accessibilityRole={tone === "error" ? "alert" : "summary"}
        accessibilityLabel={summaryLabel}
        style={styles.summary}
      >
        <View style={styles.tagRow}>
          <ScalableText accessible={false} style={[styles.symbol, { color: palette.accent }]}>
            {palette.symbol}
          </ScalableText>
          <ScalableText style={[styles.tag, { color: palette.text }]}>{palette.prefix}</ScalableText>
        </View>
        <ScalableText style={[styles.title, { color: palette.text }]}>{title}</ScalableText>
        <ScalableText style={styles.message}>{message}</ScalableText>
        {metadataLines?.map((line) => (
          <ScalableText key={line} style={styles.meta}>
            {line}
          </ScalableText>
        ))}
      </View>
      {actionLabel && onAction ? (
        <View style={styles.actionRow}>
          <ActionButton
            variant="secondary"
            label={actionLabel}
            onPress={onAction}
            accessibilityLabel={actionLabel}
          />
        </View>
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    borderRadius: radii.md,
    borderWidth: 1,
    padding: spacing.md,
    gap: spacing.xs,
  },
  summary: {
    gap: spacing.xs,
  },
  tagRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.xs,
  },
  symbol: {
    fontSize: typography.caption,
    fontWeight: "700",
  },
  tag: {
    fontSize: typography.micro,
    fontWeight: "700",
    letterSpacing: 0.6,
  },
  title: {
    fontSize: typography.section,
    fontWeight: "600",
  },
  message: {
    fontSize: typography.body,
    color: colors.textPrimary,
  },
  meta: {
    fontSize: typography.caption,
    color: colors.textSecondary,
  },
  actionRow: {
    marginTop: spacing.xs,
    width: "100%",
  },
});
