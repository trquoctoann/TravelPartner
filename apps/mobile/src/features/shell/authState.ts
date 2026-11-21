import type { QueryClient } from "@tanstack/react-query";

import type { TravelPartnerApiClient, VerifiedPrincipal } from "@/platform/api/client";
import { ApiProblemError, ApiTransportError } from "@/platform/api/errors";
import type { TokenStore } from "@/platform/security/tokenStore";

export const BACKEND_STATUS_QUERY_KEY = ["foundation-backend-status"] as const;
export const PRINCIPAL_QUERY_KEY = ["foundation-me"] as const;

export type AuthShellState =
  | { readonly kind: "signed_out"; readonly rejectionProblem?: ApiProblemError }
  | { readonly kind: "unavailable"; readonly problem: ApiProblemError }
  | { readonly kind: "expired_offline"; readonly pendingDraftCount: number }
  | {
      readonly kind: "authenticated";
      readonly principal: VerifiedPrincipal;
      readonly displayLabel?: string;
    };

export interface DerivedAuthResult {
  readonly authState: AuthShellState;
  readonly unexpectedError: ApiProblemError | ApiTransportError | null;
}

/**
 * Fetches /api/v1/me and immediately invalidates any cached principal when authentication is
 * rejected (401/503) so an expired or revoked session can never remain displayed as signed in.
 */
export async function fetchVerifiedPrincipalWithInvalidation(
  apiClient: TravelPartnerApiClient,
  tokenStore: TokenStore,
  queryClient: QueryClient
): Promise<VerifiedPrincipal> {
  try {
    return await apiClient.getCurrentPrincipal();
  } catch (error) {
    if (error instanceof ApiProblemError && (error.status === 401 || error.status === 503)) {
      queryClient.setQueryData(PRINCIPAL_QUERY_KEY, undefined);
      if (error.status === 401) {
        await tokenStore.clearAccessToken();
      }
    }
    throw error;
  }
}

/**
 * Always evaluates query error state before cached data so TanStack Query's retained previous
 * data after a failed refetch cannot keep an expired or revoked principal on screen.
 */
export function deriveAuthShellState(input: {
  readonly data: VerifiedPrincipal | undefined;
  readonly error: unknown;
  readonly isError: boolean;
}): DerivedAuthResult {
  if (input.isError || input.error != null) {
    if (input.error instanceof ApiProblemError) {
      if (input.error.status === 503) {
        return {
          authState: { kind: "unavailable", problem: input.error },
          unexpectedError: null,
        };
      }
      if (input.error.status === 401) {
        return {
          authState: { kind: "signed_out", rejectionProblem: input.error },
          unexpectedError: null,
        };
      }
      return {
        authState: { kind: "signed_out" },
        unexpectedError: input.error,
      };
    }

    if (input.error instanceof ApiTransportError) {
      return {
        authState: { kind: "signed_out" },
        unexpectedError: input.error,
      };
    }

    return {
      authState: { kind: "signed_out" },
      unexpectedError: new ApiTransportError(
        "UNEXPECTED_RESPONSE",
        "Identity check failed with an unexpected client error."
      ),
    };
  }

  if (input.data) {
    return {
      authState: { kind: "authenticated", principal: input.data },
      unexpectedError: null,
    };
  }

  return {
    authState: { kind: "signed_out" },
    unexpectedError: null,
  };
}
