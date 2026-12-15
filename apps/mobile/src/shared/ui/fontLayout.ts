/**
 * Production R1.0/R1.2 Hermes-safe dynamic font-scale layout barrel.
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
  ActionRow,
  type ActionRowProps,
  AdaptiveScreenContainer,
  type AdaptiveScreenContainerProps,
  FormField,
  type FormFieldProps,
  ScalableText,
  type ScalableTextProps,
  SectionCard,
  type SectionCardProps,
} from "./ScalablePrimitives";
