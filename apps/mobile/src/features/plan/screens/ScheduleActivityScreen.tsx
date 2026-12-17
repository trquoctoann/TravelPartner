import { withDraftAction } from "@/shared/ui/draftCheckpoint";
import React, { useEffect, useRef, useState } from "react";
import { useRouter } from "expo-router";
import { ActionButton, AdaptiveScreenContainer, FormField, ScalableText, SectionCard } from "@/shared/ui/fontLayout";
import { StateBanner } from "@/shared/ui/StateBanner";
import { clearAccountDraft, readAccountDraft, writeAccountDraft } from "@/shared/ui/accountDraftStore";
import { ExecutionAdapterError } from "@/platform/sync/offlineExecution";
import { formatUtcIsoTs, parseStrictUtcIsoTs } from "@/domain/time";
import { humanizeCode } from "@/features/r1_1/shared";
import { contextIsCurrent, contextLabel, contextTimezone, contextParams, dateForDay, dayContexts, placeFitsContext, PlanningFooter, rememberDay, usePlanningData, type DayContext } from "../planningContext";
import { useAccountDraftScope } from "@/shared/ui/useAccountDraftScope";

interface ActivityDraft {
    context: DayContext;
    id: string;
    title: string;
    time: string;
    duration: string;
    notes: string;
    basis: string;
    date: string;
    timezone: string;
    startUtc: string;
    endUtc: string;
    fold: "REJECT" | "EARLIER" | "LATER";
    gap: "REJECT" | "NEXT_VALID" | "SHIFT_FORWARD";
}
// Match the accepted FIXED_INSTANT adapter's projection. End instant remains authoritative.
function instantDuration(startUtc: string, endUtc: string): string | null {
    try {
        const elapsed = parseStrictUtcIsoTs(endUtc).utc_ms - parseStrictUtcIsoTs(startUtc).utc_ms;
        return elapsed > 0 ? String(Math.max(1, Math.floor(elapsed / 60_000))) : null;
    } catch { return null; }
}
export function ScheduleActivityScreen({ tripId, initialContext, placeId, itemId, returnToPlan = false }: {
    tripId: string;
    initialContext: DayContext | null;
    placeId?: string;
    itemId?: string;
    returnToPlan?: boolean;
}) {
    const { data, runtime, trip, accountId, loading, error } = usePlanningData(tripId);
    const router = useRouter();
    const draftKey = `activity:${tripId}:${itemId ?? placeId ?? "rest"}:${initialContext ? contextParams(initialContext) : "missing"}`;
    const [draft, setDraft] = useState<ActivityDraft | null>(() => readAccountDraft(accountId, draftKey));
    const draftScope = `${accountId}:${draftKey}`;
    const draftOwnership=useAccountDraftScope(accountId,draftKey,Boolean(trip)&&runtime.sessionPhase==="AUTHENTICATED");
    const hydratedScope = useRef(draftScope);
    const [hydratedKey, setHydratedKey] = useState(draftScope);
    const [changingDay, setChangingDay] = useState(false);
    const [removeConfirm, setRemoveConfirm] = useState(false);
    const [saving, setSaving] = useState(false);
    const busy = useRef(false);
    const mounted = useRef(true);
    const seq = useRef(0);
    const [actionError, setActionError] = useState<string | null>(null);
    const [reviewAttempt, setReviewAttempt] = useState(0);
    const [review, setReview] = useState<{
        key: string;
        result: Awaited<ReturnType<typeof runtime.previewScheduleItemCreateLocalFirst>>;
    } | null>(null);
    const plan = data?.normalized;
    const item = data?.items.find(i => i.id === itemId);
    const effectivePlaceId = placeId ?? (typeof item?.data.place_id === "string" ? item.data.place_id : undefined);
    const place = data?.places.find(p => p.id === effectivePlaceId);
    const context = draft?.context ?? initialContext;
    const validContext = Boolean(context && plan && data?.plan && contextIsCurrent(plan, data.plan.id, context));
    const writable = trip?.status === "PLANNING" || trip?.status === "ACTIVE";
    const protectedItem = item?.data.kind === "COMPOSITE_TOUR" || item?.data.fixity === "HARD_BOOKING" || Boolean(item?.data.booking_id) || item?.data.execution_status === "DONE";
    const selectedLeg = plan?.legs.find(l => l.legKey === context?.legKey);
    const timezone = draft?.timezone ?? contextTimezone(data?.plan?.data, context, place);
    const activeKey = `${accountId}:${runtime.sessionPhase}:${tripId}:${draftKey}`;
    const active = useRef(activeKey);
    active.current = activeKey;
    useEffect(() => {
        if (hydratedScope.current === draftScope)
            return;
        hydratedScope.current = draftScope;
        seq.current += 1;
        setReview(null);
        setDraft(readAccountDraft(accountId, draftKey));
        setHydratedKey(draftScope);
        setActionError(null);
    }, [draftScope, accountId, draftKey]);
    useEffect(() => () => { mounted.current = false; seq.current += 1; }, []);
    useEffect(() => {
        let cancelled = false;
        if (!accountId || !data || !initialContext || !plan || draft || (itemId && !item))
            return;
        const restored = readAccountDraft<ActivityDraft>(accountId, draftKey);
        if (restored) {
            setDraft(restored);
            return;
        }
        const d = item?.data;
        const date = dateForDay(plan, initialContext.day);
        void (itemId ? Promise.resolve(itemId) : runtime.mintUuidV4()).then(id => {
            if (cancelled)
                return;
            setDraft({ context: initialContext, id, title: String(d?.title ?? place?.data.display_name ?? (placeId ? "" : "Free time / rest")),
                time: String(d?.local_time ?? ""), duration: d?.duration_minutes ? String(d.duration_minutes) : "", notes: String(d?.notes ?? ""),
                timezone: String(d?.iana_timezone ?? contextTimezone(data.plan?.data, initialContext, place) ?? ""), basis: String(d?.time_basis ?? (date ? "FIXED_LOCAL" : "RELATIVE_DAY")), date: String(d?.local_date ?? date ?? ""),
                startUtc: String(d?.start_utc ?? ""), endUtc: String(d?.end_utc ?? ""), fold: (d?.ambiguous_policy ?? "REJECT") as ActivityDraft["fold"], gap: (d?.nonexistent_policy ?? "REJECT") as ActivityDraft["gap"] });
        });
        return () => { cancelled = true; };
    }, [accountId, data, initialContext, plan, itemId, item, place, draft, draftKey, runtime.mintUuidV4]);
    useEffect(() => { if (draft && hydratedKey === draftScope)
        writeAccountDraft(accountId, draftKey, draft,draftOwnership.renderLease); }, [draft, accountId, draftKey, draftScope, hydratedKey,draftOwnership.renderLease]);
    const update = (patch: Partial<ActivityDraft>) => { seq.current += 1; setReview(null); setActionError(null); setDraft(d => d ? { ...d, ...patch } : d); };
    const updateInstant = (field: "startUtc" | "endUtc" | "duration", value: string) => {
        if (!draft) return;
        const next = { ...draft, [field]: value };
        const patch: Partial<ActivityDraft> = { [field]: value };
        if (field === "duration") {
            if (/^\d+$/.test(value) && Number(value) >= 1 && Number(value) <= 10080) {
                try { patch.endUtc = formatUtcIsoTs(parseStrictUtcIsoTs(next.startUtc).utc_ms + Number(value) * 60_000); }
                catch { /* Keep typed input; coherence validation blocks an invalid interval. */ }
            }
        } else patch.duration = instantDuration(next.startUtc, next.endUtc) ?? "";
        update(patch);
    };
    const maxDuration = draft?.basis === "RELATIVE_DAY" ? 1440 : 10080;
    const durationValid = Boolean(draft && /^\d+$/.test(draft.duration) && Number(draft.duration) >= 1 && Number(draft.duration) <= maxDuration);
    const intervalCoherent = !draft || draft.basis !== "FIXED_INSTANT" || instantDuration(draft.startUtc, draft.endUtc) === String(Number(draft.duration));
    const expectedDate = context && plan ? dateForDay(plan, context.day) : null;
    const dateValid = draft?.basis !== "FIXED_LOCAL" || Boolean(expectedDate && draft.date === expectedDate);
    const dayTripWindowValid = !context?.dayTripKey || Boolean(plan?.dayTrips.some(d => d.dayTripKey === context.dayTripKey && d.returnMinuteOfDay !== null));
    const timeValid = Boolean(draft && /^(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$/.test(draft.time));
    const fieldsValid = Boolean(hydratedScope.current === draftScope && draft?.title.trim() && durationValid && intervalCoherent && dateValid && dayTripWindowValid && (draft.basis === "FIXED_INSTANT" ? draft.startUtc && draft.endUtc : timeValid) && timezone);
    const placeValid = !effectivePlaceId || Boolean(place && context && plan && placeFitsContext(plan, context, place));
    const payload = draft && context ? { title: draft.title.trim(), kind: effectivePlaceId ? "SINGLE_PLACE" : "FREE_REST", leg_key: context.legKey, day_index: context.day, day_trip_key: context.dayTripKey ?? null,
        time_basis: draft.basis, iana_timezone: timezone, local_time: draft.basis === "FIXED_INSTANT" ? null : draft.time.length === 5 ? `${draft.time}:00` : draft.time,
        local_date: draft.basis === "FIXED_LOCAL" ? draft.date : null, start_utc: draft.basis === "FIXED_INSTANT" ? draft.startUtc : null, end_utc: draft.basis === "FIXED_INSTANT" ? draft.endUtc : null,
        duration_minutes: Number(draft.duration), ambiguous_policy: draft.fold, nonexistent_policy: draft.gap,
        ...(itemId ? {} : { fixity: "FLEXIBLE", place_id: effectivePlaceId ?? null, is_must_go: data?.wishlist.some(w => w.data.place_id === effectivePlaceId && w.data.priority === "MUST_GO") ?? false }), notes: draft.notes } : null;
    const payloadKey = JSON.stringify(payload);
    const requestKey = `${activeKey}:${runtime.localDataRevision}:${reviewAttempt}:${payloadKey}`;
    const latestRequest = useRef(requestKey);
    latestRequest.current = requestKey;
    const alreadySaved = !itemId && draft && data?.items.some(i => i.id === draft.id);
    useEffect(() => {
        const requestSeq = ++seq.current;
        setReview(null);
        if (!draft || !payload || !fieldsValid || !validContext || !placeValid || !writable || protectedItem || alreadySaved || data?.availability !== "READY" || loading)
            return;
        const timer = setTimeout(() => {
            const call = itemId ? runtime.previewScheduleItemUpdateLocalFirst({ tripId, itemId, patch: payload }) : runtime.previewScheduleItemCreateLocalFirst({ tripId, itemId: draft.id, payload });
            void call.then(result => { if (mounted.current && seq.current === requestSeq && latestRequest.current === requestKey && active.current === activeKey) {
                setReview({ key: requestKey, result });
                setActionError(null);
            } }).catch(e => {
                if (mounted.current && seq.current === requestSeq && latestRequest.current === requestKey)
                    setActionError(e instanceof ExecutionAdapterError ? humanizeCode(e.code) + ". Check the interval and current plan; your draft is kept." : "Validation unavailable. Reopen this draft after access is restored.");
            });
        }, 200);
        return () => { clearTimeout(timer); };
    }, [requestKey, fieldsValid, validContext, placeValid, writable, protectedItem, alreadySaved, data?.availability, loading]);
    const liveReview = review?.key === requestKey ? review.result : null;
    const itemKey = String(item?.data.item_key ?? draft?.id ?? "");
    const red = liveReview?.conflicts.red_errors.filter(e => e.affected_item_ids.includes(itemKey)) ?? [];
    const finish = () => { if (context)
        rememberDay(accountId, tripId, context); router.dismissTo(`/trips/${encodeURIComponent(tripId)}/plan`); };
    const save = withDraftAction(async () => {
        const submittedLease=draftOwnership.lease();
        if (busy.current || !fieldsValid || !draft || !payload || !liveReview || red.length || !writable || protectedItem || !placeValid || !validContext || alreadySaved)
            return;
        busy.current = true;
        setSaving(true);
        setActionError(null);
        const saveKey = activeKey;
        try {
            if (itemId)
                await runtime.queueScheduleItemUpdateLocalFirst({ tripId, itemId, patch: payload, expectedSourceKey: liveReview.sourceKey });
            else
                await runtime.queueScheduleItemCreateLocalFirst({ tripId, itemId: draft.id, payload, expectedSourceKey: liveReview.sourceKey });
            clearAccountDraft(accountId, draftKey,submittedLease);
            if (mounted.current && active.current === saveKey)
                finish();
        }
        catch (e) {
            if (mounted.current && active.current === saveKey) {
                setReview(null);
                setActionError(e instanceof ExecutionAdapterError ? `${humanizeCode(e.code)}. Draft kept. Change or review the interval again.` : "Save unavailable. Draft kept. Check access and retry.");
            }
        }
        finally {
            busy.current = false;
            if (mounted.current)
                setSaving(false);
        }
    });
    const mutateExisting = withDraftAction(async (kind: "remove" | "pin") => {
        const submittedLease=draftOwnership.lease();
        if (busy.current || !itemId || protectedItem || !writable)
            return;
        busy.current = true;
        setSaving(true);
        try {
            if (kind === "remove")
                await runtime.queueScheduleItemDeleteLocalFirst({ tripId, itemId, returnToBackup: true, expectedItemData: item?.data });
            else
                await runtime.queueScheduleItemPinToggleLocalFirst({ tripId, itemId, pinned: item?.data.fixity !== "PINNED", expectedItemData: item?.data });
            clearAccountDraft(accountId, draftKey,submittedLease);
            if (mounted.current && active.current === activeKey)
                finish();
        }
        catch {
            if (mounted.current)
                setActionError("This activity could not be changed. The draft is kept; review the latest saved plan.");
        }
        finally {
            busy.current = false;
            if (mounted.current)
                setSaving(false);
        }
    });
    if (!trip)
        return <AdaptiveScreenContainer testID="planning-trip-unavailable"><ScalableText>This trip is unavailable or access was removed.</ScalableText><ActionButton label="Back to Trips" variant="secondary" onPress={() => router.replace("/")}/></AdaptiveScreenContainer>;
    if (hydratedKey !== draftScope)
        return <AdaptiveScreenContainer><ScalableText>Loading this activity draft…</ScalableText></AdaptiveScreenContainer>;
    return <AdaptiveScreenContainer testID="schedule-activity-screen" draftScope={draftOwnership.scope}>
    <ScalableText accessibilityRole="header" style={{ fontSize: 28, fontWeight: "500" }}>{itemId ? "Edit your activity." : "Make time for it."}</ScalableText>
    {context && plan && <SectionCard title={effectivePlaceId ? String(place?.data.display_name ?? "Place unavailable") : "Free time / rest"} testID="activity-identity"><ScalableText>{contextLabel(plan, context)}</ScalableText><ScalableText>{`${timezone ?? "Timezone unknown"} · ${draft?.basis === "RELATIVE_DAY" ? "Dates not set · No UTC assigned" : draft?.date || "Fixed instant"}`}</ScalableText></SectionCard>}
    {(error || actionError) && <StateBanner tone="error" title="Draft kept" message={actionError ?? error!}/>}
    {(!validContext || !placeValid || !writable || protectedItem) && !loading && <StateBanner tone="warning" title="Scheduling unavailable" message={!placeValid ? "This place needs a lawful return-day-trip context on the selected day. Return to Plan to set up its travel window; no other visit is substituted." : protectedItem ? "This protected activity uses its dedicated booking or execution action." : "The exact day, visit or editable plan is unavailable. Return to Plan and review its current context."}/>}
    {alreadySaved && <StateBanner tone="info" title="Saved on this device" message="This draft's activity is already in your plan. Waiting to sync; another save is blocked." actionLabel="Return to day" onAction={finish}/>}
    {loading && <ScalableText>Loading current planning context…</ScalableText>}
    {draft && <>
      <FormField testID="activity-title" label="Activity name" value={draft.title} onChangeText={title => update({ title })} errorText={!draft.title.trim() ? "Enter an activity name." : undefined} editable={!saving}/>
      {draft.basis === "FIXED_INSTANT" ? <><FormField testID="activity-start-utc" label="Start instant (UTC, with seconds)" value={draft.startUtc} onChangeText={value => updateInstant("startUtc", value)} editable={!saving}/><FormField testID="activity-end-utc" label="End instant (UTC, with seconds)" value={draft.endUtc} onChangeText={value => updateInstant("endUtc", value)} editable={!saving}/></> : <>
        {draft.basis === "FIXED_LOCAL" && <FormField testID="activity-date" label="Selected day's local date" value={draft.date} editable={false} errorText={!dateValid ? "The saved date differs from this day. Change day explicitly or review the current plan." : undefined}/>}
        <FormField testID="activity-time" label="Local start time (HH:MM or HH:MM:SS)" value={draft.time} onChangeText={time => update({ time })} errorText={!timeValid ? "Enter a valid local time, including seconds when needed." : undefined} editable={!saving}/>
      </>}
      <FormField testID="activity-duration" label="Duration in minutes" value={draft.duration} onChangeText={duration => draft.basis === "FIXED_INSTANT" ? updateInstant("duration", duration) : update({ duration })} keyboardType="number-pad" errorText={!durationValid ? `Enter 1–${maxDuration} whole minutes.` : !intervalCoherent ? "Duration differs from the UTC interval. Edit duration or an interval boundary to review again." : undefined} editable={!saving}/>
      <FormField testID="activity-timezone" label="Destination IANA timezone" value={draft.timezone} onChangeText={timezone => update({ timezone })} errorText={!draft.timezone.trim() ? "Enter the actual destination timezone, such as Asia/Tokyo." : undefined} editable={!saving}/>
      <FormField testID="activity-notes" label="Notes (optional)" value={draft.notes} onChangeText={notes => update({ notes })} multiline editable={!saving}/>
      {draft.basis === "FIXED_LOCAL" && <SectionCard title="Daylight saving choices"><ScalableText>Ambiguous or missing local times require an explicit choice. The validated result appears below.</ScalableText>
        {(["REJECT", "EARLIER", "LATER"] as const).map(fold => <ActionButton key={fold} label={`Repeated time: ${fold === "REJECT" ? "Ask me" : fold === "EARLIER" ? "First occurrence" : "Second occurrence"}`} variant={draft.fold === fold ? "primary" : "secondary"} disabled={saving} onPress={() => update({ fold })}/>)}
        {(["REJECT", "NEXT_VALID", "SHIFT_FORWARD"] as const).map(gap => <ActionButton key={gap} label={`Missing time: ${gap === "REJECT" ? "Ask me" : gap === "NEXT_VALID" ? "Next valid time" : "Shift by gap"}`} variant={draft.gap === gap ? "primary" : "secondary"} disabled={saving} onPress={() => update({ gap })}/>)}
      </SectionCard>}
      <ActionButton testID="activity-change-day" label="Change day explicitly" variant="secondary" disabled={saving} onPress={() => setChangingDay(!changingDay)}/>
      {changingDay && plan && data?.plan && dayContexts(plan, data.plan.id).flatMap(c => [c, ...plan.dayTrips.filter(d => d.baseLegKey === c.legKey && d.scheduledDay === c.day).map(d => ({ ...c, dayTripKey: d.dayTripKey }))]).filter(c => !place || placeFitsContext(plan, c, place)).map(c => <ActionButton key={contextParams(c)} label={contextLabel(plan, c)} variant="secondary" onPress={() => { update({ context: c, timezone: contextTimezone(data?.plan?.data, c, place) ?? "", ...(draft.basis === "FIXED_INSTANT" ? {} : { basis: dateForDay(plan, c.day) ? "FIXED_LOCAL" : "RELATIVE_DAY", date: dateForDay(plan, c.day) ?? "" }) }); setChangingDay(false); }}/>)}
      <SectionCard title="Interval & constraint review" testID="activity-review">
        {liveReview ? <><ScalableText>{`${liveReview.proposedItem.local_date ?? `Day ${context?.day}`} · ${liveReview.proposedItem.local_time ?? liveReview.proposedItem.start_utc} · ${liveReview.proposedItem.duration_minutes} min · ${liveReview.proposedItem.iana_timezone}`}</ScalableText>
          {Boolean(liveReview.proposedItem.start_utc) && <ScalableText>{`UTC ${liveReview.proposedItem.start_utc} → ${liveReview.proposedItem.end_utc} · offset ${liveReview.proposedItem.offset_seconds} · fold ${liveReview.proposedItem.fold} · TZDB ${liveReview.proposedItem.tzdb_version}`}</ScalableText>}
          {red.map(e => <ScalableText key={e.finding_fingerprint}>{`Blocking: ${humanizeCode(e.code)}`}</ScalableText>)}
          {liveReview.conflicts.yellow_warnings.map(e => <ScalableText key={e.finding_fingerprint}>{`Warning: ${humanizeCode(e.code)}`}</ScalableText>)}
          {liveReview.conflicts.diagnostics.map((e, i) => <ScalableText key={`${e.code}:${i}`}>{`Unverified: ${humanizeCode(e.code)}`}</ScalableText>)}
          <ScalableText>Unknown opening hours and travel remain unverified. Saving does not certify feasibility.</ScalableText>
        </> : <ScalableText>Complete the interval to validate against the current saved plan. A changed source requires a new review.</ScalableText>}
      </SectionCard>
      <ActionButton testID="activity-revalidate" label="Review current interval again" variant="secondary" disabled={saving || !fieldsValid} onPress={() => { seq.current += 1; setReview(null); setReviewAttempt(n => n + 1); }}/>
      {context?.dayTripKey && plan && <SectionCard title="Return day-trip window">
        <ScalableText>{(() => { const dt = plan.dayTrips.find(d => d.dayTripKey === context.dayTripKey); const minute = dt?.returnMinuteOfDay; return typeof minute === "number" ? `Latest return: ${String(Math.floor(minute / 60)).padStart(2, "0")}:${String(minute % 60).padStart(2, "0")} · Selected Day ${context.day}` : "Return cutoff unavailable. Review this day trip in planning tools."; })()}</ScalableText>
        <ScalableText>Travel out and back must fit this selected day's return window. Unprovided travel allowances remain unverified; no departure or travel duration is invented.</ScalableText>
      </SectionCard>}
      <ActionButton testID="activity-save" label={saving ? "Saving…" : itemId ? "Save changes" : `Add to Day ${context?.day ?? "—"}`} loading={saving} disabled={saving || !fieldsValid || !liveReview || red.length > 0 || !validContext || !placeValid || !writable || protectedItem || Boolean(alreadySaved)} onPress={() => void save()}/>
      {itemId && !protectedItem && <>
        <ActionButton testID="activity-pin" label={item?.data.fixity === "PINNED" ? "Unpin activity" : "Pin activity"} variant="secondary" disabled={saving || !writable} onPress={() => void mutateExisting("pin")}/>
        <ActionButton testID="activity-remove" label="Remove flexible visit" variant="secondary" disabled={saving || !writable} onPress={() => setRemoveConfirm(!removeConfirm)}/>
        {removeConfirm && <SectionCard title="Remove this visit?"><ScalableText>The place remains saved. Its trip intent returns to Backup through the same atomic operation where applicable.</ScalableText><ActionButton testID="activity-confirm-remove" label="Remove visit & return to Backup" variant="danger" disabled={saving} onPress={() => void mutateExisting("remove")}/></SectionCard>}
      </>}
    </>}
    <ActionButton testID="activity-cancel" label="Cancel changes" variant="secondary" disabled={saving} onPress={() => {
        clearAccountDraft(accountId, draftKey,draftOwnership.lease());
        if (returnToPlan) {
            if (initialContext) rememberDay(accountId, tripId, initialContext);
            router.dismissTo(`/trips/${encodeURIComponent(tripId)}/plan`);
        } else router.back();
    }}/>
    <PlanningFooter tripId={tripId} active="plan"/>
  </AdaptiveScreenContainer>;
}
