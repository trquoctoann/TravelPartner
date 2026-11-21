import React from "react";
import { StyleSheet, View } from "react-native";
import { Button, Text } from "react-native-paper";

import { colors, radii, spacing, typography } from "./tokens";

export type StateBannerTone = "info" | "success" | "warning" | "error";

interface TonePalette {
  readonly prefix: string;
  readonly bg: string;
  readonly border: string;
  readonly text: string;
}

const TONE_PALETTES: Readonly<Record<StateBannerTone, TonePalette>> = {
  info: {
    prefix: "INFO",
    bg: colors.infoBg,
    border: colors.infoBorder,
    text: colors.infoText,
  },
  success: {
    prefix: "READY",
    bg: colors.successBg,
    border: colors.successBorder,
    text: colors.successText,
  },
  warning: {
    prefix: "NOTICE",
    bg: colors.warningBg,
    border: colors.warningBorder,
    text: colors.warningText,
  },
  error: {
    prefix: "ERROR",
    bg: colors.errorBg,
    border: colors.errorBorder,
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
        <Text style={[styles.tag, { color: palette.text }]} maxFontSizeMultiplier={2}>
          {palette.prefix}
        </Text>
        <Text style={[styles.title, { color: palette.text }]} maxFontSizeMultiplier={2}>
          {title}
        </Text>
        <Text style={styles.message} maxFontSizeMultiplier={2}>
          {message}
        </Text>
        {metadataLines?.map((line) => (
          <Text key={line} style={styles.meta} maxFontSizeMultiplier={2}>
            {line}
          </Text>
        ))}
      </View>
      {actionLabel && onAction ? (
        <View style={styles.actionRow}>
          <Button
            mode="outlined"
            onPress={onAction}
            accessibilityRole="button"
            accessibilityLabel={actionLabel}
          >
            {actionLabel}
          </Button>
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
  tag: {
    fontSize: typography.caption,
    fontWeight: "700",
    letterSpacing: 0.6,
  },
  title: {
    fontSize: typography.section,
    fontWeight: "700",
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
    alignItems: "flex-start",
  },
});
