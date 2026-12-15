/**
 * Monochrome Journeys revision 3 semantic design tokens (resolved DUX-02 light palette).
 *
 * Source of truth: `engineering/ux/dux-02-tokens.json` (revision 2, light mode active; native
 * dark mode is intentionally not activated in R1.2-B5.1).
 *
 * Resolved WCAG constraints preserved in tokens:
 * - Essential control boundaries and secondary text use `#6E706E` (`controlBorder` / `textSecondary`)
 *   rather than `#E9E9E5` (`line`), keeping >= 4.574:1 contrast on `#F5F5F3` and 4.993:1 on `#FFFFFF`.
 * - Warning surfaces (`#FFF0E2`) pair with primary ink text (`#202120`, 14.475:1) and orange border /
 *   icon accents (`#B95209`, 4.402:1 >= 3:1).
 * - Decorative hairlines (`#E9E9E5`) are reserved strictly for non-essential dividers and pressed
 *   secondary fills.
 */

export const spacing = {
  xs: 4,
  sm: 8,
  md: 12,
  lg: 16,
  xl: 22,
  xxl: 28,
} as const;

export const radii = {
  sm: 8,
  md: 14,
  lg: 22,
  xl: 27,
  pill: 999,
} as const;

export const geometry = {
  contentPadding: 22,
  primaryMinHeight: 52,
  fieldMinHeight: 50,
  touchTargetMin: 48,
  navMinHeight: 58,
  navItemRadius: 21,
} as const;

export const brand = {
  charcoal: "#1C1C1C",
  white: "#FFFFFF",
  apricot: "#FB9441",
} as const;

export const colors = {
  // Surfaces & ink (Monochrome Journeys rev 3 light)
  background: "#FFFFFF",
  surface: "#FFFFFF",
  surfaceMuted: "#F5F5F3",
  line: "#E9E9E5",
  controlBorder: "#6E706E",
  border: "#6E706E",
  textPrimary: "#202120",
  textSecondary: "#6E706E",

  // Actions & interactive states (opaque, zero opacity-dimmed busy states)
  primary: "#282A28",
  onPrimary: "#FFFFFF",
  primaryPressed: "#202120",
  secondaryBg: "#F5F5F3",
  secondaryPressed: "#E9E9E5",
  secondaryText: "#202120",
  dangerPressed: "#8B2D26",
  disabledBg: "#F5F5F3",
  disabledBorder: "#6E706E",
  disabledText: "#6E706E",
  focusRing: "#202120",
  focusRingOnDark: "#FFFFFF",

  // Bottom navigation capsule (one active bar at a time)
  navBg: "#2B2D2B",
  navText: "#CBCECA",
  navSelected: "#FFFFFF",
  navChip: "#444744",

  // Semantic tones (non-color-only, WCAG AA verified)
  infoBg: "#EDF3F6",
  infoBorder: "#426277",
  infoText: "#426277",

  successBg: "#EFF4F0",
  successBorder: "#3B624B",
  successText: "#2E523D",

  warningBg: "#FFF0E2",
  warningBorder: "#B95209",
  warningAccent: "#B95209",
  warningText: "#202120",

  errorBg: "#FDF2F2",
  errorBorder: "#A63830",
  errorText: "#A63830",
} as const;

export const typography = {
  display: 24,
  title: 22,
  section: 17,
  body: 15,
  caption: 13,
  micro: 12,
} as const;
