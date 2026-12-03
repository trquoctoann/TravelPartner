import React from "react";
import { render, waitFor } from "@testing-library/react-native";
import { Platform, ScrollView, StyleSheet, Text, View, type TextStyle, type ViewStyle } from "react-native";

import {
  ANDROID_EXPLICIT_FONT_FAMILY,
  CLOSURE_MAX_FONT_SCALE,
  ZERO_WIDTH_SPACE,
} from "./closureFontLayout";

let mockedDimensions = { width: 407, height: 904, scale: 3, fontScale: 2.0 };

jest.mock("react-native/Libraries/Utilities/useWindowDimensions", () => ({
  __esModule: true,
  default: () => mockedDimensions,
}));

jest.mock("react-native-safe-area-context", () => {
  const ReactActual = require("react") as typeof import("react");
  const { View: RNView } = require("react-native") as typeof import("react-native");
  return {
    SafeAreaProvider: ({ children }: { children: React.ReactNode }) =>
      ReactActual.createElement(RNView, null, children),
    useSafeAreaInsets: () => ({ top: 41, bottom: 16, left: 0, right: 0 }),
  };
});

jest.mock("expo-file-system", () => ({
  documentDirectory: "file:///mock-doc/",
  EncodingType: { UTF8: "utf8", Base64: "base64" },
  getInfoAsync: jest.fn(async () => ({ exists: false, isDirectory: false })),
  makeDirectoryAsync: jest.fn(async () => undefined),
  readAsStringAsync: jest.fn(async () => "{}"),
  writeAsStringAsync: jest.fn(async () => undefined),
  moveAsync: jest.fn(async () => undefined),
  deleteAsync: jest.fn(async () => undefined),
  readDirectoryAsync: jest.fn(async () => []),
}));

jest.mock("expo-secure-store", () => ({
  WHEN_UNLOCKED_THIS_DEVICE_ONLY: 6,
  isAvailableAsync: jest.fn(async () => true),
  getItemAsync: jest.fn(async () => null),
  setItemAsync: jest.fn(async () => undefined),
  deleteItemAsync: jest.fn(async () => undefined),
}));

jest.mock("expo-sqlite", () => ({
  openDatabaseAsync: jest.fn(),
}));

jest.mock("./nativeAndroidCrypto", () => ({
  AndroidNativeAeadCipher: class MockCipher {
    randomBytes(length: number): Uint8Array {
      return new Uint8Array(length).fill(1);
    }
    sha256Hex(): string {
      return "0".repeat(64);
    }
    encryptAes256Gcm(): Uint8Array {
      return new Uint8Array(32);
    }
    decryptAes256Gcm(): Uint8Array {
      return new Uint8Array(0);
    }
  },
  inspectAndroidHardwareKeystore: jest.fn(async () => ({
    apiLevel: 36,
    deviceBootCount: 94,
    hasHardwareKeystoreFeature: true,
    hasStrongBoxFeature: false,
    probeKeyAlias: "tp.closure.v1.hw_probe_key",
    probeKeyExistedBeforeCall: true,
    probeSecurityLevel: "TRUSTED_ENVIRONMENT",
    probeInsideSecureHardware: true,
    secureStoreKeyAliasCount: 1,
    secureStoreKeySecurityLevel: "TRUSTED_ENVIRONMENT",
    secureStoreKeyInsideSecureHardware: true,
    flagSecureEnabledOnWindow: true,
  })),
}));

import { ClosureHarnessApp } from "./ClosureHarnessApp";

describe("ClosureHarnessApp 200% font-scale layout invariants (Android 16 / HyperOS)", () => {
  const originalPlatformOs = Platform.OS;

  beforeEach(() => {
    Object.defineProperty(Platform, "OS", { configurable: true, value: "android" });
    mockedDimensions = { width: 407, height: 904, scale: 3, fontScale: 2.0 };
  });

  afterAll(() => {
    Object.defineProperty(Platform, "OS", { configurable: true, value: originalPlatformOs });
  });

  it("enforces Android sans-serif metrics, zero vertical flexShrink, zero fixed heights, soft-break tokens, and fontScale-keyed ScrollView at 200% scale", async () => {
    const view = render(<ClosureHarnessApp />);

    await waitFor(() => {
      const texts = view.UNSAFE_getAllByType(Text);
      const joined = texts.map((n) => String(n.props.children)).join(" ");
      expect(joined).toContain(`TRUSTED_${ZERO_WIDTH_SPACE}ENVIRONMENT`);
      expect(joined).toContain("200% (407dp)");
    });

    const scrollView = view.UNSAFE_getByType(ScrollView);
    expect(scrollView.props.overScrollMode).toBe("always");
    const contentContainer = StyleSheet.flatten(scrollView.props.contentContainerStyle) as ViewStyle;
    expect(contentContainer.flexGrow).toBe(1);
    expect(contentContainer.paddingHorizontal).toBe(10);
    expect(Number(contentContainer.paddingBottom)).toBeGreaterThanOrEqual(48);

    const rootContainer = view.getByTestId("closure-root-container");
    const rootStyle = StyleSheet.flatten(rootContainer.props.style) as ViewStyle;
    expect(rootStyle.paddingTop).toBe(41);

    const allTexts = view.UNSAFE_getAllByType(Text);
    expect(allTexts.length).toBeGreaterThanOrEqual(20);

    for (const textNode of allTexts) {
      expect(textNode.props.allowFontScaling).toBe(true);
      expect(textNode.props.maxFontSizeMultiplier).toBe(CLOSURE_MAX_FONT_SCALE);
      expect(textNode.props.textBreakStrategy).toBe("simple");
      expect(textNode.props.android_hyphenationFrequency).toBe("none");
      expect(textNode.props.numberOfLines).toBeUndefined();

      const flat = StyleSheet.flatten(textNode.props.style) as TextStyle;
      expect(flat.fontFamily).toBe(ANDROID_EXPLICIT_FONT_FAMILY);
      expect(flat.includeFontPadding).toBe(true);
      expect(flat.lineHeight).toBeUndefined();
      expect(flat.flexShrink).not.toBe(1);
      expect(flat.height).toBeUndefined();
      expect(flat.maxHeight).toBeUndefined();
    }

    for (const containerId of [
      "closure-status-card",
      "closure-trips-card",
      "closure-button-list",
    ]) {
      const container = view.getByTestId(containerId);
      const flat = StyleSheet.flatten(container.props.style) as ViewStyle;
      expect(flat.height).toBeUndefined();
      expect(flat.maxHeight).toBeUndefined();
    }

    // Confirm nested Views inside cards never clamp vertical text growth with fixed heights.
    const allViews = view.UNSAFE_getAllByType(View);
    for (const v of allViews) {
      const flat = StyleSheet.flatten(v.props.style) as ViewStyle | undefined;
      if (flat) {
        expect(flat.height).toBeUndefined();
        expect(flat.maxHeight).toBeUndefined();
      }
    }
  });

  it("adapts horizontal padding and display diagnostics cleanly between 100% and 200% font scales", async () => {
    mockedDimensions = { width: 360, height: 800, scale: 3, fontScale: 1.0 };
    const view = render(<ClosureHarnessApp />);

    await waitFor(() => {
      const texts = view.UNSAFE_getAllByType(Text);
      const joined = texts.map((n) => String(n.props.children)).join(" ");
      expect(joined).toContain("100% (360dp)");
    });

    const normalScroll = view.UNSAFE_getByType(ScrollView);
    const normalContent = StyleSheet.flatten(normalScroll.props.contentContainerStyle) as ViewStyle;
    expect(normalContent.paddingHorizontal).toBe(16);

    mockedDimensions = { width: 360, height: 800, scale: 3, fontScale: 2.0 };
    view.rerender(<ClosureHarnessApp />);

    await waitFor(() => {
      const texts = view.UNSAFE_getAllByType(Text);
      const joined = texts.map((n) => String(n.props.children)).join(" ");
      expect(joined).toContain("200% (360dp)");
    });

    const largeScroll = view.UNSAFE_getByType(ScrollView);
    const largeContent = StyleSheet.flatten(largeScroll.props.contentContainerStyle) as ViewStyle;
    expect(largeContent.paddingHorizontal).toBe(10);
  });
});
