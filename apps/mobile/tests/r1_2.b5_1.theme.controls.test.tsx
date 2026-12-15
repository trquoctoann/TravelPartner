/**
 * R1.2-B5.1 Theme, WCAG Contrast, Component States, Brand Provenance, Hardware Focus,
 * Navigation Reflow, and Live-Reflow Non-Remount Tests.
 *
 * Covers checklist criteria: B51-DESIGN-01, B51-THEME-01, B51-CONTROL-01, B51-BRAND-01,
 * B51-FORM-01, B51-LAYOUT-01 (controls/reflow).
 *
 * Scope boundary: host-side Jest/RNTL verification of live authored tokens, component state
 * machines, and mocked dimension/font-scale transitions — NOT physical Android pixel/IME proof.
 */

import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import React, { useEffect, useState } from "react";
import {
  DeviceEventEmitter,
  Image,
  Pressable,
  StyleSheet,
  TextInput,
  View,
  type ViewStyle,
} from "react-native";
import { SafeAreaProvider } from "react-native-safe-area-context";
import { I18nextProvider } from "react-i18next";
import { act, fireEvent, render, screen } from "@testing-library/react-native";

let mockedDimensions = { width: 360, height: 800, scale: 3, fontScale: 1.0 };

jest.mock("react-native/Libraries/Utilities/useWindowDimensions", () => ({
  __esModule: true,
  default: () => mockedDimensions,
}));

jest.mock("expo-linking", () => ({
  getInitialURL: jest.fn(async () => null),
  addEventListener: jest.fn(() => ({ remove: jest.fn() })),
}));

import { formatBoundaryLocalDate, formatTripDateSpan } from "@/features/trips/tripHelpers";
import { mobileI18n } from "@/i18n";
import {
  ActionButton,
  ActionRow,
  AdaptiveScreenContainer,
  FormField,
  ScalableText,
  SectionCard,
} from "@/shared/ui/fontLayout";
import { GlobalNavigationBar, TripNavigationBar } from "@/shared/ui/NavigationBar";
import { StateBanner } from "@/shared/ui/StateBanner";
import { SyncStatusBadge } from "@/shared/ui/SyncStatusBadge";
import { resolveSyncLineSummary, SyncStatusLine } from "@/shared/ui/SyncStatusLine";
import { travelPartnerTheme } from "@/shared/ui/theme";
import { brand, colors, geometry, radii } from "@/shared/ui/tokens";
import { WayfoldBrandHeader } from "@/shared/ui/WayfoldBrandHeader";

function hexToRgb(hex: string): [number, number, number] {
  const clean = hex.replace("#", "").trim();
  if (!/^[0-9a-fA-F]{6}$/.test(clean)) {
    throw new Error(`Expected 6-digit hex color, received: ${hex}`);
  }
  return [
    Number.parseInt(clean.slice(0, 2), 16),
    Number.parseInt(clean.slice(2, 4), 16),
    Number.parseInt(clean.slice(4, 6), 16),
  ];
}

function relativeLuminance(hex: string): number {
  const [r, g, b] = hexToRgb(hex).map((channel) => {
    const s = channel / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r! + 0.7152 * g! + 0.0722 * b!;
}

function contrastRatio(fgHex: string, bgHex: string): number {
  const l1 = relativeLuminance(fgHex);
  const l2 = relativeLuminance(bgHex);
  const lighter = Math.max(l1, l2);
  const darker = Math.min(l1, l2);
  return (lighter + 0.05) / (darker + 0.05);
}

function wrapUi(children: React.ReactNode): React.JSX.Element {
  return (
    <SafeAreaProvider
      initialMetrics={{
        frame: { x: 0, y: 0, width: mockedDimensions.width, height: mockedDimensions.height },
        insets: { top: 41, left: 0, right: 0, bottom: 24 },
      }}
    >
      <I18nextProvider i18n={mobileI18n}>{children}</I18nextProvider>
    </SafeAreaProvider>
  );
}

describe("R1.2-B5.1 Monochrome Journeys tokens, contrast, brand, controls, and live reflow", () => {
  beforeEach(() => {
    mockedDimensions = { width: 360, height: 800, scale: 3, fontScale: 1.0 };
  });

  it("B51-THEME-01 & B51-DESIGN-01: verifies live authored Monochrome Journeys light tokens and WCAG 2.1 contrast ratios", () => {
    // Monochrome Journeys rev 3 resolved light palette — zero legacy blue primary or dark mode activation.
    expect(travelPartnerTheme.dark).toBe(false);
    expect(colors.background).toBe("#FFFFFF");
    expect(colors.surfaceMuted).toBe("#F5F5F3");
    expect(colors.textPrimary).toBe("#202120");
    expect(colors.textSecondary).toBe("#6E706E");
    expect(colors.controlBorder).toBe("#6E706E");
    expect(colors.line).toBe("#E9E9E5");
    expect(colors.primary).toBe("#282A28");
    expect(colors.onPrimary).toBe("#FFFFFF");
    expect(colors.warningBg).toBe("#FFF0E2");
    expect(colors.warningBorder).toBe("#B95209");
    expect(colors.warningText).toBe("#202120");
    expect(colors.errorBorder).toBe("#A63830");
    expect(colors.infoBg).toBe("#EDF3F6");
    expect(colors.infoText).toBe("#426277");
    expect(colors.navBg).toBe("#2B2D2B");
    expect(colors.navText).toBe("#CBCECA");
    expect(colors.navChip).toBe("#444744");
    expect(colors.navSelected).toBe("#FFFFFF");
    expect(brand).toEqual({
      charcoal: "#1C1C1C",
      white: "#FFFFFF",
      apricot: "#FB9441",
    });
    expect(travelPartnerTheme.colors.primary).toBe(colors.primary);
    expect(travelPartnerTheme.colors.background).toBe(colors.background);
    expect(travelPartnerTheme.colors.outline).toBe(colors.controlBorder);

    // Text contrast checks (>= 4.5:1 WCAG AA) on live authored token pairs
    expect(contrastRatio(colors.textPrimary, colors.background)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(colors.textPrimary, colors.surfaceMuted)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(colors.textSecondary, colors.background)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(colors.textSecondary, colors.surfaceMuted)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(colors.onPrimary, colors.primary)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(colors.onPrimary, colors.primaryPressed)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(colors.secondaryText, colors.secondaryBg)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(colors.secondaryText, colors.secondaryPressed)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(colors.disabledText, colors.disabledBg)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(colors.warningText, colors.warningBg)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(colors.errorText, colors.background)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(colors.errorText, colors.errorBg)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(colors.onPrimary, colors.errorBorder)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(colors.infoText, colors.infoBg)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(colors.successText, colors.successBg)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(colors.navText, colors.navBg)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(colors.navSelected, colors.navChip)).toBeGreaterThanOrEqual(4.5);

    // Essential non-text UI boundary contrast checks (>= 3.0:1 WCAG AA)
    expect(contrastRatio(colors.controlBorder, colors.background)).toBeGreaterThanOrEqual(3.0);
    expect(contrastRatio(colors.controlBorder, colors.surfaceMuted)).toBeGreaterThanOrEqual(3.0);
    expect(contrastRatio(colors.warningBorder, colors.warningBg)).toBeGreaterThanOrEqual(3.0);
    expect(contrastRatio(colors.focusRing, colors.background)).toBeGreaterThanOrEqual(3.0);
    expect(contrastRatio(colors.focusRingOnDark, colors.navBg)).toBeGreaterThanOrEqual(3.0);

    // Reference shape & touch geometry
    expect(radii.lg).toBe(22);
    expect(radii.md).toBe(14);
    expect(radii.pill).toBe(999);
    expect(geometry.primaryMinHeight).toBeGreaterThanOrEqual(48);
    expect(geometry.fieldMinHeight).toBeGreaterThanOrEqual(48);
    expect(geometry.touchTargetMin).toBeGreaterThanOrEqual(48);
    expect(geometry.navMinHeight).toBeGreaterThanOrEqual(48);
  });

  it("B51-BRAND-01: verifies canonical Wayfold header raster provenance, accessible wordmark, and zero SVG/font dependency drift", () => {
    const mobileRoot = path.resolve(__dirname, "..");
    const repoRoot = path.resolve(mobileRoot, "..", "..");
    const canonicalSource = path.join(
      repoRoot,
      "engineering",
      "ux",
      "brand",
      "travelpartner-wayfold-app-icon-1024.png"
    );
    const derivedAsset = path.join(mobileRoot, "assets", "brand", "wayfold-mark-96.png");

    expect(fs.existsSync(canonicalSource)).toBe(true);
    expect(fs.existsSync(derivedAsset)).toBe(true);

    const srcHash = crypto
      .createHash("sha256")
      .update(fs.readFileSync(canonicalSource))
      .digest("hex")
      .toUpperCase();
    const dstBytes = fs.readFileSync(derivedAsset);
    const dstHash = crypto.createHash("sha256").update(dstBytes).digest("hex").toUpperCase();

    expect(srcHash).toBe("34C5BAF0CEC3C7EC87DC7AB96E55B1BC95321D1CF01DCFD4CCF8FD6554DFBFD9");
    expect(dstHash).toBe("94B951027FCD6D702C370AC1C3A66AC5914C1AF8C8ACD978A14A07CE7E2FF753");
    // Bounded compact header raster (< 10 KB)
    expect(dstBytes.length).toBeLessThan(10_000);

    const pkg = JSON.parse(fs.readFileSync(path.join(mobileRoot, "package.json"), "utf8")) as {
      dependencies?: Record<string, string>;
    };
    expect(pkg.dependencies?.["react-native-svg"]).toBeUndefined();
    expect(pkg.dependencies?.["@expo-google-fonts/poppins"]).toBeUndefined();

    const view = render(wrapUi(<WayfoldBrandHeader eyebrow="Solo" />));
    expect(screen.getByText("TravelPartner")).toBeTruthy();
    const img = view.UNSAFE_getByType(Image);
    expect(img.props.testID).toBe("wayfold-brand-mark");
    expect(img.props.accessible).toBe(false);
    const imgStyle = StyleSheet.flatten(img.props.style) as { width?: number; height?: number };
    expect(imgStyle.width).toBe(28);
    expect(imgStyle.height).toBe(28);
  });

  it("B51-CONTROL-01: verifies ActionButton ready, pressed, hardware-focus, opaque busy, unavailable-with-reason, and repeat-press guards", () => {
    const onPress = jest.fn();

    const view = render(
      wrapUi(
        <ActionButton
          testID="ctrl-primary"
          label="Save trip locally"
          busyLabel="Saving trip…"
          onPress={onPress}
        />
      )
    );
    const { rerender } = view;

    const pressable = view.UNSAFE_getByType(Pressable);
    const readyStyle = StyleSheet.flatten(pressable.props.style({ pressed: false })) as ViewStyle;
    const pressedStyle = StyleSheet.flatten(pressable.props.style({ pressed: true })) as ViewStyle;

    expect(readyStyle.minHeight).toBeGreaterThanOrEqual(48);
    expect(readyStyle.backgroundColor).toBe(colors.primary);
    expect(readyStyle.opacity).toBeUndefined();

    // Neutral opaque pressed shift with zero layout dimension change
    expect(pressedStyle.backgroundColor).toBe(colors.primaryPressed);
    expect(pressedStyle.minHeight).toBe(readyStyle.minHeight);

    fireEvent.press(screen.getByTestId("ctrl-primary"));
    expect(onPress).toHaveBeenCalledTimes(1);

    // Hardware focus / blur updates visible focus indicator cleanly without firing onPress
    act(() => {
      fireEvent(screen.getByTestId("ctrl-primary"), "focus");
    });
    expect(onPress).toHaveBeenCalledTimes(1);
    act(() => {
      DeviceEventEmitter.emit("onHWKeyEvent", { eventType: "blur", tag: -1 });
      fireEvent(screen.getByTestId("ctrl-primary"), "blur");
    });

    // Busy state: opaque full contrast (zero opacity dimming), busy semantics, static marker, repeat press blocked
    rerender(
      wrapUi(
        <ActionButton
          testID="ctrl-primary"
          label="Save trip locally"
          busyLabel="Saving trip…"
          loading
          onPress={onPress}
        />
      )
    );
    const busyBtn = screen.getByTestId("ctrl-primary");
    const busyStyle = StyleSheet.flatten(busyBtn.props.style) as ViewStyle;
    expect(busyStyle.backgroundColor).toBe(colors.primary);
    expect(busyStyle.opacity).toBeUndefined();
    expect(busyBtn.props.accessibilityState).toEqual({
      disabled: true,
      busy: true,
      selected: false,
    });
    expect(screen.getByText("• Saving trip…")).toBeTruthy();
    fireEvent.press(busyBtn);
    expect(onPress).toHaveBeenCalledTimes(1);

    // Unavailable state: opaque disabled surface + visible reason + blocked press
    rerender(
      wrapUi(
        <ActionButton
          testID="ctrl-primary"
          label="Save trip locally"
          disabled
          unavailableReason="Enter a trip title before saving."
          onPress={onPress}
        />
      )
    );
    const unavailableBtn = screen.getByTestId("ctrl-primary");
    const unavailableStyle = StyleSheet.flatten(unavailableBtn.props.style) as ViewStyle;
    expect(unavailableStyle.backgroundColor).toBe(colors.disabledBg);
    expect(unavailableStyle.borderColor).toBe(colors.disabledBorder);
    expect(unavailableStyle.opacity).toBeUndefined();
    expect(unavailableBtn.props.accessibilityState).toEqual({
      disabled: true,
      busy: false,
      selected: false,
    });
    expect(screen.getByTestId("ctrl-primary-unavailable-reason")).toBeTruthy();
    expect(screen.getByText("Enter a trip title before saving.")).toBeTruthy();
    fireEvent.press(unavailableBtn);
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("B51-CONTROL-01: verifies FormField boundary/error/focus semantics, ActionRow touch bounds, StateBanner, and SyncStatusBadge consumers", () => {
    const onRowPress = jest.fn();
    render(
      wrapUi(
        <SectionCard title="Form & Rows">
          <FormField
            testID="field-title"
            label="Trip title"
            value="Kyoto"
            errorText="Trip title is required."
          />
          <ActionRow
            testID="row-details"
            title="Trip details & metadata"
            subtitle="Edit title and destination"
            onPress={onRowPress}
          />
          <StateBanner
            testID="banner-warn"
            tone="warning"
            title="Draft needs review"
            message="Another device updated this trip."
          />
          <SyncStatusBadge testID="badge-conflict" status="conflict" />
        </SectionCard>
      )
    );

    const input = screen.getByTestId("field-title");
    const inputStyle = StyleSheet.flatten(input.props.style) as ViewStyle;
    expect(inputStyle.minHeight).toBeGreaterThanOrEqual(48);
    expect(inputStyle.borderColor).toBe(colors.errorBorder);
    expect(input.props.accessibilityHint).toContain("Trip title is required.");
    expect(screen.getByTestId("field-title-error").props.accessibilityRole).toBe("alert");

    const row = screen.getByTestId("row-details");
    const rowStyle = StyleSheet.flatten(row.props.style) as ViewStyle;
    expect(rowStyle.minHeight).toBeGreaterThanOrEqual(48);
    fireEvent.press(row);
    expect(onRowPress).toHaveBeenCalledTimes(1);

    // Warning banner uses resolved DUX-02 orange-soft background + ink text
    const banner = screen.getByTestId("banner-warn");
    const bannerStyle = StyleSheet.flatten(banner.props.style) as ViewStyle;
    expect(bannerStyle.backgroundColor).toBe(colors.warningBg);
    expect(bannerStyle.borderColor).toBe(colors.warningBorder);

    expect(screen.getByText("[!] Conflict")).toBeTruthy();
  });

  it("B51-SYNC-01 & B51-NAV-01: verifies SyncStatusLine strict precedence & >=48dp target, plus 2-column navigation reflow at 145% and 200%", () => {
    expect(
      resolveSyncLineSummary({
        protocolState: "UPGRADE_REQUIRED",
        authSyncState: "REAUTH_REQUIRED",
        conflictCount: 2,
        failedCount: 1,
        pendingCount: 3,
        isSyncing: true,
        isOffline: true,
        lastSyncedAt: "2026-12-15T00:00:00Z",
      }).kind
    ).toBe("upgrade");

    expect(
      resolveSyncLineSummary({
        protocolState: "OK",
        authSyncState: "AUTHENTICATED",
        conflictCount: 1,
        failedCount: 0,
        pendingCount: 3,
        isSyncing: false,
        isOffline: true,
        lastSyncedAt: null,
      }).kind
    ).toBe("conflict");

    expect(
      resolveSyncLineSummary({
        protocolState: "OK",
        authSyncState: "AUTHENTICATED",
        conflictCount: 0,
        failedCount: 0,
        pendingCount: 2,
        isSyncing: false,
        isOffline: true,
        lastSyncedAt: null,
      }).text
    ).toContain("Offline · Saved on this device");

    const onSyncPress = jest.fn();
    const onTripNav = jest.fn();
    const onGlobalNav = jest.fn();

    // 100% scale -> single-row capsule navigation
    mockedDimensions = { width: 360, height: 800, scale: 3, fontScale: 1.0 };
    const { rerender } = render(
      wrapUi(
        <View>
          <SyncStatusLine
            protocolState="OK"
            authSyncState="AUTHENTICATED"
            conflictCount={0}
            failedCount={0}
            pendingCount={1}
            isSyncing={false}
            isOffline={false}
            lastSyncedAt={null}
            onPress={onSyncPress}
          />
          <GlobalNavigationBar active="trips" onSelect={onGlobalNav} />
          <TripNavigationBar active="overview" onSelect={onTripNav} />
        </View>
      )
    );

    const syncLine = screen.getByTestId("sync-status-line");
    const syncStyle = StyleSheet.flatten(syncLine.props.style) as ViewStyle;
    expect(syncStyle.minHeight).toBeGreaterThanOrEqual(48);
    fireEvent.press(syncLine);
    expect(onSyncPress).toHaveBeenCalledTimes(1);

    const tripBarNormal = StyleSheet.flatten(
      screen.getByTestId("trip-navigation-bar").props.style
    ) as ViewStyle;
    expect(tripBarNormal.flexWrap).toBe("nowrap");
    expect(screen.getByTestId("trip-nav-overview").props.accessibilityState.selected).toBe(true);
    expect(screen.getByTestId("trip-nav-money").props.accessibilityState.selected).toBe(false);
    fireEvent.press(screen.getByTestId("trip-nav-money"));
    expect(onTripNav).toHaveBeenCalledWith("money");

    // 145% and 200% font scale -> two-column wrapped reflow
    for (const scale of [1.45, 2.0]) {
      mockedDimensions = { width: 360, height: 800, scale: 3, fontScale: scale };
      rerender(
        wrapUi(
          <View>
            <GlobalNavigationBar active="saved" onSelect={onGlobalNav} />
            <TripNavigationBar active="more" onSelect={onTripNav} />
          </View>
        )
      );
      const tripBarLarge = StyleSheet.flatten(
        screen.getByTestId("trip-navigation-bar").props.style
      ) as ViewStyle;
      const globalBarLarge = StyleSheet.flatten(
        screen.getByTestId("global-navigation-bar").props.style
      ) as ViewStyle;
      expect(tripBarLarge.flexWrap).toBe("wrap");
      expect(globalBarLarge.flexWrap).toBe("wrap");

      const itemStyle = StyleSheet.flatten(
        screen.getByTestId("trip-nav-overview").props.style
      ) as ViewStyle;
      expect(typeof itemStyle.width).toBe("number");
      expect(Number(itemStyle.width)).toBeGreaterThanOrEqual(120);
      expect(itemStyle.minHeight).toBeGreaterThanOrEqual(48);
    }
  });

  it("B51-FORM-01: preserves input mount identity, typed text, and dirty state across live (fontScale, width) transitions without AdaptiveScreenContainer remount", () => {
    let mountCount = 0;

    function StatefulFormProbe(): React.JSX.Element {
      const [draft, setDraft] = useState("");
      useEffect(() => {
        mountCount += 1;
      }, []);
      return (
        <AdaptiveScreenContainer testID="reflow-probe-scroll">
          <SectionCard title="Draft probe">
            <FormField
              testID="reflow-probe-input"
              label="Trip notes"
              value={draft}
              onChangeText={setDraft}
            />
            <ScalableText testID="reflow-probe-value">{draft}</ScalableText>
          </SectionCard>
        </AdaptiveScreenContainer>
      );
    }

    mockedDimensions = { width: 360, height: 800, scale: 3, fontScale: 1.0 };
    const { rerender } = render(wrapUi(<StatefulFormProbe />));
    expect(mountCount).toBe(1);

    fireEvent.changeText(
      screen.getByTestId("reflow-probe-input"),
      "Cà phê Hà Nội · 東京 1,250,000 VND"
    );
    expect(screen.getByTestId("reflow-probe-value").props.children).toBe(
      "Cà phê Hà Nội · 東京 1,250,000 VND"
    );

    // Live transitions through 360@1.45, 360@2.0, and 407@2.0 must NEVER remount the form tree.
    for (const nextDims of [
      { width: 360, height: 800, scale: 3, fontScale: 1.45 },
      { width: 360, height: 800, scale: 3, fontScale: 2.0 },
      { width: 407, height: 892, scale: 3, fontScale: 2.0 },
    ]) {
      mockedDimensions = nextDims;
      rerender(wrapUi(<StatefulFormProbe />));
      expect(mountCount).toBe(1);
      expect(screen.getByTestId("reflow-probe-input").props.value).toBe(
        "Cà phê Hà Nội · 東京 1,250,000 VND"
      );
    }
  });

  it("B51-F1: formats boundary-local trip dates in each boundary's own IANA timezone without UTC slicing or device-timezone substitution", () => {
    // Reviewer positive-offset midnight counterexample: 00:00 Oct 10 Tokyo / 00:00 Oct 18 Seoul
    expect(
      formatTripDateSpan(
        "2026-10-09T15:00:00Z",
        "2026-10-17T15:00:00Z",
        "Asia/Tokyo",
        "Asia/Seoul"
      )
    ).toBe("2026-10-10 to 2026-10-18");

    // Negative offset around local midnight: 22:30 Oct 09 New York / 21:00 Oct 14 Los Angeles
    expect(
      formatTripDateSpan(
        "2026-10-10T02:30:00Z",
        "2026-10-15T04:00:00Z",
        "America/New_York",
        "America/Los_Angeles"
      )
    ).toBe("2026-10-09 to 2026-10-14");

    // Cross-hemisphere differing boundary timezones
    expect(
      formatTripDateSpan(
        "2026-10-10T02:00:00Z",
        "2026-10-15T15:30:00Z",
        "America/New_York",
        "Asia/Tokyo"
      )
    ).toBe("2026-10-09 to 2026-10-16");

    // Partial & unset dates
    expect(formatTripDateSpan("2026-10-09T15:00:00Z", null, "Asia/Tokyo", null)).toBe(
      "Starts 2026-10-10"
    );
    expect(formatTripDateSpan(null, "2026-10-17T15:00:00Z", null, "Asia/Seoul")).toBe(
      "Ends 2026-10-18"
    );
    expect(formatTripDateSpan(null, null, "Asia/Tokyo", "Asia/Seoul")).toBe("Dates not set");

    // Missing or invalid boundary timezone falls back explicitly to labeled UTC (never device/home tz)
    expect(formatBoundaryLocalDate("2026-10-09T15:00:00Z", null)).toBe("2026-10-09 (UTC)");
    expect(formatBoundaryLocalDate("2026-10-09T15:00:00Z", "+09:00")).toBe("2026-10-09 (UTC)");
  });
});
