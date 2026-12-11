/** Host renderer feasibility checks of existing native primitives, not Android pixel proof. */
import React from "react";
import { StyleSheet } from "react-native";
import { cleanup, fireEvent, render } from "@testing-library/react-native";

let mockDimensions = { width: 360, height: 800, scale: 3, fontScale: 1 };
jest.mock("react-native/Libraries/Utilities/useWindowDimensions", () => ({
  __esModule: true,
  default: () => mockDimensions,
}));

import { ActionButton, ScalableText } from "@/shared/ui/ScalablePrimitives";
import {
  ANDROID_EXPLICIT_FONT_FAMILY,
  MAX_FONT_SIZE_MULTIPLIER,
} from "@/shared/ui/fontLayoutCore";

afterEach(cleanup);

describe.each([
  [360, 1], [407, 1], [360, 1.45], [407, 1.45], [360, 2], [407, 2],
])("existing native primitives: width %s / scale %s", (width, fontScale) => {
  beforeEach(() => {
    mockDimensions = { width, height: 800, scale: 3, fontScale };
  });

  it("preserves system font, Unicode, font scaling and unconstrained text height", () => {
    const sample = "Tokyo · Kyoto · Cà phê · 東京 · 1,250,000 VND";
    const screen = render(<ScalableText>{sample}</ScalableText>);
    const text = screen.getByText(sample);
    const style = StyleSheet.flatten(text.props.style);
    expect(ANDROID_EXPLICIT_FONT_FAMILY).toBe("sans-serif");
    expect(style.fontFamily).toBe("sans-serif");
    expect(text.props.allowFontScaling).toBe(true);
    expect(text.props.maxFontSizeMultiplier).toBe(MAX_FONT_SIZE_MULTIPLIER);
    expect(MAX_FONT_SIZE_MULTIPLIER).toBe(2);
    expect(style.lineHeight).toBeUndefined();
    expect(style.height).toBeUndefined();
    expect(text.props.numberOfLines).toBeUndefined();
  });

  it("exposes busy/disabled independently and prevents duplicate presses", () => {
    const onPress = jest.fn();
    const screen = render(<ActionButton label="Save changes" onPress={onPress} />);
    fireEvent.press(screen.getByRole("button"));
    expect(onPress).toHaveBeenCalledTimes(1);

    screen.rerender(<ActionButton label="Saving…" loading onPress={onPress} />);
    expect(screen.getByRole("button").props.accessibilityState).toEqual({
      disabled: true, busy: true,
    });
    fireEvent.press(screen.getByRole("button"));
    expect(onPress).toHaveBeenCalledTimes(1);

    screen.rerender(<ActionButton label="Save changes" disabled onPress={onPress} />);
    expect(screen.getByRole("button").props.accessibilityState).toEqual({
      disabled: true, busy: false,
    });
    fireEvent.press(screen.getByRole("button"));
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("retains a full scalable action label without fixed height or ellipsis", () => {
    const label = "Review changes before continuing with this journey";
    const screen = render(<ActionButton label={label} onPress={() => {}} />);
    const text = screen.getByText(label);
    const buttonStyle = StyleSheet.flatten(screen.getByRole("button").props.style);
    expect(buttonStyle.height).toBeUndefined();
    expect(buttonStyle.maxHeight).toBeUndefined();
    expect(buttonStyle.minHeight).toBe(44);
    expect(text.props.numberOfLines).toBeUndefined();
    expect(text.props.allowFontScaling).toBe(true);
    expect(text.props.maxFontSizeMultiplier).toBe(2);
  });
});
