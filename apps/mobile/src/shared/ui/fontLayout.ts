/**
 * Production R1.0 Hermes-safe dynamic font-scale layout helpers (plan v1.5 §5.5).
 *
 * Re-exports `ScalableText`, `AdaptiveScreenContainer`, and `ActionButton` from
 * `ScalablePrimitives.tsx` so all R1.0 screens share one consistent Android 16 / HyperOS
 * Fabric font-scale contract.
 */

import { useWindowDimensions } from "react-native";

export const ZERO_WIDTH_SPACE = "\u200B";
export const ANDROID_EXPLICIT_FONT_FAMILY = "sans-serif";
export const MAX_FONT_SIZE_MULTIPLIER = 2;

export interface AdaptiveLayoutMetrics {
  readonly windowWidthDp: number;
  readonly effectiveFontScale: number;
  readonly fontScalePercent: number;
  readonly isLargeFont: boolean;
  readonly isExtraLargeFont: boolean;
  readonly layoutKey: string;
  readonly containerPaddingHorizontal: number;
  readonly cardPadding: number;
  readonly cardBorderWidth: number;
  readonly buttonPaddingHorizontal: number;
  readonly buttonPaddingVertical: number;
  readonly sectionGap: number;
  readonly fieldGap: number;
  readonly cardInnerWidthDp: number;
  readonly buttonInnerWidthDp: number;
  readonly headingFontSize: number;
  readonly subheadingFontSize: number;
  readonly cardTitleFontSize: number;
  readonly bodyFontSize: number;
  readonly labelFontSize: number;
  readonly captionFontSize: number;
  readonly buttonFontSize: number;
}

export interface TokenWidthOverflow {
  readonly token: string;
  readonly estimatedWidthDp: number;
  readonly maxWidthDp: number;
}

/**
 * Inserts zero-width break opportunities after technical punctuation so Android `StaticLayout`
 * can wrap long identifiers, UUIDs, URLs, and error codes cleanly at 200% font scale.
 */
export function insertSoftBreakOpportunities(input: string): string {
  if (!input) {
    return input;
  }
  return input.replace(/([_/.=:\-,@])(?=[^\s\u200B])/g, `$1${ZERO_WIDTH_SPACE}`);
}

export function computeAdaptiveLayout(
  windowWidthDp: number,
  fontScale: number
): AdaptiveLayoutMetrics {
  const safeWidthDp =
    Number.isFinite(windowWidthDp) && windowWidthDp > 0 ? Math.max(windowWidthDp, 280) : 360;
  const rawScale = Number.isFinite(fontScale) && fontScale > 0 ? fontScale : 1;
  const effectiveFontScale = Math.min(Math.max(rawScale, 1), MAX_FONT_SIZE_MULTIPLIER);
  const fontScalePercent = Math.round(rawScale * 100);
  const isLargeFont = effectiveFontScale >= 1.35;
  const isExtraLargeFont = effectiveFontScale >= 1.8;

  const containerPaddingHorizontal = isLargeFont ? 10 : 16;
  const cardPadding = isLargeFont ? 10 : 14;
  const cardBorderWidth = 1;
  const buttonPaddingHorizontal = isLargeFont ? 12 : 16;
  const buttonPaddingVertical = 14;
  const sectionGap = isLargeFont ? 12 : 14;
  const fieldGap = isLargeFont ? 10 : 8;

  const cardInnerWidthDp = Math.max(
    180,
    safeWidthDp - containerPaddingHorizontal * 2 - (cardPadding + cardBorderWidth) * 2
  );
  const buttonInnerWidthDp = Math.max(
    180,
    safeWidthDp - containerPaddingHorizontal * 2 - buttonPaddingHorizontal * 2
  );

  return {
    windowWidthDp: safeWidthDp,
    effectiveFontScale,
    fontScalePercent,
    isLargeFont,
    isExtraLargeFont,
    layoutKey: `r1-layout-${fontScalePercent}-${Math.round(safeWidthDp)}`,
    containerPaddingHorizontal,
    cardPadding,
    cardBorderWidth,
    buttonPaddingHorizontal,
    buttonPaddingVertical,
    sectionGap,
    fieldGap,
    cardInnerWidthDp,
    buttonInnerWidthDp,
    headingFontSize: 18,
    subheadingFontSize: 13,
    cardTitleFontSize: 15,
    bodyFontSize: 14,
    labelFontSize: 12,
    captionFontSize: 12,
    buttonFontSize: 14,
  };
}

/**
 * Conservative host-side width estimator verifying that no unbreakable token segment exceeds
 * available container inner width at extreme font scales (e.g. mocked 200% on 360dp/407dp).
 */
export function findOverflowingTokensAtScale(options: {
  readonly displayText: string;
  readonly fontSizeSp: number;
  readonly fontScale: number;
  readonly maxWidthDp: number;
  readonly maxGlyphWidthFactor?: number;
}): TokenWidthOverflow[] {
  const clampedScale = Math.min(Math.max(options.fontScale, 1), MAX_FONT_SIZE_MULTIPLIER);
  const glyphWidthFactor = options.maxGlyphWidthFactor ?? 0.68;
  const tokens = options.displayText.split(/[\s\u200B]+/).filter((t) => t.length > 0);
  const overflows: TokenWidthOverflow[] = [];

  for (const token of tokens) {
    const estimatedWidthDp = Number(
      (token.length * options.fontSizeSp * clampedScale * glyphWidthFactor).toFixed(2)
    );
    if (estimatedWidthDp > options.maxWidthDp) {
      overflows.push({
        token,
        estimatedWidthDp,
        maxWidthDp: Number(options.maxWidthDp.toFixed(2)),
      });
    }
  }
  return overflows;
}

export function useAdaptiveFontLayout(): AdaptiveLayoutMetrics {
  const { width, fontScale } = useWindowDimensions();
  return computeAdaptiveLayout(width, fontScale);
}

export {
  ActionButton,
  type ActionButtonProps,
  type ActionButtonVariant,
  AdaptiveScreenContainer,
  type AdaptiveScreenContainerProps,
  FormField,
  type FormFieldProps,
  ScalableText,
  type ScalableTextProps,
  SectionCard,
  type SectionCardProps,
} from "./ScalablePrimitives";
