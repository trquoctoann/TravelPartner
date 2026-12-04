/**
 * Production native Android JCA AES-256-GCM + AndroidKeyStore `KeyInfo` bridge.
 *
 * Backed by `TravelPartnerCryptoModule.kt` (registered via
 * `apps/mobile/plugins/withAndroidSecurityHardening.cjs`), with zero Node.js built-ins.
 */

import { NativeModules } from "react-native";

import {
  type AeadCipherPort,
  type HardwareKeystoreSecurityLevel,
  OfflineSecurityError,
} from "./contracts";
import { base64ToBytes, bytesToBase64, sha256HexPure } from "./primitives";

export interface HardwareKeystoreCapabilityReport {
  readonly apiLevel: number;
  readonly deviceBootCount: number;
  readonly hasHardwareKeystoreFeature: boolean;
  readonly hasStrongBoxFeature: boolean;
  readonly probeKeyAlias: string;
  readonly probeKeyExistedBeforeCall: boolean;
  readonly probeSecurityLevel: HardwareKeystoreSecurityLevel;
  readonly probeInsideSecureHardware: boolean;
  readonly secureStoreKeyAliasCount: number;
  readonly secureStoreKeySecurityLevel: HardwareKeystoreSecurityLevel | "NONE_YET";
  readonly secureStoreKeyInsideSecureHardware: boolean;
  readonly flagSecureEnabledOnWindow: boolean;
}

export interface NativeTravelPartnerCryptoBridge {
  randomBytesBase64(length: number): Promise<string>;
  encryptAes256GcmBase64(keyB64: string, plaintextB64: string, aad: string): Promise<string>;
  decryptAes256GcmBase64(keyB64: string, envelopeB64: string, aad: string): Promise<string>;
  inspectHardwareKeystoreCapabilities(): Promise<HardwareKeystoreCapabilityReport>;
}

function getNativeBridge(
  override?: NativeTravelPartnerCryptoBridge
): NativeTravelPartnerCryptoBridge {
  if (override) {
    return override;
  }
  const mod = (NativeModules as { TravelPartnerCrypto?: NativeTravelPartnerCryptoBridge })
    .TravelPartnerCrypto;
  if (!mod) {
    throw new OfflineSecurityError(
      "KEY_UNAVAILABLE",
      "Native TravelPartnerCrypto module is unavailable on this runtime."
    );
  }
  return mod;
}

export class AndroidNativeAeadCipher implements AeadCipherPort {
  constructor(private readonly bridgeOverride?: NativeTravelPartnerCryptoBridge) {}

  async randomBytes(length: number): Promise<Uint8Array> {
    const b64 = await getNativeBridge(this.bridgeOverride).randomBytesBase64(length);
    return base64ToBytes(b64);
  }

  sha256Hex(data: Uint8Array | string): string {
    return sha256HexPure(data);
  }

  async encryptAes256Gcm(
    key: Uint8Array,
    plaintext: Uint8Array,
    aad: string
  ): Promise<Uint8Array> {
    const b64 = await getNativeBridge(this.bridgeOverride).encryptAes256GcmBase64(
      bytesToBase64(key),
      bytesToBase64(plaintext),
      aad
    );
    return base64ToBytes(b64);
  }

  async decryptAes256Gcm(
    key: Uint8Array,
    envelope: Uint8Array,
    aad: string
  ): Promise<Uint8Array> {
    try {
      const b64 = await getNativeBridge(this.bridgeOverride).decryptAes256GcmBase64(
        bytesToBase64(key),
        bytesToBase64(envelope),
        aad
      );
      return base64ToBytes(b64);
    } catch {
      throw new OfflineSecurityError(
        "DECRYPTION_OR_INTEGRITY_FAILED",
        "Native Android AES-256-GCM decryption or authentication failed."
      );
    }
  }
}

export async function inspectAndroidHardwareKeystore(
  bridgeOverride?: NativeTravelPartnerCryptoBridge
): Promise<HardwareKeystoreCapabilityReport> {
  return getNativeBridge(bridgeOverride).inspectHardwareKeystoreCapabilities();
}
