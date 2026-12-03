import type { SqliteAdapter } from "@/platform/database/sqlite";

/**
 * Pure TypeScript SQLite adapter contract shared by both host bridge tests and native
 * `expo-sqlite` / SQLCipher adapters without pulling in Node-only modules.
 */
export interface SpikeSqliteAdapter extends SqliteAdapter {
  getAllAsync<T>(source: string, ...params: unknown[]): Promise<T[]>;
  withTransactionAsync<T>(fn: (tx: SpikeSqliteAdapter) => Promise<T>): Promise<T>;
  integrityCheck(): Promise<string>;
  simulateHardCrashMidTransaction(sql: string, ...params: unknown[]): Promise<void>;
}
