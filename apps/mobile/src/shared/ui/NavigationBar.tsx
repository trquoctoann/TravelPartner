import React, { useRef } from "react";
import { Pressable, StyleSheet, View } from "react-native";

import { ScalableText, useAdaptiveFontLayout } from "./fontLayout";
import { useHardwareFocus } from "./hardwareFocus";
import { colors, geometry, radii, spacing } from "./tokens";

export type GlobalNavDestination = "trips" | "saved" | "profile";
export type TripNavDestination = "overview" | "plan" | "places" | "money" | "more";

interface NavItemSpec<T extends string> {
  readonly id: T;
  readonly label: string;
  readonly glyph: string;
}

const GLOBAL_ITEMS: readonly NavItemSpec<GlobalNavDestination>[] = [
  { id: "trips", label: "Trips", glyph: "◇" },
  { id: "saved", label: "Saved", glyph: "☆" },
  { id: "profile", label: "Profile", glyph: "○" },
];

const TRIP_ITEMS: readonly NavItemSpec<TripNavDestination>[] = [
  { id: "overview", label: "Overview", glyph: "◇" },
  { id: "plan", label: "Plan", glyph: "≡" },
  { id: "places", label: "Places", glyph: "☆" },
  { id: "money", label: "Money", glyph: "◎" },
  { id: "more", label: "More", glyph: "⋯" },
];

interface CapsuleNavItemProps {
  readonly id: string;
  readonly label: string;
  readonly glyph: string;
  readonly selected: boolean;
  readonly disabled: boolean;
  readonly twoColumnWidth: number | null;
  readonly testID: string;
  readonly onPress: () => void;
}

function CapsuleNavItem({
  label,
  glyph,
  selected,
  disabled,
  twoColumnWidth,
  testID,
  onPress,
}: CapsuleNavItemProps): React.JSX.Element {
  const pressableRef = useRef<View>(null);
  const focus = useHardwareFocus(pressableRef, disabled);

  return (
    <Pressable
      ref={pressableRef}
      testID={testID}
      accessibilityRole="button"
      accessibilityLabel={`Navigation ${label}`}
      accessibilityState={{ selected, disabled }}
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
        styles.item,
        twoColumnWidth !== null ? { flex: 0, width: twoColumnWidth } : styles.itemFlex,
        selected ? styles.itemSelected : styles.itemUnselected,
        pressed && !disabled && !selected ? styles.itemPressed : null,
        focus.isFocused ? styles.itemFocused : styles.itemIdleBorder,
      ]}
    >
      <ScalableText
        accessible={false}
        style={[
          styles.glyph,
          { color: selected ? colors.navSelected : colors.navText },
        ]}
      >
        {glyph}
      </ScalableText>
      <ScalableText
        style={[
          styles.label,
          selected ? styles.labelSelected : styles.labelUnselected,
        ]}
      >
        {label}
      </ScalableText>
    </Pressable>
  );
}

export interface GlobalNavigationBarProps {
  readonly active: GlobalNavDestination;
  readonly onSelect: (destination: GlobalNavDestination) => void;
  readonly disabled?: boolean;
  readonly testID?: string;
}

/**
 * Single active Global navigation bar (Trips / Saved / Profile) styled as the dark charcoal
 * Monochrome Journeys capsule, automatically reflowing into a 2-column grid at large text scales.
 */
export function GlobalNavigationBar({
  active,
  onSelect,
  disabled = false,
  testID = "global-navigation-bar",
}: GlobalNavigationBarProps): React.JSX.Element {
  const metrics = useAdaptiveFontLayout();
  const isTwoColumn = metrics.isLargeFont;
  const twoColumnWidth = isTwoColumn
    ? Math.max(120, Math.floor((metrics.windowWidthDp - metrics.containerPaddingHorizontal * 2 - 20) / 2))
    : null;

  return (
    <View
      testID={testID}
      accessibilityRole="tablist"
      accessibilityLabel="Global navigation"
      style={[styles.bar, isTwoColumn ? styles.barWrap : styles.barSingleRow]}
    >
      {GLOBAL_ITEMS.map((item) => (
        <CapsuleNavItem
          key={item.id}
          id={item.id}
          label={item.label}
          glyph={item.glyph}
          selected={active === item.id}
          disabled={disabled}
          twoColumnWidth={twoColumnWidth}
          testID={`global-nav-${item.id}`}
          onPress={() => onSelect(item.id)}
        />
      ))}
    </View>
  );
}

export interface TripNavigationBarProps {
  readonly active: TripNavDestination;
  readonly onSelect: (destination: TripNavDestination) => void;
  readonly disabled?: boolean;
  readonly testID?: string;
}

/**
 * Single active Trip navigation bar (Overview / Plan / Places / Money / More) styled as the dark
 * charcoal Monochrome Journeys capsule, automatically reflowing into a 2-column grid at large text
 * scales so zero tabs clip or overflow at 145%–200% font scale.
 */
export function TripNavigationBar({
  active,
  onSelect,
  disabled = false,
  testID = "trip-navigation-bar",
}: TripNavigationBarProps): React.JSX.Element {
  const metrics = useAdaptiveFontLayout();
  const isTwoColumn = metrics.isLargeFont;
  const twoColumnWidth = isTwoColumn
    ? Math.max(120, Math.floor((metrics.windowWidthDp - metrics.containerPaddingHorizontal * 2 - 20) / 2))
    : null;

  return (
    <View
      testID={testID}
      accessibilityRole="tablist"
      accessibilityLabel="Trip navigation"
      style={[styles.bar, isTwoColumn ? styles.barWrap : styles.barSingleRow]}
    >
      {TRIP_ITEMS.map((item) => (
        <CapsuleNavItem
          key={item.id}
          id={item.id}
          label={item.label}
          glyph={item.glyph}
          selected={active === item.id}
          disabled={disabled}
          twoColumnWidth={twoColumnWidth}
          testID={`trip-nav-${item.id}`}
          onPress={() => onSelect(item.id)}
        />
      ))}
    </View>
  );
}

const styles = StyleSheet.create({
  bar: {
    flexDirection: "row",
    backgroundColor: colors.navBg,
    borderRadius: radii.xl,
    padding: 7,
    gap: 4,
  },
  barSingleRow: {
    flexWrap: "nowrap",
  },
  barWrap: {
    flexWrap: "wrap",
  },
  item: {
    minHeight: geometry.navMinHeight,
    borderRadius: geometry.navItemRadius,
    paddingVertical: spacing.sm,
    paddingHorizontal: spacing.xs,
    alignItems: "center",
    justifyContent: "center",
    gap: 2,
    borderWidth: 2,
  },
  itemFlex: {
    flex: 1,
  },
  itemSelected: {
    backgroundColor: colors.navChip,
  },
  itemUnselected: {
    backgroundColor: "transparent",
  },
  itemPressed: {
    backgroundColor: colors.navChip,
  },
  itemIdleBorder: {
    borderColor: "transparent",
  },
  itemFocused: {
    borderColor: colors.focusRingOnDark,
  },
  glyph: {
    fontSize: 13,
    fontWeight: "600",
    textAlign: "center",
  },
  label: {
    fontSize: 12,
    textAlign: "center",
  },
  labelSelected: {
    color: colors.navSelected,
    fontWeight: "600",
  },
  labelUnselected: {
    color: colors.navText,
    fontWeight: "500",
  },
});
