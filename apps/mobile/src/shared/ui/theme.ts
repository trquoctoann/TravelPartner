import { MD3LightTheme, type MD3Theme } from "react-native-paper";

import { colors } from "./tokens";

/**
 * Monochrome Journeys revision 3 light MD3 theme.
 * Native dark mode remains intentionally inactive in R1.2-B5.1.
 */
export const travelPartnerTheme: MD3Theme = {
  ...MD3LightTheme,
  colors: {
    ...MD3LightTheme.colors,
    primary: colors.primary,
    onPrimary: colors.onPrimary,
    primaryContainer: colors.surfaceMuted,
    onPrimaryContainer: colors.textPrimary,
    secondary: colors.textSecondary,
    onSecondary: colors.onPrimary,
    secondaryContainer: colors.surfaceMuted,
    onSecondaryContainer: colors.textPrimary,
    background: colors.background,
    surface: colors.surface,
    surfaceVariant: colors.surfaceMuted,
    onSurface: colors.textPrimary,
    onSurfaceVariant: colors.textSecondary,
    outline: colors.controlBorder,
    outlineVariant: colors.line,
    error: colors.errorBorder,
    onError: colors.onPrimary,
    errorContainer: colors.errorBg,
    onErrorContainer: colors.errorText,
  },
};
