import { useEffect, useState, type RefObject } from "react";
import { DeviceEventEmitter, findNodeHandle } from "react-native";

interface HardwareKeyEventPayload {
  readonly eventType?: string;
  readonly tag?: number;
}

/**
 * Pinned React Native 0.76 hardware keyboard focus observer (proven in DUX-02/DUX-04 Android
 * proofs). Tracks native Android hardware focus events for the referenced host view without
 * invoking actions or hijacking TalkBack/screen-reader focus.
 */
export function useHardwareFocus(
  viewRef: RefObject<unknown>,
  disabled = false
): {
  readonly isFocused: boolean;
  readonly onFocus: () => void;
  readonly onBlur: () => void;
} {
  const [isFocused, setIsFocused] = useState(false);

  useEffect(() => {
    if (disabled) {
      setIsFocused(false);
    }
  }, [disabled]);

  useEffect(() => {
    if (typeof DeviceEventEmitter?.addListener !== "function") {
      return undefined;
    }
    const subscription = DeviceEventEmitter.addListener(
      "onHWKeyEvent",
      (event: HardwareKeyEventPayload | undefined) => {
        if (!event || typeof event !== "object") {
          return;
        }
        const current = viewRef.current;
        if (!current) {
          return;
        }
        let targetTag: number | null = null;
        try {
          targetTag = findNodeHandle(current as Parameters<typeof findNodeHandle>[0]);
        } catch {
          targetTag = null;
        }
        if (targetTag === null) {
          return;
        }
        if (event.eventType === "focus") {
          setIsFocused(event.tag === targetTag && !disabled);
        } else if (event.eventType === "blur" && event.tag === targetTag) {
          setIsFocused(false);
        }
      }
    );
    return () => {
      subscription.remove();
    };
  }, [disabled, viewRef]);

  return {
    isFocused: disabled ? false : isFocused,
    onFocus: () => {
      if (!disabled) {
        setIsFocused(true);
      }
    },
    onBlur: () => {
      setIsFocused(false);
    },
  };
}
