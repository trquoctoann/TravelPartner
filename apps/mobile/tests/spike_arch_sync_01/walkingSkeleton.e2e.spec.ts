import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { createTravelPartnerApiClient } from "@/platform/api/client";
import { InMemoryTokenStore } from "@/platform/security/tokenStore";

import { RealSqliteBridgeAdapter } from "./realSqliteAdapter";
import { SyncCoordinator } from "./syncCoordinator";
import { SyncStore } from "./syncStore";

interface E2EConfig {
  readonly base_url: string;
  readonly issuer: string;
  readonly account_a_id: string;
  readonly account_b_id: string;
  readonly subject_a: string;
  readonly subject_b: string;
  readonly token_a: string;
  readonly token_b: string;
  readonly shared_trip_id: string;
  readonly shared_scope_id: string;
  readonly admin_secret: string;
}

/**
 * Live cross-process ARCH-01 Host Walking Skeleton E2E spec.
 * Executed exclusively by the Docker verification harness with TP_E2E_CONFIG_PATH pointing to a
 * live Uvicorn FastAPI + JwksTokenVerifier + PostgreSQL 17 instance (not run in static unit CI).
 */
describe("ARCH-01 host Walking Skeleton live cross-process E2E", () => {
  it("runs mobile TypeScript client -> FastAPI -> PostgreSQL 17 RLS -> real SQLite 3 -> server stop -> offline read", async () => {
    const configPath = process.env.TP_E2E_CONFIG_PATH;
    if (!configPath) {
      throw new Error("TP_E2E_CONFIG_PATH must be set when running walkingSkeleton.e2e.spec.ts");
    }
    const cfg = JSON.parse(fs.readFileSync(configPath, "utf-8")) as E2EConfig;
    const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), "tp-arch01-e2e-"));
    const dbAPath = path.join(tempDir, "device-a.db");
    const dbBPath = path.join(tempDir, "device-b.db");

    const openAdapters: RealSqliteBridgeAdapter[] = [];
    try {
      // 1. Verify foundation mobile API client (/health/live and /api/v1/me) against live FastAPI + JWKS.
      const tokenStoreA = new InMemoryTokenStore();
      await tokenStoreA.setAccessToken(cfg.token_a);
      const foundationClient = createTravelPartnerApiClient({
        baseUrl: cfg.base_url,
        tokenStore: tokenStoreA,
        correlationIdFactory: () => "mob-arch01-me",
      });
      const live = await foundationClient.checkLiveness();
      expect(live.status).toBe("alive");
      const me = await foundationClient.getCurrentPrincipal();
      expect(me.issuer).toBe(cfg.issuer);
      expect(me.subject).toBe(cfg.subject_a);

      // 2. Account A creates a Trip offline in real on-disk SQLite 3, reopens offline, then syncs to PostgreSQL 17.
      const adapterA1 = await RealSqliteBridgeAdapter.open(dbAPath);
      openAdapters.push(adapterA1);
      const storeA1 = new SyncStore(adapterA1);
      await storeA1.initialize();

      const tripId = crypto.randomUUID();
      await storeA1.queueCreateTrip({
        operationId: `arch01-e2e-op-${crypto.randomUUID().slice(0, 8)}`,
        tripId,
        title: "ARCH-01 Walking Skeleton Trip",
        destination: "Kyoto, Japan",
        notes: "Created offline then synced through FastAPI and tp_app RLS",
        clientCreatedAtIso: new Date().toISOString(),
      });
      expect(await storeA1.listVisibleTrips()).toEqual([
        expect.objectContaining({
          id: tripId,
          title: "ARCH-01 Walking Skeleton Trip",
          syncBadge: "Pending sync",
        }),
      ]);
      await adapterA1.closeAsync();

      const adapterA2 = await RealSqliteBridgeAdapter.open(dbAPath);
      openAdapters.push(adapterA2);
      const storeA2 = new SyncStore(adapterA2);
      const coordA = new SyncCoordinator({
        baseUrl: cfg.base_url,
        store: storeA2,
        deviceId: "arch01-host-dev-a",
        getAccessToken: async () => cfg.token_a,
        correlationIdPrefix: "mob-arch01-synca",
      });
      const syncA = await coordA.syncOnce();
      expect(syncA.status).toBe("OK");
      expect(syncA.pushedCount).toBe(1);
      expect(await storeA2.listVisibleTrips()).toEqual(
        expect.arrayContaining([
          expect.objectContaining({
            id: tripId,
            title: "ARCH-01 Walking Skeleton Trip",
            version: 1,
            syncBadge: "Synced",
          }),
        ])
      );
      await adapterA2.closeAsync();

      // 3. Account B syncs live: sees shared trip, NEVER sees Account A's private trip (PostgreSQL RLS),
      //    and after live server revocation purges the shared trip via the entitlement control stream.
      const adapterB = await RealSqliteBridgeAdapter.open(dbBPath);
      openAdapters.push(adapterB);
      const storeB = new SyncStore(adapterB);
      await storeB.initialize();
      const coordB = new SyncCoordinator({
        baseUrl: cfg.base_url,
        store: storeB,
        deviceId: "arch01-host-dev-b",
        getAccessToken: async () => cfg.token_b,
        correlationIdPrefix: "mob-arch01-syncb",
      });

      const syncB1 = await coordB.syncOnce();
      expect(syncB1.status).toBe("OK");
      const bTripsBeforeRevoke = await storeB.listVisibleTrips();
      expect(bTripsBeforeRevoke.map((t) => t.id)).toEqual([cfg.shared_trip_id]);

      // Trigger server revocation of Account B on shared trip while B is offline.
      const revokeResp = await fetch(`${cfg.base_url}/_spike/admin/revoke-b`, {
        method: "POST",
        headers: { "X-Spike-Admin": cfg.admin_secret },
      });
      expect(revokeResp.status).toBe(200);

      // Account B syncs again -> control stream REVOKED locks key and purges local cached trip.
      const syncB2 = await coordB.syncOnce();
      expect(syncB2.status).toBe("OK");
      expect(syncB2.controlEventCount).toBeGreaterThanOrEqual(1);
      expect(await storeB.listVisibleTrips()).toEqual([]);
      expect(await storeB.listRawServerTrips()).toEqual([]);
      await adapterB.closeAsync();

      // 4. Capture Prometheus /metrics snapshot before stopping API server.
      const metricsResp = await fetch(`${cfg.base_url}/metrics`);
      expect(metricsResp.status).toBe(200);
      const metricsText = await metricsResp.text();
      expect(metricsText).toContain("http_requests_total");
      expect(metricsText).toContain("/api/v1/me");
      expect(metricsText).toContain("/_spike/sync/commands");
      expect(metricsText).toContain("/_spike/sync/changes");

      // 5. Stop the live FastAPI server completely and verify API is unreachable.
      const stopResp = await fetch(`${cfg.base_url}/_spike/admin/shutdown`, {
        method: "POST",
        headers: { "X-Spike-Admin": cfg.admin_secret },
      });
      expect(stopResp.status).toBe(200);

      let serverStopped = false;
      for (let attempt = 0; attempt < 25; attempt += 1) {
        try {
          await fetch(`${cfg.base_url}/health/live`);
          await new Promise((resolve) => setTimeout(resolve, 100));
        } catch {
          serverStopped = true;
          break;
        }
      }
      expect(serverStopped).toBe(true);

      // 6. Reopen Account A's SQLite .db file truly offline and read the synced Trip cleanly.
      const adapterAOffline = await RealSqliteBridgeAdapter.open(dbAPath);
      openAdapters.push(adapterAOffline);
      expect(await adapterAOffline.integrityCheck()).toBe("ok");
      const storeAOffline = new SyncStore(adapterAOffline);
      const offlineTrips = await storeAOffline.listVisibleTrips();
      expect(offlineTrips).toEqual(
        expect.arrayContaining([
          expect.objectContaining({
            id: tripId,
            title: "ARCH-01 Walking Skeleton Trip",
            destination: "Kyoto, Japan",
            version: 1,
            syncBadge: "Synced",
          }),
        ])
      );
      await adapterAOffline.closeAsync();
    } finally {
      for (const adapter of openAdapters) {
        await adapter.closeAsync();
      }
      fs.rmSync(tempDir, { recursive: true, force: true });
    }
  }, 30000);
});
