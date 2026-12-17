import { useAccountDraftScope, useDraftField } from "@/shared/ui/useAccountDraftScope";
import { withDraftAction } from "@/shared/ui/draftCheckpoint";
import React, { useEffect, useState } from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import {
  evaluateCandidateRouteLocally,
  humanizeCode,
  safeFormatMinor,
  StatusChip,
} from "@/features/r1_1/shared";
import { setPendingStructureDraft } from "@/features/r1_1/structureDraftBridge";
import {
  CURRENCY_REGISTRY_VERSION,
  normalizeCostCategory,
} from "@/features/r1_1/wireNormalizers";
import { mapSyncBadgeToStatus } from "@/features/trips/tripHelpers";
import type { VisibleEntityOverlay } from "@/platform/sync/syncStore";
import {
  ActionButton,
  AdaptiveScreenContainer,
  FormField,
  ScalableText,
  SectionCard,
  useAdaptiveFontLayout,
} from "@/shared/ui/fontLayout";
import { StateBanner } from "@/shared/ui/StateBanner";
import { SyncStatusBadge } from "@/shared/ui/SyncStatusBadge";
import { colors, spacing } from "@/shared/ui/tokens";

export interface CandidateRouteEditorScreenProps {
  readonly tripId: string;
  readonly routeId: string;
  readonly onOpenStructurePreview?: () => void;
  readonly onCompareRoutes?: () => void;
  readonly onBack?: () => void;
}

interface StopDraft {
  readonly nights: string;
  readonly estimatedMinor: string;
  readonly overlapLodgingMinor: string;
}

interface TransitDraft {
  readonly estimatedMinor: string;
  readonly durationMinutes: string;
  readonly includedInMainTicket: boolean;
}

function readBoundaryFields(raw: unknown): {
  readonly code: string;
  readonly country: string;
  readonly timezone: string;
} {
  if (!raw || typeof raw !== "object") {
    return { code: "", country: "", timezone: "" };
  }
  const rec = raw as Record<string, unknown>;
  return {
    code: typeof rec.location_code === "string" ? rec.location_code : "",
    country: typeof rec.country_code === "string" ? rec.country_code : "",
    timezone: typeof rec.timezone === "string" ? rec.timezone : "",
  };
}

function parseOptionalBoundaryInput(
  codeRaw: string,
  countryRaw: string,
  timezoneRaw: string
):
  | {
      readonly ok: true;
      readonly value: {
        readonly location_code: string;
        readonly country_code: string;
        readonly timezone: string;
      } | null;
    }
  | { readonly ok: false } {
  const code = codeRaw.trim().toUpperCase();
  const country = countryRaw.trim().toUpperCase();
  const timezone = timezoneRaw.trim();
  if (!code && !country && !timezone) {
    return { ok: true, value: null };
  }
  if (!code || country.length !== 2 || !timezone) {
    return { ok: false };
  }
  return {
    ok: true,
    value: { location_code: code, country_code: country, timezone },
  };
}

export function CandidateRouteEditorScreen({
  tripId,
  routeId,
  onOpenStructurePreview,
  onCompareRoutes,
  onBack,
}: CandidateRouteEditorScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const {
    sessionPhase,
    trips,
    isOffline,
    localDataRevision,
    loadCandidateRoute,
    queueR11CommandLocalFirst,
  } = useAppRuntime();

  const trip = trips.find((item) => item.id === tripId) ?? null;
  const draftOwnership=useAccountDraftScope(useAppRuntime().accountProfile?.accountId,`form:${tripId}:explore/${routeId}`,sessionPhase==="AUTHENTICATED"&&Boolean(trip));
  const tripCurrency = trip?.baseCurrency ?? "USD";
  const isTripExploring = trip?.status === "EXPLORING";
  const isReadOnlyNonExploring = trip !== null && !isTripExploring;

  const [route, setRoute] = useState<VisibleEntityOverlay | null>(null);
  const [loading, setLoading] = useState(true);
  const [actionError, setActionError] = useState<string | null>(null);

  const [titleInput, setTitleInput] = useDraftField(draftOwnership,"titleInput","");
  const [totalDaysInput, setTotalDaysInput] = useDraftField(draftOwnership,"totalDaysInput","5");
  const [travelersInput, setTravelersInput] = useDraftField(draftOwnership,"travelersInput","1");
  const [startBoundaryCode, setStartBoundaryCode] = useDraftField(draftOwnership,"startBoundaryCode","");
  const [startBoundaryCountry, setStartBoundaryCountry] = useDraftField(draftOwnership,"startBoundaryCountry","");
  const [startBoundaryTz, setStartBoundaryTz] = useDraftField(draftOwnership,"startBoundaryTz","");
  const [endBoundaryCode, setEndBoundaryCode] = useDraftField(draftOwnership,"endBoundaryCode","");
  const [endBoundaryCountry, setEndBoundaryCountry] = useDraftField(draftOwnership,"endBoundaryCountry","");
  const [endBoundaryTz, setEndBoundaryTz] = useDraftField(draftOwnership,"endBoundaryTz","");

  const [dayContextsDraft, setDayContextsDraft] = useDraftField<Record<number, string>>(draftOwnership,"dayContextsDraft",{});
  const [stopDrafts, setStopDrafts] = useDraftField<Record<string, StopDraft>>(draftOwnership,"stopDrafts",{});
  const [transitDrafts, setTransitDrafts] = useDraftField<Record<string, TransitDraft>>(draftOwnership,"transitDrafts",{});

  const [insertCity, setInsertCity] = useDraftField(draftOwnership,"insertCity","OSA");
  const [insertCountry, setInsertCountry] = useDraftField(draftOwnership,"insertCountry","JP");
  const [insertTimezone, setInsertTimezone] = useDraftField(draftOwnership,"insertTimezone","Asia/Tokyo");
  const [insertNights, setInsertNights] = useDraftField(draftOwnership,"insertNights","2");
  const [insertEstimate, setInsertEstimate] = useDraftField(draftOwnership,"insertEstimate","");
  const [insertOverlap, setInsertOverlap] = useDraftField(draftOwnership,"insertOverlap","");

  const [dayTripBaseStop, setDayTripBaseStop] = useDraftField(draftOwnership,"dayTripBaseStop","");
  const [dayTripCity, setDayTripCity] = useDraftField(draftOwnership,"dayTripCity","NARA");
  const [dayTripCountry, setDayTripCountry] = useDraftField(draftOwnership,"dayTripCountry","JP");
  const [dayTripEstimate, setDayTripEstimate] = useDraftField(draftOwnership,"dayTripEstimate","");

  const [costCategory, setCostCategory] = useDraftField(draftOwnership,"costCategory","MAIN_TICKET");
  const [costAmountMinor, setCostAmountMinor] = useDraftField(draftOwnership,"costAmountMinor","");
  const [costCurrency, setCostCurrency] = useDraftField(draftOwnership,"costCurrency",tripCurrency);
  const [costFxRate, setCostFxRate] = useDraftField(draftOwnership,"costFxRate","1");

  const META_DIRTY_KEYS = [
    "meta.title",
    "meta.totalDays",
    "meta.travelers",
    "meta.startBoundaryCode",
    "meta.startBoundaryCountry",
    "meta.startBoundaryTz",
    "meta.endBoundaryCode",
    "meta.endBoundaryCountry",
    "meta.endBoundaryTz",
  ] as const;

  const hasLoadedRef = React.useRef(false);
  const restoredDirty=draftOwnership.readField("dirtyKeys");
  const loadedRouteIdRef = React.useRef<string | null>(restoredDirty===undefined?null:routeId);
  const dirtyFieldsRef = React.useRef<Set<string>>(new Set(Array.isArray(restoredDirty)?restoredDirty.filter((key):key is string=>typeof key==="string"):[]));
  const fieldEditSeqRef = React.useRef<Map<string, number>>(new Map());

  const markFieldDirty = (key: string): void => {
    dirtyFieldsRef.current.add(key);
    fieldEditSeqRef.current.set(key, (fieldEditSeqRef.current.get(key) ?? 0) + 1);
    draftOwnership.writeField("dirtyKeys",[...dirtyFieldsRef.current]);
  };

  const snapshotFieldSeqs = (keys: readonly string[]): Map<string, number> => {
    const snap = new Map<string, number>();
    for (const key of keys) {
      snap.set(key, fieldEditSeqRef.current.get(key) ?? 0);
    }
    return snap;
  };

  const clearDirtyIfUnchanged = (snapshot: ReadonlyMap<string, number>): void => {
    for (const [key, seq] of snapshot.entries()) {
      if ((fieldEditSeqRef.current.get(key) ?? 0) === seq) {
        dirtyFieldsRef.current.delete(key);
      }
    }
    draftOwnership.writeField("dirtyKeys",[...dirtyFieldsRef.current]);
  };

  useEffect(() => {
    if (sessionPhase === "CHECKING") {
      return;
    }
    let cancelled = false;
    const routeSwitched = loadedRouteIdRef.current !== routeId;
    if (routeSwitched) {
      dirtyFieldsRef.current.clear();
      fieldEditSeqRef.current.clear();
      hasLoadedRef.current = false;
    }
    if (!hasLoadedRef.current) {
      setLoading(true);
    }
    void loadCandidateRoute(routeId)
      .then((item) => {
        if (!cancelled) {
          loadedRouteIdRef.current = routeId;
          hasLoadedRef.current = true;
          setRoute(item);
          if (item) {
            const dirty = dirtyFieldsRef.current;
            if (routeSwitched || !dirty.has("meta.title")) {
              setTitleInput(String(item.data.title ?? ""));
            }
            if (routeSwitched || !dirty.has("meta.totalDays")) {
              setTotalDaysInput(String(item.data.total_days ?? 1));
            }
            if (routeSwitched || !dirty.has("meta.travelers")) {
              setTravelersInput(String(item.data.expected_travelers ?? 1));
            }

            const sb = readBoundaryFields(item.data.start_boundary);
            if (routeSwitched || !dirty.has("meta.startBoundaryCode")) {
              setStartBoundaryCode(sb.code);
            }
            if (routeSwitched || !dirty.has("meta.startBoundaryCountry")) {
              setStartBoundaryCountry(sb.country);
            }
            if (routeSwitched || !dirty.has("meta.startBoundaryTz")) {
              setStartBoundaryTz(sb.timezone);
            }

            const eb = readBoundaryFields(item.data.end_boundary);
            if (routeSwitched || !dirty.has("meta.endBoundaryCode")) {
              setEndBoundaryCode(eb.code);
            }
            if (routeSwitched || !dirty.has("meta.endBoundaryCountry")) {
              setEndBoundaryCountry(eb.country);
            }
            if (routeSwitched || !dirty.has("meta.endBoundaryTz")) {
              setEndBoundaryTz(eb.timezone);
            }

            const loadedStops = (
              Array.isArray(item.data.main_stops) ? item.data.main_stops : []
            ) as Record<string, unknown>[];
            const freshStopDrafts: Record<string, StopDraft> = {};
            const validStopKeys = new Set<string>();
            for (let idx = 0; idx < loadedStops.length; idx += 1) {
              const s = loadedStops[idx]!;
              const sKey = String(s.stop_key ?? s.stop_id ?? `stop-${idx + 1}`);
              validStopKeys.add(sKey);
              freshStopDrafts[sKey] = {
                nights: String(typeof s.nights === "number" ? s.nights : 0),
                estimatedMinor:
                  s.estimated_minor !== null && s.estimated_minor !== undefined
                    ? String(s.estimated_minor)
                    : "",
                overlapLodgingMinor:
                  s.overlap_lodging_minor !== null && s.overlap_lodging_minor !== undefined
                    ? String(s.overlap_lodging_minor)
                    : "0",
              };
            }
            for (const key of Array.from(dirty)) {
              if (key.startsWith("stop:")) {
                const stopKeyPart = key.slice("stop:".length, key.lastIndexOf(":"));
                if (!validStopKeys.has(stopKeyPart)) {
                  dirty.delete(key);
                }
              }
            }
            setStopDrafts((prev) => {
              const merged: Record<string, StopDraft> = {};
              for (const sKey of validStopKeys) {
                const fresh = freshStopDrafts[sKey]!;
                const existing = routeSwitched ? undefined : prev[sKey];
                merged[sKey] = {
                  nights:
                    existing && dirty.has(`stop:${sKey}:nights`) ? existing.nights : fresh.nights,
                  estimatedMinor:
                    existing && dirty.has(`stop:${sKey}:estimatedMinor`)
                      ? existing.estimatedMinor
                      : fresh.estimatedMinor,
                  overlapLodgingMinor:
                    existing && dirty.has(`stop:${sKey}:overlapLodgingMinor`)
                      ? existing.overlapLodgingMinor
                      : fresh.overlapLodgingMinor,
                };
              }
              return merged;
            });

            if (loadedStops.length > 0) {
              const firstKey = String(
                loadedStops[0]!.stop_key ?? loadedStops[0]!.stop_id ?? "stop-1"
              );
              setDayTripBaseStop((prev) =>
                prev && validStopKeys.has(prev) ? prev : firstKey
              );
            }

            const loadedTransits = (
              Array.isArray(item.data.transits) ? item.data.transits : []
            ) as Record<string, unknown>[];
            const freshTransitDrafts: Record<string, TransitDraft> = {};
            const validTransitKeys = new Set<string>();
            for (let idx = 0; idx < loadedTransits.length; idx += 1) {
              const tr = loadedTransits[idx]!;
              const tKey = String(tr.transit_key ?? tr.transit_id ?? `tr-${idx + 1}`);
              validTransitKeys.add(tKey);
              freshTransitDrafts[tKey] = {
                estimatedMinor:
                  tr.estimated_minor !== null && tr.estimated_minor !== undefined
                    ? String(tr.estimated_minor)
                    : "",
                durationMinutes:
                  typeof tr.estimated_duration_minutes === "number"
                    ? String(tr.estimated_duration_minutes)
                    : "",
                includedInMainTicket: Boolean(tr.included_in_main_ticket),
              };
            }
            for (const key of Array.from(dirty)) {
              if (key.startsWith("transit:")) {
                const transitKeyPart = key.slice("transit:".length, key.lastIndexOf(":"));
                if (!validTransitKeys.has(transitKeyPart)) {
                  dirty.delete(key);
                }
              }
            }
            setTransitDrafts((prev) => {
              const merged: Record<string, TransitDraft> = {};
              for (const tKey of validTransitKeys) {
                const fresh = freshTransitDrafts[tKey]!;
                const existing = routeSwitched ? undefined : prev[tKey];
                merged[tKey] = {
                  estimatedMinor:
                    existing && dirty.has(`transit:${tKey}:estimatedMinor`)
                      ? existing.estimatedMinor
                      : fresh.estimatedMinor,
                  durationMinutes:
                    existing && dirty.has(`transit:${tKey}:durationMinutes`)
                      ? existing.durationMinutes
                      : fresh.durationMinutes,
                  includedInMainTicket:
                    existing && dirty.has(`transit:${tKey}:includedInMainTicket`)
                      ? existing.includedInMainTicket
                      : fresh.includedInMainTicket,
                };
              }
              return merged;
            });

            const loadedTotalDays =
              typeof item.data.total_days === "number" && Number.isInteger(item.data.total_days)
                ? Math.max(1, item.data.total_days)
                : 1;
            const loadedContexts: Record<number, string> = {};
            if (Array.isArray(item.data.day_budget_contexts)) {
              for (const entry of item.data.day_budget_contexts) {
                if (
                  Array.isArray(entry) &&
                  typeof entry[0] === "number" &&
                  Number.isInteger(entry[0]) &&
                  typeof entry[1] === "string" &&
                  validStopKeys.has(entry[1])
                ) {
                  loadedContexts[entry[0]] = entry[1];
                }
              }
            }
            for (const key of Array.from(dirty)) {
              if (key.startsWith("dayContext:")) {
                const dayNum = Number.parseInt(key.slice("dayContext:".length), 10);
                if (!Number.isInteger(dayNum) || dayNum < 1 || dayNum > loadedTotalDays) {
                  dirty.delete(key);
                }
              }
            }
            setDayContextsDraft((prev) => {
              const merged: Record<number, string> = { ...loadedContexts };
              if (!routeSwitched) {
                for (let day = 1; day <= loadedTotalDays; day += 1) {
                  const key = `dayContext:${day}`;
                  if (dirty.has(key)) {
                    const prevStop = prev[day];
                    if (prevStop && validStopKeys.has(prevStop)) {
                      merged[day] = prevStop;
                    } else {
                      dirty.delete(key);
                    }
                  }
                }
              }
              return merged;
            });
          }
          setLoading(false);
        }
      })
      .catch(() => {
        if (!cancelled) {
          hasLoadedRef.current = true;
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [loadCandidateRoute, localDataRevision, routeId, sessionPhase]);

  if (loading) {
    return (
      <AdaptiveScreenContainer testID="route-editor-loading-screen">
        <SectionCard>
          <ScalableText style={[styles.metaText, { fontSize: metrics.bodyFontSize }]}>
            {t("common.loading")}
          </ScalableText>
        </SectionCard>
      </AdaptiveScreenContainer>
    );
  }

  if (!route) {
    return (
      <AdaptiveScreenContainer testID="route-editor-not-found-screen">
        <StateBanner
          testID="route-editor-not-found-banner"
          tone="warning"
          title={t("explore.editorNotFoundTitle")}
          message={t("explore.editorNotFoundBody")}
          actionLabel={onBack ? t("common.back") : undefined}
          onAction={onBack}
        />
      </AdaptiveScreenContainer>
    );
  }

  const summary = evaluateCandidateRouteLocally(route.data, tripCurrency);
  const isAnchor = route.data.is_anchor === true;
  const routeTotalDays =
    typeof route.data.total_days === "number" && Number.isInteger(route.data.total_days)
      ? Math.max(1, route.data.total_days)
      : 1;
  const stops = (Array.isArray(route.data.main_stops) ? route.data.main_stops : []) as Record<
    string,
    unknown
  >[];
  const transits = (Array.isArray(route.data.transits) ? route.data.transits : []) as Record<
    string,
    unknown
  >[];
  const dayTrips = (Array.isArray(route.data.day_trips) ? route.data.day_trips : []) as Record<
    string,
    unknown
  >[];
  const costLines = (Array.isArray(route.data.cost_lines) ? route.data.cost_lines : []) as Record<
    string,
    unknown
  >[];

  const guardExploringTrip = (): boolean => {
    if (!isTripExploring) {
      setActionError(
        t("explore.nonExploringBody", { status: humanizeCode(trip?.status ?? "PLANNING") })
      );
      return false;
    }
    return true;
  };

  const launchStructuralPreview = (command: Record<string, unknown>, label: string): void => {
    setActionError(null);
    if (!guardExploringTrip()) {
      return;
    }
    setPendingStructureDraft({
      targetKind: "candidate_route",
      tripId,
      entityId: route.id,
      command,
      summaryLabel: label,
    },draftOwnership.scope.accountId,draftOwnership.lease());
    onOpenStructurePreview?.();
  };

  const handleSaveMeta = withDraftAction(async (): Promise<void> => {
    setActionError(null);
    if (!guardExploringTrip()) {
      return;
    }
    const days = Number.parseInt(totalDaysInput.trim(), 10);
    const travelers = Number.parseInt(travelersInput.trim(), 10);
    if (
      !titleInput.trim() ||
      !Number.isInteger(days) ||
      days < 1 ||
      days > 90 ||
      !Number.isInteger(travelers) ||
      travelers < 1 ||
      travelers > 20
    ) {
      setActionError(t("explore.validationRequired"));
      return;
    }
    const startBoundaryParsed = parseOptionalBoundaryInput(
      startBoundaryCode,
      startBoundaryCountry,
      startBoundaryTz
    );
    const endBoundaryParsed = parseOptionalBoundaryInput(
      endBoundaryCode,
      endBoundaryCountry,
      endBoundaryTz
    );
    if (!startBoundaryParsed.ok || !endBoundaryParsed.ok) {
      setActionError(t("explore.boundaryPartialError"));
      return;
    }

    const savedMetaSeqs = snapshotFieldSeqs(META_DIRTY_KEYS);
    try {
      await queueR11CommandLocalFirst({
        commandType: "route.update_meta",
        entityType: "candidate_route",
        entityId: route.id,
        tripId,
        payload: {
          title: titleInput.trim(),
          total_days: days,
          expected_travelers: travelers,
          start_boundary: startBoundaryParsed.value,
          end_boundary: endBoundaryParsed.value,
        },
      });
      clearDirtyIfUnchanged(savedMetaSeqs);
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  });

  const handleFillDayContextsFromStops = (): void => {
    setActionError(null);
    if (!guardExploringTrip() || stops.length === 0) {
      return;
    }
    const nextMap: Record<number, string> = {};
    let cursorDay = 1;
    for (let i = 0; i < stops.length; i += 1) {
      const stop = stops[i]!;
      const stopKey = String(stop.stop_key ?? stop.stop_id ?? `stop-${i + 1}`);
      const nights =
        typeof stop.nights === "number" && Number.isInteger(stop.nights)
          ? Math.max(0, stop.nights)
          : 0;
      const isLast = i === stops.length - 1;
      if (nights === 0 && !isLast) {
        if (cursorDay <= routeTotalDays && !nextMap[cursorDay]) {
          nextMap[cursorDay] = stopKey;
        }
      } else {
        const spanEnd = isLast
          ? routeTotalDays
          : Math.min(routeTotalDays, Math.max(cursorDay, cursorDay + nights - 1));
        for (let day = cursorDay; day <= spanEnd; day += 1) {
          if (!nextMap[day]) {
            nextMap[day] = stopKey;
          }
        }
        cursorDay = Math.min(routeTotalDays, cursorDay + nights);
      }
      if (i < stops.length - 1) {
        const tr = transits[i];
        const overnightNights =
          tr && typeof tr.overnight_nights === "number" && tr.overnight_nights > 0
            ? tr.overnight_nights
            : 0;
        for (let o = 0; o < overnightNights && cursorDay <= routeTotalDays; o += 1) {
          if (!nextMap[cursorDay]) {
            nextMap[cursorDay] = stopKey;
          }
          cursorDay += 1;
        }
      }
    }
    const lastStopKey = String(
      stops[stops.length - 1]!.stop_key ?? stops[stops.length - 1]!.stop_id ?? ""
    );
    for (let day = 1; day <= routeTotalDays; day += 1) {
      if (!nextMap[day] && lastStopKey) {
        nextMap[day] = lastStopKey;
      }
    }
    for (let day = 1; day <= routeTotalDays; day += 1) {
      markFieldDirty(`dayContext:${day}`);
    }
    setDayContextsDraft(nextMap);
  };

  const handleSaveDayContexts = withDraftAction(async (): Promise<void> => {
    setActionError(null);
    if (!guardExploringTrip()) {
      return;
    }
    const validStopKeys = new Set(
      stops.map((s, idx) => String(s.stop_key ?? s.stop_id ?? `stop-${idx + 1}`))
    );
    const pairs: [number, string][] = [];
    const dayKeys: string[] = [];
    for (let day = 1; day <= routeTotalDays; day += 1) {
      dayKeys.push(`dayContext:${day}`);
      const assigned = dayContextsDraft[day];
      if (assigned && validStopKeys.has(assigned)) {
        pairs.push([day, assigned]);
      }
    }
    const savedDaySeqs = snapshotFieldSeqs(dayKeys);
    try {
      await queueR11CommandLocalFirst({
        commandType: "route.update_meta",
        entityType: "candidate_route",
        entityId: route.id,
        tripId,
        payload: {
          day_budget_contexts: pairs,
        },
      });
      clearDirtyIfUnchanged(savedDaySeqs);
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  });

  const handleUpdateStopDetails = withDraftAction(async (
    stopKey: string,
    fallbackNights: number
  ): Promise<void> => {
    setActionError(null);
    if (!guardExploringTrip()) {
      return;
    }
    const draft = stopDrafts[stopKey];
    const nightsRaw = (draft?.nights ?? String(fallbackNights)).trim();
    const nights = Number.parseInt(nightsRaw, 10);
    if (!/^\d+$/.test(nightsRaw) || !Number.isInteger(nights) || nights < 0) {
      setActionError(t("explore.validationNonNegativeInt"));
      return;
    }
    const estRaw = (draft?.estimatedMinor ?? "").trim();
    if (estRaw.length > 0 && !/^\d+$/.test(estRaw)) {
      setActionError(t("explore.validationNonNegativeInt"));
      return;
    }
    const overlapRaw = (draft?.overlapLodgingMinor ?? "").trim();
    if (overlapRaw.length > 0 && !/^\d+$/.test(overlapRaw)) {
      setActionError(t("explore.validationNonNegativeInt"));
      return;
    }
    const savedStopSeqs = snapshotFieldSeqs([
      `stop:${stopKey}:nights`,
      `stop:${stopKey}:estimatedMinor`,
      `stop:${stopKey}:overlapLodgingMinor`,
    ]);
    try {
      await queueR11CommandLocalFirst({
        commandType: "route.stop.update_details",
        entityType: "candidate_route",
        entityId: route.id,
        tripId,
        payload: {
          stop_key: stopKey,
          nights,
          estimated_minor: estRaw.length > 0 ? estRaw : null,
          overlap_lodging_minor: overlapRaw.length > 0 ? overlapRaw : "0",
        },
      });
      clearDirtyIfUnchanged(savedStopSeqs);
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  });

  const handleSaveTransit = withDraftAction(async (transit: Record<string, unknown>): Promise<void> => {
    setActionError(null);
    if (!guardExploringTrip()) {
      return;
    }
    const transitKey = String(transit.transit_key ?? transit.transit_id ?? "");
    const draft = transitDrafts[transitKey] ?? {
      estimatedMinor:
        transit.estimated_minor !== null && transit.estimated_minor !== undefined
          ? String(transit.estimated_minor)
          : "",
      durationMinutes:
        typeof transit.estimated_duration_minutes === "number"
          ? String(transit.estimated_duration_minutes)
          : "",
      includedInMainTicket: Boolean(transit.included_in_main_ticket),
    };
    const costRaw = draft.estimatedMinor.trim();
    const durationRaw = draft.durationMinutes.trim();
    if (!draft.includedInMainTicket && costRaw.length > 0 && !/^\d+$/.test(costRaw)) {
      setActionError(t("explore.validationNonNegativeInt"));
      return;
    }
    if (durationRaw.length > 0 && !/^\d+$/.test(durationRaw)) {
      setActionError(t("explore.validationNonNegativeInt"));
      return;
    }

    const parsedCost = draft.includedInMainTicket
      ? "0"
      : costRaw.length > 0
        ? costRaw
        : null;
    const parsedDuration = durationRaw.length > 0 ? Number.parseInt(durationRaw, 10) : null;
    const hasOptions = Array.isArray(transit.options) && transit.options.length > 0;
    const nextStatus =
      draft.includedInMainTicket ||
      parsedCost !== null ||
      parsedDuration !== null ||
      hasOptions
        ? "SPECIFIED"
        : "UNSPECIFIED";

    const savedTransitSeqs = snapshotFieldSeqs([
      `transit:${transitKey}:estimatedMinor`,
      `transit:${transitKey}:durationMinutes`,
      `transit:${transitKey}:includedInMainTicket`,
    ]);
    try {
      await queueR11CommandLocalFirst({
        commandType: "route.transit.upsert",
        entityType: "candidate_route",
        entityId: route.id,
        tripId,
        payload: {
          transit_key: transitKey,
          status: nextStatus,
          estimated_minor: parsedCost,
          estimated_duration_minutes: parsedDuration,
          overnight_kind: String(transit.overnight_kind ?? "NONE"),
          overnight_nights:
            typeof transit.overnight_nights === "number" ? transit.overnight_nights : 0,
          included_in_main_ticket: draft.includedInMainTicket,
        },
      });
      clearDirtyIfUnchanged(savedTransitSeqs);
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  });

  const handleAddDayTrip = withDraftAction(async (): Promise<void> => {
    setActionError(null);
    if (!guardExploringTrip()) {
      return;
    }
    const baseStop = dayTripBaseStop.trim();
    const city = dayTripCity.trim().toUpperCase();
    const country = dayTripCountry.trim().toUpperCase();
    const estRaw = dayTripEstimate.trim();
    if (!baseStop || !city || country.length !== 2) {
      setActionError(t("explore.validationRequired"));
      return;
    }
    if (estRaw.length > 0 && !/^\d+$/.test(estRaw)) {
      setActionError(t("explore.validationNonNegativeInt"));
      return;
    }
    try {
      const existingDtKeys = new Set(
        dayTrips.map((d) => String(d.day_trip_key ?? d.day_trip_id ?? ""))
      );
      let dtSeq = dayTrips.length + 1;
      while (existingDtKeys.has(`dt-${city.toLowerCase()}-${dtSeq}`)) {
        dtSeq += 1;
      }
      await queueR11CommandLocalFirst({
        commandType: "route.day_trip.upsert",
        entityType: "candidate_route",
        entityId: route.id,
        tripId,
        payload: {
          day_trip_key: `dt-${city.toLowerCase()}-${dtSeq}`,
          base_stop_key: baseStop,
          city_code: city,
          country_code: country,
          estimated_minor: estRaw.length > 0 ? estRaw : null,
          notes: "",
        },
      });
      setDayTripEstimate("");
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  });

  const handleAddCostLine = withDraftAction(async (): Promise<void> => {
    setActionError(null);
    if (!guardExploringTrip()) {
      return;
    }
    const currency = costCurrency.trim().toUpperCase();
    const minor = costAmountMinor.trim();
    const rate = costFxRate.trim() || "1";
    const rawCat = costCategory.trim();
    if (!rawCat || currency.length !== 3 || !/^\d+$/.test(minor)) {
      setActionError(t("explore.validationRequired"));
      return;
    }
    const normalizedCategory = normalizeCostCategory(rawCat);
    const existingLineKeys = new Set(
      costLines.map((l) => String(l.line_key ?? l.cost_line_id ?? ""))
    );
    let lineSeq = costLines.length + 1;
    while (existingLineKeys.has(`line-${lineSeq}`)) {
      lineSeq += 1;
    }
    const lineKey = `line-${lineSeq}`;
    const isSameCurrency = currency === tripCurrency;
    try {
      await queueR11CommandLocalFirst({
        commandType: "route.cost_line.upsert",
        entityType: "candidate_route",
        entityId: route.id,
        tripId,
        payload: {
          line_key: lineKey,
          level: "TRIP_LEVEL",
          source_ref_id: "trip",
          category: normalizedCategory,
          unit_basis: "GROUP_FLAT",
          unit_amount_minor: minor,
          unit_currency: currency,
          currency_registry_version: CURRENCY_REGISTRY_VERSION,
          included_in_main_ticket: false,
          notes: rawCat.toUpperCase() === normalizedCategory ? "" : rawCat,
          fx_snapshot: {
            snapshot_key: `fx-${lineKey}-${Date.now()}`,
            base_currency: currency,
            quote_currency: tripCurrency,
            rate: isSameCurrency ? "1" : rate,
            source_type: isSameCurrency ? "PROVIDER_REFERENCE" : "MANUAL_OVERRIDE",
            source_ref: isSameCurrency ? "identity" : "user-entered",
            observed_at_utc: new Date().toISOString(),
            rounding_mode: "ROUND_HALF_EVEN",
            currency_registry_version: CURRENCY_REGISTRY_VERSION,
          },
        },
      });
      setCostAmountMinor("");
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  });

  const handleRemoveCostLine = withDraftAction(async (lineKey: string): Promise<void> => {
    setActionError(null);
    if (!guardExploringTrip()) {
      return;
    }
    try {
      await queueR11CommandLocalFirst({
        commandType: "route.cost_line.remove",
        entityType: "candidate_route",
        entityId: route.id,
        tripId,
        payload: { line_key: lineKey },
      });
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  });

  const stopCityByKey = new Map<string, string>(
    stops.map((s, idx) => [
      String(s.stop_key ?? s.stop_id ?? `stop-${idx + 1}`),
      String(s.city_code ?? ""),
    ])
  );

  return (
    <AdaptiveScreenContainer testID="route-editor-screen" draftScope={draftOwnership.scope}>
      <View style={styles.headerBlock}>
        <ScalableText style={[styles.heading, { fontSize: metrics.headingFontSize }]}>
          {t("explore.editorHeading")}
        </ScalableText>
        <View style={styles.chipRow}>
          {isAnchor ? (
            <StatusChip tone="info" label={t("explore.anchorBadge")} />
          ) : null}
          <StatusChip
            testID="route-editor-completeness-chip"
            tone={summary.validation.is_complete_for_standard_finalize ? "success" : "warning"}
            label={
              summary.validation.is_complete_for_standard_finalize
                ? t("explore.completeBadge")
                : t("explore.incompleteBadge")
            }
          />
          <SyncStatusBadge status={mapSyncBadgeToStatus(route.syncBadge)} />
          {isOffline ? <StatusChip tone="warning" label={t("explore.offlineBadge")} /> : null}
        </View>
      </View>

      {isReadOnlyNonExploring ? (
        <StateBanner
          testID="route-editor-non-exploring-banner"
          tone="info"
          title={t("explore.nonExploringTitle")}
          message={t("explore.nonExploringBody", { status: humanizeCode(trip.status) })}
        />
      ) : null}

      {actionError ? (
        <StateBanner
          testID="route-editor-error-banner"
          tone="error"
          title={t("shell.errorTitle")}
          message={actionError}
        />
      ) : null}

      <SectionCard title={t("explore.metaSectionTitle")} testID="route-editor-meta-card">
        <FormField
          testID="route-editor-title-input"
          label={t("explore.routeTitleLabel")}
          value={titleInput}
          onChangeText={(value) => {
            markFieldDirty("meta.title");
            setTitleInput(value);
          }}
          editable={isTripExploring}
        />
        <FormField
          testID="route-editor-days-input"
          label={t("explore.totalDaysLabel")}
          keyboardType="number-pad"
          value={totalDaysInput}
          onChangeText={(value) => {
            markFieldDirty("meta.totalDays");
            setTotalDaysInput(value);
          }}
          editable={isTripExploring}
        />
        <FormField
          testID="route-editor-travelers-input"
          label={t("explore.travelersLabel")}
          keyboardType="number-pad"
          value={travelersInput}
          onChangeText={(value) => {
            markFieldDirty("meta.travelers");
            setTravelersInput(value);
          }}
          editable={isTripExploring}
        />
        <FormField
          testID="route-editor-start-boundary-code-input"
          label={t("explore.startBoundaryCodeLabel")}
          autoCapitalize="characters"
          value={startBoundaryCode}
          onChangeText={(value) => {
            markFieldDirty("meta.startBoundaryCode");
            setStartBoundaryCode(value);
          }}
          editable={isTripExploring}
        />
        <FormField
          testID="route-editor-start-boundary-country-input"
          label={t("explore.startBoundaryCountryLabel")}
          autoCapitalize="characters"
          value={startBoundaryCountry}
          onChangeText={(value) => {
            markFieldDirty("meta.startBoundaryCountry");
            setStartBoundaryCountry(value);
          }}
          editable={isTripExploring}
        />
        <FormField
          testID="route-editor-start-boundary-tz-input"
          label={t("explore.startBoundaryTimezoneLabel")}
          value={startBoundaryTz}
          onChangeText={(value) => {
            markFieldDirty("meta.startBoundaryTz");
            setStartBoundaryTz(value);
          }}
          editable={isTripExploring}
        />
        <FormField
          testID="route-editor-end-boundary-code-input"
          label={t("explore.endBoundaryCodeLabel")}
          autoCapitalize="characters"
          value={endBoundaryCode}
          onChangeText={(value) => {
            markFieldDirty("meta.endBoundaryCode");
            setEndBoundaryCode(value);
          }}
          editable={isTripExploring}
        />
        <FormField
          testID="route-editor-end-boundary-country-input"
          label={t("explore.endBoundaryCountryLabel")}
          autoCapitalize="characters"
          value={endBoundaryCountry}
          onChangeText={(value) => {
            markFieldDirty("meta.endBoundaryCountry");
            setEndBoundaryCountry(value);
          }}
          editable={isTripExploring}
        />
        <FormField
          testID="route-editor-end-boundary-tz-input"
          label={t("explore.endBoundaryTimezoneLabel")}
          value={endBoundaryTz}
          onChangeText={(value) => {
            markFieldDirty("meta.endBoundaryTz");
            setEndBoundaryTz(value);
          }}
          editable={isTripExploring}
        />
        <ActionButton
          testID="route-editor-save-meta"
          label={t("explore.saveMetaButton")}
          disabled={!isTripExploring}
          onPress={() => {
            void handleSaveMeta();
          }}
        />
      </SectionCard>

      <SectionCard
        title={t("explore.dayContextsSectionTitle")}
        testID="route-editor-day-contexts-card"
      >
        <ScalableText style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
          {t("explore.dayContextsHelp")}
        </ScalableText>
        <ActionButton
          testID="route-day-contexts-fill-from-stops"
          variant="secondary"
          label={t("explore.dayContextsFillButton")}
          disabled={!isTripExploring || stops.length === 0}
          onPress={handleFillDayContextsFromStops}
        />
        {Array.from({ length: routeTotalDays }, (_, idx) => {
          const day = idx + 1;
          const assignedStopKey = dayContextsDraft[day] ?? null;
          const assignedLabel = assignedStopKey
            ? `${stopCityByKey.get(assignedStopKey) ?? assignedStopKey} (${assignedStopKey})`
            : t("explore.dayContextsUnassigned");
          return (
            <View key={day} style={styles.subItem} testID={`route-day-context-row-${day}`}>
              <ScalableText
                softBreak
                style={[styles.itemTitle, { fontSize: metrics.captionFontSize }]}
              >
                {`Day ${day}: ${assignedLabel}`}
              </ScalableText>
              <View style={styles.chipRow}>
                {stops.map((stop, stopIdx) => {
                  const stopKey = String(stop.stop_key ?? stop.stop_id ?? `stop-${stopIdx + 1}`);
                  const cityCode = String(stop.city_code ?? stopKey);
                  const selected = assignedStopKey === stopKey;
                  return (
                    <ActionButton
                      key={stopKey}
                      testID={`route-day-context-${day}-${stopKey}`}
                      variant={selected ? "primary" : "secondary"}
                      label={`${stopIdx + 1}. ${cityCode}`}
                      disabled={!isTripExploring}
                      onPress={() => {
                        markFieldDirty(`dayContext:${day}`);
                        setDayContextsDraft((prev) => ({ ...prev, [day]: stopKey }));
                      }}
                    />
                  );
                })}
              </View>
            </View>
          );
        })}
        <ActionButton
          testID="route-day-contexts-save-button"
          label={t("explore.dayContextsSaveButton")}
          disabled={!isTripExploring}
          onPress={() => {
            void handleSaveDayContexts();
          }}
        />
      </SectionCard>

      <SectionCard title={t("explore.validationSectionTitle")} testID="route-editor-validation-card">
        <ScalableText softBreak style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
          {`${t("explore.groupTotalLabel")}: ${safeFormatMinor(summary.rollup.groupTotalMinor, tripCurrency)}`}
        </ScalableText>
        <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
          {`${t("explore.perPersonLabel")}: ${safeFormatMinor(summary.rollup.perPersonMinor, tripCurrency)} · ${t("explore.perPersonPerDayLabel")}: ${safeFormatMinor(summary.rollup.perPersonPerDayMinor, tripCurrency)}`}
        </ScalableText>
        {summary.validation.structural_errors.map((err) => (
          <ScalableText
            key={err}
            softBreak
            style={[styles.errorText, { fontSize: metrics.captionFontSize }]}
          >
            {humanizeCode(err)}
          </ScalableText>
        ))}
        {summary.validation.completeness_issues.map((issue) => (
          <ScalableText
            key={issue}
            softBreak
            style={[styles.warningText, { fontSize: metrics.captionFontSize }]}
          >
            {`${t("explore.missingItemsPrefix")}: ${humanizeCode(issue)}`}
          </ScalableText>
        ))}
        {summary.validation.country_reentry_warnings.map((warn) => (
          <ScalableText
            key={warn}
            softBreak
            style={[styles.warningText, { fontSize: metrics.captionFontSize }]}
          >
            {humanizeCode(warn)}
          </ScalableText>
        ))}
      </SectionCard>

      <SectionCard title={t("explore.stopsSectionTitle")} testID="route-editor-stops-card">
        {stops.map((stop, idx) => {
          const stopKey = String(stop.stop_key ?? stop.stop_id ?? `stop-${idx + 1}`);
          const cityCode = String(stop.city_code ?? "");
          const countryCode = String(stop.country_code ?? "");
          const nights = typeof stop.nights === "number" ? stop.nights : 0;
          const nextStop = idx + 1 < stops.length ? (stops[idx + 1] ?? null) : null;
          const canMergeNext =
            nextStop !== null &&
            String(nextStop.city_code ?? "").toUpperCase() === cityCode.toUpperCase();
          const draft = stopDrafts[stopKey] ?? {
            nights: String(nights),
            estimatedMinor:
              stop.estimated_minor !== null && stop.estimated_minor !== undefined
                ? String(stop.estimated_minor)
                : "",
            overlapLodgingMinor:
              stop.overlap_lodging_minor !== null && stop.overlap_lodging_minor !== undefined
                ? String(stop.overlap_lodging_minor)
                : "0",
          };

          return (
            <View key={stopKey} style={styles.subItem} testID={`route-stop-row-${stopKey}`}>
              <ScalableText softBreak style={[styles.itemTitle, { fontSize: metrics.bodyFontSize }]}>
                {`${idx + 1}. ${cityCode} (${countryCode}) — ${nights} night(s)`}
              </ScalableText>
              {nights === 0 ? (
                <StatusChip
                  testID={`route-stop-zero-night-${stopKey}`}
                  tone="info"
                  label={t("explore.zeroNightNotice")}
                />
              ) : null}
              <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                {`Estimate: ${safeFormatMinor(stop.estimated_minor as string | null, tripCurrency)} · Overlap: ${safeFormatMinor((stop.overlap_lodging_minor as string | null) ?? "0", tripCurrency)} · TZ: ${String(stop.timezone ?? "UTC")}`}
              </ScalableText>
              <FormField
                testID={`route-stop-nights-input-${stopKey}`}
                label={t("explore.stopNightsLabel")}
                keyboardType="number-pad"
                value={draft.nights}
                editable={isTripExploring}
                onChangeText={(value) => {
                  markFieldDirty(`stop:${stopKey}:nights`);
                  setStopDrafts((prev) => ({
                    ...prev,
                    [stopKey]: { ...(prev[stopKey] ?? draft), nights: value },
                  }));
                }}
              />
              <FormField
                testID={`route-stop-estimate-input-${stopKey}`}
                label={t("explore.stopEstimateLabel")}
                keyboardType="number-pad"
                value={draft.estimatedMinor}
                editable={isTripExploring}
                onChangeText={(value) => {
                  markFieldDirty(`stop:${stopKey}:estimatedMinor`);
                  setStopDrafts((prev) => ({
                    ...prev,
                    [stopKey]: { ...(prev[stopKey] ?? draft), estimatedMinor: value },
                  }));
                }}
              />
              <FormField
                testID={`route-stop-overlap-input-${stopKey}`}
                label={t("explore.stopOverlapLabel")}
                keyboardType="number-pad"
                value={draft.overlapLodgingMinor}
                editable={isTripExploring}
                onChangeText={(value) => {
                  markFieldDirty(`stop:${stopKey}:overlapLodgingMinor`);
                  setStopDrafts((prev) => ({
                    ...prev,
                    [stopKey]: { ...(prev[stopKey] ?? draft), overlapLodgingMinor: value },
                  }));
                }}
              />
              <View style={styles.actionsStack}>
                <ActionButton
                  testID={`route-stop-quick-estimate-${stopKey}`}
                  variant="secondary"
                  label={t("explore.saveStopDetailsButton")}
                  disabled={!isTripExploring}
                  onPress={() => {
                    void handleUpdateStopDetails(stopKey, nights);
                  }}
                />
                {idx > 0 ? (
                  <ActionButton
                    testID={`route-stop-move-up-${stopKey}`}
                    variant="secondary"
                    label={t("explore.moveUpButton")}
                    disabled={!isTripExploring}
                    onPress={() => {
                      const ids = stops.map((s, i) =>
                        String(s.stop_key ?? s.stop_id ?? `stop-${i + 1}`)
                      );
                      const swapped = [...ids];
                      const prev = swapped[idx - 1]!;
                      swapped[idx - 1] = swapped[idx]!;
                      swapped[idx] = prev;
                      launchStructuralPreview(
                        { type: "CandidateReorderStops", ordered_stop_keys: swapped },
                        `Reorder ${cityCode}`
                      );
                    }}
                  />
                ) : null}
                {canMergeNext && nextStop ? (
                  <ActionButton
                    testID={`route-stop-merge-${stopKey}`}
                    variant="secondary"
                    label={t("explore.mergeAdjacentButton")}
                    disabled={!isTripExploring}
                    onPress={() => {
                      const secondKey = String(nextStop.stop_key ?? nextStop.stop_id ?? "");
                      launchStructuralPreview(
                        {
                          type: "CandidateMergeAdjacentStops",
                          first_stop_key: stopKey,
                          second_stop_key: secondKey,
                        },
                        `Merge ${cityCode}`
                      );
                    }}
                  />
                ) : null}
                {stops.length > 1 ? (
                  <ActionButton
                    testID={`route-stop-remove-${stopKey}`}
                    variant="danger"
                    label={t("explore.removeStopButton")}
                    disabled={!isTripExploring}
                    onPress={() => {
                      launchStructuralPreview(
                        { type: "CandidateRemoveStop", stop_key: stopKey },
                        `Remove ${cityCode}`
                      );
                    }}
                  />
                ) : null}
              </View>
            </View>
          );
        })}

        <FormField
          testID="route-insert-city-input"
          label={t("explore.firstCityLabel")}
          autoCapitalize="characters"
          value={insertCity}
          onChangeText={setInsertCity}
          editable={isTripExploring}
        />
        <FormField
          testID="route-insert-country-input"
          label={t("explore.firstCountryLabel")}
          autoCapitalize="characters"
          value={insertCountry}
          onChangeText={setInsertCountry}
          editable={isTripExploring}
        />
        <FormField
          testID="route-insert-timezone-input"
          label={t("explore.firstTimezoneLabel")}
          value={insertTimezone}
          onChangeText={setInsertTimezone}
          editable={isTripExploring}
        />
        <FormField
          testID="route-insert-nights-input"
          label={t("explore.stopNightsLabel")}
          keyboardType="number-pad"
          value={insertNights}
          onChangeText={setInsertNights}
          editable={isTripExploring}
        />
        <FormField
          testID="route-insert-estimate-input"
          label={t("explore.stopEstimateLabel")}
          keyboardType="number-pad"
          value={insertEstimate}
          onChangeText={setInsertEstimate}
          editable={isTripExploring}
        />
        <FormField
          testID="route-insert-overlap-input"
          label={t("explore.stopOverlapLabel")}
          keyboardType="number-pad"
          value={insertOverlap}
          onChangeText={setInsertOverlap}
          editable={isTripExploring}
        />
        <ActionButton
          testID="route-insert-stop-preview-button"
          label={t("explore.addStopButton")}
          disabled={!isTripExploring}
          onPress={() => {
            setActionError(null);
            if (!guardExploringTrip()) {
              return;
            }
            const nightsRaw = insertNights.trim();
            if (!/^\d+$/.test(nightsRaw)) {
              setActionError(t("explore.validationNonNegativeInt"));
              return;
            }
            const nights = Number.parseInt(nightsRaw, 10);
            const estRaw = insertEstimate.trim();
            if (estRaw.length > 0 && !/^\d+$/.test(estRaw)) {
              setActionError(t("explore.validationNonNegativeInt"));
              return;
            }
            const overlapRaw = insertOverlap.trim();
            if (overlapRaw.length > 0 && !/^\d+$/.test(overlapRaw)) {
              setActionError(t("explore.validationNonNegativeInt"));
              return;
            }
            const city = insertCity.trim().toUpperCase();
            const country = insertCountry.trim().toUpperCase();
            const tz = insertTimezone.trim();
            if (!city || country.length !== 2 || !tz) {
              setActionError(t("explore.validationRequired"));
              return;
            }
            const existingStopKeys = new Set(
              stops.map((s) => String(s.stop_key ?? s.stop_id ?? ""))
            );
            let stopSeq = stops.length + 1;
            while (existingStopKeys.has(`stop-${stopSeq}`)) {
              stopSeq += 1;
            }
            const newStopKey = `stop-${stopSeq}`;
            launchStructuralPreview(
              {
                type: "CandidateInsertStop",
                insert_index: stops.length,
                stop: {
                  stop_key: newStopKey,
                  city_code: city,
                  country_code: country,
                  timezone: tz,
                  nights,
                  estimated_minor: estRaw.length > 0 ? estRaw : null,
                  overlap_lodging_minor: overlapRaw.length > 0 ? overlapRaw : "0",
                  notes: "",
                },
              },
              `Insert ${city}`
            );
          }}
        />
      </SectionCard>

      <SectionCard title={t("explore.transitsSectionTitle")} testID="route-editor-transits-card">
        {transits.length === 0 ? (
          <ScalableText style={[styles.metaText, { fontSize: metrics.bodyFontSize }]}>
            {t("explore.transitEmpty")}
          </ScalableText>
        ) : (
          transits.map((tr, idx) => {
            const transitKey = String(tr.transit_key ?? tr.transit_id ?? `tr-${idx + 1}`);
            const fromKey = String(tr.from_stop_key ?? tr.from_stop_id ?? "");
            const toKey = String(tr.to_stop_key ?? tr.to_stop_id ?? "");
            const status = String(tr.status ?? "UNSPECIFIED");
            const draft = transitDrafts[transitKey] ?? {
              estimatedMinor:
                tr.estimated_minor !== null && tr.estimated_minor !== undefined
                  ? String(tr.estimated_minor)
                  : "",
              durationMinutes:
                typeof tr.estimated_duration_minutes === "number"
                  ? String(tr.estimated_duration_minutes)
                  : "",
              includedInMainTicket: Boolean(tr.included_in_main_ticket),
            };
            const durationDisplay =
              typeof tr.estimated_duration_minutes === "number"
                ? `${tr.estimated_duration_minutes} min`
                : "—";

            return (
              <View key={transitKey} style={styles.subItem} testID={`route-transit-row-${transitKey}`}>
                <ScalableText
                  softBreak
                  style={[styles.itemTitle, { fontSize: metrics.bodyFontSize }]}
                >
                  {`${fromKey} -> ${toKey} (${status})`}
                </ScalableText>
                <ScalableText
                  softBreak
                  style={[styles.metaText, { fontSize: metrics.captionFontSize }]}
                >
                  {`Cost: ${safeFormatMinor(tr.estimated_minor as string | null, tripCurrency)} · Duration: ${durationDisplay} · Overnight: ${String(tr.overnight_kind ?? "NONE")}`}
                </ScalableText>
                <ActionButton
                  testID={`route-transit-included-toggle-${transitKey}`}
                  variant={draft.includedInMainTicket ? "primary" : "secondary"}
                  label={
                    draft.includedInMainTicket
                      ? t("explore.transitIncludedOn")
                      : t("explore.transitIncludedOff")
                  }
                  disabled={!isTripExploring}
                  onPress={() => {
                    markFieldDirty(`transit:${transitKey}:includedInMainTicket`);
                    setTransitDrafts((prev) => {
                      const current = prev[transitKey] ?? draft;
                      return {
                        ...prev,
                        [transitKey]: {
                          ...current,
                          includedInMainTicket: !current.includedInMainTicket,
                        },
                      };
                    });
                  }}
                />
                <FormField
                  testID={`route-transit-cost-input-${transitKey}`}
                  label={t("explore.transitCostLabel")}
                  keyboardType="number-pad"
                  value={draft.estimatedMinor}
                  editable={isTripExploring && !draft.includedInMainTicket}
                  onChangeText={(value) => {
                    markFieldDirty(`transit:${transitKey}:estimatedMinor`);
                    setTransitDrafts((prev) => ({
                      ...prev,
                      [transitKey]: { ...(prev[transitKey] ?? draft), estimatedMinor: value },
                    }));
                  }}
                />
                <FormField
                  testID={`route-transit-duration-input-${transitKey}`}
                  label={t("explore.transitDurationLabel")}
                  keyboardType="number-pad"
                  value={draft.durationMinutes}
                  editable={isTripExploring}
                  onChangeText={(value) => {
                    markFieldDirty(`transit:${transitKey}:durationMinutes`);
                    setTransitDrafts((prev) => ({
                      ...prev,
                      [transitKey]: { ...(prev[transitKey] ?? draft), durationMinutes: value },
                    }));
                  }}
                />
                <ActionButton
                  testID={`route-transit-specify-${transitKey}`}
                  variant="secondary"
                  label={t("explore.saveTransitButton")}
                  disabled={!isTripExploring}
                  onPress={() => {
                    void handleSaveTransit(tr);
                  }}
                />
              </View>
            );
          })
        )}
      </SectionCard>

      <SectionCard title={t("explore.dayTripsSectionTitle")} testID="route-editor-daytrips-card">
        {dayTrips.length === 0 ? (
          <ScalableText style={[styles.metaText, { fontSize: metrics.bodyFontSize }]}>
            {t("explore.dayTripsEmpty")}
          </ScalableText>
        ) : (
          dayTrips.map((dt, idx) => {
            const dtKey = String(dt.day_trip_key ?? dt.day_trip_id ?? `dt-${idx + 1}`);
            return (
              <View key={dtKey} style={styles.subItem} testID={`route-daytrip-row-${dtKey}`}>
                <ScalableText
                  softBreak
                  style={[styles.itemTitle, { fontSize: metrics.bodyFontSize }]}
                >
                  {`${String(dt.city_code ?? "")} (${String(dt.country_code ?? "")}) from ${String(dt.base_stop_key ?? dt.base_stop_id ?? "")}`}
                </ScalableText>
                <ActionButton
                  testID={`route-daytrip-remove-${dtKey}`}
                  variant="danger"
                  label={t("explore.removeDayTripButton")}
                  disabled={!isTripExploring}
                  onPress={() => {
                    launchStructuralPreview(
                      { type: "CandidateRemoveDayTrip", day_trip_key: dtKey },
                      `Remove day-trip ${String(dt.city_code ?? dtKey)}`
                    );
                  }}
                />
              </View>
            );
          })
        )}
        {stops.length > 0 ? (
          <View style={styles.subItem}>
            <ScalableText
              softBreak
              style={[styles.itemTitle, { fontSize: metrics.captionFontSize }]}
            >
              {`${t("explore.dayTripBaseStopLabel")}: ${dayTripBaseStop || String(stops[0]!.stop_key ?? stops[0]!.stop_id ?? "stop-1")}`}
            </ScalableText>
            {stops.length > 1 ? (
              <View style={styles.chipRow}>
                {stops.map((stop, stopIdx) => {
                  const sKey = String(stop.stop_key ?? stop.stop_id ?? `stop-${stopIdx + 1}`);
                  const sCity = String(stop.city_code ?? sKey);
                  return (
                    <ActionButton
                      key={sKey}
                      testID={`route-daytrip-base-${sKey}`}
                      variant={dayTripBaseStop === sKey ? "primary" : "secondary"}
                      label={`${stopIdx + 1}. ${sCity}`}
                      disabled={!isTripExploring}
                      onPress={() => setDayTripBaseStop(sKey)}
                    />
                  );
                })}
              </View>
            ) : null}
          </View>
        ) : null}
        <FormField
          testID="route-daytrip-city-input"
          label={t("explore.firstCityLabel")}
          autoCapitalize="characters"
          value={dayTripCity}
          onChangeText={setDayTripCity}
          editable={isTripExploring}
        />
        <FormField
          testID="route-daytrip-country-input"
          label={t("explore.firstCountryLabel")}
          autoCapitalize="characters"
          value={dayTripCountry}
          onChangeText={setDayTripCountry}
          editable={isTripExploring}
        />
        <FormField
          testID="route-daytrip-estimate-input"
          label={t("explore.dayTripEstimateLabel")}
          keyboardType="number-pad"
          value={dayTripEstimate}
          onChangeText={setDayTripEstimate}
          editable={isTripExploring}
        />
        <ActionButton
          testID="route-daytrip-add-button"
          variant="secondary"
          label={t("explore.addDayTripButton")}
          disabled={!isTripExploring}
          onPress={() => {
            void handleAddDayTrip();
          }}
        />
      </SectionCard>

      <SectionCard title={t("explore.costLinesSectionTitle")} testID="route-editor-costs-card">
        <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
          {`Destination: ${safeFormatMinor(summary.rollup.destinationTotalMinor, tripCurrency)} · Transit: ${safeFormatMinor(summary.rollup.internalTransitTotalMinor, tripCurrency)} · Visa: ${safeFormatMinor(summary.rollup.countryVisaTotalMinor, tripCurrency)} · Trip: ${safeFormatMinor(summary.rollup.tripLevelTotalMinor, tripCurrency)}`}
        </ScalableText>
        {costLines.map((line, idx) => {
          const lineKey = String(line.line_key ?? line.line_id ?? `line-${idx + 1}`);
          return (
            <View key={lineKey} style={styles.subItem} testID={`route-cost-line-${lineKey}`}>
              <ScalableText softBreak style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
                {`${humanizeCode(String(line.level ?? "TRIP_LEVEL"))} — ${humanizeCode(String(line.category ?? ""))}`}
              </ScalableText>
              <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                {safeFormatMinor(
                  line.unit_amount_minor as string | null,
                  String(line.unit_currency ?? tripCurrency)
                )}
              </ScalableText>
              <ActionButton
                testID={`route-cost-line-remove-${lineKey}`}
                variant="danger"
                label={t("explore.removeCostLineButton")}
                disabled={!isTripExploring}
                onPress={() => {
                  void handleRemoveCostLine(lineKey);
                }}
              />
            </View>
          );
        })}
        <FormField
          testID="route-cost-category-input"
          label={t("explore.costCategoryLabel")}
          value={costCategory}
          onChangeText={setCostCategory}
          editable={isTripExploring}
        />
        <FormField
          testID="route-cost-amount-input"
          label={t("explore.costAmountLabel")}
          keyboardType="number-pad"
          value={costAmountMinor}
          onChangeText={setCostAmountMinor}
          editable={isTripExploring}
        />
        <FormField
          testID="route-cost-currency-input"
          label={t("explore.costCurrencyLabel")}
          autoCapitalize="characters"
          value={costCurrency}
          onChangeText={setCostCurrency}
          editable={isTripExploring}
        />
        <FormField
          testID="route-cost-fx-input"
          label={t("explore.costFxRateLabel")}
          value={costFxRate}
          onChangeText={setCostFxRate}
          editable={isTripExploring}
        />
        <ActionButton
          testID="route-cost-add-button"
          variant="secondary"
          label={t("explore.addCostLineButton")}
          disabled={!isTripExploring}
          onPress={() => {
            void handleAddCostLine();
          }}
        />
      </SectionCard>

      <View style={styles.actionsStack}>
        {onCompareRoutes ? (
          <ActionButton
            testID="route-editor-compare-button"
            label={t("explore.compareRoutesButton")}
            onPress={onCompareRoutes}
          />
        ) : null}
        {onBack ? (
          <ActionButton
            testID="route-editor-back-button"
            variant="secondary"
            label={t("common.back")}
            onPress={onBack}
          />
        ) : null}
      </View>
    </AdaptiveScreenContainer>
  );
}

const styles = StyleSheet.create({
  headerBlock: {
    gap: 8,
  },
  heading: {
    fontWeight: "700",
    color: colors.textPrimary,
  },
  chipRow: {
    flexDirection: "row",
    flexWrap: "wrap",
    gap: spacing.sm,
  },
  subItem: {
    borderTopWidth: 1,
    borderTopColor: colors.border,
    paddingTop: spacing.sm,
    gap: spacing.xs,
  },
  itemTitle: {
    fontWeight: "600",
    color: colors.textPrimary,
  },
  bodyText: {
    color: colors.textPrimary,
  },
  metaText: {
    color: colors.textSecondary,
  },
  warningText: {
    color: colors.warningText,
  },
  errorText: {
    color: colors.errorText,
  },
  actionsStack: {
    gap: spacing.sm,
  },
});
