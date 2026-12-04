/**
 * Production native `expo-sqlite` + SQLCipher adapter (promoted from ADR-006 physical closure).
 *
 * Uses a single SQLCipher-keyed connection serialized through a FIFO operation mutex (`opQueue`)
 * with explicit `BEGIN IMMEDIATE` / `COMMIT` / `ROLLBACK` transactions rather than `expo-sqlite`'s
 * `withExclusiveTransactionAsync()` (which opens a fresh unkeyed connection and fails with
 * `SQLITE_NOTADB` under SQLCipher). Nested `tx.withTransactionAsync(...)` calls use explicit
 * SQLite `SAVEPOINT`s on the same keyed connection.
 */

import * as SQLite from "expo-sqlite";
import type { SQLiteDatabase } from "expo-sqlite";

import { OfflineSecurityError } from "../security/contracts";
import type { EncryptedSqliteAdapter } from "./sqlite";

const SQLCIPHER_RAW_HEX_KEY_RE = /^[0-9a-f]{64}$/i;

export type ExpoSqliteTransactionPort = Pick<
  SQLiteDatabase,
  "execAsync" | "getFirstAsync" | "getAllAsync" | "runAsync"
>;

export interface ExpoSqliteDatabasePort extends ExpoSqliteTransactionPort {
  closeAsync(): Promise<void>;
}

class ExpoSqlCipherTransactionHandle implements EncryptedSqliteAdapter {
  private active = true;
  private nestedTxQueue: Promise<void> = Promise.resolve();

  constructor(
    private readonly db: ExpoSqliteDatabasePort,
    private readonly allocateSavepointName: () => string,
    private readonly isParentClosed: () => boolean
  ) {}

  invalidate(): void {
    this.active = false;
  }

  private assertActive(): void {
    if (!this.active || this.isParentClosed()) {
      throw new OfflineSecurityError(
        "VAULT_LOCKED",
        "SQLCipher transaction handle is no longer active."
      );
    }
  }

  private enqueueNestedTx<T>(fn: () => Promise<T>): Promise<T> {
    const next = this.nestedTxQueue.then(fn, fn);
    this.nestedTxQueue = next.then(
      () => undefined,
      () => undefined
    );
    return next;
  }

  async execAsync(source: string): Promise<void> {
    this.assertActive();
    await this.db.execAsync(source);
  }

  async getFirstAsync<T>(source: string, ...params: unknown[]): Promise<T | null> {
    this.assertActive();
    return this.db.getFirstAsync<T>(source, ...(params as []));
  }

  async getAllAsync<T>(source: string, ...params: unknown[]): Promise<T[]> {
    this.assertActive();
    return this.db.getAllAsync<T>(source, ...(params as []));
  }

  async runAsync(source: string, ...params: unknown[]): Promise<unknown> {
    this.assertActive();
    return this.db.runAsync(source, ...(params as []));
  }

  async withTransactionAsync<T>(fn: (tx: EncryptedSqliteAdapter) => Promise<T>): Promise<T> {
    return this.enqueueNestedTx(async () => {
      this.assertActive();
      const spName = this.allocateSavepointName();
      await this.db.execAsync(`SAVEPOINT ${spName};`);
      const childHandle = new ExpoSqlCipherTransactionHandle(
        this.db,
        this.allocateSavepointName,
        () => !this.active || this.isParentClosed()
      );
      try {
        const value = await fn(childHandle);
        await this.db.execAsync(`RELEASE SAVEPOINT ${spName};`);
        return value;
      } catch (error) {
        try {
          await this.db.execAsync(`ROLLBACK TO SAVEPOINT ${spName};`);
          await this.db.execAsync(`RELEASE SAVEPOINT ${spName};`);
        } catch {
          // Preserve original failure if SQLite already rolled back or closed.
        }
        throw error;
      } finally {
        childHandle.invalidate();
      }
    });
  }

  async integrityCheck(): Promise<string> {
    this.assertActive();
    const row = await this.db.getFirstAsync<{ integrity_check?: string }>(
      "PRAGMA integrity_check;"
    );
    return row?.integrity_check ?? "unknown";
  }

  async closeAsync(): Promise<void> {
    throw new OfflineSecurityError(
      "VAULT_LOCKED",
      "Cannot close database directly from a transaction handle."
    );
  }
}

export class ExpoSqlCipherAdapter implements EncryptedSqliteAdapter {
  private closed = false;
  private savepointSeq = 0;
  private opQueue: Promise<void> = Promise.resolve();

  private constructor(
    readonly dbName: string,
    private readonly db: ExpoSqliteDatabasePort,
    readonly cipherVersion: string | null
  ) {}

  static async openEncrypted(options: {
    readonly dbName: string;
    readonly rawKeyHex: string;
    readonly openDatabase?: (dbName: string) => Promise<ExpoSqliteDatabasePort>;
    readonly verifyCipherVersion?: boolean;
  }): Promise<ExpoSqlCipherAdapter> {
    if (!SQLCIPHER_RAW_HEX_KEY_RE.test(options.rawKeyHex)) {
      throw new OfflineSecurityError(
        "KEY_UNAVAILABLE",
        "SQLCipher raw key must be exactly 64 hexadecimal characters (256-bit key)."
      );
    }

    const openDatabase =
      options.openDatabase ??
      (async (name: string): Promise<ExpoSqliteDatabasePort> => {
        return SQLite.openDatabaseAsync(name);
      });
    const verifyCipherVersion = options.verifyCipherVersion ?? true;

    const db = await openDatabase(options.dbName);
    try {
      // PRAGMA key MUST be the very first statement executed on an encrypted SQLCipher DB.
      await db.execAsync(`PRAGMA key = "x'${options.rawKeyHex.toLowerCase()}'";`);
      await db.execAsync("PRAGMA cipher_compatibility = 4;");

      let detectedCipherVersion: string | null = null;
      if (verifyCipherVersion) {
        const cipherRow = await db.getFirstAsync<{ cipher_version?: string }>(
          "PRAGMA cipher_version;"
        );
        if (!cipherRow?.cipher_version) {
          throw new OfflineSecurityError(
            "KEY_UNAVAILABLE",
            "Native SQLCipher runtime is not active (`PRAGMA cipher_version` returned empty)."
          );
        }
        detectedCipherVersion = cipherRow.cipher_version;
      }

      await db.execAsync(
        "PRAGMA journal_mode = WAL; PRAGMA synchronous = FULL; PRAGMA foreign_keys = ON;"
      );
      const check = await db.getFirstAsync<{ integrity_check?: string }>(
        "PRAGMA integrity_check;"
      );
      if (check?.integrity_check !== "ok") {
        throw new OfflineSecurityError(
          "DECRYPTION_OR_INTEGRITY_FAILED",
          "SQLCipher database failed integrity_check on open."
        );
      }

      return new ExpoSqlCipherAdapter(options.dbName, db, detectedCipherVersion);
    } catch (error) {
      try {
        await db.closeAsync();
      } catch {
        // Ignore close errors while unwinding a failed open.
      }
      if (error instanceof OfflineSecurityError) {
        throw error;
      }
      // Never propagate raw SQL/PRAGMA text in case a driver echoes statements.
      throw new OfflineSecurityError(
        "DECRYPTION_OR_INTEGRITY_FAILED",
        "Failed to open or unlock encrypted SQLCipher database."
      );
    }
  }

  isClosed(): boolean {
    return this.closed;
  }

  private assertOpen(): void {
    if (this.closed) {
      throw new OfflineSecurityError("VAULT_LOCKED", "Encrypted SQLCipher database is closed.");
    }
  }

  private enqueue<T>(fn: () => Promise<T>): Promise<T> {
    const next = this.opQueue.then(fn, fn);
    this.opQueue = next.then(
      () => undefined,
      () => undefined
    );
    return next;
  }

  async execAsync(source: string): Promise<void> {
    await this.enqueue(async () => {
      this.assertOpen();
      await this.db.execAsync(source);
    });
  }

  async getFirstAsync<T>(source: string, ...params: unknown[]): Promise<T | null> {
    return this.enqueue(async () => {
      this.assertOpen();
      return this.db.getFirstAsync<T>(source, ...(params as []));
    });
  }

  async getAllAsync<T>(source: string, ...params: unknown[]): Promise<T[]> {
    return this.enqueue(async () => {
      this.assertOpen();
      return this.db.getAllAsync<T>(source, ...(params as []));
    });
  }

  async runAsync(source: string, ...params: unknown[]): Promise<unknown> {
    return this.enqueue(async () => {
      this.assertOpen();
      return this.db.runAsync(source, ...(params as []));
    });
  }

  async withTransactionAsync<T>(fn: (tx: EncryptedSqliteAdapter) => Promise<T>): Promise<T> {
    return this.enqueue(async () => {
      this.assertOpen();
      await this.db.execAsync("BEGIN IMMEDIATE;");
      const txHandle = new ExpoSqlCipherTransactionHandle(
        this.db,
        () => {
          this.savepointSeq += 1;
          return `tp_sp_${this.savepointSeq}`;
        },
        () => this.closed
      );
      try {
        const result = await fn(txHandle);
        await this.db.execAsync("COMMIT;");
        return result;
      } catch (error) {
        try {
          await this.db.execAsync("ROLLBACK;");
        } catch {
          // Preserve original failure if SQLite already rolled back.
        }
        throw error;
      } finally {
        txHandle.invalidate();
      }
    });
  }

  async integrityCheck(): Promise<string> {
    return this.enqueue(async () => {
      this.assertOpen();
      const row = await this.db.getFirstAsync<{ integrity_check?: string }>(
        "PRAGMA integrity_check;"
      );
      return row?.integrity_check ?? "unknown";
    });
  }

  async closeAsync(): Promise<void> {
    await this.enqueue(async () => {
      if (!this.closed) {
        this.closed = true;
        await this.db.closeAsync();
      }
    });
  }
}
