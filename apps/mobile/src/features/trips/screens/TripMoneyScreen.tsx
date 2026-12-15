import React, { useEffect, useRef, useState } from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import { StatusChip } from "@/features/r1_1/shared";
import { normalizeTripBudgetWire } from "@/features/r1_1/wireNormalizers";
import { formatGroupedMinor, formatTravelerCount } from "@/features/trips/tripHelpers";
import type { VisibleEntityOverlay } from "@/platform/sync/syncStore";
import { ScopeAccessRevokedError } from "@/platform/time/trustedClock";
import {
  ActionButton,
  AdaptiveScreenContainer,
  ScalableText,
  SectionCard,
  useAdaptiveFontLayout,
} from "@/shared/ui/fontLayout";
import { TripNavigationBar, type TripNavDestination } from "@/shared/ui/NavigationBar";
import { StateBanner } from "@/shared/ui/StateBanner";
import { SyncStatusLine } from "@/shared/ui/SyncStatusLine";
import { colors, radii, spacing, typography } from "@/shared/ui/tokens";

export interface TripMoneyScreenProps {
  readonly tripId: string;
  readonly onBack?: () => void;
  readonly onOpenPlan?: () => void;
  readonly onOpenSyncDetails?: () => void;
  readonly onSelectTripNav?: (destination: TripNavDestination) => void;
}

interface LoadedMoneyState {
  readonly tripId: string;
  readonly loading: boolean;
  readonly error: string | null;
  readonly accessRevoked: boolean;
  readonly budget: VisibleEntityOverlay | null;
}

function createEmptyMoneyState(tripId: string, loading: boolean): LoadedMoneyState {
  return {
    tripId,
    loading,
    error: null,
    accessRevoked: false,
    budget: null,
  };
}

function parseExactMinorBigInt(raw: unknown): bigint | null {
  if (typeof raw === "bigint") {
    return raw;
  }
  if (typeof raw === "number" && Number.isInteger(raw) && Number.isSafeInteger(raw)) {
    return BigInt(raw);
  }
  if (typeof raw === "string" && /^-?\d+$/.test(raw.trim())) {
    try {
      return BigInt(raw.trim());
    } catch {
      return null;
    }
  }
  return null;
}

/**
 * Strictly read-only Money screen (`/trips/[tripId]/money`) backed by `loadTripBudget` and exact
 * BigInt currency formatting. Never converts canonical minor-unit strings through unsafe `Number`,
 * never substitutes unknown costs with zero, and never renders R1.3 expense/refund editors.
 */
export function TripMoneyScreen({
  tripId,
  onBack,
  onOpenPlan,
  onOpenSyncDetails,
  onSelectTripNav,
}: TripMoneyScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const {
    sessionPhase,
    accountProfile,
    isOffline,
    authSyncState,
    protocolState,
    trips,
    conflicts,
    lastSyncedAt,
    isSyncing,
    localDataRevision,
    loadTripBudget,
  } = useAppRuntime();

  const accountId = accountProfile?.accountId ?? null;
  const trip = trips.find((item) => item.id === tripId) ?? null;

  const [loaded, setLoaded] = useState<LoadedMoneyState>(() =>
    createEmptyMoneyState(tripId, Boolean(trip))
  );
  const loadSeqRef = useRef(0);
  const activeKeyRef = useRef({ tripId, accountId, sessionPhase });
  activeKeyRef.current = { tripId, accountId, sessionPhase };

  useEffect(() => {
    loadSeqRef.current += 1;
    const seq = loadSeqRef.current;

    if (!trip || sessionPhase !== "AUTHENTICATED" || !accountId) {
      setLoaded(createEmptyMoneyState(tripId, false));
      return;
    }

    setLoaded((prev) =>
      prev.tripId === tripId
        ? { ...prev, loading: true, error: null, accessRevoked: false }
        : createEmptyMoneyState(tripId, true)
    );

    let cancelled = false;
    const isStillCurrent = (): boolean =>
      !cancelled &&
      loadSeqRef.current === seq &&
      activeKeyRef.current.tripId === tripId &&
      activeKeyRef.current.accountId === accountId &&
      activeKeyRef.current.sessionPhase === "AUTHENTICATED";

    const runLoad = async (): Promise<void> => {
      try {
        const budget = await loadTripBudget(tripId);
        if (!isStillCurrent()) {
          return;
        }
        setLoaded({
          tripId,
          loading: false,
          error: null,
          accessRevoked: false,
          budget,
        });
      } catch (error) {
        if (!isStillCurrent()) {
          return;
        }
        if (error instanceof ScopeAccessRevokedError) {
          setLoaded({
            ...createEmptyMoneyState(tripId, false),
            accessRevoked: true,
            error: "Access to this trip was revoked on this device.",
          });
          return;
        }
        setLoaded((prev) => ({
          ...prev,
          loading: false,
          error: error instanceof Error ? error.message : t("shell.errorTitle"),
        }));
      }
    };

    void runLoad();
    return () => {
      cancelled = true;
    };
  }, [accountId, loadTripBudget, localDataRevision, sessionPhase, t, trip, tripId]);

  if (!trip || loaded.accessRevoked) {
    return (
      <AdaptiveScreenContainer testID="trip-money-not-found-screen">
        <StateBanner
          testID="trip-money-not-found-banner"
          tone="warning"
          title={t("trips.notFoundTitle")}
          message={loaded.error ?? t("trips.notFoundBody")}
          actionLabel={onBack ? t("common.back") : undefined}
          onAction={onBack}
        />
      </AdaptiveScreenContainer>
    );
  }

  const safeLoaded = loaded.tripId === tripId ? loaded : createEmptyMoneyState(tripId, true);
  const budget = safeLoaded.budget;
  const currency =
    budget && typeof budget.data.currency === "string" && budget.data.currency.trim().length === 3
      ? budget.data.currency.trim().toUpperCase()
      : trip.baseCurrency;

  const normalizedBudget = budget ? normalizeTripBudgetWire(budget.data, currency) : null;
  const baselineBig = normalizedBudget
    ? parseExactMinorBigInt(normalizedBudget.initialTargetBudgetMinorStr)
    : null;
  const baselineSet = normalizedBudget?.baselineStatus === "SET" && baselineBig !== null;

  let forecastBig: bigint | null = normalizedBudget
    ? parseExactMinorBigInt(normalizedBudget.authoritativeForecastMinorStr)
    : null;
  if (forecastBig === null && normalizedBudget && normalizedBudget.estimates.length > 0) {
    let sum = 0n;
    let hadValidEstimate = false;
    for (const est of normalizedBudget.estimates) {
      if (est.isActive && !est.includedInMainTicket) {
        const parsed = parseExactMinorBigInt(est.convertedTripMinorStr);
        if (parsed !== null) {
          sum += parsed;
          hadValidEstimate = true;
        }
      }
    }
    if (hadValidEstimate) {
      forecastBig = sum;
    }
  }

  const forecastIncomplete = Boolean(
    budget &&
      (budget.data.is_incomplete ||
        String(
          budget.data.forecast_completeness ?? budget.data.completeness_status ?? ""
        ).toUpperCase() === "INCOMPLETE" ||
        forecastBig === null)
  );
  const forecastRevision = normalizedBudget ? normalizedBudget.forecastRevision : null;

  const perPersonForecastBig =
    forecastBig !== null && trip.expectedTravelers > 0
      ? forecastBig / BigInt(trip.expectedTravelers)
      : null;

  const varianceBig =
    baselineSet && baselineBig !== null && forecastBig !== null
      ? forecastBig - baselineBig
      : null;

  const tripConflicts = conflicts.filter(
    (c) => c.entityId === trip.id || c.scopeId === trip.scopeId
  );
  const failedCount = trip.syncBadge === "Sync failed" ? 1 : 0;

  return (
    <AdaptiveScreenContainer testID="trip-money-screen">
      <View style={[styles.mainContent, { gap: metrics.sectionGap }]}>
        <View style={styles.headerBlock}>
          <ScalableText style={[styles.eyebrow, { fontSize: metrics.captionFontSize }]}>
            {`${trip.title} · ${currency} · ${formatTravelerCount(trip.expectedTravelers)}`}
          </ScalableText>
          <ScalableText
            accessibilityRole="header"
            style={[
              styles.heading,
              { fontSize: metrics.isLargeFont ? metrics.headingFontSize : typography.display },
            ]}
          >
            {t("b51.moneyHeadline")}
          </ScalableText>
          <View style={styles.chipRow}>
            <StatusChip testID="money-readonly-chip" label="Read-only" tone="neutral" />
          </View>
        </View>

        <View testID="money-readonly-note" style={styles.softNotice}>
          <ScalableText style={[styles.noticeText, { fontSize: metrics.captionFontSize }]}>
            {t("b51.moneyReadOnlyNote")}
          </ScalableText>
        </View>

        {safeLoaded.error ? (
          <StateBanner
            testID="money-error-banner"
            tone="error"
            title={t("shell.errorTitle")}
            message={safeLoaded.error}
          />
        ) : null}

        {safeLoaded.loading ? (
          <SectionCard testID="money-loading-card">
            <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
              {t("common.loading")}
            </ScalableText>
          </SectionCard>
        ) : !budget ? (
          <SectionCard
            title={t("b51.moneyNoBudgetTitle")}
            surface="soft"
            testID="money-no-budget-card"
          >
            <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
              {t("b51.moneyNoBudgetBody")}
            </ScalableText>
            {onOpenPlan ? (
              <ActionButton
                testID="money-open-plan-button"
                variant="secondary"
                label={t("b51.moneyOpenPlanButton")}
                onPress={onOpenPlan}
              />
            ) : null}
          </SectionCard>
        ) : (
          <>
            <SectionCard title={t("plan.baselineLabel")} testID="money-baseline-card">
              <StatusChip
                testID="money-baseline-status-chip"
                label={baselineSet ? t("plan.baselineSetBadge") : t("plan.baselineUnsetBadge")}
                tone={baselineSet ? "success" : "neutral"}
              />
              {baselineSet && baselineBig !== null ? (
                <>
                  <ScalableText
                    softBreak
                    testID="money-baseline-amount"
                    style={[styles.amountText, { fontSize: metrics.headingFontSize }]}
                  >
                    {formatGroupedMinor(baselineBig, currency)}
                  </ScalableText>
                  <ScalableText style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                    Immutable baseline locked once. Future forecast updates remain separate from
                    this original target.
                  </ScalableText>
                </>
              ) : (
                <ScalableText
                  testID="money-baseline-unset-note"
                  style={[styles.metaText, { fontSize: metrics.bodyFontSize }]}
                >
                  {t("plan.baselineUnsetNotice")}
                </ScalableText>
              )}
            </SectionCard>

            <SectionCard title={t("plan.forecastLabel")} testID="money-forecast-card">
              <StatusChip
                testID="money-forecast-completeness-chip"
                label={forecastIncomplete ? "[!] Incomplete estimate" : "[OK] Complete forecast"}
                tone={forecastIncomplete ? "warning" : "success"}
              />
              <ScalableText
                softBreak
                testID="money-forecast-amount"
                style={[styles.amountText, { fontSize: metrics.headingFontSize }]}
              >
                {forecastBig !== null
                  ? formatGroupedMinor(forecastBig, currency)
                  : "Unknown / incomplete"}
              </ScalableText>
              {perPersonForecastBig !== null ? (
                <ScalableText
                  softBreak
                  testID="money-forecast-per-person"
                  style={[styles.metaText, { fontSize: metrics.captionFontSize }]}
                >
                  {`Per traveler estimate: ${formatGroupedMinor(perPersonForecastBig, currency)}`}
                </ScalableText>
              ) : null}
              {varianceBig !== null ? (
                <ScalableText
                  softBreak
                  testID="money-forecast-variance"
                  style={[styles.metaText, { fontSize: metrics.captionFontSize }]}
                >
                  {`Difference vs baseline: ${varianceBig >= 0n ? "+" : "-"}${formatGroupedMinor(varianceBig < 0n ? -varianceBig : varianceBig, currency)}`}
                </ScalableText>
              ) : null}
              {forecastRevision !== null ? (
                <ScalableText style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                  {`${t("plan.forecastRevisionLabel")}: ${forecastRevision}`}
                </ScalableText>
              ) : null}
              {forecastIncomplete ? (
                <ScalableText style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                  Missing cost estimates are kept as unknown and are never treated as zero.
                </ScalableText>
              ) : null}
            </SectionCard>

            <SectionCard
              title="Actual spending & refunds (R1.3)"
              surface="soft"
              testID="money-actual-boundary-card"
            >
              <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
                Actual expense logging, group splits, and refund ledgers are not enabled yet in
                this release.
              </ScalableText>
              {onOpenPlan ? (
                <ActionButton
                  testID="money-open-plan-button"
                  variant="secondary"
                  label={t("b51.moneyOpenPlanButton")}
                  onPress={onOpenPlan}
                />
              ) : null}
            </SectionCard>
          </>
        )}
      </View>

      <View style={styles.footerBlock}>
        {onOpenSyncDetails ? (
          <SyncStatusLine
            testID="money-sync-status-line"
            protocolState={protocolState}
            authSyncState={authSyncState}
            conflictCount={tripConflicts.length}
            failedCount={failedCount}
            pendingCount={trip.pendingCount}
            isSyncing={isSyncing}
            isOffline={isOffline}
            lastSyncedAt={lastSyncedAt}
            onPress={onOpenSyncDetails}
          />
        ) : null}
        {onSelectTripNav ? (
          <TripNavigationBar active="money" onSelect={onSelectTripNav} />
        ) : null}
      </View>
    </AdaptiveScreenContainer>
  );
}

const styles = StyleSheet.create({
  mainContent: {
    flexGrow: 1,
  },
  footerBlock: {
    gap: spacing.sm,
    marginTop: spacing.sm,
  },
  headerBlock: {
    gap: spacing.xs,
  },
  eyebrow: {
    color: colors.textSecondary,
    fontWeight: "600",
  },
  heading: {
    fontWeight: "600",
    color: colors.textPrimary,
    letterSpacing: -0.3,
  },
  chipRow: {
    flexDirection: "row",
    flexWrap: "wrap",
    gap: spacing.xs,
    marginTop: spacing.xs,
  },
  softNotice: {
    backgroundColor: colors.surfaceMuted,
    borderRadius: radii.md,
    borderWidth: 1,
    borderColor: colors.line,
    padding: spacing.md,
  },
  noticeText: {
    color: colors.textSecondary,
  },
  amountText: {
    fontWeight: "600",
    color: colors.textPrimary,
  },
  bodyText: {
    color: colors.textPrimary,
  },
  metaText: {
    color: colors.textSecondary,
  },
});
