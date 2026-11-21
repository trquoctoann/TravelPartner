import createClient from "openapi-fetch";

import type { components, paths } from "@contracts/generated/openapi";

import type { TokenStore } from "../security/tokenStore";
import {
  ApiProblemError,
  ApiTransportError,
  isCurrentPrincipalPayload,
  isLivenessPayload,
  isReadinessPayload,
  mapErrorResponseToApiError,
} from "./errors";

export interface VerifiedPrincipal {
  readonly issuer: string;
  readonly subject: string;
  readonly scopes: readonly string[];
}

export interface BackendStatusSnapshot {
  readonly live: boolean;
  readonly dataReady: boolean;
  readonly livenessRequestId?: string;
  readonly readinessRequestId?: string;
  readonly readinessProblem?: ApiProblemError;
  readonly transportError?: ApiTransportError;
}

export interface TravelPartnerApiClientOptions {
  readonly baseUrl: string;
  readonly tokenStore: TokenStore;
  readonly timeoutMs?: number;
  readonly fetchImpl?: typeof fetch;
  readonly correlationIdFactory?: () => string;
}

export interface TravelPartnerApiClient {
  checkLiveness(): Promise<{ status: "alive"; requestId?: string }>;
  checkReadiness(): Promise<{ status: "ready"; requestId?: string }>;
  checkBackendStatus(): Promise<BackendStatusSnapshot>;
  getCurrentPrincipal(): Promise<VerifiedPrincipal>;
}

const CORRELATION_ID_RE = /^[A-Za-z0-9._-]{1,64}$/;

function defaultCorrelationId(): string {
  const rand = Math.random().toString(36).slice(2, 10);
  return `mob-${Date.now().toString(36)}-${rand}`;
}

function mapPrincipalDto(dto: components["schemas"]["CurrentPrincipalResponse"]): VerifiedPrincipal {
  return {
    issuer: dto.issuer,
    subject: dto.subject,
    scopes: [...dto.scopes],
  };
}

interface RawOpenApiResult {
  readonly data?: unknown;
  readonly error?: unknown;
  readonly response: Response;
}

async function executeValidatedCall<T>(
  operation: () => Promise<RawOpenApiResult>,
  validator: (value: unknown) => value is T,
  endpointLabel: string
): Promise<{ readonly data: T; readonly response: Response }> {
  let result: RawOpenApiResult;
  try {
    result = await operation();
  } catch (error) {
    if (error instanceof ApiTransportError || error instanceof ApiProblemError) {
      throw error;
    }
    // Malformed bodies (e.g., HTML returned with HTTP 200) cause openapi-fetch JSON parsing to throw.
    throw new ApiTransportError(
      "UNEXPECTED_RESPONSE",
      `Backend returned a malformed or non-JSON response for ${endpointLabel}.`
    );
  }

  const { data, error, response } = result;
  if (!response.ok) {
    throw mapErrorResponseToApiError(error, response);
  }
  if (!validator(data)) {
    throw new ApiTransportError(
      "UNEXPECTED_RESPONSE",
      `Backend returned HTTP ${response.status} with an invalid payload shape for ${endpointLabel}.`,
      {
        status: response.status,
        requestId: response.headers.get("x-request-id") ?? undefined,
      }
    );
  }
  return { data, response };
}

export function createTravelPartnerApiClient(
  options: TravelPartnerApiClientOptions
): TravelPartnerApiClient {
  const timeoutMs = options.timeoutMs ?? 5000;
  const baseFetch = options.fetchImpl ?? globalThis.fetch;
  const makeCorrelationId = options.correlationIdFactory ?? defaultCorrelationId;

  const timedFetch: typeof fetch = async (input, init) => {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    const headers = new Headers(input instanceof Request ? input.headers : undefined);
    if (init?.headers) {
      new Headers(init.headers).forEach((value: string, key: string) => {
        headers.set(key, value);
      });
    }
    const correlationId = makeCorrelationId();
    if (CORRELATION_ID_RE.test(correlationId) && !headers.has("X-Correlation-ID")) {
      headers.set("X-Correlation-ID", correlationId);
    }

    try {
      return await baseFetch(input, {
        ...init,
        headers,
        signal: init?.signal ?? controller.signal,
      });
    } catch (error) {
      if (error instanceof Error && error.name === "AbortError") {
        throw new ApiTransportError("REQUEST_TIMEOUT", "Request to TravelPartner API timed out.");
      }
      throw new ApiTransportError(
        "NETWORK_OFFLINE",
        "Unable to reach TravelPartner API. Check your network connection."
      );
    } finally {
      clearTimeout(timer);
    }
  };

  const client = createClient<paths>({
    baseUrl: options.baseUrl,
    fetch: timedFetch,
  });

  async function checkLiveness(): Promise<{ status: "alive"; requestId?: string }> {
    const { data, response } = await executeValidatedCall(
      () => client.GET("/health/live"),
      isLivenessPayload,
      "/health/live"
    );
    return {
      status: data.status,
      requestId: response.headers.get("x-request-id") ?? undefined,
    };
  }

  async function checkReadiness(): Promise<{ status: "ready"; requestId?: string }> {
    const { data, response } = await executeValidatedCall(
      () => client.GET("/health/ready"),
      isReadinessPayload,
      "/health/ready"
    );
    return {
      status: data.status,
      requestId: response.headers.get("x-request-id") ?? undefined,
    };
  }

  async function checkBackendStatus(): Promise<BackendStatusSnapshot> {
    let live = false;
    let livenessRequestId: string | undefined;
    try {
      const liveResp = await checkLiveness();
      live = liveResp.status === "alive";
      livenessRequestId = liveResp.requestId;
    } catch (error) {
      if (error instanceof ApiTransportError) {
        return { live: false, dataReady: false, transportError: error };
      }
      if (error instanceof ApiProblemError) {
        return { live: false, dataReady: false, readinessProblem: error };
      }
      throw error;
    }

    // Liveness alone never indicates data readiness; mobile must require 200 from /health/ready.
    try {
      const readyResp = await checkReadiness();
      return {
        live,
        dataReady: readyResp.status === "ready",
        livenessRequestId,
        readinessRequestId: readyResp.requestId,
      };
    } catch (error) {
      if (error instanceof ApiProblemError) {
        return {
          live,
          dataReady: false,
          livenessRequestId,
          readinessRequestId: error.requestId,
          readinessProblem: error,
        };
      }
      if (error instanceof ApiTransportError) {
        return {
          live,
          dataReady: false,
          livenessRequestId,
          transportError: error,
        };
      }
      throw error;
    }
  }

  async function getCurrentPrincipal(): Promise<VerifiedPrincipal> {
    const accessToken = await options.tokenStore.getAccessToken();
    const headers: Record<string, string> = {};
    if (accessToken) {
      headers.Authorization = `Bearer ${accessToken}`;
    }

    const { data } = await executeValidatedCall(
      () => client.GET("/api/v1/me", { headers }),
      isCurrentPrincipalPayload,
      "/api/v1/me"
    );
    return mapPrincipalDto(data);
  }

  return {
    checkLiveness,
    checkReadiness,
    checkBackendStatus,
    getCurrentPrincipal,
  };
}
