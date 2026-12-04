import * as SecureStore from "expo-secure-store";
import type { SecureStoreOptions } from "expo-secure-store";

import { OfflineSecurityError, type SecureStoreModulePort } from "./contracts";
import { utf8ByteLength } from "./primitives";

export interface TokenStore {
  getAccessToken(): Promise<string | null>;
  setAccessToken(token: string): Promise<void>;
  clearAccessToken(): Promise<void>;
}

/**
 * Extended OS keystore token & session identity store (`<= 2048` bytes per entry).
 * Strictly separated from `ExpoSecureStoreKeyVault`'s `<= 512` byte key-only boundary so
 * ES256/RS256 JWTs and refresh tokens never touch the cryptographic key vault.
 */
export interface SessionTokenStore extends TokenStore {
  getRefreshToken(): Promise<string | null>;
  setRefreshToken(token: string): Promise<void>;
  clearRefreshToken(): Promise<void>;
  getActiveAccountId(): Promise<string | null>;
  setActiveAccountId(accountId: string): Promise<void>;
  clearActiveAccountId(): Promise<void>;
  getDeviceId(): Promise<string | null>;
  setDeviceId(deviceId: string): Promise<void>;
  getOrCreateDeviceId(factory: () => string | Promise<string>): Promise<string>;
  clearSessionTokens(): Promise<void>;
}

const ACCESS_TOKEN_KEY = "tp.auth.access_token";
const REFRESH_TOKEN_KEY = "tp.auth.refresh_token";
const ACTIVE_ACCOUNT_ID_KEY = "tp.auth.active_account_id";
const DEVICE_ID_KEY = "tp.auth.device_id";
const TOKEN_STORE_MAX_VALUE_BYTES = 2048;

export function isSessionTokenStore(store: TokenStore): store is SessionTokenStore {
  const candidate = store as Partial<SessionTokenStore>;
  return (
    typeof candidate.getRefreshToken === "function" &&
    typeof candidate.clearRefreshToken === "function" &&
    typeof candidate.clearSessionTokens === "function"
  );
}

/**
 * OS-backed keystore token storage (iOS Keychain / Android Keystore via `expo-secure-store`).
 * Enforces `WHEN_UNLOCKED_THIS_DEVICE_ONLY` accessibility and a `<= 2048` byte value ceiling.
 * Never log stored tokens or serialize them into URLs or navigation params.
 */
export class SecureTokenStore implements SessionTokenStore {
  private readonly store: SecureStoreModulePort;
  private readonly storeOptions: SecureStoreOptions;

  constructor(store?: SecureStoreModulePort, options?: { readonly keychainService?: string }) {
    this.store = store ?? (SecureStore as unknown as SecureStoreModulePort);
    this.storeOptions = {
      keychainAccessible: this.store.WHEN_UNLOCKED_THIS_DEVICE_ONLY,
      ...(options?.keychainService ? { keychainService: options.keychainService } : {}),
    };
  }

  private assertWithinCeiling(value: string): void {
    if (utf8ByteLength(value) > TOKEN_STORE_MAX_VALUE_BYTES) {
      throw new OfflineSecurityError(
        "KEY_VAULT_PAYLOAD_TOO_LARGE",
        `SecureTokenStore entry exceeds ${TOKEN_STORE_MAX_VALUE_BYTES} bytes.`
      );
    }
  }

  private async readEntry(key: string): Promise<string | null> {
    return this.store.getItemAsync(key, this.storeOptions);
  }

  private async writeEntry(key: string, value: string): Promise<void> {
    const trimmed = value.trim();
    if (!trimmed) {
      await this.store.deleteItemAsync(key, this.storeOptions);
      return;
    }
    this.assertWithinCeiling(trimmed);
    await this.store.setItemAsync(key, trimmed, this.storeOptions);
  }

  private async deleteEntry(key: string): Promise<void> {
    await this.store.deleteItemAsync(key, this.storeOptions);
  }

  async getAccessToken(): Promise<string | null> {
    return this.readEntry(ACCESS_TOKEN_KEY);
  }

  async setAccessToken(token: string): Promise<void> {
    await this.writeEntry(ACCESS_TOKEN_KEY, token);
  }

  async clearAccessToken(): Promise<void> {
    await this.deleteEntry(ACCESS_TOKEN_KEY);
  }

  async getRefreshToken(): Promise<string | null> {
    return this.readEntry(REFRESH_TOKEN_KEY);
  }

  async setRefreshToken(token: string): Promise<void> {
    await this.writeEntry(REFRESH_TOKEN_KEY, token);
  }

  async clearRefreshToken(): Promise<void> {
    await this.deleteEntry(REFRESH_TOKEN_KEY);
  }

  async getActiveAccountId(): Promise<string | null> {
    return this.readEntry(ACTIVE_ACCOUNT_ID_KEY);
  }

  async setActiveAccountId(accountId: string): Promise<void> {
    await this.writeEntry(ACTIVE_ACCOUNT_ID_KEY, accountId);
  }

  async clearActiveAccountId(): Promise<void> {
    await this.deleteEntry(ACTIVE_ACCOUNT_ID_KEY);
  }

  async getDeviceId(): Promise<string | null> {
    return this.readEntry(DEVICE_ID_KEY);
  }

  async setDeviceId(deviceId: string): Promise<void> {
    await this.writeEntry(DEVICE_ID_KEY, deviceId);
  }

  async getOrCreateDeviceId(factory: () => string | Promise<string>): Promise<string> {
    const existing = await this.getDeviceId();
    if (existing) {
      return existing;
    }
    const created = (await factory()).trim();
    if (!created) {
      throw new OfflineSecurityError("KEY_UNAVAILABLE", "Generated device_id must not be empty.");
    }
    await this.setDeviceId(created);
    return created;
  }

  async clearSessionTokens(): Promise<void> {
    const failures: unknown[] = [];
    for (const step of [
      () => this.clearRefreshToken(),
      () => this.clearAccessToken(),
      () => this.clearActiveAccountId(),
    ]) {
      try {
        await step();
      } catch (error) {
        failures.push(error);
      }
    }
    if (failures.length > 0) {
      throw failures[0];
    }
  }
}

/** Controlled test-only token store; never wire as a production persistence fallback. */
export class InMemoryTokenStore implements SessionTokenStore {
  private accessToken: string | null;
  private refreshToken: string | null;
  private activeAccountId: string | null;
  private deviceId: string | null;

  constructor(
    initialToken: string | null = null,
    initial?: {
      readonly refreshToken?: string | null;
      readonly activeAccountId?: string | null;
      readonly deviceId?: string | null;
    }
  ) {
    this.accessToken = initialToken;
    this.refreshToken = initial?.refreshToken ?? null;
    this.activeAccountId = initial?.activeAccountId ?? null;
    this.deviceId = initial?.deviceId ?? null;
  }

  async getAccessToken(): Promise<string | null> {
    return this.accessToken;
  }

  async setAccessToken(token: string): Promise<void> {
    this.accessToken = token.trim() || null;
  }

  async clearAccessToken(): Promise<void> {
    this.accessToken = null;
  }

  async getRefreshToken(): Promise<string | null> {
    return this.refreshToken;
  }

  async setRefreshToken(token: string): Promise<void> {
    this.refreshToken = token.trim() || null;
  }

  async clearRefreshToken(): Promise<void> {
    this.refreshToken = null;
  }

  async getActiveAccountId(): Promise<string | null> {
    return this.activeAccountId;
  }

  async setActiveAccountId(accountId: string): Promise<void> {
    this.activeAccountId = accountId.trim() || null;
  }

  async clearActiveAccountId(): Promise<void> {
    this.activeAccountId = null;
  }

  async getDeviceId(): Promise<string | null> {
    return this.deviceId;
  }

  async setDeviceId(deviceId: string): Promise<void> {
    this.deviceId = deviceId.trim() || null;
  }

  async getOrCreateDeviceId(factory: () => string | Promise<string>): Promise<string> {
    if (this.deviceId) {
      return this.deviceId;
    }
    const created = (await factory()).trim();
    if (!created) {
      throw new OfflineSecurityError("KEY_UNAVAILABLE", "Generated device_id must not be empty.");
    }
    this.deviceId = created;
    return created;
  }

  async clearSessionTokens(): Promise<void> {
    this.refreshToken = null;
    this.accessToken = null;
    this.activeAccountId = null;
  }
}
