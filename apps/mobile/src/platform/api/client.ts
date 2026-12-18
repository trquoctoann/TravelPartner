import createClient from "openapi-fetch";

import type { components, paths } from "@contracts/generated/openapi";

import type { TokenStore } from "../security/tokenStore";
import {
  type AccountProfileResponseDto,
  type AccountSessionListResponseDto,
  ApiProblemError,
  ApiTransportError,
  type BootstrapAccountRequestDto,
  type BootstrapAccountResponseDto,
  type CandidateRouteImpactPreviewResponseDto,
  type DisruptionRecoveryPreviewResponseDto,
  type ExecuteSyncCommandRequestDto,
  type ExecutionPreviewRequestDto,
  isAccountProfilePayload,
  isAccountSessionListPayload,
  isBootstrapAccountPayload,
  isCandidateRouteImpactPreviewPayload,
  isCurrentPrincipalPayload,
  isDisruptionRecoveryPreviewPayload,
  isLivenessPayload,
  isMaterializationPreviewPayload,
  isPlaceSearchPayload,
  isReadinessPayload,
  isReverseGeocodePayload,
  isRevokeAllSessionsPayload,
  isRevokeSessionPayload,
  isRippleShiftPreviewPayload,
  isRoutingEstimatePayload,
  isSessionStatusPayload,
  isStructureImpactPreviewPayload,
  isSyncChangesPayload,
  isSyncCommandPayload,
  isSyncSnapshotPayload,
  isTransportSwitchPreviewPayload,
  isTripBookingsPayload,
  isTripBoundariesPreviewPayload,
  isTripCancelPreviewPayload,
  isTripChecklistPayload,
  isTripConflictsPayload,
  isTripListPayload,
  isTripLodgingsPayload,
  isTripPayload,
  isTripSchedulePayload,
  isTripTodayPayload,
  mapErrorResponseToApiError,
  type MaterializationPreviewResponseDto,
  type PlaceSearchResponseDto,
  type PreviewCandidateRouteStructureRequestDto,
  type PreviewMaterializeDatesRequestDto,
  type PreviewPlanStructureRequestDto,
  type ReverseGeocodeRequestDto,
  type ReverseGeocodeResponseDto,
  type RevokeAllSessionsResponseDto,
  type RevokeSessionResponseDto,
  type RippleShiftPreviewResponseDto,
  type RoutingEstimateRequestDto,
  type RoutingEstimateResponseDto,
  type SessionStatusResponseDto,
  type StructureImpactPreviewResponseDto,
  type SyncChangesResponseDto,
  type SyncCommandResponseDto,
  type SyncSnapshotResponseDto,
  type TransportSwitchPreviewResponseDto,
  type TripBookingsResponseDto,
  type TripBoundariesPreviewRequestDto,
  type TripBoundariesPreviewResponseDto,
  type TripCancelPreviewResponseDto,
  type TripChecklistResponseDto,
  type TripConflictsResponseDto,
  type TripListResponseDto,
  type TripLodgingsResponseDto,
  type TripResponseDto,
  type TripScheduleResponseDto,
  type TripTodayResponseDto,
  type UpdateAccountRequestDto,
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

export interface ListTripsQuery {
  readonly limit?: number;
  readonly cursor?: string;
}

export interface PullSyncChangesQuery {
  readonly cursor?: string;
  readonly controlCursor?: string;
  readonly limit?: number;
  readonly protocolVersion?: number;
}

export interface GetSyncSnapshotQuery {
  readonly protocolVersion?: number;
}

export interface SearchPlacesQuery {
  readonly q: string;
  readonly limit?: number;
  readonly countryBias?: string | null;
  readonly language?: string | null;
  readonly nearLat?: number | null;
  readonly nearLon?: number | null;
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
  getCurrentPrincipal(accessTokenOverride?: string): Promise<VerifiedPrincipal>;

  // R1.0-B1 Accounts & Trusted Sessions
  bootstrapAccount(
    body?: BootstrapAccountRequestDto,
    accessTokenOverride?: string
  ): Promise<BootstrapAccountResponseDto>;
  checkAccountSessionStatus(expiredAccessTokenOverride?: string): Promise<SessionStatusResponseDto>;
  getCurrentAccount(accessTokenOverride?: string): Promise<AccountProfileResponseDto>;
  updateCurrentAccount(
    body: UpdateAccountRequestDto,
    accessTokenOverride?: string
  ): Promise<AccountProfileResponseDto>;
  listAccountSessions(accessTokenOverride?: string): Promise<AccountSessionListResponseDto>;
  revokeCurrentAccountSession(accessTokenOverride?: string): Promise<RevokeSessionResponseDto>;
  revokeAccountSession(
    sessionId: string,
    accessTokenOverride?: string
  ): Promise<RevokeSessionResponseDto>;
  revokeAllAccountSessions(accessTokenOverride?: string): Promise<RevokeAllSessionsResponseDto>;

  // R1.0-B2 Solo Trips & Authoritative Sync Protocol
  listTrips(query?: ListTripsQuery, accessTokenOverride?: string): Promise<TripListResponseDto>;
  getTrip(tripId: string, accessTokenOverride?: string): Promise<TripResponseDto>;
  executeSyncCommand(
    body: ExecuteSyncCommandRequestDto,
    accessTokenOverride?: string
  ): Promise<SyncCommandResponseDto>;
  pullSyncChanges(
    query?: PullSyncChangesQuery,
    accessTokenOverride?: string
  ): Promise<SyncChangesResponseDto>;
  getSyncSnapshot(
    query?: GetSyncSnapshotQuery,
    accessTokenOverride?: string
  ): Promise<SyncSnapshotResponseDto>;

  // R1.1 Transient Online Endpoints (Search, Reverse Geocode, Routing Estimate, Phase-1 Previews)
  searchPlaces(
    query: SearchPlacesQuery,
    accessTokenOverride?: string
  ): Promise<PlaceSearchResponseDto>;
  reverseGeocodePlace(
    body: ReverseGeocodeRequestDto,
    accessTokenOverride?: string
  ): Promise<ReverseGeocodeResponseDto>;
  estimateTransitDuration(
    body: RoutingEstimateRequestDto,
    accessTokenOverride?: string
  ): Promise<RoutingEstimateResponseDto>;
  previewCandidateRouteStructureChange(
    tripId: string,
    routeId: string,
    body: PreviewCandidateRouteStructureRequestDto,
    accessTokenOverride?: string
  ): Promise<CandidateRouteImpactPreviewResponseDto>;
  previewStructureChange(
    tripId: string,
    body: PreviewPlanStructureRequestDto,
    accessTokenOverride?: string
  ): Promise<StructureImpactPreviewResponseDto>;
  previewMaterializeTripDates(
    tripId: string,
    body: PreviewMaterializeDatesRequestDto,
    accessTokenOverride?: string
  ): Promise<MaterializationPreviewResponseDto>;

  // R1.2-B2 / B3 Read & Phase-1 Execution/Lifecycle Preview Endpoints
  getTripSchedule(
    tripId: string,
    accessTokenOverride?: string
  ): Promise<TripScheduleResponseDto>;
  getTripBookings(
    tripId: string,
    accessTokenOverride?: string
  ): Promise<TripBookingsResponseDto>;
  getTripLodgings(
    tripId: string,
    accessTokenOverride?: string
  ): Promise<TripLodgingsResponseDto>;
  getTripChecklist(
    tripId: string,
    accessTokenOverride?: string
  ): Promise<TripChecklistResponseDto>;
  getTripConflicts(
    tripId: string,
    accessTokenOverride?: string
  ): Promise<TripConflictsResponseDto>;
  getTripToday(
    tripId: string,
    query?: { readonly deviceTimezone?: string },
    accessTokenOverride?: string
  ): Promise<TripTodayResponseDto>;
  previewRippleShift(
    tripId: string,
    body: ExecutionPreviewRequestDto,
    accessTokenOverride?: string
  ): Promise<RippleShiftPreviewResponseDto>;
  previewDisruptionRecovery(
    tripId: string,
    body: ExecutionPreviewRequestDto,
    accessTokenOverride?: string
  ): Promise<DisruptionRecoveryPreviewResponseDto>;
  previewTransportSwitch(
    tripId: string,
    body: ExecutionPreviewRequestDto,
    accessTokenOverride?: string
  ): Promise<TransportSwitchPreviewResponseDto>;
  previewTripCancel(
    tripId: string,
    body?: components["schemas"]["TripCancelPreviewRequest"] | null,
    accessTokenOverride?: string
  ): Promise<TripCancelPreviewResponseDto>;
  previewTripBoundaries(
    tripId: string,
    body: TripBoundariesPreviewRequestDto,
    accessTokenOverride?: string
  ): Promise<TripBoundariesPreviewResponseDto>;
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
    // Offline authority belongs to the encrypted store, never OkHttp/browser response files.
    headers.set("Cache-Control", "no-store");
    const correlationId = makeCorrelationId();
    if (CORRELATION_ID_RE.test(correlationId) && !headers.has("X-Correlation-ID")) {
      headers.set("X-Correlation-ID", correlationId);
    }

    try {
      return await baseFetch(input, {
        ...init,
        cache: "no-store",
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

  async function buildAuthHeaders(tokenOverride?: string): Promise<Record<string, string>> {
    const accessToken =
      tokenOverride !== undefined ? tokenOverride.trim() : await options.tokenStore.getAccessToken();
    const headers: Record<string, string> = {};
    if (accessToken) {
      headers.Authorization = `Bearer ${accessToken}`;
    }
    return headers;
  }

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

  async function getCurrentPrincipal(accessTokenOverride?: string): Promise<VerifiedPrincipal> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () => client.GET("/api/v1/me", { headers }),
      isCurrentPrincipalPayload,
      "/api/v1/me"
    );
    return mapPrincipalDto(data);
  }

  async function bootstrapAccount(
    body: BootstrapAccountRequestDto = {},
    accessTokenOverride?: string
  ): Promise<BootstrapAccountResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () => client.POST("/api/v1/account/bootstrap", { headers, body }),
      isBootstrapAccountPayload,
      "/api/v1/account/bootstrap"
    );
    return data;
  }

  async function checkAccountSessionStatus(
    expiredAccessTokenOverride?: string
  ): Promise<SessionStatusResponseDto> {
    const headers = await buildAuthHeaders(expiredAccessTokenOverride);
    const { data } = await executeValidatedCall(
      () => client.POST("/api/v1/account/session-status", { headers }),
      isSessionStatusPayload,
      "/api/v1/account/session-status"
    );
    return data;
  }

  async function getCurrentAccount(
    accessTokenOverride?: string
  ): Promise<AccountProfileResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () => client.GET("/api/v1/account", { headers }),
      isAccountProfilePayload,
      "/api/v1/account"
    );
    return data;
  }

  async function updateCurrentAccount(
    body: UpdateAccountRequestDto,
    accessTokenOverride?: string
  ): Promise<AccountProfileResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () => client.PATCH("/api/v1/account", { headers, body }),
      isAccountProfilePayload,
      "/api/v1/account"
    );
    return data;
  }

  async function listAccountSessions(
    accessTokenOverride?: string
  ): Promise<AccountSessionListResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () => client.GET("/api/v1/account/sessions", { headers }),
      isAccountSessionListPayload,
      "/api/v1/account/sessions"
    );
    return data;
  }

  async function revokeCurrentAccountSession(
    accessTokenOverride?: string
  ): Promise<RevokeSessionResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () => client.POST("/api/v1/account/sessions/current/revoke", { headers }),
      isRevokeSessionPayload,
      "/api/v1/account/sessions/current/revoke"
    );
    return data;
  }

  async function revokeAccountSession(
    sessionId: string,
    accessTokenOverride?: string
  ): Promise<RevokeSessionResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () =>
        client.POST("/api/v1/account/sessions/{session_id}/revoke", {
          headers,
          params: { path: { session_id: sessionId } },
        }),
      isRevokeSessionPayload,
      "/api/v1/account/sessions/{session_id}/revoke"
    );
    return data;
  }

  async function revokeAllAccountSessions(
    accessTokenOverride?: string
  ): Promise<RevokeAllSessionsResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () => client.POST("/api/v1/account/sessions/revoke-all", { headers }),
      isRevokeAllSessionsPayload,
      "/api/v1/account/sessions/revoke-all"
    );
    return data;
  }

  async function listTrips(
    query?: ListTripsQuery,
    accessTokenOverride?: string
  ): Promise<TripListResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () =>
        client.GET("/api/v1/trips", {
          headers,
          params: {
            query: {
              ...(query?.limit !== undefined ? { limit: query.limit } : {}),
              ...(query?.cursor !== undefined ? { cursor: query.cursor } : {}),
            },
          },
        }),
      isTripListPayload,
      "/api/v1/trips"
    );
    return data;
  }

  async function getTrip(
    tripId: string,
    accessTokenOverride?: string
  ): Promise<TripResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () =>
        client.GET("/api/v1/trips/{trip_id}", {
          headers,
          params: { path: { trip_id: tripId } },
        }),
      isTripPayload,
      "/api/v1/trips/{trip_id}"
    );
    return data;
  }

  async function executeSyncCommand(
    body: ExecuteSyncCommandRequestDto,
    accessTokenOverride?: string
  ): Promise<SyncCommandResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () => client.POST("/api/v1/sync/commands", { headers, body }),
      isSyncCommandPayload,
      "/api/v1/sync/commands"
    );
    return data;
  }

  async function pullSyncChanges(
    query?: PullSyncChangesQuery,
    accessTokenOverride?: string
  ): Promise<SyncChangesResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () =>
        client.GET("/api/v1/sync/changes", {
          headers,
          params: {
            query: {
              ...(query?.cursor !== undefined ? { cursor: query.cursor } : {}),
              ...(query?.controlCursor !== undefined
                ? { control_cursor: query.controlCursor }
                : {}),
              ...(query?.limit !== undefined ? { limit: query.limit } : {}),
              ...(query?.protocolVersion !== undefined
                ? { protocol_version: query.protocolVersion }
                : {}),
            },
          },
        }),
      isSyncChangesPayload,
      "/api/v1/sync/changes"
    );
    return data;
  }

  async function getSyncSnapshot(
    query?: GetSyncSnapshotQuery,
    accessTokenOverride?: string
  ): Promise<SyncSnapshotResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () =>
        client.GET("/api/v1/sync/snapshot", {
          headers,
          params: {
            query: {
              ...(query?.protocolVersion !== undefined
                ? { protocol_version: query.protocolVersion }
                : {}),
            },
          },
        }),
      isSyncSnapshotPayload,
      "/api/v1/sync/snapshot"
    );
    return data;
  }

  async function searchPlaces(
    query: SearchPlacesQuery,
    accessTokenOverride?: string
  ): Promise<PlaceSearchResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () =>
        client.GET("/api/v1/places/search", {
          headers,
          params: {
            query: {
              q: query.q,
              ...(query.limit !== undefined ? { limit: query.limit } : {}),
              ...(query.countryBias !== undefined ? { country_bias: query.countryBias } : {}),
              ...(query.language !== undefined ? { language: query.language } : {}),
              ...(query.nearLat !== undefined ? { near_lat: query.nearLat } : {}),
              ...(query.nearLon !== undefined ? { near_lon: query.nearLon } : {}),
            },
          },
        }),
      isPlaceSearchPayload,
      "/api/v1/places/search"
    );
    return data;
  }

  async function reverseGeocodePlace(
    body: ReverseGeocodeRequestDto,
    accessTokenOverride?: string
  ): Promise<ReverseGeocodeResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () => client.POST("/api/v1/places/reverse", { headers, body }),
      isReverseGeocodePayload,
      "/api/v1/places/reverse"
    );
    return data;
  }

  async function estimateTransitDuration(
    body: RoutingEstimateRequestDto,
    accessTokenOverride?: string
  ): Promise<RoutingEstimateResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () => client.POST("/api/v1/routing/estimate", { headers, body }),
      isRoutingEstimatePayload,
      "/api/v1/routing/estimate"
    );
    return data;
  }

  async function previewCandidateRouteStructureChange(
    tripId: string,
    routeId: string,
    body: PreviewCandidateRouteStructureRequestDto,
    accessTokenOverride?: string
  ): Promise<CandidateRouteImpactPreviewResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () =>
        client.POST("/api/v1/trips/{trip_id}/routes/{route_id}/structure/preview", {
          headers,
          params: { path: { trip_id: tripId, route_id: routeId } },
          body,
        }),
      isCandidateRouteImpactPreviewPayload,
      "/api/v1/trips/{trip_id}/routes/{route_id}/structure/preview"
    );
    return data;
  }

  async function previewStructureChange(
    tripId: string,
    body: PreviewPlanStructureRequestDto,
    accessTokenOverride?: string
  ): Promise<StructureImpactPreviewResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () =>
        client.POST("/api/v1/trips/{trip_id}/structure/preview", {
          headers,
          params: { path: { trip_id: tripId } },
          body,
        }),
      isStructureImpactPreviewPayload,
      "/api/v1/trips/{trip_id}/structure/preview"
    );
    return data;
  }

  async function previewMaterializeTripDates(
    tripId: string,
    body: PreviewMaterializeDatesRequestDto,
    accessTokenOverride?: string
  ): Promise<MaterializationPreviewResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () =>
        client.POST("/api/v1/trips/{trip_id}/dates/materialize/preview", {
          headers,
          params: { path: { trip_id: tripId } },
          body,
        }),
      isMaterializationPreviewPayload,
      "/api/v1/trips/{trip_id}/dates/materialize/preview"
    );
    return data;
  }

  async function getTripSchedule(
    tripId: string,
    accessTokenOverride?: string
  ): Promise<TripScheduleResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () =>
        client.GET("/api/v1/trips/{trip_id}/schedule", {
          headers,
          params: { path: { trip_id: tripId } },
        }),
      isTripSchedulePayload,
      "/api/v1/trips/{trip_id}/schedule"
    );
    return data;
  }

  async function getTripBookings(
    tripId: string,
    accessTokenOverride?: string
  ): Promise<TripBookingsResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () =>
        client.GET("/api/v1/trips/{trip_id}/bookings", {
          headers,
          params: { path: { trip_id: tripId } },
        }),
      isTripBookingsPayload,
      "/api/v1/trips/{trip_id}/bookings"
    );
    return data;
  }

  async function getTripLodgings(
    tripId: string,
    accessTokenOverride?: string
  ): Promise<TripLodgingsResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () =>
        client.GET("/api/v1/trips/{trip_id}/lodgings", {
          headers,
          params: { path: { trip_id: tripId } },
        }),
      isTripLodgingsPayload,
      "/api/v1/trips/{trip_id}/lodgings"
    );
    return data;
  }

  async function getTripChecklist(
    tripId: string,
    accessTokenOverride?: string
  ): Promise<TripChecklistResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () =>
        client.GET("/api/v1/trips/{trip_id}/checklist", {
          headers,
          params: { path: { trip_id: tripId } },
        }),
      isTripChecklistPayload,
      "/api/v1/trips/{trip_id}/checklist"
    );
    return data;
  }

  async function getTripConflicts(
    tripId: string,
    accessTokenOverride?: string
  ): Promise<TripConflictsResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () =>
        client.GET("/api/v1/trips/{trip_id}/conflicts", {
          headers,
          params: { path: { trip_id: tripId } },
        }),
      isTripConflictsPayload,
      "/api/v1/trips/{trip_id}/conflicts"
    );
    return data;
  }

  async function getTripToday(
    tripId: string,
    query?: { readonly deviceTimezone?: string },
    accessTokenOverride?: string
  ): Promise<TripTodayResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () =>
        client.GET("/api/v1/trips/{trip_id}/today", {
          headers,
          params: {
            path: { trip_id: tripId },
            ...(query?.deviceTimezone !== undefined
              ? { query: { device_timezone: query.deviceTimezone } }
              : {}),
          },
        }),
      isTripTodayPayload,
      "/api/v1/trips/{trip_id}/today"
    );
    return data;
  }

  async function previewRippleShift(
    tripId: string,
    body: ExecutionPreviewRequestDto,
    accessTokenOverride?: string
  ): Promise<RippleShiftPreviewResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () =>
        client.POST("/api/v1/trips/{trip_id}/schedule/ripple-shift/preview", {
          headers,
          params: { path: { trip_id: tripId } },
          body,
        }),
      isRippleShiftPreviewPayload,
      "/api/v1/trips/{trip_id}/schedule/ripple-shift/preview"
    );
    return data;
  }

  async function previewDisruptionRecovery(
    tripId: string,
    body: ExecutionPreviewRequestDto,
    accessTokenOverride?: string
  ): Promise<DisruptionRecoveryPreviewResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () =>
        client.POST("/api/v1/trips/{trip_id}/schedule/disruption/preview", {
          headers,
          params: { path: { trip_id: tripId } },
          body,
        }),
      isDisruptionRecoveryPreviewPayload,
      "/api/v1/trips/{trip_id}/schedule/disruption/preview"
    );
    return data;
  }

  async function previewTransportSwitch(
    tripId: string,
    body: ExecutionPreviewRequestDto,
    accessTokenOverride?: string
  ): Promise<TransportSwitchPreviewResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () =>
        client.POST("/api/v1/trips/{trip_id}/schedule/transport-switch/preview", {
          headers,
          params: { path: { trip_id: tripId } },
          body,
        }),
      isTransportSwitchPreviewPayload,
      "/api/v1/trips/{trip_id}/schedule/transport-switch/preview"
    );
    return data;
  }

  async function previewTripCancel(
    tripId: string,
    body?: components["schemas"]["TripCancelPreviewRequest"] | null,
    accessTokenOverride?: string
  ): Promise<TripCancelPreviewResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () =>
        client.POST("/api/v1/trips/{trip_id}/cancel/preview", {
          headers,
          params: { path: { trip_id: tripId } },
          ...(body !== undefined ? { body } : {}),
        }),
      isTripCancelPreviewPayload,
      "/api/v1/trips/{trip_id}/cancel/preview"
    );
    return data;
  }

  async function previewTripBoundaries(
    tripId: string,
    body: TripBoundariesPreviewRequestDto,
    accessTokenOverride?: string
  ): Promise<TripBoundariesPreviewResponseDto> {
    const headers = await buildAuthHeaders(accessTokenOverride);
    const { data } = await executeValidatedCall(
      () =>
        client.POST("/api/v1/trips/{trip_id}/boundaries/preview", {
          headers,
          params: { path: { trip_id: tripId } },
          body,
        }),
      isTripBoundariesPreviewPayload,
      "/api/v1/trips/{trip_id}/boundaries/preview"
    );
    return data;
  }

  return {
    checkLiveness,
    checkReadiness,
    checkBackendStatus,
    getCurrentPrincipal,
    bootstrapAccount,
    checkAccountSessionStatus,
    getCurrentAccount,
    updateCurrentAccount,
    listAccountSessions,
    revokeCurrentAccountSession,
    revokeAccountSession,
    revokeAllAccountSessions,
    listTrips,
    getTrip,
    executeSyncCommand,
    pullSyncChanges,
    getSyncSnapshot,
    searchPlaces,
    reverseGeocodePlace,
    estimateTransitDuration,
    previewCandidateRouteStructureChange,
    previewStructureChange,
    previewMaterializeTripDates,
    getTripSchedule,
    getTripBookings,
    getTripLodgings,
    getTripChecklist,
    getTripConflicts,
    getTripToday,
    previewRippleShift,
    previewDisruptionRecovery,
    previewTransportSwitch,
    previewTripCancel,
    previewTripBoundaries,
  };
}
