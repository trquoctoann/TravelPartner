export const en = {
  common: {
    appName: "TravelPartner",
    retry: "Retry",
    refresh: "Refresh status",
    openDiagnostics: "Open diagnostics",
    backToShell: "Back to home",
    requestIdLabel: "Request ID",
    errorCodeLabel: "Error code",
  },
  navigation: {
    homeTitle: "TravelPartner",
    diagnosticsTitle: "Foundation Diagnostics",
  },
  sync: {
    unavailable: "Sync unavailable",
    pending: "Pending sync",
    synced: "Synced",
    conflict: "Conflict",
    failed: "Sync failed",
    badgeA11y: "Sync status: {{status}}",
  },
  connectivity: {
    onlineTitle: "Connected",
    onlineBody: "Network is available. Server checks reflect live foundation endpoints.",
    offlineTitle: "Offline mode",
    offlineBody:
      "Network is unavailable. Local entries remain on this device and stay marked Pending sync until reconnected.",
  },
  backend: {
    sectionTitle: "Backend foundation status",
    loading: "Checking backend liveness, readiness, and local database...",
    liveOk: "API process alive (/health/live)",
    liveDown: "API process unreachable (/health/live)",
    readyOk: "Backend data ready (/health/ready)",
    readyUnwired: "Backend data not ready — liveness passed, but readiness returned 503.",
    readyDown: "Backend data not ready (/health/ready failed)",
  },
  auth: {
    sectionTitle: "Identity boundary (/api/v1/me)",
    signedOutTitle: "Signed out",
    signedOutBody: "No access token is stored on this device. Sign in when OIDC auth is configured.",
    rejectedTitle: "Session rejected — sign in required",
    unavailableTitle: "Authentication not configured",
    unavailableBody:
      "The backend rejected protected access fail-closed (503 AUTH_NOT_CONFIGURED). No fake actor was created.",
    expiredOfflineTitle: "Session expired while offline",
    expiredOfflineBody:
      "Sign in again once connectivity returns. Your unsent local drafts remain preserved on this device.",
    signedInTitle: "Verified identity",
    issuerLabel: "Issuer",
    subjectLabel: "Subject",
    scopesLabel: "Scopes",
  },
  shell: {
    emptyTitle: "No trips on this device yet",
    emptyBody:
      "This foundation shell verifies navigation, English i18n, typed API contracts, and local SQLite lifecycle. Trip workflows arrive in later vertical slices.",
    errorTitle: "Request could not be completed",
    errorSavedLocallyNote: "Local state on this device was not modified.",
    errorNotSentNote: "Nothing was committed to the server. Review the details below and retry.",
  },
  diagnostics: {
    environmentLabel: "Environment",
    apiBaseUrlLabel: "API base URL",
    sqliteSectionTitle: "Local SQLite lifecycle",
    sqliteReady: "Local shell database ready (schema v{{version}})",
    sqliteUnencryptedNote:
      "Foundation metadata only. Encrypted offline Vault storage remains gated by OFFSEC-01.",
    sqliteError: "Local database initialization failed.",
  },
} as const;

export type EnglishTranslationCatalog = typeof en;
