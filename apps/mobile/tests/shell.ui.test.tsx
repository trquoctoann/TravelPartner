import React from "react";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { I18nextProvider } from "react-i18next";
import { PaperProvider } from "react-native-paper";

import {
  FoundationShellView,
  type FoundationShellViewProps,
} from "@/features/shell/screens/FoundationShellScreen";
import { mobileI18n } from "@/i18n";
import { ApiProblemError } from "@/platform/api/errors";
import { SyncStatusBadge } from "@/shared/ui/SyncStatusBadge";
import { travelPartnerTheme } from "@/shared/ui/theme";

function renderWithShellProviders(ui: React.ReactElement): ReturnType<typeof render> {
  return render(
    <I18nextProvider i18n={mobileI18n}>
      <PaperProvider theme={travelPartnerTheme}>{ui}</PaperProvider>
    </I18nextProvider>
  );
}

function makeBaseProps(overrides: Partial<FoundationShellViewProps> = {}): FoundationShellViewProps {
  return {
    loading: false,
    isOffline: false,
    syncStatus: "synced",
    backendStatus: {
      live: true,
      dataReady: true,
      livenessRequestId: "req-live-ok",
      readinessRequestId: "req-ready-ok",
    },
    authState: { kind: "signed_out" },
    error: null,
    onRetry: jest.fn(),
    onOpenDiagnostics: jest.fn(),
    ...overrides,
  };
}

describe("FoundationShellView English shell states", () => {
  it("renders loading and empty foundation states cleanly in English", () => {
    renderWithShellProviders(<FoundationShellView {...makeBaseProps({ loading: true })} />);
    expect(screen.getByTestId("shell-loading-card")).toBeTruthy();
    expect(screen.getByText("Checking backend liveness, readiness, and local database...")).toBeTruthy();
    expect(screen.getByText("No trips on this device yet")).toBeTruthy();
  });

  it("renders offline mode and preserves pending local drafts when session expires offline", () => {
    renderWithShellProviders(
      <FoundationShellView
        {...makeBaseProps({
          isOffline: true,
          syncStatus: "pending",
          backendStatus: null,
          authState: { kind: "expired_offline", pendingDraftCount: 2 },
        })}
      />
    );

    expect(screen.getByTestId("shell-offline-banner")).toBeTruthy();
    expect(screen.getByText("Offline mode")).toBeTruthy();
    expect(screen.getByText("[...] Pending sync")).toBeTruthy();
    expect(screen.getByText("Session expired while offline")).toBeTruthy();
    expect(screen.getByText("Pending local drafts preserved: 2")).toBeTruthy();
  });

  it("distinguishes liveness 200 from unwired readiness 503 and never claims data ready", () => {
    const readinessProblem = new ApiProblemError({
      type: "urn:travel-partner:problem:readiness-unwired",
      title: "Readiness Unwired",
      status: 503,
      detail: "Database readiness checks are disabled.",
      instance: "urn:travel-partner:occurrence:req-503",
      code: "READINESS_UNWIRED",
      request_id: "req-503",
    });

    renderWithShellProviders(
      <FoundationShellView
        {...makeBaseProps({
          syncStatus: "pending",
          backendStatus: {
            live: true,
            dataReady: false,
            livenessRequestId: "req-live",
            readinessRequestId: "req-503",
            readinessProblem,
          },
        })}
      />
    );

    expect(screen.getByText("API process alive (/health/live)")).toBeTruthy();
    expect(
      screen.getByText("Backend data not ready — liveness passed, but readiness returned 503.")
    ).toBeTruthy();
    expect(screen.queryByTestId("shell-readiness-ready")).toBeNull();
    expect(screen.getByText("Error code: READINESS_UNWIRED")).toBeTruthy();
  });

  it("renders fail-closed auth 503 and RFC 9457 error details with retry callback", () => {
    const onRetry = jest.fn();
    const authProblem = new ApiProblemError({
      type: "urn:travel-partner:problem:auth-not-configured",
      title: "Authentication Not Configured",
      status: 503,
      detail: "Authentication is disabled.",
      instance: "urn:travel-partner:occurrence:req-auth",
      code: "AUTH_NOT_CONFIGURED",
      request_id: "req-auth",
    });
    const validationProblem = new ApiProblemError({
      type: "urn:travel-partner:problem:validation-error",
      title: "Validation Error",
      status: 422,
      detail: "Request validation failed.",
      instance: "urn:travel-partner:occurrence:req-422",
      code: "VALIDATION_ERROR",
      request_id: "req-422",
      errors: [{ field: "amount_minor", code: "string_type", message: "Input should be a string." }],
    });

    renderWithShellProviders(
      <FoundationShellView
        {...makeBaseProps({
          authState: { kind: "unavailable", problem: authProblem },
          error: validationProblem,
          onRetry,
        })}
      />
    );

    expect(screen.getByText("Authentication not configured")).toBeTruthy();
    expect(screen.getByText("Error code: AUTH_NOT_CONFIGURED")).toBeTruthy();
    expect(screen.getByText("Request could not be completed")).toBeTruthy();
    expect(screen.getByText("Error code: VALIDATION_ERROR")).toBeTruthy();
    expect(screen.getByText("Request ID: req-422")).toBeTruthy();
    expect(screen.getByText("amount_minor: Input should be a string. (string_type)")).toBeTruthy();

    fireEvent.press(screen.getByLabelText("Retry"));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("renders authenticated principal and preserves Unicode user/place content verbatim", () => {
    renderWithShellProviders(
      <FoundationShellView
        {...makeBaseProps({
          authState: {
            kind: "authenticated",
            principal: {
              issuer: "https://auth.travelpartner.example",
              subject: "acct-789",
              scopes: ["trips:read"],
            },
            displayLabel: "Nguyễn Minh — Đà Nẵng / 京都",
          },
        })}
      />
    );

    expect(screen.getByText("Verified identity")).toBeTruthy();
    expect(screen.getByText("Nguyễn Minh — Đà Nẵng / 京都")).toBeTruthy();
    expect(screen.getByText("Issuer: https://auth.travelpartner.example")).toBeTruthy();
    expect(screen.getByText("Subject: acct-789")).toBeTruthy();
  });

  it("renders all four accessible SyncStatusBadge labels without relying on color alone", () => {
    renderWithShellProviders(
      <>
        <SyncStatusBadge status="pending" />
        <SyncStatusBadge status="synced" />
        <SyncStatusBadge status="conflict" />
        <SyncStatusBadge status="failed" />
      </>
    );

    expect(screen.getByText("[...] Pending sync")).toBeTruthy();
    expect(screen.getByText("[OK] Synced")).toBeTruthy();
    expect(screen.getByText("[!] Conflict")).toBeTruthy();
    expect(screen.getByText("[X] Sync failed")).toBeTruthy();
  });
});
