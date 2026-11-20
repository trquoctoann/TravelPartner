import {
  LocalShellDatabase,
  SHELL_SCHEMA_VERSION,
  type SqliteAdapter,
} from "@/platform/database/sqlite";

class FakeSqliteAdapter implements SqliteAdapter {
  userVersion = 0;
  closed = false;
  readonly rows = new Map<string, { value: string; updatedAt: string }>();

  async execAsync(source: string): Promise<void> {
    const match = /PRAGMA user_version = (\d+)/i.exec(source);
    if (match) {
      this.userVersion = Number(match[1]);
    }
  }

  async getFirstAsync<T>(source: string, ...params: unknown[]): Promise<T | null> {
    if (source.trim().toUpperCase() === "PRAGMA USER_VERSION") {
      return { user_version: this.userVersion } as T;
    }
    if (source.includes("FROM app_shell_metadata")) {
      const key = String(params[0]);
      const entry = this.rows.get(key);
      return entry ? ({ value: entry.value } as T) : null;
    }
    return null;
  }

  async runAsync(source: string, ...params: unknown[]): Promise<unknown> {
    if (source.includes("INTO app_shell_metadata")) {
      const key = String(params[0]);
      const value = String(params[1]);
      const updatedAt = String(params[2]);
      this.rows.set(key, { value, updatedAt });
    }
    return { changes: 1 };
  }

  async closeAsync(): Promise<void> {
    this.closed = true;
  }
}

describe("LocalShellDatabase lifecycle", () => {
  it("initializes schema version, persists metadata, and closes cleanly", async () => {
    const adapter = new FakeSqliteAdapter();
    const db = new LocalShellDatabase(async () => adapter);

    await expect(db.getMetadata("last_probe")).rejects.toThrow("not been initialized");

    const version = await db.initialize();
    expect(version).toBe(SHELL_SCHEMA_VERSION);
    expect(await db.getSchemaVersion()).toBe(1);
    expect(await db.getMetadata("last_probe")).toBeNull();

    await db.setMetadata("last_probe", "Đà Nẵng", "2026-12-01T07:00:00Z");
    expect(await db.getMetadata("last_probe")).toBe("Đà Nẵng");

    await db.close();
    expect(adapter.closed).toBe(true);
    await expect(db.getMetadata("last_probe")).rejects.toThrow("not been initialized");
  });
});
