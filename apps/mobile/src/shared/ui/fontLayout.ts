/**
 * Production R1.0 Hermes-safe dynamic font-scale layout barrel (plan v1.5 §5.5).
 *
 * Re-exports pure helpers from `fontLayoutCore.ts` and native primitives from
 * `ScalablePrimitives.tsx` with zero circular imports.
 */

export {
  type AdaptiveLayoutMetrics,
  ANDROID_EXPLICIT_FONT_FAMILY,
  computeAdaptiveLayout,
  findOverflowingTokensAtScale,
  insertSoftBreakOpportunities,
  MAX_FONT_SIZE_MULTIPLIER,
  type TokenWidthOverflow,
  useAdaptiveFontLayout,
  ZERO_WIDTH_SPACE,
} from "./fontLayoutCore";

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
