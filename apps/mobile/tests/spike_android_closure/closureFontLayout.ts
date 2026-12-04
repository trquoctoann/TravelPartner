/**
 * Pure Hermes-safe 200% font-scale layout helpers for the isolated Android closure harness.
 *
 * Addresses five concrete root causes observed on Android 16 / HyperOS (`MiSans`) under
 * React Native 0.76 Fabric (`newArchEnabled: true`) at elevated font scales (`145%`–`200%`):
 * 1. Explicit Android `fontFamily: "sans-serif"` ensures Fabric's `TextLayoutManager` attaches
 *    `CustomStyleSpan` for both measurement and drawing, eliminating the `Typeface.DEFAULT` vs
 *    OEM `MiSans` metric mismatch that clips trailing glyphs and wrapped lines.
 * 2. Omitting fixed `lineHeight` on scalable `<Text>` avoids `CustomLineHeightSpan` cropping
 *    ascenders/descenders under Android 14-16 non-linear font scaling (`FontScaleConverter`).
 * 3. Inserting Unicode zero-width break opportunities (`\u200B`) after technical delimiters
 *    (`_`, `/`, `.`, `=`, `:`, `-`, `,`) allows Android `StaticLayout` to wrap long
 *    identifiers (e.g. `TRUSTED_ENVIRONMENT`, `FLAG_SECURE`, `/api/v1/me`) within card widths
 *    at 200% scale instead of overflowing horizontally.
 * 4. Re-keying the root `ScrollView` on `(fontScale, width)` forces clean Fabric/Yoga
 *    re-measurement when OS accessibility font settings change live.
 * 5. Paired with `withAndroidClosureSecurity.cjs`'s `MainActivity.kt` `DisplayMetricsHolder`
 *    refresh and `ReactHost.reload(...)` on process-wide `fontScale` delta, eliminating RN 0.76
 *    Android Fabric's stale C++ `TextLayoutManager::textMeasureCache_` (`fontSizeMultiplier=1.0`)
 *    when switching font size live in Android Settings without force-stopping the app.
 */

export const ZERO_WIDTH_SPACE = "\u200B";
export const ANDROID_EXPLICIT_FONT_FAMILY = "sans-serif";
export const CLOSURE_MAX_FONT_SCALE = 2;

export interface AdaptiveClosureLayoutMetrics {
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
  readonly sectionMarginBottom: number;
  readonly fieldMarginBottom: number;
  readonly cardInnerWidthDp: number;
  readonly buttonInnerWidthDp: number;
  readonly headingFontSize: number;
  readonly subheadingFontSize: number;
  readonly cardTitleFontSize: number;
  readonly statusFontSize: number;
  readonly labelFontSize: number;
  readonly valueFontSize: number;
  readonly tripTitleFontSize: number;
  readonly tripMetaFontSize: number;
  readonly buttonFontSize: number;
}

export interface TokenWidthOverflow {
  readonly token: string;
  readonly estimatedWidthDp: number;
  readonly maxWidthDp: number;
}

/**
 * Inserts zero-width break opportunities after technical punctuation so Android `StaticLayout`
 * can wrap long uppercase constants, paths, and key=value diagnostics at 200% font scale.
 */
export function insertSoftBreakOpportunities(input: string): string {
  if (!input) {
    return input;
  }
  return input.replace(/([_/.=:\-,])(?=[^\s\u200B])/g, `$1${ZERO_WIDTH_SPACE}`);
}

export function computeAdaptiveClosureLayout(
  windowWidthDp: number,
  fontScale: number
): AdaptiveClosureLayoutMetrics {
  const safeWidthDp =
    Number.isFinite(windowWidthDp) && windowWidthDp > 0 ? Math.max(windowWidthDp, 280) : 360;
  const rawScale = Number.isFinite(fontScale) && fontScale > 0 ? fontScale : 1;
  const effectiveFontScale = Math.min(Math.max(rawScale, 1), CLOSURE_MAX_FONT_SCALE);
  const fontScalePercent = Math.round(rawScale * 100);
  const isLargeFont = effectiveFontScale >= 1.35;
  const isExtraLargeFont = effectiveFontScale >= 1.8;

  const containerPaddingHorizontal = isLargeFont ? 10 : 16;
  const cardPadding = isLargeFont ? 10 : 14;
  const cardBorderWidth = 1;
  const buttonPaddingHorizontal = isLargeFont ? 12 : 16;
  const buttonPaddingVertical = isLargeFont ? 14 : 14;
  const sectionMarginBottom = isLargeFont ? 12 : 14;
  const fieldMarginBottom = isLargeFont ? 10 : 6;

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
    layoutKey: `closure-layout-${fontScalePercent}-${Math.round(safeWidthDp)}`,
    containerPaddingHorizontal,
    cardPadding,
    cardBorderWidth,
    buttonPaddingHorizontal,
    buttonPaddingVertical,
    sectionMarginBottom,
    fieldMarginBottom,
    cardInnerWidthDp,
    buttonInnerWidthDp,
    headingFontSize: 18,
    subheadingFontSize: 12,
    cardTitleFontSize: 15,
    statusFontSize: 13,
    labelFontSize: 12,
    valueFontSize: 13,
    tripTitleFontSize: 14,
    tripMetaFontSize: 12,
    buttonFontSize: 14,
  };
}

/**
 * Conservative host-side width estimator verifying that no unbreakable token segment exceeds
 * available container inner width at extreme font scales (e.g. 200% on 360dp or 407dp Android).
 */
export function findOverflowingTokensAtScale(options: {
  readonly displayText: string;
  readonly fontSizeSp: number;
  readonly fontScale: number;
  readonly maxWidthDp: number;
  readonly maxGlyphWidthFactor?: number;
}): TokenWidthOverflow[] {
  const clampedScale = Math.min(Math.max(options.fontScale, 1), CLOSURE_MAX_FONT_SCALE);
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
