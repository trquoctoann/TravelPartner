/**
 * Production hardware-backed `expo-secure-store` KeyVaultPort implementation.
 *
 * Enforces:
 * - Android Keystore / iOS Keychain `WHEN_UNLOCKED_THIS_DEVICE_ONLY` accessibility.
 * - Strict `<= 512` byte payload ceiling (small cryptographic keys only, never tokens or files).
 * - Valid SecureStore key character set (`[A-Za-z0-9._-]{1,128}`).
 * - Cross-alias serialization keyed by backing `SecureStoreModulePort` so concurrent
 *   `setItemIfAbsent` calls across separate wrapper instances can never race or overwrite keys.
 */

import * as SecureStore from "expo-secure-store";
import type { SecureStoreOptions } from "expo-secure-store";

import {
  type KeyVaultPort,
  OfflineSecurityError,
  type SecureStoreModulePort,
} from "./contracts";
import { utf8ByteLength } from "./primitives";

export const KEY_VAULT_MAX_VALUE_BYTES = 512;
const SECURE_STORE_KEY_RE = /^[A-Za-z0-9._-]{1,128}$/;
const KEY_INDEX_KEY_NAME = "tp.offsec.v1._key_index";

const secureStoreQueues = new WeakMap<SecureStoreModulePort, Promise<void>>();

function runSerializedForSecureStore<T>(
  secureStore: SecureStoreModulePort,
  fn: () => Promise<T>
): Promise<T> {
  const previous = secureStoreQueues.get(secureStore) ?? Promise.resolve();
  const next = previous.then(fn, fn);
  const settled = next.then(
    () => undefined,
    () => undefined
  );
  secureStoreQueues.set(secureStore, settled);
  void settled.finally(() => {
    if (secureStoreQueues.get(secureStore) === settled) {
      secureStoreQueues.delete(secureStore);
    }
  });
  return next;
}

export class ExpoSecureStoreKeyVault implements KeyVaultPort {
  readonly runtimeKind: "HARDWARE_KEYSTORE" | "HOST_SIMULATED_KEY_VAULT";
  readonly isHardwareBacked: boolean;

  private readonly secureStore: SecureStoreModulePort;
  private readonly storeOptions: SecureStoreOptions;

  constructor(
    secureStore?: SecureStoreModulePort,
    options?: {
      readonly isHardwareBacked?: boolean;
      readonly keychainService?: string;
    }
  ) {
    this.secureStore = secureStore ?? (SecureStore as unknown as SecureStoreModulePort);
    this.isHardwareBacked = options?.isHardwareBacked ?? true;
    this.runtimeKind = this.isHardwareBacked ? "HARDWARE_KEYSTORE" : "HOST_SIMULATED_KEY_VAULT";
    this.storeOptions = {
      keychainAccessible: this.secureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY,
      ...(options?.keychainService ? { keychainService: options.keychainService } : {}),
    };
  }

  private runSerialized<T>(fn: () => Promise<T>): Promise<T> {
    return runSerializedForSecureStore(this.secureStore, fn);
  }

  private assertValidKey(key: string): void {
    if (!SECURE_STORE_KEY_RE.test(key) || key === KEY_INDEX_KEY_NAME) {
      throw new OfflineSecurityError(
        "KEY_UNAVAILABLE",
        "Key name violates SecureStore key naming policy."
      );
    }
  }

  private assertSmallKeyPayload(value: string): void {
    if (utf8ByteLength(value) > KEY_VAULT_MAX_VALUE_BYTES) {
      throw new OfflineSecurityError(
        "KEY_VAULT_PAYLOAD_TOO_LARGE",
        `SecureStore KeyVaultPort only stores small key material (<= ${KEY_VAULT_MAX_VALUE_BYTES} bytes).`
      );
    }
  }

  private async readIndexUnsafe(): Promise<string[]> {
    const raw = await this.secureStore.getItemAsync(KEY_INDEX_KEY_NAME, this.storeOptions);
    if (!raw) {
      return [];
    }
    try {
      const parsed = JSON.parse(raw) as unknown;
      return Array.isArray(parsed)
        ? parsed.filter((item): item is string => typeof item === "string")
        : [];
    } catch {
      return [];
    }
  }

  private async writeIndexUnsafe(keys: readonly string[]): Promise<void> {
    const uniqueSorted = [...new Set(keys)].sort();
    await this.secureStore.setItemAsync(
      KEY_INDEX_KEY_NAME,
      JSON.stringify(uniqueSorted),
      this.storeOptions
    );
  }

  async assertHardwareAvailable(): Promise<boolean> {
    const available = await this.secureStore.isAvailableAsync();
    if (!available) {
      throw new OfflineSecurityError(
        "KEY_UNAVAILABLE",
        "OS SecureStore / Android Keystore is unavailable on this runtime."
      );
    }
    return true;
  }

  async getItem(key: string): Promise<string | null> {
    this.assertValidKey(key);
    return this.runSerialized(() => this.secureStore.getItemAsync(key, this.storeOptions));
  }

  async setItem(key: string, value: string): Promise<void> {
    this.assertValidKey(key);
    this.assertSmallKeyPayload(value);
    await this.runSerialized(async () => {
      await this.secureStore.setItemAsync(key, value, this.storeOptions);
      const index = await this.readIndexUnsafe();
      if (!index.includes(key)) {
        index.push(key);
        await this.writeIndexUnsafe(index);
      }
    });
  }

  async setItemIfAbsent(key: string, value: string): Promise<{ created: boolean; value: string }> {
    this.assertValidKey(key);
    this.assertSmallKeyPayload(value);
    return this.runSerialized(async () => {
      const existing = await this.secureStore.getItemAsync(key, this.storeOptions);
      if (existing !== null) {
        return { created: false, value: existing };
      }
      await this.secureStore.setItemAsync(key, value, this.storeOptions);
      const index = await this.readIndexUnsafe();
      if (!index.includes(key)) {
        index.push(key);
        await this.writeIndexUnsafe(index);
      }
      return { created: true, value };
    });
  }

  async deleteItem(key: string): Promise<void> {
    this.assertValidKey(key);
    await this.runSerialized(async () => {
      await this.secureStore.deleteItemAsync(key, this.storeOptions);
      const index = await this.readIndexUnsafe();
      const filtered = index.filter((k) => k !== key);
      if (filtered.length !== index.length) {
        await this.writeIndexUnsafe(filtered);
      }
    });
  }

  async listKeys(): Promise<string[]> {
    return this.runSerialized(async () => {
      const index = await this.readIndexUnsafe();
      return [...index].sort();
    });
  }
}
