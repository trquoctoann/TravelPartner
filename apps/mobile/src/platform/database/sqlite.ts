import * as SQLite from "expo-sqlite";

export interface SqliteAdapter {
  execAsync(source: string): Promise<void>;
  getFirstAsync<T>(source: string, ...params: unknown[]): Promise<T | null>;
  runAsync(source: string, ...params: unknown[]): Promise<unknown>;
  closeAsync(): Promise<void>;
}

/**
 * Extended production SQLite / SQLCipher contract used by encrypted per-account repositories
 * and the R1.0 offline sync engine (strictly excluding test-only crash-injection methods).
 */
export interface EncryptedSqliteAdapter extends SqliteAdapter {
  getAllAsync<T>(source: string, ...params: unknown[]): Promise<T[]>;
  withTransactionAsync<T>(fn: (tx: EncryptedSqliteAdapter) => Promise<T>): Promise<T>;
  integrityCheck(): Promise<string>;
}

export const SHELL_SCHEMA_VERSION = 1;
const SHELL_DATABASE_NAME = "travel_partner_shell.db";

const BOOTSTRAP_SQL = `
CREATE TABLE IF NOT EXISTS app_shell_metadata (
  key TEXT PRIMARY KEY NOT NULL,
  value TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
PRAGMA user_version = ${SHELL_SCHEMA_VERSION};
`;

/**
 * Foundation SQLite lifecycle boundary.
 * Stores non-sensitive shell metadata only; sensitive account, trip, and Vault data lives
 * strictly inside per-account SQLCipher databases (`ExpoSqlCipherAdapter`).
 */
export class LocalShellDatabase {
  private adapter: SqliteAdapter | null = null;
  private readonly openAdapter: () => Promise<SqliteAdapter>;

  constructor(openAdapter?: () => Promise<SqliteAdapter>) {
    this.openAdapter =
      openAdapter ??
      (async () => {
        const db = await SQLite.openDatabaseAsync(SHELL_DATABASE_NAME);
        return db;
      });
  }

  async initialize(): Promise<number> {
    if (!this.adapter) {
      this.adapter = await this.openAdapter();
    }
    await this.adapter.execAsync(BOOTSTRAP_SQL);
    return this.getSchemaVersion();
  }

  async getSchemaVersion(): Promise<number> {
    const db = this.requireAdapter();
    const row = await db.getFirstAsync<{ user_version: number }>("PRAGMA user_version");
    return row?.user_version ?? 0;
  }

  async getMetadata(key: string): Promise<string | null> {
    const db = this.requireAdapter();
    const row = await db.getFirstAsync<{ value: string }>(
      "SELECT value FROM app_shell_metadata WHERE key = ?",
      key
    );
    return row?.value ?? null;
  }

  async setMetadata(key: string, value: string, updatedAtIso: string): Promise<void> {
    const db = this.requireAdapter();
    await db.runAsync(
      `INSERT INTO app_shell_metadata (key, value, updated_at)
       VALUES (?, ?, ?)
       ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at`,
      key,
      value,
      updatedAtIso
    );
  }

  async close(): Promise<void> {
    if (!this.adapter) {
      return;
    }
    const closing = this.adapter;
    this.adapter = null;
    await closing.closeAsync();
  }

  private requireAdapter(): SqliteAdapter {
    if (!this.adapter) {
      throw new Error("LocalShellDatabase has not been initialized.");
    }
    return this.adapter;
  }
}
