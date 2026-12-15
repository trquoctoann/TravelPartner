/**
 * Runtime monotonic & boot-epoch clock bridge (`R1.2-B4` Stage E).
 *
 * Strictly Hermes-safe (zero `node:*`, zero `Buffer`).
 * - On Android devices with `TravelPartnerClock` native module and `BOOT_COUNT >= 0`, returns
 *   paired `(clockEpochId: "android-boot:<bootCount>", monotonicMs: elapsedRealtime(), wallClockMs)`
 *   with `source: "ANDROID_BOOT_ELAPSED_REALTIME"` and `hasNativeBootEpoch: true`.
 * - Whenever native `TravelPartnerClock` or `BOOT_COUNT` is unavailable (host Jest, web, iOS, or
 *   restricted Android ROM), honestly reports `source: "PROCESS_FALLBACK"` and
 *   `hasNativeBootEpoch: false` with a fresh process-scoped UUID (`"process:<uuid>"`) paired with
 *   `performance.now()` (never fabricating a cross-process boot epoch!).
 */

import { NativeModules, Platform } from "react-native";

import { formatUuidV4 } from "../security/primitives";

export type ClockSampleSource = "ANDROID_BOOT_ELAPSED_REALTIME" | "PROCESS_FALLBACK";

export interface RuntimeClockSample {
  readonly wallClockMs: number;
  readonly monotonicMs: number;
  readonly clockEpochId: string;
  readonly source: ClockSampleSource;
  readonly bootCount: number | null;
  readonly hasNativeBootEpoch: boolean;
}

export interface RuntimeClockPort {
  readSample(): Promise<RuntimeClockSample>;
}

interface RawNativeBootClockSample {
  readonly bootCount?: number | null;
  readonly clockEpochId?: string | null;
  readonly monotonicMs?: number;
  readonly wallClockMs?: number;
  readonly source?: string;
}

interface NativeTravelPartnerClockModule {
  readBootClockSample(): Promise<RawNativeBootClockSample>;
}

function generateProcessEpochId(): string {
  const bytes = new Uint8Array(16);
  const cryptoObj = (globalThis as { crypto?: { getRandomValues?: (arr: Uint8Array) => Uint8Array } })
    .crypto;
  if (cryptoObj && typeof cryptoObj.getRandomValues === "function") {
    cryptoObj.getRandomValues(bytes);
  } else {
    const now = Date.now();
    for (let i = 0; i < bytes.length; i += 1) {
      bytes[i] = ((now >>> ((i % 4) * 8)) ^ Math.floor(Math.random() * 256)) & 0xff;
    }
  }
  return `process:${formatUuidV4(bytes)}`;
}

function readProcessMonotonicMs(fallbackOriginMs: number): number {
  const perf = (globalThis as { performance?: { now?: () => number } }).performance;
  if (perf && typeof perf.now === "function") {
    const val = perf.now();
    if (typeof val === "number" && Number.isFinite(val) && val >= 0) {
      return val;
    }
  }
  return Math.max(0, Date.now() - fallbackOriginMs);
}

function isValidNativeBootSample(
  raw: RawNativeBootClockSample | null | undefined
): raw is Required<Pick<RawNativeBootClockSample, "bootCount" | "clockEpochId" | "monotonicMs" | "wallClockMs">> & {
  readonly bootCount: number;
  readonly clockEpochId: string;
} {
  if (!raw || typeof raw !== "object") {
    return false;
  }
  if (
    typeof raw.bootCount !== "number" ||
    !Number.isInteger(raw.bootCount) ||
    raw.bootCount < 0
  ) {
    return false;
  }
  if (typeof raw.clockEpochId !== "string" || !raw.clockEpochId.startsWith("android-boot:")) {
    return false;
  }
  if (typeof raw.monotonicMs !== "number" || !Number.isFinite(raw.monotonicMs) || raw.monotonicMs < 0) {
    return false;
  }
  if (typeof raw.wallClockMs !== "number" || !Number.isFinite(raw.wallClockMs)) {
    return false;
  }
  return true;
}

export function createNativeRuntimeClockPort(options?: {
  readonly processEpochId?: string;
  readonly nativeModuleOverride?: NativeTravelPartnerClockModule | null;
  readonly platformOsOverride?: string;
}): RuntimeClockPort {
  const processEpochId = options?.processEpochId ?? generateProcessEpochId();
  const fallbackOriginMs = Date.now();

  return {
    async readSample(): Promise<RuntimeClockSample> {
      const os = options?.platformOsOverride ?? Platform.OS;
      const nativeMod: NativeTravelPartnerClockModule | undefined | null =
        options?.nativeModuleOverride !== undefined
          ? options.nativeModuleOverride
          : (NativeModules?.TravelPartnerClock as NativeTravelPartnerClockModule | undefined);

      if (os === "android" && nativeMod && typeof nativeMod.readBootClockSample === "function") {
        try {
          const raw = await nativeMod.readBootClockSample();
          if (isValidNativeBootSample(raw)) {
            return {
              wallClockMs: Math.trunc(raw.wallClockMs),
              monotonicMs: raw.monotonicMs,
              clockEpochId: raw.clockEpochId,
              source: "ANDROID_BOOT_ELAPSED_REALTIME",
              bootCount: raw.bootCount,
              hasNativeBootEpoch: true,
            };
          }
        } catch {
          // Fall through honestly to process-scoped fallback; never synthesize a cross-boot epoch.
        }
      }

      return {
        wallClockMs: Date.now(),
        monotonicMs: readProcessMonotonicMs(fallbackOriginMs),
        clockEpochId: processEpochId,
        source: "PROCESS_FALLBACK",
        bootCount: null,
        hasNativeBootEpoch: false,
      };
    },
  };
}
