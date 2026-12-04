import path from "node:path";
import vm from "node:vm";
import { transformFileSync } from "@babel/core";

import { loadMobileConfig } from "@/bootstrap/config";
import { createTravelPartnerApiClient } from "@/platform/api/client";
import { ApiProblemError, ApiTransportError } from "@/platform/api/errors";
import { InMemoryTokenStore } from "@/platform/security/tokenStore";

function jsonResponse(
  status: number,
  body: unknown,
  headers: Record<string, string> = {}
): Response {
  const isProblem = status >= 400;
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": isProblem ? "application/problem+json" : "application/json",
      ...headers,
    },
  });
}

describe("loadMobileConfig", () => {
  it("allows local loopback HTTP defaults and rejects insecure HTTP outside local", () => {
    const localCfg = loadMobileConfig({});
    expect(localCfg.environment).toBe("local");
    expect(localCfg.apiBaseUrl).toBe("http://127.0.0.1:8000");

    expect(() =>
      loadMobileConfig({
        EXPO_PUBLIC_ENVIRONMENT: "production",
        EXPO_PUBLIC_API_BASE_URL: "http://api.travelpartner.example",
      })
    ).toThrow("HTTPS");

    expect(() =>
      loadMobileConfig({
        EXPO_PUBLIC_ENVIRONMENT: "local",
        EXPO_PUBLIC_API_BASE_URL: "http://user:pass@127.0.0.1:8000",
      })
    ).toThrow("credentials");

    const prodCfg = loadMobileConfig({
      EXPO_PUBLIC_ENVIRONMENT: "production",
      EXPO_PUBLIC_API_BASE_URL: "https://api.travelpartner.example/",
      EXPO_PUBLIC_AUTH_BASE_URL: "https://proj.supabase.co/auth/v1/",
      EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY: "sb_publishable_example_key",
    });
    expect(prodCfg.apiBaseUrl).toBe("https://api.travelpartner.example");
    expect(prodCfg.authBaseUrl).toBe("https://proj.supabase.co/auth/v1");
    expect(prodCfg.authPublishableKey).toBe("sb_publishable_example_key");
    expect(prodCfg.authRedirectUrl).toBe("travelpartner://auth/callback");
  });

  it("inlines EXPO_PUBLIC_* values under Expo production Babel transform", () => {
    const prevEnv = {
      NODE_ENV: process.env.NODE_ENV,
      EXPO_PUBLIC_ENVIRONMENT: process.env.EXPO_PUBLIC_ENVIRONMENT,
      EXPO_PUBLIC_API_BASE_URL: process.env.EXPO_PUBLIC_API_BASE_URL,
      EXPO_PUBLIC_AUTH_BASE_URL: process.env.EXPO_PUBLIC_AUTH_BASE_URL,
      EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY: process.env.EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY,
      EXPO_PUBLIC_AUTH_REDIRECT_URL: process.env.EXPO_PUBLIC_AUTH_REDIRECT_URL,
      EXPO_PUBLIC_HTTP_TIMEOUT_MS: process.env.EXPO_PUBLIC_HTTP_TIMEOUT_MS,
    };

    try {
      process.env.NODE_ENV = "production";
      process.env.EXPO_PUBLIC_ENVIRONMENT = "production";
      process.env.EXPO_PUBLIC_API_BASE_URL = "https://api.travelpartner.example";
      process.env.EXPO_PUBLIC_AUTH_BASE_URL = "https://proj.supabase.co/auth/v1";
      process.env.EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY = "sb_publishable_prod_key";
      process.env.EXPO_PUBLIC_AUTH_REDIRECT_URL = "travelpartner://auth/callback";
      process.env.EXPO_PUBLIC_HTTP_TIMEOUT_MS = "8500";

      const configPath = path.resolve(__dirname, "..", "src", "bootstrap", "config.ts");
      const transformed = transformFileSync(configPath, {
        cwd: path.resolve(__dirname, ".."),
        presets: [["babel-preset-expo", { jsxRuntime: "automatic" }]],
        babelrc: false,
        configFile: false,
      });

      expect(transformed?.code).toBeTruthy();
      // Execute transformed code with an empty process.env so values can only come from inlining.
      const moduleExports: Record<string, unknown> = {};
      const sandbox = {
        exports: moduleExports,
        module: { exports: moduleExports },
        process: { env: {} },
        URL,
      };
      vm.runInNewContext(transformed?.code ?? "", sandbox);
      const loadConfig = (sandbox.module.exports as { loadMobileConfig: () => unknown })
        .loadMobileConfig;

      expect(loadConfig()).toEqual({
        environment: "production",
        apiBaseUrl: "https://api.travelpartner.example",
        authBaseUrl: "https://proj.supabase.co/auth/v1",
        authPublishableKey: "sb_publishable_prod_key",
        authRedirectUrl: "travelpartner://auth/callback",
        requestTimeoutMs: 8500,
      });
    } finally {
      for (const [key, value] of Object.entries(prevEnv)) {
        if (value === undefined) {
          delete process.env[key];
        } else {
          process.env[key] = value;
        }
      }
    }
  });
});

describe("TravelPartner generated OpenAPI client", () => {
  it("never reports dataReady when /health/live succeeds but /health/ready returns 503", async () => {
    const fetchMock = jest.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      if (url.endsWith("/health/live")) {
        return jsonResponse(200, { status: "alive" }, { "x-request-id": "req-live-1" });
      }
      if (url.endsWith("/health/ready")) {
        return jsonResponse(
          503,
          {
            type: "urn:travel-partner:problem:readiness-unwired",
            title: "Readiness Unwired",
            status: 503,
            detail: "Database readiness checks are disabled.",
            instance: "urn:travel-partner:occurrence:req-ready-1",
            code: "READINESS_UNWIRED",
            request_id: "req-ready-1",
          },
          { "x-request-id": "req-ready-1" }
        );
      }
      throw new Error(`Unexpected URL: ${url}`);
    }) as unknown as typeof fetch;

    const client = createTravelPartnerApiClient({
      baseUrl: "http://127.0.0.1:8000",
      tokenStore: new InMemoryTokenStore(),
      fetchImpl: fetchMock,
      correlationIdFactory: () => "corr-health-1",
    });

    const snapshot = await client.checkBackendStatus();
    expect(snapshot.live).toBe(true);
    expect(snapshot.dataReady).toBe(false);
    expect(snapshot.readinessProblem).toBeInstanceOf(ApiProblemError);
    expect(snapshot.readinessProblem?.code).toBe("READINESS_UNWIRED");
    expect(snapshot.readinessProblem?.requestId).toBe("req-ready-1");
  });

  it("marks dataReady true only when /health/ready returns 200 ready", async () => {
    const fetchMock = jest.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      if (url.endsWith("/health/live")) {
        return jsonResponse(200, { status: "alive" }, { "x-request-id": "req-live-2" });
      }
      return jsonResponse(200, { status: "ready" }, { "x-request-id": "req-ready-2" });
    }) as unknown as typeof fetch;

    const client = createTravelPartnerApiClient({
      baseUrl: "http://127.0.0.1:8000",
      tokenStore: new InMemoryTokenStore(),
      fetchImpl: fetchMock,
    });

    const snapshot = await client.checkBackendStatus();
    expect(snapshot.live).toBe(true);
    expect(snapshot.dataReady).toBe(true);
    expect(snapshot.readinessRequestId).toBe("req-ready-2");
  });

  it("injects Bearer token and X-Correlation-ID on /api/v1/me and maps verified claims", async () => {
    let seenAuthHeader: string | null = null;
    let seenCorrelationHeader: string | null = null;

    const fetchMock = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const headers = new Headers(init?.headers ?? (input instanceof Request ? input.headers : undefined));
      seenAuthHeader = headers.get("authorization");
      seenCorrelationHeader = headers.get("x-correlation-id");
      return jsonResponse(200, {
        issuer: "https://auth.travelpartner.example",
        subject: "user-sub-42",
        scopes: ["trips:read", "trips:write"],
      });
    }) as unknown as typeof fetch;

    const client = createTravelPartnerApiClient({
      baseUrl: "http://127.0.0.1:8000",
      tokenStore: new InMemoryTokenStore("eyJ.synthetic.token"),
      fetchImpl: fetchMock,
      correlationIdFactory: () => "corr-me-42",
    });

    const principal = await client.getCurrentPrincipal();
    expect(seenAuthHeader).toBe("Bearer eyJ.synthetic.token");
    expect(seenCorrelationHeader).toBe("corr-me-42");
    expect(principal).toEqual({
      issuer: "https://auth.travelpartner.example",
      subject: "user-sub-42",
      scopes: ["trips:read", "trips:write"],
    });
  });

  it("maps 401, 422 validation issues, and 503 RFC 9457 Problem Details into ApiProblemError", async () => {
    const fetch503 = jest.fn(async () =>
      jsonResponse(503, {
        type: "urn:travel-partner:problem:auth-not-configured",
        title: "Authentication Not Configured",
        status: 503,
        detail: "Authentication is disabled in this environment.",
        instance: "urn:travel-partner:occurrence:req-auth-503",
        code: "AUTH_NOT_CONFIGURED",
        request_id: "req-auth-503",
      })
    ) as unknown as typeof fetch;

    const client503 = createTravelPartnerApiClient({
      baseUrl: "http://127.0.0.1:8000",
      tokenStore: new InMemoryTokenStore(),
      fetchImpl: fetch503,
    });

    await expect(client503.getCurrentPrincipal()).rejects.toMatchObject({
      name: "ApiProblemError",
      code: "AUTH_NOT_CONFIGURED",
      status: 503,
      requestId: "req-auth-503",
    });

    const fetch401 = jest.fn(async () =>
      jsonResponse(401, {
        type: "urn:travel-partner:problem:unauthenticated",
        title: "Unauthenticated",
        status: 401,
        detail: "Bearer token is invalid or expired.",
        instance: "urn:travel-partner:occurrence:req-auth-401",
        code: "UNAUTHENTICATED",
        request_id: "req-auth-401",
      })
    ) as unknown as typeof fetch;

    const client401 = createTravelPartnerApiClient({
      baseUrl: "http://127.0.0.1:8000",
      tokenStore: new InMemoryTokenStore("expired.token"),
      fetchImpl: fetch401,
    });

    await expect(client401.getCurrentPrincipal()).rejects.toMatchObject({
      name: "ApiProblemError",
      code: "UNAUTHENTICATED",
      status: 401,
      requestId: "req-auth-401",
    });

    const fetch422 = jest.fn(async () =>
      jsonResponse(422, {
        type: "urn:travel-partner:problem:validation-error",
        title: "Validation Error",
        status: 422,
        detail: "Validation failed.",
        instance: "urn:travel-partner:occurrence:req-422",
        code: "VALIDATION_ERROR",
        request_id: "req-422",
        errors: [{ field: "currency", code: "value_error", message: "Unsupported currency." }],
      })
    ) as unknown as typeof fetch;

    const client422 = createTravelPartnerApiClient({
      baseUrl: "http://127.0.0.1:8000",
      tokenStore: new InMemoryTokenStore(),
      fetchImpl: fetch422,
    });

    await expect(client422.getCurrentPrincipal()).rejects.toMatchObject({
      name: "ApiProblemError",
      code: "VALIDATION_ERROR",
      status: 422,
      issues: [{ field: "currency", code: "value_error", message: "Unsupported currency." }],
    });
  });

  it("maps network outages, timeouts, and malformed responses into ApiTransportError", async () => {
    const offlineFetch = jest.fn(async () => {
      throw new TypeError("Network request failed");
    }) as unknown as typeof fetch;

    const offlineClient = createTravelPartnerApiClient({
      baseUrl: "http://127.0.0.1:8000",
      tokenStore: new InMemoryTokenStore(),
      fetchImpl: offlineFetch,
    });

    const snapshot = await offlineClient.checkBackendStatus();
    expect(snapshot.live).toBe(false);
    expect(snapshot.dataReady).toBe(false);
    expect(snapshot.transportError).toBeInstanceOf(ApiTransportError);
    expect(snapshot.transportError?.kind).toBe("NETWORK_OFFLINE");

    const timeoutFetch = jest.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      return await new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => {
          const err = new Error("Aborted");
          err.name = "AbortError";
          reject(err);
        });
      });
    }) as unknown as typeof fetch;

    const timeoutClient = createTravelPartnerApiClient({
      baseUrl: "http://127.0.0.1:8000",
      tokenStore: new InMemoryTokenStore(),
      fetchImpl: timeoutFetch,
      timeoutMs: 25,
    });

    await expect(timeoutClient.getCurrentPrincipal()).rejects.toMatchObject({
      name: "ApiTransportError",
      kind: "REQUEST_TIMEOUT",
    });

    const badJsonFetch = jest.fn(
      async () => new Response("gateway error", { status: 502 })
    ) as unknown as typeof fetch;
    const badClient = createTravelPartnerApiClient({
      baseUrl: "http://127.0.0.1:8000",
      tokenStore: new InMemoryTokenStore(),
      fetchImpl: badJsonFetch,
    });

    await expect(badClient.getCurrentPrincipal()).rejects.toMatchObject({
      name: "ApiTransportError",
      kind: "UNEXPECTED_RESPONSE",
      status: 502,
    });
  });

  it("maps HTTP 200 HTML bodies and invalid JSON shapes to UNEXPECTED_RESPONSE", async () => {
    const html200Fetch = jest.fn(
      async () =>
        new Response("<html><body>Captive portal</body></html>", {
          status: 200,
          headers: { "Content-Type": "text/html" },
        })
    ) as unknown as typeof fetch;

    const htmlClient = createTravelPartnerApiClient({
      baseUrl: "http://127.0.0.1:8000",
      tokenStore: new InMemoryTokenStore("token"),
      fetchImpl: html200Fetch,
    });

    await expect(htmlClient.getCurrentPrincipal()).rejects.toMatchObject({
      name: "ApiTransportError",
      kind: "UNEXPECTED_RESPONSE",
    });

    const htmlStatus = await htmlClient.checkBackendStatus();
    expect(htmlStatus.live).toBe(false);
    expect(htmlStatus.dataReady).toBe(false);
    expect(htmlStatus.transportError).toBeInstanceOf(ApiTransportError);
    expect(htmlStatus.transportError?.kind).toBe("UNEXPECTED_RESPONSE");

    const invalidShapeFetch = jest.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      if (url.endsWith("/health/live")) {
        return jsonResponse(200, { status: "alive" });
      }
      if (url.endsWith("/health/ready")) {
        return jsonResponse(200, { status: "not-ready-string" });
      }
      return jsonResponse(200, { issuer: 123, subject: null, scopes: "not-an-array" });
    }) as unknown as typeof fetch;

    const shapeClient = createTravelPartnerApiClient({
      baseUrl: "http://127.0.0.1:8000",
      tokenStore: new InMemoryTokenStore("token"),
      fetchImpl: invalidShapeFetch,
    });

    await expect(shapeClient.getCurrentPrincipal()).rejects.toMatchObject({
      name: "ApiTransportError",
      kind: "UNEXPECTED_RESPONSE",
      status: 200,
    });

    const badReadyStatus = await shapeClient.checkBackendStatus();
    expect(badReadyStatus.live).toBe(true);
    expect(badReadyStatus.dataReady).toBe(false);
    expect(badReadyStatus.transportError?.kind).toBe("UNEXPECTED_RESPONSE");
  });

  it("enforces auth config HTTPS, publishable key, and redirect URL validation outside local", () => {
    const b64url = (obj: Record<string, unknown>): string =>
      Buffer.from(JSON.stringify(obj), "utf8").toString("base64url");
    const makeLegacySupabaseJwt = (role: string): string =>
      `${b64url({ alg: "HS256", typ: "JWT" })}.${b64url({
        iss: "supabase",
        ref: "projref",
        role,
        iat: 1_700_000_000,
        exp: 2_000_000_000,
      })}.synthetic_sig`;

    const legacyAnonJwt = makeLegacySupabaseJwt("anon");
    const legacyServiceRoleJwt = makeLegacySupabaseJwt("service_role");
    const legacyAdminJwt = makeLegacySupabaseJwt("supabase_admin");
    const userSessionJwt = makeLegacySupabaseJwt("authenticated");
    // Confirm the encoded service_role JWT does not contain literal "service_role".
    expect(legacyServiceRoleJwt.toLowerCase()).not.toContain("service_role");

    expect(() =>
      loadMobileConfig({
        EXPO_PUBLIC_ENVIRONMENT: "staging",
        EXPO_PUBLIC_API_BASE_URL: "https://api.travelpartner.example",
        EXPO_PUBLIC_AUTH_BASE_URL: "http://proj.supabase.co/auth/v1",
        EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY: "sb_publishable_valid_key_01",
      })
    ).toThrow("HTTPS");

    expect(() =>
      loadMobileConfig({
        EXPO_PUBLIC_ENVIRONMENT: "production",
        EXPO_PUBLIC_API_BASE_URL: "https://api.travelpartner.example",
        EXPO_PUBLIC_AUTH_BASE_URL: "https://proj.supabase.co/auth/v1",
        EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY: "",
      })
    ).toThrow("EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY");

    // Valid modern publishable key and legacy anon JWT succeed in production.
    expect(
      loadMobileConfig({
        EXPO_PUBLIC_ENVIRONMENT: "production",
        EXPO_PUBLIC_API_BASE_URL: "https://api.travelpartner.example",
        EXPO_PUBLIC_AUTH_BASE_URL: "https://proj.supabase.co/auth/v1",
        EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY: legacyAnonJwt,
      }).authPublishableKey
    ).toBe(legacyAnonJwt);

    // Reject privileged keys (sb_secret_*, legacy service_role JWT, admin/authenticated JWTs,
    // malformed JWTs, and local stub key outside local) across environments.
    const rejectedInAllEnvs = [
      "sb_secret_1234567890abcdef",
      "SB_SECRET_UPPER_12345678",
      legacyServiceRoleJwt,
      legacyAdminJwt,
      userSessionJwt,
      "eyJhbGciOiJIUzI1NiJ9.not-json-payload.sig",
      "arbitrary-opaque-non-publishable-key",
    ];
    for (const envName of ["local", "staging", "production"] as const) {
      for (const badKey of rejectedInAllEnvs) {
        expect(() =>
          loadMobileConfig({
            EXPO_PUBLIC_ENVIRONMENT: envName,
            EXPO_PUBLIC_API_BASE_URL:
              envName === "local" ? "http://127.0.0.1:8000" : "https://api.travelpartner.example",
            EXPO_PUBLIC_AUTH_BASE_URL:
              envName === "local"
                ? "http://127.0.0.1:8001/auth/v1"
                : "https://proj.supabase.co/auth/v1",
            EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY: badKey,
          })
        ).toThrow("EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY");
      }
    }

    // Local stub key is allowed strictly in local and rejected in staging/production.
    expect(() =>
      loadMobileConfig({
        EXPO_PUBLIC_ENVIRONMENT: "production",
        EXPO_PUBLIC_API_BASE_URL: "https://api.travelpartner.example",
        EXPO_PUBLIC_AUTH_BASE_URL: "https://proj.supabase.co/auth/v1",
        EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY: "local-dev-publishable-key",
      })
    ).toThrow("EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY");

    expect(() =>
      loadMobileConfig({
        EXPO_PUBLIC_ENVIRONMENT: "local",
        EXPO_PUBLIC_AUTH_REDIRECT_URL: "http://insecure.example/callback",
      })
    ).toThrow("EXPO_PUBLIC_AUTH_REDIRECT_URL");

    // Build-time Expo/Babel guard MUST reject privileged keys BEFORE Babel transforms/bundles.
    // Use bracket access on `env` so `babel-preset-expo` does not inline `process.env.EXPO_PUBLIC_*`
    // inside this test's own setup/cleanup statements.
    const env = process.env as Record<string, string | undefined>;
    const keyName = "EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY";
    const envName = "EXPO_PUBLIC_ENVIRONMENT";
    const extraName = "EXPO_PUBLIC_ACCIDENTAL_SECRET";
    const prevKey = env[keyName];
    const prevEnv = env[envName];
    const prevExtra = env[extraName];
    const configPath = path.resolve(__dirname, "..", "src", "bootstrap", "config.ts");
    const babelConfigPath = path.resolve(__dirname, "..", "babel.config.js");
    try {
      for (const privileged of ["sb_secret_build_time_leak_1234", legacyServiceRoleJwt]) {
        env[envName] = "production";
        env[keyName] = privileged;
        expect(() =>
          transformFileSync(configPath, {
            cwd: path.resolve(__dirname, ".."),
            configFile: babelConfigPath,
            babelrc: false,
          })
        ).toThrow(/EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY|privileged Supabase/i);
      }

      // Privileged key accidentally placed in another EXPO_PUBLIC_* variable is also blocked!
      delete env[keyName];
      env[extraName] = legacyServiceRoleJwt;
      expect(() =>
        transformFileSync(configPath, {
          cwd: path.resolve(__dirname, ".."),
          configFile: babelConfigPath,
          babelrc: false,
        })
      ).toThrow(/privileged Supabase JWT/i);

      // Valid sb_publishable_* and legacy anon JWT pass Babel bundling cleanly.
      delete env[extraName];
      env[keyName] = legacyAnonJwt;
      const okTransformed = transformFileSync(configPath, {
        cwd: path.resolve(__dirname, ".."),
        configFile: babelConfigPath,
        babelrc: false,
      });
      expect(okTransformed?.code).toBeTruthy();
    } finally {
      if (prevKey === undefined) delete env[keyName];
      else env[keyName] = prevKey;
      if (prevEnv === undefined) delete env[envName];
      else env[envName] = prevEnv;
      if (prevExtra === undefined) delete env[extraName];
      else env[extraName] = prevExtra;
    }
  });

  it("maps extended RFC 9457 Problem Details fields and Retry-After headers into ApiProblemError", async () => {
    const mkClient = (status: number, body: Record<string, unknown>, headers?: Record<string, string>) =>
      createTravelPartnerApiClient({
        baseUrl: "http://127.0.0.1:8000",
        tokenStore: new InMemoryTokenStore("eyJ.tok.1"),
        fetchImpl: jest.fn(async () => jsonResponse(status, body, headers)) as unknown as typeof fetch,
      });

    // 401 SESSION_REVOKED
    await expect(
      mkClient(401, {
        type: "urn:travel-partner:problem:session-revoked",
        title: "Session Revoked",
        status: 401,
        detail: "Session has been revoked.",
        instance: "urn:travel-partner:occurrence:req-rev",
        code: "SESSION_REVOKED",
        request_id: "req-rev",
        session_revoked: true,
      }).checkAccountSessionStatus("eyJ.expired.tok")
    ).rejects.toMatchObject({
      name: "ApiProblemError",
      code: "SESSION_REVOKED",
      status: 401,
      sessionRevoked: true,
    });

    // 409 IDEMPOTENCY_IN_PROGRESS + Retry-After: 1
    await expect(
      mkClient(
        409,
        {
          type: "urn:travel-partner:problem:idempotency-in-progress",
          title: "Idempotency In Progress",
          status: 409,
          detail: "Operation already in flight.",
          instance: "urn:travel-partner:occurrence:req-inprog",
          code: "IDEMPOTENCY_IN_PROGRESS",
          request_id: "req-inprog",
        },
        { "Retry-After": "1" }
      ).getCurrentAccount()
    ).rejects.toMatchObject({
      code: "IDEMPOTENCY_IN_PROGRESS",
      retryAfterSeconds: 1,
    });

    // 409 VERSION_CONFLICT + server_version & server_snapshot
    await expect(
      mkClient(409, {
        type: "urn:travel-partner:problem:version-conflict",
        title: "Version Conflict",
        status: 409,
        detail: "Stale base_version.",
        instance: "urn:travel-partner:occurrence:req-vc",
        code: "VERSION_CONFLICT",
        request_id: "req-vc",
        server_version: 4,
        server_snapshot: { id: "trip-1", version: 4 },
      }).getCurrentAccount()
    ).rejects.toMatchObject({
      code: "VERSION_CONFLICT",
      serverVersion: 4,
      serverSnapshot: { id: "trip-1", version: 4 },
    });

    // 409 SYNC_OPERATION_EXPIRED + max_offline_days
    await expect(
      mkClient(409, {
        type: "urn:travel-partner:problem:sync-operation-expired",
        title: "Sync Operation Expired",
        status: 409,
        detail: "Older than 120d.",
        instance: "urn:travel-partner:occurrence:req-exp",
        code: "SYNC_OPERATION_EXPIRED",
        request_id: "req-exp",
        max_offline_days: 120,
      }).getCurrentAccount()
    ).rejects.toMatchObject({
      code: "SYNC_OPERATION_EXPIRED",
      maxOfflineDays: 120,
    });

    // 410 SYNC_CURSOR_EXPIRED + attached entitlement_events
    await expect(
      mkClient(410, {
        type: "urn:travel-partner:problem:sync-cursor-expired",
        title: "Sync Cursor Expired",
        status: 410,
        detail: "Resync required.",
        instance: "urn:travel-partner:occurrence:req-410",
        code: "SYNC_CURSOR_EXPIRED",
        request_id: "req-410",
        min_retained_cursor: "100:5",
        resync_required: true,
        next_control_cursor: "100:2",
        entitlement_events: [
          {
            control_seq: 2,
            control_cursor: "100:2",
            scope_id: "trip:t1",
            scope_version: 2,
            key_epoch: 1,
            status: "REVOKED",
            occurred_at: "2026-12-04T10:00:00Z",
          },
        ],
      }).pullSyncChanges({ cursor: "0:0" })
    ).rejects.toMatchObject({
      code: "SYNC_CURSOR_EXPIRED",
      status: 410,
      minRetainedCursor: "100:5",
      resyncRequired: true,
      nextControlCursor: "100:2",
      entitlementEvents: [{ scope_id: "trip:t1", status: "REVOKED" }],
    });

    // 426 SYNC_PROTOCOL_UNSUPPORTED + supported_versions
    await expect(
      mkClient(426, {
        type: "urn:travel-partner:problem:sync-protocol-unsupported",
        title: "Upgrade Required",
        status: 426,
        detail: "Unsupported protocol.",
        instance: "urn:travel-partner:occurrence:req-426",
        code: "SYNC_PROTOCOL_UNSUPPORTED",
        request_id: "req-426",
        supported_versions: [1],
      }).getSyncSnapshot({ protocolVersion: 99 })
    ).rejects.toMatchObject({
      code: "SYNC_PROTOCOL_UNSUPPORTED",
      status: 426,
      supportedVersions: [1],
    });
  });

  it("executes all R1.0 account, trip, and sync endpoints cleanly without X-Device-ID or apikey headers", async () => {
    const sampleTrip = {
      id: "11111111-1111-4111-8111-111111111111",
      scope_id: "trip:11111111-1111-4111-8111-111111111111",
      mode: "SOLO" as const,
      status: "EXPLORING" as const,
      title: "Đà Nẵng Solo",
      destination_summary: "Đà Nẵng, Vietnam",
      notes: "",
      base_currency: "VND",
      currency_registry_version: "iso4217-subset/v1",
      expected_travelers: 1,
      version: 1,
      deleted_at: null,
      created_at: "2026-12-04T10:00:00Z",
      updated_at: "2026-12-04T10:00:00Z",
    };
    const sampleAccount = {
      account_id: "22222222-2222-4222-8222-222222222222",
      display_name: "Minh",
      preferred_locale: "en",
      preferred_currency: "VND",
      home_timezone: "Asia/Ho_Chi_Minh",
      status: "ACTIVE" as const,
      session_epoch: 1,
      current_session_id: "33333333-3333-4333-8333-333333333333",
      version: 1,
      created_at: "2026-12-04T10:00:00Z",
      updated_at: "2026-12-04T10:00:00Z",
    };

    const seenHeaders: Headers[] = [];
    const fetchMock = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      const method = init?.method ?? (input instanceof Request ? input.method : "GET");
      const headers = new Headers(init?.headers ?? (input instanceof Request ? input.headers : undefined));
      seenHeaders.push(headers);

      if (url.endsWith("/api/v1/account/bootstrap")) {
        return jsonResponse(201, { ...sampleAccount, created: true });
      }
      if (url.endsWith("/api/v1/account/session-status")) {
        expect(headers.get("authorization")).toBe("Bearer eyJ.expired.override");
        return jsonResponse(200, { session_status: "EXPIRED_NOT_REVOKED" });
      }
      if (url.endsWith("/api/v1/account") && method === "GET") {
        return jsonResponse(200, sampleAccount);
      }
      if (url.endsWith("/api/v1/account") && method === "PATCH") {
        return jsonResponse(200, { ...sampleAccount, version: 2, display_name: "Minh v2" });
      }
      if (url.endsWith("/api/v1/account/sessions")) {
        return jsonResponse(200, {
          sessions: [
            {
              id: sampleAccount.current_session_id,
              device_id: "dev-1",
              device_label: "Redmi",
              status: "ACTIVE",
              is_current: true,
              last_seen_at: "2026-12-04T10:00:00Z",
              revoked_at: null,
              created_at: "2026-12-04T10:00:00Z",
            },
          ],
        });
      }
      if (url.endsWith("/api/v1/account/sessions/current/revoke") || url.includes("/revoke")) {
        if (url.endsWith("/revoke-all")) {
          return jsonResponse(200, {
            session_epoch: 2,
            revoked_before_utc: "2026-12-04T10:05:00Z",
            revoked_count: 1,
          });
        }
        return jsonResponse(200, {
          session_id: sampleAccount.current_session_id,
          status: "REVOKED",
          revoked_at: "2026-12-04T10:05:00Z",
        });
      }
      if (url.includes("/api/v1/trips/")) {
        return jsonResponse(200, sampleTrip);
      }
      if (url.includes("/api/v1/trips")) {
        return jsonResponse(200, { items: [sampleTrip], has_more: false, next_cursor: null });
      }
      if (url.endsWith("/api/v1/sync/commands")) {
        return jsonResponse(201, {
          operation_id: "op-1",
          replayed: false,
          entity_id: sampleTrip.id,
          scope_id: sampleTrip.scope_id,
          version: 1,
          change_seq: 1,
          deleted_at: null,
          server_trip: sampleTrip,
          applied_at: "2026-12-04T10:00:00Z",
        });
      }
      if (url.includes("/api/v1/sync/changes")) {
        return jsonResponse(200, {
          protocol_version: 1,
          entitlement_events: [],
          next_control_cursor: "0:0",
          changes: [],
          next_cursor: "0:0",
          has_more: false,
          server_time: "2026-12-04T10:00:00Z",
        });
      }
      if (url.includes("/api/v1/sync/snapshot")) {
        return jsonResponse(200, {
          protocol_version: 1,
          snapshot_cursor: "0:0",
          latest_control_cursor: "0:0",
          authorized_scopes: [],
          items: [sampleTrip],
          tombstones: [],
          checksum_sha256: "a".repeat(64),
          generated_at: "2026-12-04T10:00:00Z",
        });
      }
      throw new Error(`Unhandled ${method} ${url}`);
    }) as unknown as typeof fetch;

    const api = createTravelPartnerApiClient({
      baseUrl: "http://127.0.0.1:8000",
      tokenStore: new InMemoryTokenStore("eyJ.live.jwt"),
      fetchImpl: fetchMock,
    });

    expect((await api.bootstrapAccount({ device_id: "dev-1" })).created).toBe(true);
    expect((await api.checkAccountSessionStatus("eyJ.expired.override")).session_status).toBe(
      "EXPIRED_NOT_REVOKED"
    );
    expect((await api.getCurrentAccount()).account_id).toBe(sampleAccount.account_id);
    expect((await api.updateCurrentAccount({ expected_version: 1, display_name: "Minh v2" })).version).toBe(2);
    expect((await api.listAccountSessions()).sessions).toHaveLength(1);
    expect((await api.revokeCurrentAccountSession()).status).toBe("REVOKED");
    expect((await api.revokeAccountSession(sampleAccount.current_session_id)).status).toBe("REVOKED");
    expect((await api.revokeAllAccountSessions()).session_epoch).toBe(2);
    expect((await api.listTrips({ limit: 10 })).items).toHaveLength(1);
    expect((await api.getTrip(sampleTrip.id)).title).toBe("Đà Nẵng Solo");
    expect(
      (
        await api.executeSyncCommand({
          operation_id: "op-1",
          device_id: "dev-1",
          sync_protocol_version: 1,
          command_type: "trip.create",
          entity_id: sampleTrip.id,
          base_version: 0,
          client_created_at: "2026-12-04T10:00:00Z",
          payload: { title: "Đà Nẵng Solo", destination_summary: "Đà Nẵng, Vietnam" },
        })
      ).version
    ).toBe(1);
    expect((await api.pullSyncChanges({ cursor: "0:0", controlCursor: "0:0", limit: 50 })).has_more).toBe(false);
    expect((await api.getSyncSnapshot({ protocolVersion: 1 })).items).toHaveLength(1);

    // Zero client-controlled X-Device-ID or Supabase apikey headers ever reach FastAPI!
    for (const h of seenHeaders) {
      expect(h.has("x-device-id")).toBe(false);
      expect(h.has("apikey")).toBe(false);
      expect(h.get("authorization")).toBeTruthy();
      expect(h.get("x-correlation-id")).toBeTruthy();
    }
  });
});
