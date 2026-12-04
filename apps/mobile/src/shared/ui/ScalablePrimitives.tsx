import React, { useContext } from "react";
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
import { colors, radii } from "./tokens";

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
}

/**
 * Safe-area-aware, `(fontScale, width)`-keyed scrollable root ensuring live OS font-scale
 * transitions trigger clean Fabric layout measurement with adaptive horizontal padding.
 */
export function AdaptiveScreenContainer({
  children,
  style,
  contentContainerStyle,
  ...rest
}: AdaptiveScreenContainerProps): React.JSX.Element {
  const metrics = useAdaptiveFontLayout();
  const insets = useContext(SafeAreaInsetsContext) ?? { top: 0, right: 0, bottom: 0, left: 0 };

  return (
    <ScrollView
      {...rest}
      key={metrics.layoutKey}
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
      {children}
    </ScrollView>
  );
}

export interface SectionCardProps {
  readonly title?: string;
  readonly children: React.ReactNode;
  readonly testID?: string;
  readonly style?: ViewStyle;
}

/**
 * Adaptive-padding card with zero fixed height and zero column-axis `flexShrink: 1`.
 */
export function SectionCard({
  title,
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
        {
          padding: metrics.cardPadding,
          borderWidth: metrics.cardBorderWidth,
          gap: metrics.fieldGap,
        },
        style,
      ]}
    >
      {title ? (
        <ScalableText style={[baseStyles.cardTitle, { fontSize: metrics.cardTitleFontSize }]}>
          {title}
        </ScalableText>
      ) : null}
      {children}
    </View>
  );
}

export interface FormFieldProps extends Omit<TextInputProps, "style"> {
  readonly label: string;
  readonly errorText?: string | null;
  readonly testID?: string;
}

/**
 * Accessible scalable text input pair with zero fixed height and clear error feedback.
 */
export function FormField({
  label,
  errorText,
  testID,
  multiline = false,
  ...inputProps
}: FormFieldProps): React.JSX.Element {
  const metrics = useAdaptiveFontLayout();
  return (
    <View style={baseStyles.fieldGroup}>
      <ScalableText style={[baseStyles.fieldLabel, { fontSize: metrics.labelFontSize }]}>
        {label}
      </ScalableText>
      <TextInput
        {...inputProps}
        testID={testID}
        accessibilityLabel={inputProps.accessibilityLabel ?? label}
        allowFontScaling
        maxFontSizeMultiplier={MAX_FONT_SIZE_MULTIPLIER}
        multiline={multiline}
        placeholderTextColor={colors.textSecondary}
        style={[
          baseStyles.input,
          { fontSize: metrics.bodyFontSize },
          multiline ? baseStyles.inputMultiline : null,
          errorText ? baseStyles.inputError : null,
        ]}
      />
      {errorText ? (
        <ScalableText
          accessibilityRole="alert"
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
  readonly testID?: string;
  readonly accessibilityLabel?: string;
}

/**
 * Multi-line-safe accessible button with zero fixed height and zero clipped labels at 200% scale.
 */
export function ActionButton({
  label,
  onPress,
  variant = "primary",
  disabled = false,
  loading = false,
  testID,
  accessibilityLabel,
}: ActionButtonProps): React.JSX.Element {
  const metrics = useAdaptiveFontLayout();
  const isDisabled = disabled || loading;

  const containerVariantStyle: ViewStyle =
    variant === "primary"
      ? baseStyles.buttonPrimary
      : variant === "danger"
        ? baseStyles.buttonDanger
        : baseStyles.buttonSecondary;

  const textVariantStyle: TextStyle =
    variant === "secondary" ? baseStyles.buttonTextSecondary : baseStyles.buttonTextInverted;

  return (
    <Pressable
      testID={testID}
      accessibilityRole="button"
      accessibilityLabel={accessibilityLabel ?? label}
      accessibilityState={{ disabled: isDisabled, busy: loading }}
      disabled={isDisabled}
      onPress={onPress}
      style={({ pressed }) => [
        baseStyles.buttonBase,
        containerVariantStyle,
        {
          paddingHorizontal: metrics.buttonPaddingHorizontal,
          paddingVertical: metrics.buttonPaddingVertical,
        },
        isDisabled ? baseStyles.buttonDisabled : null,
        pressed && !isDisabled ? baseStyles.buttonPressed : null,
      ]}
    >
      <ScalableText
        style={[
          baseStyles.buttonTextBase,
          textVariantStyle,
          { fontSize: metrics.buttonFontSize },
        ]}
      >
        {label}
      </ScalableText>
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
    borderColor: colors.border,
    borderRadius: radii.md,
  },
  cardTitle: {
    fontWeight: "700",
    color: colors.textPrimary,
  },
  fieldGroup: {
    gap: 6,
  },
  fieldLabel: {
    fontWeight: "600",
    color: colors.textSecondary,
  },
  input: {
    fontFamily: ANDROID_EXPLICIT_FONT_FAMILY,
    color: colors.textPrimary,
    backgroundColor: colors.surface,
    borderColor: colors.border,
    borderWidth: 1,
    borderRadius: radii.sm,
    paddingHorizontal: 12,
    paddingVertical: 10,
    minHeight: 44,
  },
  inputMultiline: {
    minHeight: 88,
    textAlignVertical: "top",
  },
  inputError: {
    borderColor: colors.errorBorder,
  },
  fieldError: {
    color: colors.errorText,
    fontWeight: "600",
  },
  buttonBase: {
    width: "100%",
    minHeight: 44,
    borderRadius: radii.md,
    borderWidth: 1,
    alignItems: "center",
    justifyContent: "center",
  },
  buttonPrimary: {
    backgroundColor: colors.primary,
    borderColor: colors.primary,
  },
  buttonSecondary: {
    backgroundColor: colors.surface,
    borderColor: colors.primary,
  },
  buttonDanger: {
    backgroundColor: colors.errorBorder,
    borderColor: colors.errorBorder,
  },
  buttonDisabled: {
    opacity: 0.55,
  },
  buttonPressed: {
    opacity: 0.85,
  },
  buttonTextBase: {
    fontWeight: "600",
    textAlign: "center",
  },
  buttonTextInverted: {
    color: colors.onPrimary,
  },
  buttonTextSecondary: {
    color: colors.primary,
  },
});
