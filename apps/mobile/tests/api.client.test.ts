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
});
