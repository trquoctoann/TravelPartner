import React from "react";
import { Image, StyleSheet, View } from "react-native";

import { ScalableText, useAdaptiveFontLayout } from "./fontLayout";
import { colors, radii, spacing } from "./tokens";

// Canonical 96x96 PNG derived deterministically from engineering/ux/brand/travelpartner-wayfold-app-icon-1024.png.
const WAYFOLD_MARK_SOURCE = require("../../../assets/brand/wayfold-mark-96.png") as number;

export interface WayfoldBrandHeaderProps {
  readonly eyebrow?: string;
  readonly testID?: string;
}

/**
 * Compact monochrome TravelPartner header bearing the canonical Wayfold mark (restrained apricot
 * facet preserved exclusively inside the mark). Zero fixed height on View containers.
 */
export function WayfoldBrandHeader({
  eyebrow,
  testID = "wayfold-brand-header",
}: WayfoldBrandHeaderProps): React.JSX.Element {
  const metrics = useAdaptiveFontLayout();

  return (
    <View testID={testID} style={styles.container}>
      <View style={styles.brandRow}>
        <Image
          testID="wayfold-brand-mark"
          source={WAYFOLD_MARK_SOURCE}
          style={styles.mark}
          resizeMode="contain"
          accessible={false}
        />
        <ScalableText
          style={[styles.brandName, { fontSize: metrics.isLargeFont ? 15 : 16 }]}
        >
          TravelPartner
        </ScalableText>
      </View>
      {eyebrow ? (
        <ScalableText style={[styles.eyebrow, { fontSize: metrics.captionFontSize }]}>
          {eyebrow}
        </ScalableText>
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    flexDirection: "row",
    flexWrap: "wrap",
    alignItems: "center",
    justifyContent: "space-between",
    gap: spacing.sm,
    paddingVertical: spacing.xs,
  },
  brandRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
  },
  mark: {
    width: 28,
    height: 28,
    borderRadius: radii.sm,
  },
  brandName: {
    fontWeight: "600",
    color: colors.textPrimary,
    letterSpacing: -0.2,
  },
  eyebrow: {
    color: colors.textSecondary,
    fontWeight: "500",
  },
});
