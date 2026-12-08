import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import readline from "node:readline";

import type { EncryptedSqliteAdapter } from "../../src/platform/database/sqlite";

interface BridgeResponse {
  readonly id: number;
  readonly ok: boolean;
  readonly result?: unknown;
  readonly error?: string;
}

function resolvePythonExecutable(): string {
  const envBin = process.env.TP_PYTHON_BIN?.trim();
  if (envBin && fs.existsSync(envBin)) {
    return envBin;
  }

  const repoRoot = path.resolve(__dirname, "../../../..");
  const windowsVenv = path.join(repoRoot, "backend", ".venv", "Scripts", "python.exe");
  if (fs.existsSync(windowsVenv)) {
    return windowsVenv;
  }

  const unixVenv = path.join(repoRoot, "backend", ".venv", "bin", "python");
  if (fs.existsSync(unixVenv)) {
    return unixVenv;
  }

  return process.platform === "win32" ? "python" : "python3";
}

/**
 * Test-only adapter backed by a real on-disk SQLite 3 database via CPython's stdlib sqlite3 C
 * library (WAL mode, foreign keys, ACID transactions, and true OS-level SIGKILL crash recovery).
 */
export class RealSqliteBridgeAdapter implements EncryptedSqliteAdapter {
  private readonly child: ChildProcessWithoutNullStreams;
  private readonly rl: readline.Interface;
  private readonly pending = new Map<
    number,
    { resolve: (value: unknown) => void; reject: (err: Error) => void }
  >();
  private readonly exitPromise: Promise<void>;
  private nextId = 1;
  private closing = false;
  private closed = false;
  private stderrChunks: string[] = [];
  private opQueue: Promise<void> = Promise.resolve();

  private enqueueOp<T>(fn: () => Promise<T>): Promise<T> {
    const next = this.opQueue.then(fn, fn);
    this.opQueue = next.then(
      () => undefined,
      () => undefined
    );
    return next;
  }

  private constructor(readonly dbPath: string, pythonBin: string) {
    const bridgeScript = path.join(__dirname, "sqlite_bridge.py");
    this.child = spawn(pythonBin, ["-u", bridgeScript, dbPath], {
      stdio: ["pipe", "pipe", "pipe"],
      windowsHide: true,
      env: { ...process.env, PYTHONUTF8: "1" },
    });

    // Prevent uncaught Node.js stream `write EPIPE` events when a concurrent background sync
    // races with `closeAsync()` / `SIGKILL` shutdown; callers receive the write callback rejection.
    this.child.stdin.on("error", () => {
      this.closed = true;
    });

    this.child.stderr.on("data", (chunk: Buffer) => {
      this.stderrChunks.push(chunk.toString("utf-8"));
    });

    this.rl = readline.createInterface({ input: this.child.stdout });
    this.rl.on("line", (line: string) => {
      if (!line.trim()) {
        return;
      }
      const msg = JSON.parse(line) as BridgeResponse;
      const waiter = this.pending.get(msg.id);
      if (!waiter) {
        return;
      }
      this.pending.delete(msg.id);
      if (msg.ok) {
        waiter.resolve(msg.result);
      } else {
        waiter.reject(new Error(msg.error ?? "SQLite bridge error"));
      }
    });

    this.exitPromise = new Promise<void>((resolve) => {
      this.child.once("close", () => {
        this.closed = true;
        this.rl.close();
        const detail = this.stderrChunks.join("").trim();
        for (const waiter of this.pending.values()) {
          waiter.reject(
            new Error(`SQLite bridge exited unexpectedly.${detail ? ` stderr: ${detail}` : ""}`)
          );
        }
        this.pending.clear();
        resolve();
      });
    });
  }

  static async open(dbPath: string): Promise<RealSqliteBridgeAdapter> {
    const adapter = new RealSqliteBridgeAdapter(dbPath, resolvePythonExecutable());
    await adapter.getFirstAsync<{ ok: number }>("SELECT 1 AS ok");
    return adapter;
  }

  private send(op: string, sql = "", params: unknown[] = []): Promise<unknown> {
    if (
      this.closed ||
      (this.closing && op !== "close") ||
      this.child.stdin.destroyed ||
      !this.child.stdin.writable
    ) {
      return Promise.reject(new Error("SQLite bridge adapter is already closed."));
    }
    const id = this.nextId++;
    return new Promise<unknown>((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      const payload = JSON.stringify({ id, op, sql, params }) + "\n";
      this.child.stdin.write(payload, "utf-8", (err) => {
        if (err) {
          this.pending.delete(id);
          reject(err);
        }
      });
    });
  }

  async execAsync(source: string): Promise<void> {
    await this.enqueueOp(async () => {
      await this.send("exec", source);
    });
  }

  async getFirstAsync<T>(source: string, ...params: unknown[]): Promise<T | null> {
    return this.enqueueOp(async () => {
      const res = await this.send("first", source, params);
      return (res as T | null) ?? null;
    });
  }

  async getAllAsync<T>(source: string, ...params: unknown[]): Promise<T[]> {
    return this.enqueueOp(async () => {
      const res = await this.send("all", source, params);
      return (res as T[]) ?? [];
    });
  }

  async runAsync(source: string, ...params: unknown[]): Promise<unknown> {
    return this.enqueueOp(() => this.send("run", source, params));
  }

  async withTransactionAsync<T>(fn: (tx: EncryptedSqliteAdapter) => Promise<T>): Promise<T> {
    return this.enqueueOp(async () => {
      const txHandle: EncryptedSqliteAdapter = {
        execAsync: async (source: string) => {
          await this.send("exec", source);
        },
        getFirstAsync: async <R,>(source: string, ...params: unknown[]) => {
          const res = await this.send("first", source, params);
          return (res as R | null) ?? null;
        },
        getAllAsync: async <R,>(source: string, ...params: unknown[]) => {
          const res = await this.send("all", source, params);
          return (res as R[]) ?? [];
        },
        runAsync: (source: string, ...params: unknown[]) => this.send("run", source, params),
        withTransactionAsync: async <R,>(nestedFn: (nestedTx: EncryptedSqliteAdapter) => Promise<R>) =>
          nestedFn(txHandle),
        integrityCheck: async () => {
          const row = (await this.send("first", "PRAGMA integrity_check")) as
            | { integrity_check?: string }
            | null;
          return row?.integrity_check ?? "unknown";
        },
        closeAsync: async () => {
          throw new Error("Cannot close database directly from a transaction handle.");
        },
      };

      await this.send("begin");
      try {
        const value = await fn(txHandle);
        await this.send("commit");
        return value;
      } catch (error) {
        if (!this.closed) {
          try {
            await this.send("rollback");
          } catch {
            // Ignore rollback failure if connection already died.
          }
        }
        throw error;
      }
    });
  }

  async integrityCheck(): Promise<string> {
    const row = await this.getFirstAsync<{ integrity_check: string }>("PRAGMA integrity_check");
    return row?.integrity_check ?? "unknown";
  }

  /**
   * Write an uncommitted row inside BEGIN IMMEDIATE, wait for the SQLite worker to flush the
   * handshake, and immediately terminate the OS process with SIGKILL to prove WAL recovery.
   */
  async simulateHardCrashMidTransaction(sql: string, ...params: unknown[]): Promise<void> {
    const info = (await this.send("hang_after_uncommitted_write", sql, params)) as {
      pid: number;
      state: string;
    };
    if (info.state !== "uncommitted_waiting_for_kill") {
      throw new Error(`Unexpected crash simulation state: ${info.state}`);
    }
    this.child.kill("SIGKILL");
    await this.exitPromise;
  }

  async closeAsync(): Promise<void> {
    this.closing = true;
    if (!this.closed) {
      try {
        await this.send("close");
      } catch {
        this.child.kill("SIGKILL");
      }
    }
    await this.exitPromise;
  }
}
