import type { components } from "@contracts/generated/openapi";

export type ProblemDetailsDto = components["schemas"]["ProblemDetails"];
export type ValidationIssueDto = components["schemas"]["ValidationIssue"];
export type LivenessResponseDto = components["schemas"]["LivenessResponse"];
export type ReadinessResponseDto = components["schemas"]["ReadinessResponse"];
export type CurrentPrincipalResponseDto = components["schemas"]["CurrentPrincipalResponse"];

export class ApiProblemError extends Error {
  readonly code: string;
  readonly status: number;
  readonly title: string;
  readonly detail: string;
  readonly requestId: string;
  readonly instance: string;
  readonly issues: readonly ValidationIssueDto[];

  constructor(problem: ProblemDetailsDto) {
    super(`${problem.code} (${problem.status}): ${problem.detail}`);
    this.name = "ApiProblemError";
    this.code = problem.code;
    this.status = problem.status;
    this.title = problem.title;
    this.detail = problem.detail;
    this.requestId = problem.request_id;
    this.instance = problem.instance;
    this.issues = problem.errors ?? [];
  }
}

export type TransportFailureKind = "NETWORK_OFFLINE" | "REQUEST_TIMEOUT" | "UNEXPECTED_RESPONSE";

export class ApiTransportError extends Error {
  readonly kind: TransportFailureKind;
  readonly status?: number;
  readonly requestId?: string;

  constructor(
    kind: TransportFailureKind,
    message: string,
    opts?: { status?: number; requestId?: string }
  ) {
    super(message);
    this.name = "ApiTransportError";
    this.kind = kind;
    this.status = opts?.status;
    this.requestId = opts?.requestId;
  }
}

export function isProblemDetailsPayload(value: unknown): value is ProblemDetailsDto {
  if (typeof value !== "object" || value === null) {
    return false;
  }
  const candidate = value as Record<string, unknown>;
  return (
    typeof candidate.type === "string" &&
    typeof candidate.title === "string" &&
    typeof candidate.status === "number" &&
    typeof candidate.detail === "string" &&
    typeof candidate.instance === "string" &&
    typeof candidate.code === "string" &&
    typeof candidate.request_id === "string"
  );
}

export function isLivenessPayload(value: unknown): value is LivenessResponseDto {
  return (
    typeof value === "object" &&
    value !== null &&
    (value as Record<string, unknown>).status === "alive"
  );
}

export function isReadinessPayload(value: unknown): value is ReadinessResponseDto {
  return (
    typeof value === "object" &&
    value !== null &&
    (value as Record<string, unknown>).status === "ready"
  );
}

export function isCurrentPrincipalPayload(value: unknown): value is CurrentPrincipalResponseDto {
  if (typeof value !== "object" || value === null) {
    return false;
  }
  const candidate = value as Record<string, unknown>;
  return (
    typeof candidate.issuer === "string" &&
    candidate.issuer.trim().length > 0 &&
    typeof candidate.subject === "string" &&
    candidate.subject.trim().length > 0 &&
    Array.isArray(candidate.scopes) &&
    candidate.scopes.every((scope) => typeof scope === "string")
  );
}

export function mapErrorResponseToApiError(
  errorBody: unknown,
  response: Response | undefined
): ApiProblemError | ApiTransportError {
  if (isProblemDetailsPayload(errorBody)) {
    return new ApiProblemError(errorBody);
  }
  const requestId = response?.headers.get("x-request-id") ?? undefined;
  return new ApiTransportError(
    "UNEXPECTED_RESPONSE",
    response
      ? `Backend returned HTTP ${response.status} without a valid RFC 9457 Problem Details payload.`
      : "Backend returned an unreadable error response.",
    {
      status: response?.status,
      requestId,
    }
  );
}
