import React, { useRef } from "react";
import { Pressable, StyleSheet, View } from "react-native";

import type { SyncAuthState, SyncProtocolState } from "@/platform/sync/syncStore";

import { ScalableText, useAdaptiveFontLayout } from "./fontLayout";
import { useHardwareFocus } from "./hardwareFocus";
import { colors, geometry, radii, spacing } from "./tokens";

export type SyncLineStatusKind =
  | "upgrade"
  | "reauth"
  | "conflict"
  | "failed"
  | "syncing"
  | "pending"
  | "offline"
  | "synced";

export interface SyncLineSummary {
  readonly kind: SyncLineStatusKind;
  readonly symbol: string;
  readonly text: string;
  readonly accessibilityLabel: string;
}

/**
 * Resolves quiet sync-line state using strict blocking precedence:
 * Upgrade required > Re-sign-in required > Conflict > Sync failed > Syncing > Pending > Offline > Synced.
 */
export function resolveSyncLineSummary(input: {
  readonly protocolState: SyncProtocolState;
  readonly authSyncState: SyncAuthState;
  readonly conflictCount: number;
  readonly failedCount: number;
  readonly pendingCount: number;
  readonly isSyncing: boolean;
  readonly isOffline: boolean;
  readonly lastSyncedAt: string | null;
}): SyncLineSummary {
  if (input.protocolState === "UPGRADE_REQUIRED") {
    return {
      kind: "upgrade",
      symbol: "!",
      text: "Update required · Local drafts kept",
      accessibilityLabel: "App update required to sync. Local drafts kept. Open Offline and sync details.",
    };
  }
  if (input.authSyncState === "REAUTH_REQUIRED") {
    return {
      kind: "reauth",
      symbol: "△",
      text: "Sign in again to sync · Drafts kept",
      accessibilityLabel: "Sign in again when online to sync. Drafts kept. Open Offline and sync details.",
    };
  }
  if (input.conflictCount > 0) {
    const label =
      input.conflictCount === 1
        ? "Draft saved · 1 change needs review"
        : `Draft saved · ${input.conflictCount} changes need review`;
    return {
      kind: "conflict",
      symbol: "△",
      text: label,
      accessibilityLabel: `${label}. Open Offline and sync details.`,
    };
  }
  if (input.failedCount > 0) {
    const label =
      input.failedCount === 1
        ? "Sync failed · 1 change needs attention"
        : `Sync failed · ${input.failedCount} changes need attention`;
    return {
      kind: "failed",
      symbol: "!",
      text: label,
      accessibilityLabel: `${label}. Open Offline and sync details.`,
    };
  }
  if (input.isSyncing) {
    return {
      kind: "syncing",
      symbol: "•",
      text: "Syncing changes…",
      accessibilityLabel: "Syncing changes. Open Offline and sync details.",
    };
  }
  if (input.pendingCount > 0) {
    const countPart =
      input.pendingCount === 1 ? "1 change waiting to sync" : `${input.pendingCount} changes waiting to sync`;
    const prefix = input.isOffline ? "Offline · Saved on this device" : "Saved on this device";
    return {
      kind: "pending",
      symbol: "•",
      text: `${prefix} · ${countPart}`,
      accessibilityLabel: `${prefix}, ${countPart}. Open Offline and sync details.`,
    };
  }
  if (input.isOffline) {
    return {
      kind: "offline",
      symbol: "•",
      text: "Offline · Saved data available",
      accessibilityLabel: "Offline. Saved data available on this device. Open Offline and sync details.",
    };
  }
  return {
    kind: "synced",
    symbol: "✓",
    text: input.lastSyncedAt ? "All changes synced" : "Saved on this device · Ready to sync",
    accessibilityLabel: input.lastSyncedAt
      ? "All changes synced. Open Offline and sync details."
      : "Saved on this device, ready to sync. Open Offline and sync details.",
  };
}

export interface SyncStatusLineProps {
  readonly protocolState: SyncProtocolState;
  readonly authSyncState: SyncAuthState;
  readonly conflictCount: number;
  readonly failedCount: number;
  readonly pendingCount: number;
  readonly isSyncing: boolean;
  readonly isOffline: boolean;
  readonly lastSyncedAt: string | null;
  readonly onPress: () => void;
  readonly testID?: string;
}

/**
 * Calm inline sync status line leading to Offline & sync details without adding modal clutter.
 */
export function SyncStatusLine({
  protocolState,
  authSyncState,
  conflictCount,
  failedCount,
  pendingCount,
  isSyncing,
  isOffline,
  lastSyncedAt,
  onPress,
  testID = "sync-status-line",
}: SyncStatusLineProps): React.JSX.Element {
  const metrics = useAdaptiveFontLayout();
  const pressableRef = useRef<View>(null);
  const focus = useHardwareFocus(pressableRef, false);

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

  const isWarning = summary.kind === "conflict" || summary.kind === "reauth";
  const isError = summary.kind === "failed" || summary.kind === "upgrade";
  const isInfo = summary.kind === "offline" || summary.kind === "pending" || summary.kind === "syncing";

  return (
    <Pressable
      ref={pressableRef}
      testID={testID}
      accessibilityRole="button"
      accessibilityLabel={summary.accessibilityLabel}
      focusable
      onFocus={focus.onFocus}
      onBlur={focus.onBlur}
      onPress={onPress}
      style={({ pressed }) => [
        styles.container,
        isWarning ? styles.containerWarning : null,
        isError ? styles.containerError : null,
        focus.isFocused ? styles.containerFocused : styles.containerIdleBorder,
        pressed ? styles.containerPressed : null,
      ]}
    >
      <View style={styles.textRow}>
        <ScalableText
          accessible={false}
          style={[
            styles.symbol,
            {
              color: isWarning
                ? colors.warningAccent
                : isError
                  ? colors.errorText
                  : isInfo
                    ? colors.infoText
                    : colors.textSecondary,
              fontSize: metrics.captionFontSize,
            },
          ]}
        >
          {summary.symbol}
        </ScalableText>
        <ScalableText
          softBreak
          style={[
            styles.label,
            {
              color: isWarning
                ? colors.warningText
                : isError
                  ? colors.errorText
                  : isInfo
                    ? colors.infoText
                    : colors.textSecondary,
              fontSize: metrics.captionFontSize,
            },
          ]}
        >
          {summary.text}
        </ScalableText>
      </View>
      <ScalableText
        accessible={false}
        style={[styles.chevron, { fontSize: metrics.bodyFontSize }]}
      >
        ›
      </ScalableText>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  container: {
    minHeight: geometry.touchTargetMin,
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    gap: spacing.sm,
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.sm,
    borderRadius: radii.md,
    borderWidth: 2,
    backgroundColor: colors.surfaceMuted,
  },
  containerIdleBorder: {
    borderColor: "transparent",
  },
  containerFocused: {
    borderColor: colors.focusRing,
  },
  containerWarning: {
    backgroundColor: colors.warningBg,
  },
  containerError: {
    backgroundColor: colors.errorBg,
  },
  containerPressed: {
    backgroundColor: colors.secondaryPressed,
  },
  textRow: {
    flex: 1,
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
  },
  symbol: {
    fontWeight: "700",
  },
  label: {
    flex: 1,
    fontWeight: "500",
  },
  chevron: {
    color: colors.textSecondary,
    fontWeight: "600",
  },
});
