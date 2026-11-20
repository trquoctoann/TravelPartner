import * as SecureStore from "expo-secure-store";

export interface TokenStore {
  getAccessToken(): Promise<string | null>;
  setAccessToken(token: string): Promise<void>;
  clearAccessToken(): Promise<void>;
}

const ACCESS_TOKEN_KEY = "tp.auth.access_token";

/**
 * OS-backed keystore token storage (iOS Keychain / Android Keystore via expo-secure-store).
 * Never log stored tokens or serialize them into URLs or navigation params.
 */
export class SecureTokenStore implements TokenStore {
  async getAccessToken(): Promise<string | null> {
    return SecureStore.getItemAsync(ACCESS_TOKEN_KEY);
  }

  async setAccessToken(token: string): Promise<void> {
    const trimmed = token.trim();
    if (!trimmed) {
      await SecureStore.deleteItemAsync(ACCESS_TOKEN_KEY);
      return;
    }
    await SecureStore.setItemAsync(ACCESS_TOKEN_KEY, trimmed);
  }

  async clearAccessToken(): Promise<void> {
    await SecureStore.deleteItemAsync(ACCESS_TOKEN_KEY);
  }
}

/** Controlled test-only token store; never wire as a production persistence fallback. */
export class InMemoryTokenStore implements TokenStore {
  private token: string | null;

  constructor(initialToken: string | null = null) {
    this.token = initialToken;
  }

  async getAccessToken(): Promise<string | null> {
    return this.token;
  }

  async setAccessToken(token: string): Promise<void> {
    this.token = token.trim() || null;
  }

  async clearAccessToken(): Promise<void> {
    this.token = null;
  }
}
