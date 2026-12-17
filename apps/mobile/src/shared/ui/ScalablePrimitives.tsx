import React, { useContext, useEffect, useRef } from "react";
import {
  Pressable,
  ScrollView,
  type ScrollViewProps,
  StyleSheet,
  Text,
  TextInput,
  type TextInputProps,
  type TextProps,
  type TextStyle,
  View,
  type ViewStyle,
} from "react-native";
import { SafeAreaInsetsContext } from "react-native-safe-area-context";

import {
  ANDROID_EXPLICIT_FONT_FAMILY,
  insertSoftBreakOpportunities,
  MAX_FONT_SIZE_MULTIPLIER,
  useAdaptiveFontLayout,
} from "./fontLayoutCore";
import { useHardwareFocus } from "./hardwareFocus";
import { DraftForm, DraftFormContext, useCheckpointInput, type DraftFormScope } from "./DraftForm";
import { isDraftCaptureActive } from "./draftCheckpoint";
import { colors, geometry, radii, spacing } from "./tokens";

export interface ScalableTextProps extends Omit<TextProps, "maxFontSizeMultiplier"> {
  readonly softBreak?: boolean;
  readonly maxFontSizeMultiplier?: number;
}

/**
 * Production scalable text enforcing explicit Android `sans-serif`, `allowFontScaling={true}`,
 * `maxFontSizeMultiplier={2}`, `textBreakStrategy="simple"`, and omitted fixed `lineHeight`.
 */
export function ScalableText({
  children,
  style,
  softBreak = false,
  maxFontSizeMultiplier = MAX_FONT_SIZE_MULTIPLIER,
  ...rest
}: ScalableTextProps): React.JSX.Element {
  const content =
    softBreak && typeof children === "string" ? insertSoftBreakOpportunities(children) : children;

  return (
    <Text
      {...rest}
      allowFontScaling
      maxFontSizeMultiplier={maxFontSizeMultiplier}
      textBreakStrategy="simple"
      style={[baseStyles.scalableText, style]}
    >
      {content}
    </Text>
  );
}

export interface AdaptiveScreenContainerProps extends Omit<ScrollViewProps, "style"> {
  readonly children: React.ReactNode;
  readonly style?: ViewStyle;
  readonly contentContainerStyle?: ViewStyle;
  readonly draftScope?:DraftFormScope;
}

/**
 * Safe-area-aware scrollable screen root adapting padding and spacing to live `(fontScale, width)`
 * metrics in place without remounting child form inputs or discarding scroll/caret state.
 */
export function AdaptiveScreenContainer({
  children,
  style,
  contentContainerStyle,
  draftScope,
  ...rest
}: AdaptiveScreenContainerProps): React.JSX.Element {
  const metrics = useAdaptiveFontLayout();
  const insets = useContext(SafeAreaInsetsContext) ?? { top: 0, right: 0, bottom: 0, left: 0 };

  return (
    <ScrollView
      {...rest}
      overScrollMode="always"
      keyboardShouldPersistTaps="handled"
      style={[baseStyles.screenRoot, style]}
      contentContainerStyle={[
        {
          flexGrow: 1,
          paddingTop: Math.max(12, insets.top + 8),
          paddingBottom: Math.max(48, insets.bottom + 24),
          paddingHorizontal: metrics.containerPaddingHorizontal,
          gap: metrics.sectionGap,
        },
        contentContainerStyle,
      ]}
    >
      {draftScope?<DraftForm scope={draftScope}>{children}</DraftForm>:children}
    </ScrollView>
  );
}

export interface SectionCardProps {
  readonly title?: string;
  readonly surface?: "paper" | "soft";
  readonly children: React.ReactNode;
  readonly testID?: string;
  readonly style?: ViewStyle;
}

/**
 * Adaptive-padding monochrome card with rounded corners, hairline border, zero fixed height, and
 * zero column-axis `flexShrink: 1`.
 */
export function SectionCard({
  title,
  surface = "paper",
  children,
  testID,
  style,
}: SectionCardProps): React.JSX.Element {
  const metrics = useAdaptiveFontLayout();
  return (
    <View
      testID={testID}
      style={[
        baseStyles.card,
        surface === "soft" ? baseStyles.cardSoft : null,
        {
          padding: metrics.cardPadding,
          borderWidth: metrics.cardBorderWidth,
          gap: metrics.fieldGap,
        },
        style,
      ]}
    >
      {title ? (
        <ScalableText
          accessibilityRole="header"
          style={[baseStyles.cardTitle, { fontSize: metrics.cardTitleFontSize }]}
        >
          {title}
        </ScalableText>
      ) : null}
      {children}
    </View>
  );
}

export interface FormFieldProps extends Omit<TextInputProps, "style"> {
  readonly label: string;
  readonly helperText?: string | null;
  readonly errorText?: string | null;
  readonly testID?: string;
}

/**
 * Accessible scalable text input pair with high-contrast essential boundary (`#6E706E`), clear
 * focus/error visual states, zero fixed height, and stable mount identity across live reflow.
 */
export function FormField({
  label,
  helperText,
  errorText,
  testID,
  multiline = false,
  editable = true,
  onFocus,
  onBlur,
  ...inputProps
}: FormFieldProps): React.JSX.Element {
  const metrics = useAdaptiveFontLayout();
  const inputRef = useRef<TextInput>(null);
  const changeText = useCheckpointInput(inputRef,testID,inputProps);
  const focus = useHardwareFocus(inputRef, !editable);
  const combinedHint = [errorText, helperText, inputProps.accessibilityHint]
    .filter((part): part is string => Boolean(part && part.trim().length > 0))
    .join(". ");

  return (
    <View style={baseStyles.fieldGroup}>
      <ScalableText style={[baseStyles.fieldLabel, { fontSize: metrics.labelFontSize }]}>
        {label}
      </ScalableText>
      <TextInput
        {...inputProps}
        onChangeText={changeText}
        ref={inputRef}
        testID={testID}
        editable={editable}
        accessibilityLabel={inputProps.accessibilityLabel ?? label}
        accessibilityHint={combinedHint || undefined}
        accessibilityState={{ disabled: !editable }}
        allowFontScaling
        maxFontSizeMultiplier={MAX_FONT_SIZE_MULTIPLIER}
        multiline={multiline}
        placeholderTextColor={colors.textSecondary}
        onFocus={(event) => {
          focus.onFocus();
          onFocus?.(event);
        }}
        onBlur={(event) => {
          focus.onBlur();
          onBlur?.(event);
        }}
        style={[
          baseStyles.input,
          { fontSize: metrics.bodyFontSize },
          multiline ? baseStyles.inputMultiline : null,
          !editable ? baseStyles.inputDisabled : null,
          focus.isFocused && !errorText ? baseStyles.inputFocused : null,
          errorText ? baseStyles.inputError : null,
        ]}
      />
      {helperText && !errorText ? (
        <ScalableText
          testID={testID ? `${testID}-helper` : undefined}
          style={[baseStyles.fieldHelper, { fontSize: metrics.captionFontSize }]}
        >
          {helperText}
        </ScalableText>
      ) : null}
      {errorText ? (
        <ScalableText
          testID={testID ? `${testID}-error` : undefined}
          accessibilityRole="alert"
          accessibilityLiveRegion="assertive"
          style={[baseStyles.fieldError, { fontSize: metrics.captionFontSize }]}
        >
          {errorText}
        </ScalableText>
      ) : null}
    </View>
  );
}

export type ActionButtonVariant = "primary" | "secondary" | "danger";

export interface ActionButtonProps {
  readonly label: string;
  readonly onPress: () => void;
  readonly variant?: ActionButtonVariant;
  readonly disabled?: boolean;
  readonly loading?: boolean;
  readonly busyLabel?: string;
  readonly unavailableReason?: string | null;
  readonly selected?: boolean;
  readonly testID?: string;
  readonly accessibilityLabel?: string;
  readonly accessibilityHint?: string;
}

/**
 * Multi-line-safe pill action button implementing DUX-02 component states:
 * - Opaque busy state retaining full surface contrast (never faded with opacity)
 * - Opaque unavailable/disabled treatment with optional visible explanation
 * - Neutral opaque pressed state with zero layout shift
 * - Visible monochrome hardware keyboard focus ring without hijacking screen-reader focus
 */
export function ActionButton({
  label,
  onPress,
  variant = "primary",
  disabled = false,
  loading = false,
  busyLabel,
  unavailableReason,
  selected = false,
  testID,
  accessibilityLabel,
  accessibilityHint,
}: ActionButtonProps): React.JSX.Element {
  const draftScope=useContext(DraftFormContext);
  const mounted=useRef(true);
  useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;};},[]);
  const metrics = useAdaptiveFontLayout();
  const pressableRef = useRef<View>(null);
  const isDisabled = disabled || loading;
  const isUnavailable = disabled && !loading;
  const focus = useHardwareFocus(pressableRef, isDisabled);

  const visibleLabel = loading ? `• ${busyLabel ?? label}` : label;
  const effectiveHint = [
    isUnavailable ? unavailableReason : null,
    accessibilityHint,
  ]
    .filter((part): part is string => Boolean(part && part.trim().length > 0))
    .join(". ");

  const containerVariantStyle: ViewStyle = isUnavailable
    ? baseStyles.buttonUnavailable
    : variant === "primary"
      ? baseStyles.buttonPrimary
      : variant === "danger"
        ? baseStyles.buttonDanger
        : selected
          ? baseStyles.buttonSecondarySelected
          : baseStyles.buttonSecondary;

  const pressedVariantStyle: ViewStyle =
    variant === "primary"
      ? baseStyles.buttonPrimaryPressed
      : variant === "danger"
        ? baseStyles.buttonDangerPressed
        : baseStyles.buttonSecondaryPressed;

  const textVariantStyle: TextStyle = isUnavailable
    ? baseStyles.buttonTextUnavailable
    : variant === "secondary"
      ? baseStyles.buttonTextSecondary
      : baseStyles.buttonTextInverted;

  const handlePress = (): void => {
    if (!mounted.current || isDisabled || isDraftCaptureActive()) {
      return;
    }
    draftScope?.editingStarted();
    onPress();
  };

  return (
    <View style={baseStyles.buttonWrapper}>
      <View
        style={[
          baseStyles.focusFrame,
          focus.isFocused ? baseStyles.focusFrameActive : baseStyles.focusFrameIdle,
        ]}
      >
        <Pressable
          ref={pressableRef}
          testID={testID}
          accessibilityRole="button"
          accessibilityLabel={accessibilityLabel ?? (loading ? (busyLabel ?? label) : label)}
          accessibilityHint={effectiveHint || undefined}
          accessibilityState={{ disabled: isDisabled, busy: loading, selected }}
          disabled={isDisabled}
          focusable={!isDisabled}
          onFocus={focus.onFocus}
          onBlur={focus.onBlur}
          onPress={handlePress}
          style={({ pressed }) => [
            baseStyles.buttonBase,
            containerVariantStyle,
            {
              paddingHorizontal: metrics.buttonPaddingHorizontal,
              paddingVertical: metrics.buttonPaddingVertical,
            },
            pressed && !isDisabled ? pressedVariantStyle : null,
          ]}
        >
          <ScalableText
            style={[
              baseStyles.buttonTextBase,
              textVariantStyle,
              { fontSize: metrics.buttonFontSize },
            ]}
          >
            {visibleLabel}
          </ScalableText>
        </Pressable>
      </View>
      {isUnavailable && unavailableReason ? (
        <ScalableText
          testID={testID ? `${testID}-unavailable-reason` : undefined}
          style={[baseStyles.unavailableReason, { fontSize: metrics.captionFontSize }]}
        >
          {unavailableReason}
        </ScalableText>
      ) : null}
    </View>
  );
}

export interface ActionRowProps {
  readonly title: string;
  readonly subtitle?: string | null;
  readonly trailingText?: string | null;
  readonly onPress: () => void;
  readonly disabled?: boolean;
  readonly hideDivider?: boolean;
  readonly testID?: string;
  readonly accessibilityLabel?: string;
  readonly accessibilityHint?: string;
}

/**
 * Monochrome interactive navigation/utility row with >= 52dp touch height, hairline separator,
 * visible hardware focus outline, and zero fixed height.
 */
export function ActionRow({
  title,
  subtitle,
  trailingText,
  onPress,
  disabled = false,
  hideDivider = false,
  testID,
  accessibilityLabel,
  accessibilityHint,
}: ActionRowProps): React.JSX.Element {
  const metrics = useAdaptiveFontLayout();
  const pressableRef = useRef<View>(null);
  const focus = useHardwareFocus(pressableRef, disabled);
  const computedLabel =
    accessibilityLabel ??
    [title, subtitle, trailingText].filter((part): part is string => Boolean(part)).join(". ");

  return (
    <Pressable
      ref={pressableRef}
      testID={testID}
      accessibilityRole="button"
      accessibilityLabel={computedLabel}
      accessibilityHint={accessibilityHint}
      accessibilityState={{ disabled }}
      disabled={disabled}
      focusable={!disabled}
      onFocus={focus.onFocus}
      onBlur={focus.onBlur}
      onPress={() => {
        if (!disabled) {
          onPress();
        }
      }}
      style={({ pressed }) => [
        baseStyles.rowBase,
        hideDivider ? baseStyles.rowNoDivider : baseStyles.rowWithDivider,
        focus.isFocused ? baseStyles.rowFocused : baseStyles.rowIdleBorder,
        pressed && !disabled ? baseStyles.rowPressed : null,
      ]}
    >
      <View style={baseStyles.rowTextCol}>
        <ScalableText
          softBreak
          style={[
            baseStyles.rowTitle,
            disabled ? baseStyles.rowTitleDisabled : null,
            { fontSize: metrics.bodyFontSize },
          ]}
        >
          {title}
        </ScalableText>
        {subtitle ? (
          <ScalableText
            softBreak
            style={[baseStyles.rowSubtitle, { fontSize: metrics.captionFontSize }]}
          >
            {subtitle}
          </ScalableText>
        ) : null}
      </View>
      <View style={baseStyles.rowTrailing}>
        {trailingText ? (
          <ScalableText style={[baseStyles.rowTrailingText, { fontSize: metrics.captionFontSize }]}>
            {trailingText}
          </ScalableText>
        ) : null}
        <ScalableText
          accessible={false}
          style={[
            baseStyles.rowChevron,
            disabled ? baseStyles.rowTitleDisabled : null,
          ]}
        >
          ›
        </ScalableText>
      </View>
    </Pressable>
  );
}

const baseStyles = StyleSheet.create({
  scalableText: {
    fontFamily: ANDROID_EXPLICIT_FONT_FAMILY,
    color: colors.textPrimary,
  },
  screenRoot: {
    flex: 1,
    backgroundColor: colors.background,
  },
  card: {
    backgroundColor: colors.surface,
    borderColor: colors.line,
    borderRadius: radii.lg,
  },
  cardSoft: {
    backgroundColor: colors.surfaceMuted,
  },
  cardTitle: {
    fontWeight: "600",
    color: colors.textPrimary,
  },
  fieldGroup: {
    gap: 6,
  },
  fieldLabel: {
    fontWeight: "600",
    color: colors.textPrimary,
  },
  input: {
    fontFamily: ANDROID_EXPLICIT_FONT_FAMILY,
    color: colors.textPrimary,
    backgroundColor: colors.surfaceMuted,
    borderColor: colors.controlBorder,
    borderWidth: 2,
    borderRadius: radii.md,
    paddingHorizontal: spacing.md,
    paddingVertical: 10,
    minHeight: geometry.fieldMinHeight,
  },
  inputMultiline: {
    minHeight: 88,
    textAlignVertical: "top",
  },
  inputFocused: {
    borderColor: colors.focusRing,
    backgroundColor: colors.surface,
  },
  inputDisabled: {
    backgroundColor: colors.disabledBg,
    borderColor: colors.disabledBorder,
    color: colors.disabledText,
  },
  inputError: {
    borderColor: colors.errorBorder,
    backgroundColor: colors.surface,
  },
  fieldHelper: {
    color: colors.textSecondary,
  },
  fieldError: {
    color: colors.errorText,
    fontWeight: "600",
  },
  buttonWrapper: {
    width: "100%",
    gap: spacing.xs,
  },
  focusFrame: {
    width: "100%",
    borderRadius: radii.pill,
    borderWidth: 2,
    padding: 2,
  },
  focusFrameIdle: {
    borderColor: "transparent",
  },
  focusFrameActive: {
    borderColor: colors.focusRing,
  },
  buttonBase: {
    width: "100%",
    minHeight: geometry.primaryMinHeight,
    borderRadius: radii.pill,
    borderWidth: 1,
    alignItems: "center",
    justifyContent: "center",
  },
  buttonPrimary: {
    backgroundColor: colors.primary,
    borderColor: colors.primary,
  },
  buttonPrimaryPressed: {
    backgroundColor: colors.primaryPressed,
    borderColor: colors.primaryPressed,
  },
  buttonSecondary: {
    backgroundColor: colors.secondaryBg,
    borderColor: colors.controlBorder,
  },
  buttonSecondarySelected: {
    backgroundColor: colors.secondaryPressed,
    borderColor: colors.textPrimary,
  },
  buttonSecondaryPressed: {
    backgroundColor: colors.secondaryPressed,
    borderColor: colors.textPrimary,
  },
  buttonDanger: {
    backgroundColor: colors.errorBorder,
    borderColor: colors.errorBorder,
  },
  buttonDangerPressed: {
    backgroundColor: colors.dangerPressed,
    borderColor: colors.dangerPressed,
  },
  buttonUnavailable: {
    backgroundColor: colors.disabledBg,
    borderColor: colors.disabledBorder,
  },
  buttonTextBase: {
    fontWeight: "600",
    textAlign: "center",
  },
  buttonTextInverted: {
    color: colors.onPrimary,
  },
  buttonTextSecondary: {
    color: colors.secondaryText,
  },
  buttonTextUnavailable: {
    color: colors.disabledText,
  },
  unavailableReason: {
    color: colors.textSecondary,
    paddingHorizontal: spacing.xs,
  },
  rowBase: {
    minHeight: geometry.primaryMinHeight,
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    gap: spacing.md,
    paddingVertical: spacing.md,
    paddingHorizontal: spacing.sm,
    borderRadius: radii.md,
    borderWidth: 2,
  },
  rowIdleBorder: {
    borderColor: "transparent",
  },
  rowFocused: {
    borderColor: colors.focusRing,
    backgroundColor: colors.surfaceMuted,
  },
  rowWithDivider: {
    borderBottomWidth: 1,
    borderBottomColor: colors.line,
  },
  rowNoDivider: {
    borderBottomWidth: 2,
  },
  rowPressed: {
    backgroundColor: colors.surfaceMuted,
  },
  rowTextCol: {
    flex: 1,
    gap: spacing.xs,
  },
  rowTitle: {
    fontWeight: "600",
    color: colors.textPrimary,
  },
  rowTitleDisabled: {
    color: colors.disabledText,
  },
  rowSubtitle: {
    color: colors.textSecondary,
  },
  rowTrailing: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.xs,
  },
  rowTrailingText: {
    color: colors.textSecondary,
    fontWeight: "600",
  },
  rowChevron: {
    fontSize: 20,
    color: colors.textPrimary,
    fontWeight: "600",
  },
});
