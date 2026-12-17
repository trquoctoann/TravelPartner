import React from "react";
import { BackHandler, ScrollView, StyleSheet, Text, TextInput, Pressable } from "react-native";
import { Stack } from "expo-router";
import { ExpoRoot } from "expo-router/build/ExpoRoot";
import { store as routerStore } from "expo-router/build/global-state/router-store";
import { getMockContext } from "expo-router/build/testing-library/mock-config";
import { SafeAreaProvider } from "react-native-safe-area-context";
import { QueryClient, notifyManager } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, cleanup, within } from "@testing-library/react-native";
let mockedDimensions = { width: 360, height: 800, scale: 3, fontScale: 1 };
let mockedDimensionListeners = new Set<() => void>();
jest.mock("react-native/Libraries/Utilities/useWindowDimensions", () => ({ __esModule: true, default: () => require("react").useSyncExternalStore((cb: () => void) => { mockedDimensionListeners.add(cb); return () => mockedDimensionListeners.delete(cb); }, () => mockedDimensions) }));
jest.mock("expo-linking", () => ({ createURL: jest.fn((p: string) => `travelpartner://${p.replace(/^\/+/, "")}`), getInitialURL: jest.fn(async () => null), addEventListener: jest.fn(() => ({ remove: jest.fn() })) }));
import { AppProviders, useAppRuntime, type AppRuntimeContextValue } from "@/bootstrap/providers";
import { TrustedClockService } from "@/platform/time/trustedClock";
import { computeSnapshotChecksumV3, DEFAULT_TRIP_ALERT_SETTINGS, tripScopeId } from "@/platform/sync/cursor";
import type { SyncSnapshotResponseDto } from "@/platform/api/errors";
import type { SyncStore } from "@/platform/sync/syncStore";
import { previewScheduleItemCreateOffline, queueScheduleItemCreateOffline, queueScheduleItemUpdateOffline, queueRippleShiftApplyOffline, queueChecklistItemCreateOffline, queueBookingUpsertOffline, queueLodgingUpsertOffline, queueTripSettingsUpdateOffline, queueTripCompleteOffline } from "@/platform/sync/offlineExecution";
import { clearAllAccountDrafts, readAccountDraft, writeAccountDraft } from "@/shared/ui/accountDraftStore";
import { persistAuthLockMarkerAtomically } from "@/platform/security/startupBootstrap";
import { contextParams, dayContexts, placeFitsContext } from "@/features/plan/planningContext";
import { normalizeTripPlanWire } from "@/features/r1_1/wireNormalizers";
import Home from "../app/index";
import Overview from "../app/trips/[tripId]/index";
import Plan from "../app/trips/[tripId]/plan/index";
import Tools from "../app/trips/[tripId]/plan/tools";
import Picker from "../app/trips/[tripId]/plan/choose-place";
import Activity from "../app/trips/[tripId]/plan/activity";
import Places from "../app/trips/[tripId]/places/index";
import Detail from "../app/trips/[tripId]/places/[placeId]";
import Add from "../app/trips/[tripId]/places/add";
import Explore from "../app/trips/[tripId]/explore/index";
import Compare from "../app/trips/[tripId]/explore/compare";
import Tour from "../app/trips/[tripId]/execution/tour";
import Disruption from "../app/trips/[tripId]/execution/disruption";
import Transport from "../app/trips/[tripId]/execution/transport";
import Bookings from "../app/trips/[tripId]/records/bookings";
import Booking from "../app/trips/[tripId]/records/booking";
import Lodgings from "../app/trips/[tripId]/records/lodgings";
import Lodging from "../app/trips/[tripId]/records/lodging";
import Checklist from "../app/trips/[tripId]/checklist/index";
import ChecklistEdit from "../app/trips/[tripId]/checklist/edit";
import Settings from "../app/trips/[tripId]/settings";
import Lifecycle from "../app/trips/[tripId]/lifecycle";
import Boundaries from "../app/trips/[tripId]/boundaries";
import Trash from "../app/trips/[tripId]/trash";
import Review from "../app/trips/[tripId]/records/review";
import SyncDetails from "../app/trips/[tripId]/more/sync";
import Conflict from "../app/trips/conflict/[operationId]";
import Today from "../app/trips/[tripId]/today";
import ExecutionActivity from "../app/trips/[tripId]/execution/activity";
import Delay from "../app/trips/[tripId]/execution/delay";
import Locked from "../app/locked-reauth";
import { createR1TestFixture, makeDefaultBootstrapResponse, makeFreshAuthTokens, makeTestTripDto, TEST_MOBILE_CONFIG, installActWarningGuard, type R1TestRuntimeFixture } from "./helpers/r1TestHarness";
const ACCOUNT = "acct-b52";
const TRIP = "11111111-1111-4111-8111-111111111152";
const PLAN = "22222222-2222-4222-8222-222222222252";
const PLACE = "33333333-3333-4333-8333-333333333352";
const OUTSIDE = "33333333-3333-4333-8333-333333333353";
const WISH = "44444444-4444-4444-8444-444444444452";
const ids = ["55555555-5555-4555-8555-555555555551", "55555555-5555-4555-8555-555555555552", "55555555-5555-4555-8555-555555555553"];
const scope = tripScopeId(TRIP);
const context = { planId: PLAN, legKey: "tokyo-a", day: 2, side: "ORIGIN" as const, planRevision: 1 };
const metadata = { created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z", deleted_at: null, version: 1 };
interface ReviewFixture { items?: Record<string,unknown>[]; backupFor?: string; bookings?: Record<string,unknown>[]; lodgings?: Record<string,unknown>[]; checklist?: Record<string,unknown>[]; reviews?: Record<string,unknown>[]; currency?: string; planPatch?: Record<string,unknown>; tripPatch?: Record<string,unknown>; anchorUtc?: string; seedCurrentTzdb?: boolean; seedExtra?: (store:SyncStore)=>Promise<void>; }
const REVIEW_ITEM = "66666666-6666-4666-8666-666666666652";
function reviewItem(patch: Record<string,unknown> = {}): Record<string,unknown> {
    return { id:REVIEW_ITEM, trip_id:TRIP, plan_id:PLAN, scope_id:scope, item_key:"review-instant", title:"Review flexible rest", kind:"FREE_REST", fixity:"FLEXIBLE", leg_key:"tokyo-a", day_index:2, day_trip_key:null,
        time_basis:"FIXED_INSTANT", start_utc:"2026-12-02T01:00:17Z", end_utc:"2026-12-02T02:00:17Z", local_date:"2026-12-02", local_time:"10:00:17", iana_timezone:"Asia/Tokyo", duration_minutes:60, place_id:null,
        plan_status:"SCHEDULED", execution_status:"PLANNED", participants:["owner"], notes:"", ...metadata, ...patch };
}
function snapshot(status = "PLANNING", review: ReviewFixture = {}): SyncSnapshotResponseDto {
    const base = { protocol_version: 3 as const, snapshot_cursor: "v3:52:1", latest_control_cursor: "0:0", generated_at: "2026-12-15T00:00:00Z",
        authorized_scopes: [{ scope_id: `account:${ACCOUNT}`, key_epoch: 1, scope_version: 1 }, { scope_id: scope, key_epoch: 1, scope_version: 1 }],
        items: [{ ...makeTestTripDto({ id: TRIP, scope_id: scope, title: "京都 → 東京 · Long Unicode journey", status: status as "PLANNING", base_currency: review.currency ?? "JPY", expected_travelers: 2, start_at_utc: null, end_at_utc: null, start_timezone: null, end_timezone: null }), previous_status: null, alert_settings: { ...DEFAULT_TRIP_ALERT_SETTINGS }, ...review.tripPatch }], tombstones: [],
        candidate_routes: ids.map((id, i) => ({ id, trip_id: TRIP, scope_id: scope, title: `Idea ${i + 1}`, is_anchor: i === 0, day_budget_contexts: Array.from({ length: 5 + i }, (_, d) => [d + 1, "s1"]), total_days: 5 + i, expected_travelers: 2, start_boundary: { location_code: "TYO", country_code: "JP", timezone: "Asia/Tokyo" }, end_boundary: { location_code: "TYO", country_code: "JP", timezone: "Asia/Tokyo" }, main_stops: [{ stop_key: "s1", city_code: "tokyo", country_code: "JP", timezone: "Asia/Tokyo", nights: 4 + i, estimated_minor: "900719925474099301", overlap_lodging_minor: "0" }], transits: [], day_trips: [], cost_lines: [], ...metadata })), candidate_route_tombstones: [],
        trip_plans: [{ id: PLAN, trip_id: TRIP, scope_id: scope, source_candidate_route_id: ids[1], plan_revision: 1, total_days: 5, expected_travelers: 2, time_basis: "RELATIVE_DAY", legs: [
                    { leg_key: "tokyo-a", position: 0, city_code: "tokyo", country_code: "JP", timezone: "Asia/Tokyo", start_day: 1, end_day: 2, nights: 1 },
                    { leg_key: "kyoto", position: 1, city_code: "kyoto", country_code: "JP", timezone: "Asia/Tokyo", start_day: 2, end_day: 4, nights: 2 },
                    { leg_key: "tokyo-b", position: 2, city_code: "tokyo", country_code: "JP", timezone: "Asia/Tokyo", start_day: 4, end_day: 5, nights: 1 }
                ],
                inter_leg_transits: [], boundary_transits: [], day_trips: [{ day_trip_key: "dt-correct", base_leg_key: "tokyo-a", city_code: "nikko", country_code: "JP", scheduled_day: 2, return_minute_of_day: 1080 }, { day_trip_key: "dt-wrong", base_leg_key: "tokyo-b", city_code: "nikko", country_code: "JP", scheduled_day: 4, return_minute_of_day: 1080 }], needs_review: review.reviews ?? [], schedule_items: [{ title: "Legacy ghost must not render" }], ...metadata, ...review.planPatch }],
        trip_budgets: [], places: [{ id: PLACE, scope_id: `account:${ACCOUNT}`, display_name: "Cà phê · 東京公園", city: "tokyo", city_key: "tokyo", country_code: "JP", category: "NATURE", iana_timezone: "Asia/Tokyo", source_type: "MANUAL", opening_hours: null, ...metadata }, { id: OUTSIDE, scope_id: `account:${ACCOUNT}`, display_name: "Nikko private walk", city: "nikko", country_code: "JP", category: "CULTURE", iana_timezone: "Asia/Tokyo", source_type: "MANUAL", ...metadata }],
        wishlist_items: [{ id: WISH, trip_id: TRIP, scope_id: scope, place_id: review.backupFor ?? PLACE, priority: review.backupFor ? "BACKUP" : "MUST_GO", notes: "", ...metadata }], wishlist_item_tombstones: [], bookings: review.bookings ?? [], booking_tombstones: [], schedule_items: review.items ?? [], schedule_item_tombstones: [], trip_lodgings: review.lodgings ?? [], trip_lodging_tombstones: [], checklist_items: review.checklist ?? [], checklist_item_tombstones: [] };
    return { ...base, checksum_sha256: computeSnapshotChecksumV3(base as never) } as unknown as SyncSnapshotResponseDto;
}
async function seed(f: R1TestRuntimeFixture, status = "PLANNING", review: ReviewFixture = {}) {
    const tokens = makeFreshAuthTokens();
    await f.tokenStore.setAccessToken(tokens.accessToken);
    await f.tokenStore.setRefreshToken(tokens.refreshToken);
    await f.tokenStore.setActiveAccountId(ACCOUNT);
    await f.seedLocalAccountData(ACCOUNT, async (store) => { await store.saveAccountProfile(makeDefaultBootstrapResponse({ account_id: ACCOUNT })); await store.applySnapshotResync(snapshot(status,review)); if(review.seedCurrentTzdb!==false && (review.items?.length || review.bookings?.length)) await store.setServerTzdbVersion("2026b"); if(review.anchorUtc) await store.saveTrustedClockAnchor({serverTimeUtc:review.anchorUtc,monotonicMs:1000,clockEpochId:"boot:1",wallClockAtAnchorUtc:review.anchorUtc,anchorState:"ANCHORED",clockSource:"ANDROID_BOOT_ELAPSED_REALTIME",updatedAt:review.anchorUtc}); if(review.seedExtra) await review.seedExtra(store); });
}
async function read<T>(f: R1TestRuntimeFixture, fn: (s: SyncStore) => Promise<T>): Promise<T> { let result!: T; await act(async () => { await f.seedLocalAccountData(ACCOUNT, async (s) => { result = await fn(s); }); }); return result; }
function app(f: R1TestRuntimeFixture, onRuntime: (r: AppRuntimeContextValue) => void, anchorUtc?: string) {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: false } } });
    function Spy() { onRuntime(useAppRuntime()); return null; }
    function Layout() { return <SafeAreaProvider initialMetrics={{ frame: { x: 0, y: 0, width: 360, height: 800 }, insets: { top: 41, left: 0, right: 0, bottom: 24 } }}><AppProviders config={TEST_MOBILE_CONFIG} apiClient={f.apiClient} authClient={f.authClient} tokenStore={f.tokenStore} keyVault={f.keyVault} fileSystem={f.fileSystem} cipher={f.cipher} localDb={f.localDb} connectivityMonitor={f.connectivityMonitor} clockPort={anchorUtc ? {readSample:async()=>({wallClockMs:Date.parse(anchorUtc),monotonicMs:1000,clockEpochId:"boot:1",source:"ANDROID_BOOT_ELAPSED_REALTIME",bootCount:1,hasNativeBootEpoch:true})} : undefined} initialOffline queryClient={queryClient} openAccountStorage={f.openAccountStorage} wipeAccountStorage={f.wipeAccountStorage}><Spy /><Stack /></AppProviders></SafeAreaProvider>; }
    return getMockContext({ _layout: Layout, index: Home, "locked-reauth": Locked, "trips/[tripId]/index": Overview, "trips/[tripId]/plan/index": Plan, "trips/[tripId]/today": Today, "trips/[tripId]/execution/disruption": Disruption, "trips/[tripId]/execution/tour": Tour, "trips/[tripId]/execution/transport": Transport, "trips/[tripId]/records/bookings": Bookings, "trips/[tripId]/records/booking": Booking, "trips/[tripId]/records/lodgings": Lodgings, "trips/[tripId]/records/lodging": Lodging, "trips/[tripId]/records/review": Review, "trips/[tripId]/checklist/index": Checklist, "trips/[tripId]/checklist/edit": ChecklistEdit, "trips/[tripId]/settings": Settings, "trips/[tripId]/lifecycle": Lifecycle, "trips/[tripId]/boundaries": Boundaries, "trips/[tripId]/trash": Trash, "trips/[tripId]/more/sync": SyncDetails, "trips/conflict/[operationId]": Conflict, "trips/[tripId]/execution/activity": ExecutionActivity, "trips/[tripId]/execution/delay": Delay, "trips/[tripId]/plan/tools": Tools, "trips/[tripId]/plan/choose-place": Picker, "trips/[tripId]/plan/activity": Activity, "trips/[tripId]/places/index": Places, "trips/[tripId]/places/[placeId]": Detail, "trips/[tripId]/places/add": Add, "trips/[tripId]/explore/index": Explore, "trips/[tripId]/explore/compare": Compare });
}
beforeAll(() => notifyManager.setNotifyFunction(cb => { act(() => { cb(); }); }));
afterAll(() => notifyManager.setNotifyFunction(cb => cb()));
describe("B5.3 production execution and real SQLite", () => {
    let fixtures: R1TestRuntimeFixture[] = []; let runtime: AppRuntimeContextValue;
    let guard: ReturnType<typeof installActWarningGuard>;
    beforeEach(() => { clearAllAccountDrafts(); routerStore.cleanup(); guard=installActWarningGuard(); });
    afterEach(async()=>{ cleanup(); routerStore.cleanup(); for(const f of fixtures) await f.cleanup(); fixtures=[]; try {guard.assertNoActWarnings();} finally{guard.restore();clearAllAccountDrafts();} });
    async function start(path:string, review:ReviewFixture={}, status="ACTIVE") { const f=createR1TestFixture({initialOffline:true});fixtures.push(f);await seed(f,status,review);const ctx=app(f,r=>{runtime=r;},review.anchorUtc);const view=render(<ExpoRoot context={ctx} location={`http://localhost${path}`}/>);await waitFor(()=>expect(runtime?.accountProfile?.accountId).toBe(ACCOUNT),{timeout:10000});return {f,view,ctx}; }
    const item=reviewItem({time_basis:"FIXED_LOCAL",local_time:"12:15:17",start_utc:"2026-12-02T03:15:17Z",end_utc:"2026-12-02T04:15:17Z"});
    const protectedId="66666666-6666-4666-8666-666666666653";
    const museum=reviewItem({id:protectedId,item_key:"museum",title:"Fixed museum at 13:30",fixity:"HARD_BOOKING",local_time:"13:30:17",start_utc:"2026-12-02T04:30:17Z",end_utc:"2026-12-02T05:30:17Z"});
    it("B6: hidden Today stops projection reads on unrelated revisions and refreshes when its real route regains focus",async()=>{
        const projection=jest.spyOn(TrustedClockService.prototype,"buildLocalTodayProjection");
        try {
            const {f}=await start(`/trips/${TRIP}/today`,{items:[item,museum]});
            await waitFor(()=>expect(screen.getByTestId(`today-open-${REVIEW_ITEM}`)).toBeTruthy());
            fireEvent.press(screen.getByTestId(`today-open-${REVIEW_ITEM}`));
            await waitFor(()=>expect(screen.getByTestId("execution-delay")).toBeTruthy());
            projection.mockClear();
            await act(async()=>{await runtime.queueChecklistItemCreateLocalFirst({tripId:TRIP,title:"Independent task while Today hidden",skipAutoSync:true});});
            expect((await read(f,s=>s.listTripPendingChanges(TRIP))).map(o=>o.commandType)).toEqual(["checklist.item.create"]);
            expect(projection).not.toHaveBeenCalled();
            expect(screen.queryByTestId("trip-today-screen",{includeHiddenElements:true})).toBeNull();
            fireEvent.press(screen.getByText("Return to Today"));
            await waitFor(()=>expect(screen.getByTestId(`today-open-${REVIEW_ITEM}`)).toBeTruthy());
            expect(projection).toHaveBeenCalled();
            expect((await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data?.find(i=>i.id===REVIEW_ITEM)?.data.local_time).toBe("12:15:17");
        } finally {projection.mockRestore();}
    });
    it("B6: Today passes the current device timezone to its guarded reader without changing saved own-zone intervals",async()=>{
        const resolved=Intl.DateTimeFormat.prototype.resolvedOptions;
        const zone=jest.spyOn(Intl.DateTimeFormat.prototype,"resolvedOptions").mockImplementation(()=>({...resolved.call(new Intl.DateTimeFormat()),timeZone:"Pacific/Honolulu"}));
        try {
            const {f}=await start(`/trips/${TRIP}/today`,{items:[item,museum]});
            await waitFor(()=>expect(screen.getByText(/^Device timezone: Pacific\/\u200b?Honolulu$/)).toBeTruthy());
            expect(await read(f,s=>s.listAllPendingOperations())).toEqual([]);
            expect((await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data?.find(i=>i.id===REVIEW_ITEM)?.data).toMatchObject({start_utc:item.start_utc,end_utc:item.end_utc,iana_timezone:item.iana_timezone,local_time:"12:15:17"});
        } finally {zone.mockRestore();}
    });
    it("B6: fresh-install delay stays fail-closed offline and obtains current TZDB only through the accepted authenticated online preview",async()=>{
        const {f}=await start(`/trips/${TRIP}/execution/delay?itemId=${REVIEW_ITEM}`,{items:[item],seedCurrentTzdb:false});
        await waitFor(()=>expect(screen.getByTestId("delay-minutes")).toBeTruthy());
        fireEvent.changeText(screen.getByTestId("delay-minutes"),"10");
        await waitFor(()=>expect(screen.getByText(/Authoritative current server tzdb_version basis/)).toBeTruthy());
        expect(screen.getByTestId("delay-save").props.accessibilityState.disabled).toBe(true);
        expect(f.apiClient.previewRippleShift).not.toHaveBeenCalled();
        expect(await read(f,s=>s.getServerTzdbVersion())).toBeNull();
        const remote=f.apiClient.previewRippleShift;
        const realRemote=remote.getMockImplementation()!;
        remote.mockRejectedValue(new Error("Controlled online preview unavailable"));
        await act(async()=>{f.connectivityMonitor.setOffline(false);await runtime.syncNow({force:true,trigger:"manual"});});
        await waitFor(()=>expect(runtime.isSyncing).toBe(false));
        fireEvent.changeText(screen.getByTestId("delay-minutes"),"11");
        await waitFor(()=>expect(remote).toHaveBeenCalled());
        expect(await read(f,s=>s.getServerTzdbVersion())).toBeNull();
        expect(screen.getByTestId("delay-save").props.accessibilityState.disabled).toBe(true);
        remote.mockImplementation(realRemote);
        fireEvent.changeText(screen.getByTestId("delay-minutes"),"12");
        await waitFor(()=>expect(remote.mock.calls.some(call=>call[1]?.request.delta_minutes===12)).toBe(true));
        expect(await read(f,s=>s.getServerTzdbVersion())).toBe("2025b");
        await waitFor(()=>expect(screen.getByTestId("delay-save").props.accessibilityState.disabled).toBe(false));
        expect(remote.mock.calls.find(call=>call[1]?.request.delta_minutes===12)?.[1]?.request).toMatchObject({anchor_item_id:"review-instant",delta_minutes:12});
        expect(await read(f,s=>s.getServerTzdbVersion())).toBe("2025b");
        expect(await read(f,s=>s.listAllPendingOperations())).toEqual([]);
        expect(screen.getByTestId("delay-minutes").props.value).toBe("12");
        expect((await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data?.find(i=>i.id===REVIEW_ITEM)?.data.local_time).toBe("12:15:17");
    });
    it("B6: Android Back clears only the unsaved delay and returns to Today through the actual activity stack",async()=>{
        const handlers: {call:()=>boolean|null|undefined;active:boolean}[]=[];
        const original=BackHandler.addEventListener;
        const spy=jest.spyOn(BackHandler,"addEventListener").mockImplementation((event,call)=>{
            const subscription=original(event,call);const entry={call,active:true};handlers.push(entry);
            return {remove:()=>{entry.active=false;subscription.remove();}};
        });
        try {
            const {f}=await start(`/trips/${TRIP}/today`,{items:[item,museum]});
            await waitFor(()=>expect(screen.getByTestId(`today-open-${REVIEW_ITEM}`)).toBeTruthy());
            await act(async()=>{await runtime.queueChecklistItemCreateLocalFirst({tripId:TRIP,title:"Retained independent work",skipAutoSync:true});});
            const before=(await read(f,s=>s.listAllPendingOperations())).map(o=>o.operationId);
            fireEvent.press(screen.getByTestId(`today-open-${REVIEW_ITEM}`));
            await waitFor(()=>expect(screen.getByTestId("execution-delay")).toBeTruthy());
            fireEvent.press(screen.getByTestId("execution-delay"));
            await waitFor(()=>expect(screen.getByTestId("delay-minutes").props.value).toBe("0"));
            fireEvent.changeText(screen.getByTestId("delay-minutes"),"20");
            await act(async()=>{for(const h of [...handlers].reverse())if(h.active&&h.call())break;});
            await waitFor(()=>expect(screen.getByTestId(`today-open-${REVIEW_ITEM}`)).toBeTruthy());
            expect(screen.queryByTestId("delay-minutes")).toBeNull();
            expect(readAccountDraft(ACCOUNT,`b53:${TRIP}:delay:${REVIEW_ITEM}`)).toBeNull();
            expect((await read(f,s=>s.listAllPendingOperations())).map(o=>o.operationId)).toEqual(before);
            expect((await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data?.find(i=>i.id===REVIEW_ITEM)?.data.local_time).toBe("12:15:17");
        } finally {spy.mockRestore();}
    });
    it("B6: Today labels flexible, pinned and protected booking timing truthfully without changing guards or saved state",async()=>{
        const pinnedId="66666666-6666-4666-8666-666666666654";
        const pinned=reviewItem({id:pinnedId,item_key:"pinned-stop",title:"Pinned afternoon",fixity:"PINNED",local_time:"15:00:17",start_utc:"2026-12-02T06:00:17Z",end_utc:"2026-12-02T07:00:17Z"});
        const {f}=await start(`/trips/${TRIP}/today`,{items:[item,museum,pinned]});
        await waitFor(()=>expect(screen.getByTestId(`today-open-${pinnedId}`)).toBeTruthy());
        expect(within(screen.getByTestId(`today-item-${REVIEW_ITEM}`)).getByText("Flexible")).toBeTruthy();
        expect(within(screen.getByTestId(`today-item-${protectedId}`)).getByText("Fixed booking")).toBeTruthy();
        expect(within(screen.getByTestId(`today-item-${pinnedId}`)).getByText("Pinned timing")).toBeTruthy();
        expect(within(screen.getByTestId(`today-item-${protectedId}`)).queryByText("Flexible")).toBeNull();
        expect(within(screen.getByTestId(`today-item-${pinnedId}`)).queryByText("Flexible")).toBeNull();
        expect(await read(f,s=>s.listAllPendingOperations())).toEqual([]);
        fireEvent.press(screen.getByTestId(`today-open-${protectedId}`));
        await waitFor(()=>expect(screen.getByTestId("execution-pin").props.accessibilityState.disabled).toBe(true));
        expect((await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data?.find(i=>i.id===protectedId)?.data.fixity).toBe("HARD_BOOKING");
    });
    it("Today read/open is zero-write; explicit status keeps history, and protected pin is unavailable",async()=>{
        const {f}=await start(`/trips/${TRIP}/today`,{items:[item,museum]});
        await waitFor(()=>expect(screen.getByTestId(`today-open-${REVIEW_ITEM}`)).toBeTruthy());
        expect(await read(f,s=>s.listAllPendingOperations())).toEqual([]);
        fireEvent.press(screen.getByTestId(`today-open-${protectedId}`));
        await waitFor(()=>expect(screen.getByTestId("execution-pin").props.accessibilityState.disabled).toBe(true));
        fireEvent.press(screen.getByText("Return to Today"));
        await waitFor(()=>expect(screen.getByTestId(`today-open-${REVIEW_ITEM}`)).toBeTruthy());
        fireEvent.press(screen.getByTestId(`today-open-${REVIEW_ITEM}`));
        await waitFor(()=>expect(screen.getByTestId("execution-status-DONE")).toBeTruthy());
        fireEvent.press(screen.getByTestId("execution-status-DONE"));
        fireEvent.press(screen.getByTestId("execution-status-confirm"));
        await waitFor(()=>expect(screen.getByText("Done and skipped history")).toBeTruthy());
        const ops=await read(f,s=>s.listAllPendingOperations());expect(ops.map(o=>o.commandType)).toEqual(["schedule.item.set_status"]);
        expect((await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data?.find(i=>i.id===REVIEW_ITEM)?.data.execution_status).toBe("DONE");
    });
    it("one live delay workspace shortens reversibly against saved source, preserves fixed museum and saves one atomic adjustment",async()=>{
        const {f}=await start(`/trips/${TRIP}/execution/delay?itemId=${REVIEW_ITEM}`,{items:[item,museum]});
        await waitFor(()=>expect(screen.getByTestId("delay-minutes").props.value).toBe("0"));
        expect(screen.getByTestId("delay-save").props.accessibilityState.disabled).toBe(true);
        fireEvent.changeText(screen.getByTestId("delay-minutes"),"30");
        fireEvent.changeText(screen.getByTestId(`delay-duration-${REVIEW_ITEM}`),"30");
        fireEvent.press(screen.getByTestId(`delay-shorten-${REVIEW_ITEM}`));
        await waitFor(()=>expect(screen.getByTestId(`delay-result-${REVIEW_ITEM}`).props.children).toContain("30 min"));
        expect(await read(f,s=>s.listAllPendingOperations())).toEqual([]);
        fireEvent.press(screen.getByTestId(`delay-shorten-${REVIEW_ITEM}`));
        await waitFor(()=>expect(screen.getByTestId(`delay-result-${REVIEW_ITEM}`).props.children).toContain("60 min"));
        fireEvent.press(screen.getByTestId(`delay-shorten-${REVIEW_ITEM}`));
        await waitFor(()=>expect(screen.getByTestId("delay-save").props.accessibilityState.disabled).toBe(false));
        fireEvent.press(screen.getByTestId("delay-save"));fireEvent.press(screen.getByTestId("delay-save"));
        await waitFor(()=>expect(screen.getByTestId("trip-today-screen")).toBeTruthy());
        const ops=await read(f,s=>s.listAllPendingOperations());expect(ops.map(o=>o.commandType)).toEqual(["schedule.ripple_shift.apply"]);
        const items=(await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data!;
        expect(items.find(i=>i.id===REVIEW_ITEM)?.data).toMatchObject({local_time:"12:45:17",duration_minutes:30});
        expect(items.find(i=>i.id===protectedId)?.data).toMatchObject({start_utc:museum.start_utc,end_utc:museum.end_utc,fixity:"HARD_BOOKING"});
    });
    it("delay Reset and Cancel preserve prior pending work, skip is an unsaved choice with Undo",async()=>{
        const {f}=await start(`/trips/${TRIP}/execution/delay?itemId=${REVIEW_ITEM}`,{items:[item,museum]});
        await waitFor(()=>expect(screen.getByTestId("delay-minutes")).toBeTruthy());
        await act(async()=>{await runtime.queueChecklistItemCreateLocalFirst({tripId:TRIP,title:"Earlier independent checklist",skipAutoSync:true});});
        await waitFor(()=>expect(screen.getByTestId(`delay-skip-${REVIEW_ITEM}`)).toBeTruthy());
        fireEvent.press(screen.getByTestId(`delay-skip-${REVIEW_ITEM}`));expect(screen.getByText("Undo skip")).toBeTruthy();
        fireEvent.press(screen.getByTestId(`delay-skip-${REVIEW_ITEM}`));
        fireEvent.changeText(screen.getByTestId("delay-minutes"),"20");fireEvent.press(screen.getByTestId("delay-reset"));
        expect(screen.getByTestId("delay-minutes").props.value).toBe("0");
        fireEvent.press(screen.getByTestId("delay-cancel"));await waitFor(()=>expect(screen.getByTestId("trip-today-screen")).toBeTruthy());
        expect((await read(f,s=>s.listAllPendingOperations())).map(o=>o.commandType)).toEqual(["checklist.item.create"]);
        expect((await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data?.find(i=>i.id===REVIEW_ITEM)?.data).toMatchObject({start_utc:item.start_utc,duration_minutes:60});
    });
    it("closure cannot be kept or shortened; atomic disruption Skip retains history and queues no preliminary status write",async()=>{
        const placed={...item,place_id:PLACE,kind:"SINGLE_PLACE"};
        const {f}=await start(`/trips/${TRIP}/execution/disruption?itemId=${REVIEW_ITEM}`,{items:[placed,museum]});
        await waitFor(()=>expect(screen.getByTestId("disruption-resume")).toBeTruthy());
        fireEvent.press(screen.getByTestId("disruption-trigger-PLACE_CLOSED"));
        fireEvent.changeText(screen.getByTestId("disruption-resume"),"2026-12-02T03:00:17Z");
        expect(screen.getByTestId(`disruption-keep-${REVIEW_ITEM}`).props.accessibilityState.disabled).toBe(true);
        fireEvent.press(screen.getByTestId(`disruption-skip-${REVIEW_ITEM}`));
        await waitFor(()=>expect(screen.getByTestId("disruption-save").props.accessibilityState.disabled).toBe(false));
        expect(await read(f,s=>s.listAllPendingOperations())).toEqual([]);
        const queue=runtime.queueDisruptionApplyLocalFirst;
        let saved!:()=>void;let failed!:(error:unknown)=>void;
        const completion=new Promise<void>((resolve,reject)=>{saved=resolve;failed=reject;});
        const saveSpy=jest.spyOn(runtime,"queueDisruptionApplyLocalFirst").mockImplementation(params=>{const work=queue(params);void work.then(()=>saved(),failed);return work;});
        try { await act(async()=>{fireEvent.press(screen.getByTestId("disruption-save"));await completion;}); }
        finally { saveSpy.mockRestore(); }
        await waitFor(()=>expect(screen.getByTestId("trip-today-screen")).toBeTruthy());
        const ops=await read(f,s=>s.listAllPendingOperations());expect(ops.map(o=>o.commandType)).toEqual(["schedule.disruption.apply"]);
        const retained=(await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data?.find(i=>i.id===REVIEW_ITEM)?.data;
        expect(retained).toMatchObject({execution_status:"SKIPPED",plan_status:"UNSCHEDULED",day_index:2,leg_key:"tokyo-a",local_time:item.local_time});
        expect((await read(f,s=>s.listWishlistItemsForTrip(TRIP)))[0]?.data.priority).toBe("BACKUP");
    });
    it("disruption defer is unscheduled in the exact eligible visit/day and preserves the fixed record",async()=>{
        const {f}=await start(`/trips/${TRIP}/execution/disruption?itemId=${REVIEW_ITEM}`,{items:[item,museum]});
        await waitFor(()=>expect(screen.getByTestId("disruption-resume")).toBeTruthy());
        fireEvent.press(screen.getByTestId("disruption-trigger-CANCELLATION"));fireEvent.changeText(screen.getByTestId("disruption-resume"),"2026-12-02T03:00:17Z");
        fireEvent.changeText(screen.getByTestId(`disruption-day-${REVIEW_ITEM}`),"1");fireEvent.press(screen.getByTestId(`disruption-defer-${REVIEW_ITEM}`));
        await waitFor(()=>expect(screen.getByTestId("disruption-save").props.accessibilityState.disabled).toBe(false));
        fireEvent.press(screen.getByTestId("disruption-save"));await waitFor(()=>expect(screen.getByTestId("trip-today-screen")).toBeTruthy());
        const rows=(await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data!;
        expect(rows.find(i=>i.id===REVIEW_ITEM)?.data).toMatchObject({day_index:1,leg_key:"tokyo-a",plan_status:"UNSCHEDULED"});
        expect(rows.find(i=>i.id===protectedId)?.data.start_utc).toBe(museum.start_utc);
    });
    it("transport distinguishes exact plan/quote deltas and preserves a fixed departure when retaining its timing issue",async()=>{
        const departure={...museum,local_time:"12:00:17",start_utc:"2026-12-02T03:00:17Z",end_utc:"2026-12-02T04:00:17Z",check_in_buffer_minutes:30,segment_transport:{mode:"TAXI",from_item_id:"review-instant",duration_minutes:15,cost_minor:"150000",cost_currency:"VND"}};
        const from={...item,local_time:"10:45:17",start_utc:"2026-12-02T01:45:17Z",end_utc:"2026-12-02T02:00:17Z",duration_minutes:15};
        const {f}=await start(`/trips/${TRIP}/execution/transport?itemId=${protectedId}`,{currency:"VND",items:[from,departure]});
        await waitFor(()=>expect(screen.getByTestId("transport-duration")).toBeTruthy());
        fireEvent.press(screen.getByTestId("transport-mode-BUS"));fireEvent.changeText(screen.getByTestId("transport-duration"),"40");
        fireEvent.changeText(screen.getByTestId("transport-cost-amount"),"20000");fireEvent.changeText(screen.getByTestId("transport-quote-amount"),"350000");
        await waitFor(()=>expect(screen.getByTestId("transport-delta").props.children).toContain("+25 min"));
        expect(screen.getByTestId("transport-plan-delta").props.children).toContain("-130000 VND");expect(screen.getByTestId("transport-quote-delta").props.children).toContain("-330000 VND");
        fireEvent.press(screen.getByTestId("transport-keep"));await waitFor(()=>expect(screen.getByTestId("transport-save").props.accessibilityState.disabled).toBe(false));
        fireEvent.press(screen.getByTestId("transport-save"));await waitFor(()=>expect(screen.getByTestId("trip-today-screen")).toBeTruthy());
        expect((await read(f,s=>s.listAllPendingOperations())).map(o=>o.commandType)).toEqual(["schedule.transport.switch"]);
        expect((await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data?.find(i=>i.id===protectedId)?.data).toMatchObject({start_utc:departure.start_utc,end_utc:departure.end_utc,fixity:"HARD_BOOKING",segment_transport:{mode:"BUS",duration_minutes:40,cost_minor:"20000"}});
    });
    it("eligible combined transport and ripple produces one command and shifts only the flexible destination",async()=>{
        const from={...item,local_time:"09:00:17",start_utc:"2026-12-02T00:00:17Z",end_utc:"2026-12-02T00:30:17Z",duration_minutes:30};
        const dest=reviewItem({id:protectedId,item_key:"flex-target",time_basis:"FIXED_LOCAL",title:"Flexible destination",local_time:"10:00:17",start_utc:"2026-12-02T01:00:17Z",end_utc:"2026-12-02T02:00:17Z",segment_transport:{mode:"TAXI",from_item_id:"review-instant",duration_minutes:15,cost_minor:"150000",cost_currency:"VND"}});
        const {f}=await start(`/trips/${TRIP}/execution/transport?itemId=${protectedId}`,{currency:"VND",items:[from,dest]});
        await waitFor(()=>expect(screen.getByTestId("transport-duration")).toBeTruthy());fireEvent.press(screen.getByTestId("transport-mode-BUS"));fireEvent.changeText(screen.getByTestId("transport-duration"),"40");fireEvent.press(screen.getByTestId("transport-combined"));
        await waitFor(()=>expect(screen.getByTestId("transport-save").props.accessibilityState.disabled).toBe(false));
        fireEvent.press(screen.getByTestId("transport-save"));await waitFor(()=>expect(screen.getByTestId("trip-today-screen")).toBeTruthy());
        const ops=await read(f,s=>s.listAllPendingOperations());expect(ops.map(o=>o.commandType)).toEqual(["schedule.transport.switch"]);expect(JSON.parse(ops[0]!.payloadJson).request.apply_ripple_shift).toBe(true);
        expect((await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data?.find(i=>i.id===protectedId)?.data.local_time).toBe("10:25:17");
    });
    it("checklist CRUD uses DATE_ONLY, real status and no booking promotion",async()=>{
        const {f}=await start(`/trips/${TRIP}/checklist/edit`);
        await waitFor(()=>expect(screen.getByTestId("record-title")).toBeTruthy());fireEvent.changeText(screen.getByTestId("record-title"),"Giấy tờ · 東京");fireEvent.changeText(screen.getByTestId("record-due_date"),"2026-12-02");
        await waitFor(()=>expect(screen.getByTestId("record-save").props.accessibilityState.disabled).toBe(false));fireEvent.press(screen.getByTestId("record-save"));
        await waitFor(()=>expect(screen.getByTestId("checklist-list-screen")).toBeTruthy());
        let rows=(await read(f,s=>s.listChecklistItemsForTrip(TRIP))).data!;expect(rows[0]?.data).toMatchObject({title:"Giấy tờ · 東京",due_date:"2026-12-02",status:"NOT_STARTED"});const id=rows[0]!.id;
        fireEvent.press(screen.getByTestId(`checklist-status-DONE-${id}`));await waitFor(()=>expect(screen.getByTestId(`checklist-status-NOT_STARTED-${id}`)).toBeTruthy());
        expect((await read(f,s=>s.listBookingsForTrip(TRIP))).data).toHaveLength(0);
        fireEvent.press(screen.getByTestId(`checklist-open-${id}`));await waitFor(()=>expect(screen.getByTestId("record-title").props.value).toBe("Giấy tờ · 東京"));fireEvent.changeText(screen.getByTestId("record-title"),"Revised checklist");
        await waitFor(()=>expect(screen.getByTestId("record-save").props.accessibilityState.disabled).toBe(false));fireEvent.press(screen.getByTestId("record-save"));await waitFor(()=>expect(screen.getByTestId("checklist-list-screen")).toBeTruthy());
        fireEvent.press(screen.getByTestId(`checklist-open-${id}`));await waitFor(()=>expect(screen.getByTestId("record-delete")).toBeTruthy());fireEvent.press(screen.getByTestId("record-delete"));await waitFor(()=>expect(screen.getByTestId("record-save").props.accessibilityState.disabled).toBe(false));fireEvent.press(screen.getByTestId("record-save"));
        await waitFor(()=>expect(screen.getByTestId("checklist-list-screen")).toBeTruthy());expect((await read(f,s=>s.listChecklistItemsForTrip(TRIP))).data).toHaveLength(0);
        expect((await read(f,s=>s.listAllPendingOperations())).map(o=>o.commandType)).toEqual(["checklist.item.create","checklist.item.set_status","checklist.item.update","checklist.item.delete"]);
    });
    it("full booking entry protects exact seconds and private reference; local cancellation retains its source",async()=>{
        const {f}=await start(`/trips/${TRIP}/records/booking`);
        await waitFor(()=>expect(screen.getByTestId("record-title")).toBeTruthy());fireEvent.changeText(screen.getByTestId("record-title"),"Manual museum reservation");fireEvent.press(screen.getByTestId("record-target-tokyo-a"));fireEvent.changeText(screen.getByTestId("record-scheduled_day"),"2");
        fireEvent.changeText(screen.getByTestId("record-local_date"),"2026-12-02");fireEvent.changeText(screen.getByTestId("record-local_time"),"13:30:17");fireEvent.changeText(screen.getByTestId("record-confirmation_ref"),"PRIVATE-REFERENCE-XYZ");
        await waitFor(()=>expect(screen.getByTestId("record-save").props.accessibilityState.disabled).toBe(false));fireEvent.press(screen.getByTestId("record-save"));await waitFor(()=>expect(screen.getByTestId("booking-list-screen")).toBeTruthy());
        const bookings=(await read(f,s=>s.listBookingsForTrip(TRIP))).data!;expect(bookings).toHaveLength(1);const id=bookings[0]!.id;
        expect(bookings[0]!.data).toMatchObject({is_hard_booking:true,local_time:"13:30:17",status:"ACTIVE"});expect(bookings[0]!.data.confirmation_ref).toBeUndefined();expect(bookings[0]!.data.confirmation_ref_redacted).not.toBe("PRIVATE-REFERENCE-XYZ");
        const rows=(await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data!;expect(rows[0]?.data).toMatchObject({fixity:"HARD_BOOKING",booking_id:id,local_time:"13:30:17"});
        fireEvent.press(screen.getByTestId(`booking-open-${id}`));await waitFor(()=>expect(screen.getByTestId("record-delete")).toBeTruthy());fireEvent.press(screen.getByTestId("record-delete"));await waitFor(()=>expect(screen.getByTestId("record-save").props.accessibilityState.disabled).toBe(false));fireEvent.press(screen.getByTestId("record-save"));await waitFor(()=>expect(screen.getByTestId("booking-list-screen")).toBeTruthy());
        expect((await read(f,s=>s.listBookingsForTrip(TRIP))).data?.[0]?.data.status).toBe("CANCELLED");expect((await read(f,s=>s.listAllPendingOperations())).map(o=>o.commandType)).toEqual(["booking.upsert","booking.cancel"]);
    });
    it("lodging has multiple segment fields and exact unknown cost, keeps typed invalid dates",async()=>{
        const {f}=await start(`/trips/${TRIP}/records/lodging`);
        await waitFor(()=>expect(screen.getByTestId("record-name")).toBeTruthy());fireEvent.changeText(screen.getByTestId("record-name"),"Supplied stay");fireEvent.press(screen.getByTestId("record-target-tokyo-a"));
        fireEvent.changeText(screen.getByTestId("record-check_in_local_date"),"2026-12-01");fireEvent.changeText(screen.getByTestId("record-check_out_local_date"),"2026-11-30");expect(screen.getByTestId("record-save").props.accessibilityState.disabled).toBe(true);
        fireEvent.changeText(screen.getByTestId("record-check_out_local_date"),"2026-12-02");fireEvent.changeText(screen.getByTestId("record-check_in_local_time"),"15:00:17");fireEvent.changeText(screen.getByTestId("record-check_out_local_time"),"10:00:19");fireEvent.changeText(screen.getByTestId("record-occupants"),"2");
        await waitFor(()=>expect(screen.getByTestId("record-save").props.accessibilityState.disabled).toBe(false));fireEvent.press(screen.getByTestId("record-save"));await waitFor(()=>expect(screen.getByTestId("lodging-list-screen")).toBeTruthy());
        expect((await read(f,s=>s.listTripLodgingsForTrip(TRIP))).data?.[0]?.data).toMatchObject({leg_key:"tokyo-a",occupants:2,check_in_local_time:"15:00:17",check_out_local_time:"10:00:19",estimated_minor:null});
    });
    it("Yellow preferences reject typed out-of-range input and queue actual seven-key state",async()=>{
        const {f}=await start(`/trips/${TRIP}/settings`);await waitFor(()=>expect(screen.getByTestId("settings-long")).toBeTruthy());fireEvent.changeText(screen.getByTestId("settings-long"),"301");expect(screen.getByTestId("settings-save").props.accessibilityState.disabled).toBe(true);
        fireEvent.changeText(screen.getByTestId("settings-long"),"15");fireEvent.changeText(screen.getByTestId("settings-density"),"12");await waitFor(()=>expect(screen.getByTestId("settings-save").props.accessibilityState.disabled).toBe(false));fireEvent.press(screen.getByTestId("settings-save"));
        await waitFor(()=>expect(screen.getByTestId("settings-save").props.accessibilityState.busy).toBe(false));
        const trips=await read(f,s=>s.listVisibleTrips());expect(trips.find(t=>t.id===TRIP)?.alertSettings).toMatchObject({long_travel_minutes:15,continuous_density_hours:12});expect((await read(f,s=>s.listAllPendingOperations())).map(o=>o.commandType)).toEqual(["trip.settings.update"]);
    });
    it("explicit Complete is independent of checklist and preserves terminal history; Active has no Archive action",async()=>{
        const {f}=await start(`/trips/${TRIP}/lifecycle`,{checklist:[{id:WISH,trip_id:TRIP,scope_id:scope,title:"Still open",phase:"OTHER",status:"NOT_STARTED",...metadata}]});
        await waitFor(()=>expect(screen.getByTestId("lifecycle-trip.complete")).toBeTruthy());expect(screen.queryByTestId("lifecycle-trip.archive")).toBeNull();expect(await read(f,s=>s.listAllPendingOperations())).toEqual([]);
        fireEvent.press(screen.getByTestId("lifecycle-trip.complete"));fireEvent.press(screen.getByTestId("lifecycle-confirm"));await waitFor(()=>expect(screen.getByTestId("lifecycle-save").props.accessibilityState.disabled).toBe(false));fireEvent.press(screen.getByTestId("lifecycle-save"));await waitFor(()=>expect(screen.getByTestId("trip-overview-screen")).toBeTruthy());
        expect((await read(f,s=>s.listVisibleTrips())).find(t=>t.id===TRIP)?.status).toBe("COMPLETED");expect((await read(f,s=>s.listChecklistItemsForTrip(TRIP))).data?.[0]?.data.status).toBe("NOT_STARTED");expect((await read(f,s=>s.listAllPendingOperations())).map(o=>o.commandType)).toEqual(["trip.complete"]);
    });
    it("unanchored Start fails closed with draft retained and no lifecycle write",async()=>{
        const {f}=await start(`/trips/${TRIP}/lifecycle`,{},"PLANNING");await waitFor(()=>expect(screen.getByTestId("lifecycle-trip.activate")).toBeTruthy());fireEvent.press(screen.getByTestId("lifecycle-trip.activate"));fireEvent.press(screen.getByTestId("lifecycle-confirm"));await waitFor(()=>expect(screen.getByText(/Reconnect for current trusted trip time/, {exact:false})).toBeTruthy());expect(screen.getByTestId("lifecycle-save").props.accessibilityState.disabled).toBe(true);expect(await read(f,s=>s.listAllPendingOperations())).toEqual([]);
    });

    it("renewed Needs Review reattachment validates exact target/day and retains the source booking",async()=>{
        const bookingId="77777777-7777-4777-8777-777777777753";
        const {f}=await start(`/trips/${TRIP}/records/review`,{bookings:[{id:bookingId,booking_key:"retained-booking",trip_id:TRIP,plan_id:PLAN,scope_id:scope,title:"Retained reservation",target_kind:"LEG",target_id:"tokyo-a",scheduled_day:2,is_hard_booking:true,status:"NEEDS_REVIEW",time_basis:"RELATIVE_DAY",local_time:"13:30:17",duration_minutes:60,iana_timezone:"Asia/Tokyo",...metadata}],reviews:[{entry_key:"review-retained",source_id:"retained-booking",resolution_status:"OPEN",reason_code:"TARGET_REMOVED"}]});
        await waitFor(()=>expect(screen.getByTestId("review-entry-review-retained")).toBeTruthy());expect(await read(f,s=>s.listAllPendingOperations())).toEqual([]);fireEvent.press(screen.getByTestId("review-entry-review-retained"));fireEvent.press(screen.getByTestId("review-target-tokyo-b"));fireEvent.changeText(screen.getByTestId("review-day"),"2");await waitFor(()=>expect(screen.getByTestId("review-save").props.accessibilityState.disabled).toBe(true));
        fireEvent.changeText(screen.getByTestId("review-day"),"4");await waitFor(()=>expect(screen.getByTestId("review-save").props.accessibilityState.disabled).toBe(false));fireEvent.press(screen.getByTestId("review-save"));await waitFor(()=>expect(screen.getByText("No open Needs review entries.")).toBeTruthy());
        expect((await read(f,s=>s.listBookingsForTrip(TRIP))).data?.[0]?.data).toMatchObject({id:bookingId,target_id:"tokyo-b",scheduled_day:4,status:"ACTIVE"});expect((await read(f,s=>s.listAllPendingOperations())).map(o=>o.commandType)).toEqual(["needs_review.resolve"]);
    });
    it("trusted in-window Start uses the anchored runtime",async()=>{
        const {f,view,ctx}=await start(`/trips/${TRIP}/lifecycle`,{anchorUtc:"2026-12-02T00:00:00Z",tripPatch:{start_at_utc:"2026-12-02T01:00:17Z",end_at_utc:"2026-12-06T01:00:17Z",start_timezone:"Asia/Tokyo",end_timezone:"Asia/Tokyo"}},"PLANNING");
        await waitFor(()=>expect(screen.getByTestId("lifecycle-trip.activate")).toBeTruthy());fireEvent.press(screen.getByTestId("lifecycle-trip.activate"));fireEvent.press(screen.getByTestId("lifecycle-confirm"));await waitFor(()=>expect(screen.getByTestId("lifecycle-save").props.accessibilityState.disabled).toBe(false));fireEvent.press(screen.getByTestId("lifecycle-save"));await waitFor(()=>expect(screen.getByTestId("trip-overview-screen")).toBeTruthy());expect((await read(f,s=>s.listVisibleTrips())).find(t=>t.id===TRIP)?.status).toBe("ACTIVE");
    });
    it("Active boundary edit cannot rewrite actual start and makes zero writes",async()=>{
        const {f}=await start(`/trips/${TRIP}/boundaries`,{anchorUtc:"2026-12-02T00:00:00Z",tripPatch:{start_at_utc:"2026-12-01T01:00:17Z",end_at_utc:"2026-12-06T01:00:19Z",start_timezone:"Asia/Tokyo",end_timezone:"America/New_York"}});
        await waitFor(()=>expect(screen.getByTestId("boundary-start")).toBeTruthy());fireEvent.changeText(screen.getByTestId("boundary-start"),"2026-12-03T01:00:17Z");fireEvent.press(screen.getByTestId("lifecycle-confirm"));await waitFor(()=>expect(screen.getByTestId("lifecycle-save").props.accessibilityState.disabled).toBe(true));expect(screen.getByTestId("boundary-endZone").props.value).toBe("America/New_York");expect(await read(f,s=>s.listAllPendingOperations())).toEqual([]);
    });
    const headId="op-b53-ripple-conflict";
    const conflictSeed: ReviewFixture = {items:[item,museum],seedExtra:async store=>{
        await queueRippleShiftApplyOffline({store,operationId:headId,tripId:TRIP,request:{anchor_item_id:"review-instant",delta_minutes:10,scope_leg_id:"tokyo-a",scope_day_index:2},clientCreatedAtIso:"2026-12-02T00:00:00Z"});
        await store.recordConflict({operationId:headId,conflictKind:"REPREVIEW_REQUIRED",entityType:"trip_plan",serverSnapshot:null,serverVersion:1,detail:"Fresh server plan is required",recordedAtIso:"2026-12-02T00:00:01Z"});
        await queueScheduleItemUpdateOffline({store,operationId:"op-b53-following",tripId:TRIP,itemId:REVIEW_ITEM,patch:{notes:"Following intent stays saved"},clientCreatedAtIso:"2026-12-02T00:00:02Z"});
        await queueChecklistItemCreateOffline({store,operationId:"op-b53-independent",tripId:TRIP,checklistItemId:WISH,title:"Independent task",clientCreatedAtIso:"2026-12-02T00:00:03Z"});
    }};
    it("actual v3 conflict dispatch opens its delay intent on a pre-head current basis; offline keeps draft and independent checklist remains uploadable",async()=>{
        const {f}=await start(`/trips/conflict/${headId}`,conflictSeed);
        await waitFor(()=>expect(screen.getByTestId("delay-minutes").props.value).toBe("10"));
        expect(screen.getByTestId(`delay-item-${REVIEW_ITEM}`)).toBeTruthy();expect(screen.queryByTestId("structure-preview-screen")).toBeNull();
        expect(screen.getByTestId("sync-v3-conflict-details-card").props.children).toContain("Offline");
        const before=await read(f,s=>s.listAllPendingOperations());expect(before).toHaveLength(3);
        await expect(runtime.reapplyExecutionEditorLocalFirst({tripId:TRIP,operationId:headId,intent:{commandType:"schedule.ripple_shift.apply",entityId:PLAN,payload:{request:{anchor_item_id:"review-instant",delta_minutes:10,scope_leg_id:"tokyo-a",scope_day_index:2}}},expectedSourceKey:"unused-offline"})).rejects.toThrow("Reconnect");
        expect((await read(f,s=>s.getNextUploadableOperation()))?.operationId).toBe("op-b53-independent");expect(await read(f,s=>s.listAllPendingOperations())).toEqual(before);
    });
    it("identified discard removes only its head pre-image, retains dependent intent and independent task",async()=>{
        const {f}=await start(`/trips/conflict/${headId}`,conflictSeed);await waitFor(()=>expect(screen.getByTestId("recovery-discard").props.accessibilityState.disabled).toBe(false));
        const discard=jest.spyOn(runtime,"resolveRepreviewDiscardLocalFirst");
        fireEvent.press(screen.getByTestId("recovery-discard"));fireEvent.press(screen.getByTestId("recovery-discard-confirm"));
        try { expect(discard).toHaveBeenCalledWith(headId);await act(async()=>{await discard.mock.results[0]!.value;}); }
        finally { discard.mockRestore(); }
        await waitFor(()=>expect(screen.getByTestId("sync-details-screen")).toBeTruthy());
        const ops=await read(f,s=>s.listAllPendingOperations());expect(ops.map(o=>o.operationId)).toEqual(["op-b53-following","op-b53-independent"]);expect(await read(f,s=>s.getExecutionPreimage(headId))).toBeNull();expect((await read(f,s=>s.listChecklistItemsForTrip(TRIP))).data?.[0]?.data.title).toBe("Independent task");
    });
    it("local transaction failure retains the delay proposal and rolls back queue/pre-image; retry queues exactly once",async()=>{
        const {f}=await start(`/trips/${TRIP}/execution/delay?itemId=${REVIEW_ITEM}`,{items:[item,museum],seedExtra:async store=>{
            await (store as unknown as {db:import("@/platform/database/sqlite").EncryptedSqliteAdapter}).db.runAsync("CREATE TRIGGER b53_fail_save BEFORE INSERT ON pending_operations WHEN NEW.command_type = 'schedule.ripple_shift.apply' BEGIN SELECT RAISE(ABORT, 'test local transaction failure'); END");
        }});
        await waitFor(()=>expect(screen.getByTestId("delay-minutes")).toBeTruthy());fireEvent.changeText(screen.getByTestId("delay-minutes"),"10");await waitFor(()=>expect(screen.getByTestId("delay-save").props.accessibilityState.disabled).toBe(false));fireEvent.press(screen.getByTestId("delay-save"));await waitFor(()=>expect(screen.getByText(/test local transaction failure/, {exact:false})).toBeTruthy());expect(screen.getByTestId("delay-minutes").props.value).toBe("10");expect(await read(f,s=>s.listAllPendingOperations())).toEqual([]);expect(await read(f,s=>s.listExecutionPreimagesForScope(scope))).toEqual([]);
        await read(f,async s=>{await (s as unknown as {db:import("@/platform/database/sqlite").EncryptedSqliteAdapter}).db.runAsync("DROP TRIGGER b53_fail_save");});fireEvent.press(screen.getByTestId("delay-save"));await waitFor(()=>expect(screen.getByTestId("trip-today-screen")).toBeTruthy());expect((await read(f,s=>s.listAllPendingOperations())).map(o=>o.commandType)).toEqual(["schedule.ripple_shift.apply"]);
    });

    it("current v3 reapply uses shared preparation in the original queue slot; real ACK alone clears pending",async()=>{
        const {f}=await start(`/trips/conflict/${headId}`,{items:[item],seedExtra:async store=>{
            await queueRippleShiftApplyOffline({store,operationId:headId,tripId:TRIP,request:{anchor_item_id:"review-instant",delta_minutes:10,scope_leg_id:"tokyo-a",scope_day_index:2},clientCreatedAtIso:"2026-12-02T00:00:00Z"});await store.recordConflict({operationId:headId,conflictKind:"REPREVIEW_REQUIRED",entityType:"trip_plan",serverSnapshot:null,serverVersion:1,detail:"Renew basis",recordedAtIso:"2026-12-02T00:00:01Z"});
        }});
        await waitFor(()=>expect(screen.getByTestId("delay-minutes").props.value).toBe("10"));
        f.apiClient.pullSyncChanges.mockImplementation(async query=>({protocol_version:3,changes:[],next_cursor:query?.cursor ?? "v3:52:1",entitlement_events:[],next_control_cursor:"0:0",has_more:false,server_time:"2026-12-02T00:00:00Z"}));
        let ack!: (value:unknown)=>void;f.apiClient.executeSyncCommand.mockImplementation(async body=>await new Promise(resolve=>{ack=resolve as never;}));
        await act(async()=>{f.connectivityMonitor.setOffline(false);});await waitFor(()=>expect(runtime.isSyncing).toBe(false));
        const intent={commandType:"schedule.ripple_shift.apply" as const,entityId:PLAN,payload:{request:{anchor_item_id:"review-instant",delta_minutes:10,scope_leg_id:"tokyo-a",scope_day_index:2}}};
        let prepared!:Awaited<ReturnType<typeof runtime.previewExecutionEditorLocalFirst>>;
        await act(async()=>{prepared=await runtime.previewExecutionEditorLocalFirst({tripId:TRIP,operationId:headId,intent});});
        const old=(await read(f,s=>s.listAllPendingOperations()))[0]!;
        await act(async()=>{await runtime.reapplyExecutionEditorLocalFirst({tripId:TRIP,operationId:headId,intent,expectedSourceKey:prepared.sourceKey});});
        await waitFor(()=>expect(f.apiClient.executeSyncCommand).toHaveBeenCalledTimes(1));
        const queued=(await read(f,s=>s.listAllPendingOperations()))[0]!;expect(queued.operationId).not.toBe(headId);expect(queued.seq).toBe(old.seq);expect(queued.status).toBe("PENDING");
        const overlay=(await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data![0]!;expect(overlay.data.local_time).toBe("12:25:17");expect(overlay.syncBadge).toBe("Pending sync");
        const plan=(await read(f,s=>s.getTripPlanForTrip(TRIP)))!;
        await act(async()=>{ack({operation_id:queued.operationId,replayed:false,entity_type:"trip_plan",entity_id:PLAN,scope_id:scope,version:2,change_seq:1,applied_at:"2026-12-02T00:00:10Z",server_trip:snapshot("ACTIVE").items[0],affected_entities:[{entity_type:"trip_plan",entity_id:PLAN,scope_id:scope,committed_version:2,change_seq:1,deleted_at:null,snapshot:{...plan.data,version:2}},{entity_type:"schedule_item",entity_id:REVIEW_ITEM,scope_id:scope,committed_version:2,change_seq:2,deleted_at:null,snapshot:{...overlay.data,version:2}}]});});
        await waitFor(()=>{expect(runtime.isSyncing).toBe(false);expect(runtime.lastSyncResult).toMatchObject({status:"OK",pushedCount:1});});expect(await read(f,s=>s.listAllPendingOperations())).toEqual([]);expect(await read(f,s=>s.getExecutionPreimage(queued.operationId))).toBeNull();
    });
    it("late preview A cannot enable or replace input B; save revalidates the exact current proposal",async()=>{
        const {f}=await start(`/trips/${TRIP}/execution/delay?itemId=${REVIEW_ITEM}`,{items:[item]});await waitFor(()=>expect(screen.getByTestId("delay-minutes")).toBeTruthy());
        const real=runtime.previewRippleShiftLocalFirst;let release!:(value:Awaited<ReturnType<typeof real>>)=>void;let held!:Awaited<ReturnType<typeof real>>;
        const spy=jest.spyOn(runtime,"previewRippleShiftLocalFirst").mockImplementation(async params=>{const result=await real(params);if(params.request.delta_minutes===10){held=result;return await new Promise(resolve=>{release=resolve;});}return result;});
        fireEvent.changeText(screen.getByTestId("delay-minutes"),"10");await waitFor(()=>expect(release).toBeDefined());fireEvent.changeText(screen.getByTestId("delay-minutes"),"20");await waitFor(()=>expect(screen.getByTestId(`delay-result-${REVIEW_ITEM}`).props.children).toContain("12:35:17"));
        await act(async()=>{release(held);});expect(screen.getByTestId(`delay-result-${REVIEW_ITEM}`).props.children).toContain("12:35:17");spy.mockRestore();
        fireEvent.press(screen.getByTestId("delay-save"));await waitFor(()=>expect(screen.getByTestId("trip-today-screen")).toBeTruthy());expect(JSON.parse((await read(f,s=>s.listAllPendingOperations()))[0]!.payloadJson).request.delta_minutes).toBe(20);
    });
    it("temporary lock hides the delay workspace and preserves its RAM draft; scope draft purge includes the new key",async()=>{
        const {f}=await start(`/trips/${TRIP}/execution/delay?itemId=${REVIEW_ITEM}`,{items:[item]});await waitFor(()=>expect(screen.getByTestId("delay-minutes")).toBeTruthy());fireEvent.changeText(screen.getByTestId("delay-minutes"),"17");
        await persistAuthLockMarkerAtomically({fileSystem:f.fileSystem,nonceHex:"b5301234567890ab",marker:{state:"LOCKED_REAUTH_REQUIRED",account_id:ACCOUNT,session_epoch:1,locked_at_utc:"2026-12-02T00:00:00Z"}});
        await act(async()=>{await runtime.syncNow({force:true,trigger:"manual"});});await waitFor(()=>expect(screen.getByTestId("locked-reauth-screen")).toBeTruthy());expect(screen.queryByTestId("delay-minutes")).toBeNull();expect(screen.queryByTestId("trip-navigation-bar")).toBeNull();
        expect(readAccountDraft<{minutes:string}>(ACCOUNT,`b53:${TRIP}:delay:${REVIEW_ITEM}`)?.minutes).toBe("17");
        const {clearTripPlanningDrafts}=require("@/shared/ui/accountDraftStore");clearTripPlanningDrafts(ACCOUNT,TRIP);expect(readAccountDraft(ACCOUNT,`b53:${TRIP}:delay:${REVIEW_ITEM}`)).toBeNull();
    });
    it.each([
        [`/trips/${TRIP}/today`,"today-timeline-list"],
        [`/trips/${TRIP}/execution/activity?itemId=${REVIEW_ITEM}`,"execution-pin"],
        [`/trips/${TRIP}/execution/delay?itemId=${REVIEW_ITEM}`,"delay-minutes"],
        [`/trips/${TRIP}/execution/disruption?itemId=${REVIEW_ITEM}`,"disruption-resume"],
        [`/trips/${TRIP}/execution/transport?itemId=${REVIEW_ITEM}`,"transport-duration"],
        [`/trips/${TRIP}/execution/tour?${contextParams(context)}`,"tour-title"],
        [`/trips/${TRIP}/checklist`,"checklist-add"],
        [`/trips/conflict/op-b53-ripple-conflict`,"delay-minutes", "recovery"],
        [`/trips/${TRIP}/records/bookings`,"booking-add"],
        [`/trips/${TRIP}/records/booking`,"record-title"],
        [`/trips/${TRIP}/records/lodging`,"record-name"],
        [`/trips/${TRIP}/records/lodgings`,"lodging-add"],
        [`/trips/${TRIP}/records/review`,"needs-review-screen"],
        [`/trips/${TRIP}/checklist/edit`,"record-title"],
        [`/trips/${TRIP}/settings`,"settings-long"],
        [`/trips/${TRIP}/lifecycle`,"lifecycle-trip.complete"],
        [`/trips/${TRIP}/boundaries`,"boundary-start"],
    ])("frozen native hierarchy/targets and live field identity at 360/407 × 1/1.45/2: %s",async(path,marker,mode="")=>{
        const {f,view}=await start(path!,mode === "recovery" ? conflictSeed : {items:[item,museum]});await waitFor(()=>expect(screen.getByTestId(marker!)).toBeTruthy());
        const field=view.UNSAFE_queryAllByType(TextInput)[0];if(field){fireEvent.changeText(field,"Long Unicode · 京都 · Cà phê");}
        for(const width of [360,407]) for(const fontScale of [1,1.45,2]) {
            act(()=>{mockedDimensions={...mockedDimensions,width,fontScale};for(const cb of mockedDimensionListeners)cb();});
            expect(screen.getAllByTestId("trip-navigation-bar")).toHaveLength(1);expect(screen.queryByTestId("global-navigation-bar")).toBeNull();
            for(const t of view.UNSAFE_getAllByType(Text)){expect(t.props.allowFontScaling).toBe(true);expect(t.props.numberOfLines).toBeUndefined();expect(StyleSheet.flatten(t.props.style)?.lineHeight).toBeUndefined();}
            for(const button of view.UNSAFE_getAllByType(Pressable)){const style=StyleSheet.flatten(typeof button.props.style==="function"?button.props.style({pressed:false}):button.props.style);expect(Number(style?.minHeight)).toBeGreaterThanOrEqual(48);}
            if(field){expect(view.UNSAFE_getAllByType(TextInput)[0]).toBe(field);expect(field.props.value).toBe("Long Unicode · 京都 · Cà phê");}
            const scroll=view.UNSAFE_getAllByType(ScrollView)[0]!;expect(scroll.props.keyboardShouldPersistTaps).toBe("handled");expect(StyleSheet.flatten(scroll.props.contentContainerStyle).paddingBottom).toBeGreaterThanOrEqual(48);
        }
        expect((await read(f,s=>s.listAllPendingOperations())).length).toBe(mode === "recovery" ? 3 : 0);
    });

    it("two Red impacts require individual decisions; explicit Keep retains Needs Review and protected/DONE timing",async()=>{
        const second=reviewItem({id:protectedId,item_key:"second-flex",title:"Second flexible activity",time_basis:"FIXED_LOCAL",local_time:"12:30:17",start_utc:"2026-12-02T03:30:17Z",end_utc:"2026-12-02T04:30:17Z"});
        const fixed={...museum,id:"66666666-6666-4666-8666-666666666654",item_key:"fixed-third",start_utc:"2026-12-02T04:00:17Z",end_utc:"2026-12-02T05:00:17Z",local_time:"13:00:17"};
        const {f}=await start(`/trips/${TRIP}/execution/delay?itemId=${REVIEW_ITEM}`,{items:[item,second,fixed]});await waitFor(()=>expect(screen.getByTestId("delay-minutes")).toBeTruthy());fireEvent.changeText(screen.getByTestId("delay-minutes"),"30");
        await waitFor(()=>expect(screen.getByTestId("delay-save").props.accessibilityState.disabled).toBe(true));fireEvent.press(screen.getByTestId(`delay-keep-${REVIEW_ITEM}`));await waitFor(()=>expect(screen.getByTestId("delay-save").props.accessibilityState.disabled).toBe(true));fireEvent.press(screen.getByTestId(`delay-keep-${protectedId}`));
        await waitFor(()=>expect(screen.getByTestId("delay-save").props.accessibilityState.disabled).toBe(false));expect(screen.getAllByText(/Needs review:/,{exact:false}).length).toBeGreaterThan(0);fireEvent.press(screen.getByTestId("delay-save"));await waitFor(()=>expect(screen.getByTestId("trip-today-screen")).toBeTruthy());const items=(await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data!;expect(items.find(i=>i.id===REVIEW_ITEM)?.data.plan_status).toBe("NEEDS_REVIEW");expect(items.find(i=>i.id===protectedId)?.data.plan_status).toBe("NEEDS_REVIEW");expect(items.find(i=>i.id===fixed.id)?.data.start_utc).toBe(fixed.start_utc);
    });
    it("reopening delay uses earlier saved optimistic timing; Reset never restores an older itinerary",async()=>{
        const {f}=await start(`/trips/${TRIP}/execution/delay?itemId=${REVIEW_ITEM}`,{items:[item],seedExtra:async store=>{await queueRippleShiftApplyOffline({store,operationId:"earlier-saved-delay",tripId:TRIP,request:{anchor_item_id:"review-instant",delta_minutes:15,scope_leg_id:"tokyo-a",scope_day_index:2},clientCreatedAtIso:"2026-12-02T00:00:00Z"});}});
        await waitFor(()=>expect(screen.getByTestId("delay-minutes").props.value).toBe("0"));expect(screen.getByText(/Saved: 12:30:17/,{exact:false})).toBeTruthy();fireEvent.changeText(screen.getByTestId("delay-minutes"),"20");fireEvent.press(screen.getByTestId("delay-reset"));expect(screen.getByText(/Saved: 12:30:17/,{exact:false})).toBeTruthy();fireEvent.press(screen.getByTestId("delay-cancel"));await waitFor(()=>expect(screen.getByTestId(`today-open-${REVIEW_ITEM}`)).toBeTruthy());fireEvent.press(screen.getByTestId(`today-open-${REVIEW_ITEM}`));await waitFor(()=>expect(screen.getByTestId("execution-delay")).toBeTruthy());fireEvent.press(screen.getByTestId("execution-delay"));await waitFor(()=>expect(screen.getByTestId("delay-minutes").props.value).toBe("0"));expect((await read(f,s=>s.listAllPendingOperations())).map(o=>o.operationId)).toEqual(["earlier-saved-delay"]);
    });
    it("real received scope revocation hides all new fields/navigation and purges B5.3 draft keys",async()=>{
        const {f}=await start(`/trips/${TRIP}/checklist/edit`);await waitFor(()=>expect(screen.getByTestId("record-title")).toBeTruthy());fireEvent.changeText(screen.getByTestId("record-title"),"Revoked private task draft");
        f.apiClient.pullSyncChanges.mockResolvedValue({protocol_version:3,entitlement_events:[{control_seq:1,control_cursor:"53:1",scope_id:scope,scope_version:2,key_epoch:2,status:"REVOKED",occurred_at:"2026-12-02T00:00:01Z"}],next_control_cursor:"53:1",changes:[],next_cursor:"v3:53:1",has_more:false,server_time:"2026-12-02T00:00:02Z"});
        await act(async()=>{f.connectivityMonitor.setOffline(false);await runtime.syncNow({force:true,trigger:"manual"});});await waitFor(()=>expect(screen.getByTestId("execution-trip-unavailable")).toBeTruthy());expect(screen.queryByTestId("trip-navigation-bar")).toBeNull();expect(screen.queryByDisplayValue("Revoked private task draft")).toBeNull();expect(readAccountDraft(ACCOUNT,`b53:${TRIP}:record:checklist:new`)).toBeNull();expect(await read(f,s=>s.isScopeAccessible(scope))).toBe(false);
    });
    it("temporary lock/reauth restores a delay draft, logout/account switch removes it",async()=>{
        const {f}=await start(`/trips/${TRIP}/execution/delay?itemId=${REVIEW_ITEM}`,{items:[item]});await waitFor(()=>expect(screen.getByTestId("delay-minutes")).toBeTruthy());fireEvent.changeText(screen.getByTestId("delay-minutes"),"19");
        await persistAuthLockMarkerAtomically({fileSystem:f.fileSystem,nonceHex:"b531234567890abc",marker:{state:"LOCKED_REAUTH_REQUIRED",account_id:ACCOUNT,session_epoch:1,locked_at_utc:"2026-12-02T00:00:00Z"}});await act(async()=>{await runtime.retryLockedSessionStatus();});await waitFor(()=>expect(screen.getByTestId("locked-reauth-screen")).toBeTruthy());
        f.authClient.signInWithPassword.mockResolvedValue(makeFreshAuthTokens());f.apiClient.bootstrapAccount.mockResolvedValue(makeDefaultBootstrapResponse({account_id:ACCOUNT}));await act(async()=>{f.connectivityMonitor.setOffline(false);await runtime.signInWithPassword({email:"same@example.com",password:"password123"});});await waitFor(()=>{expect(screen.getByTestId("delay-minutes").props.value).toBe("19");expect(runtime.isSyncing).toBe(false);expect(runtime.lastSyncResult).not.toBeNull();},{timeout:10000});
        await act(async()=>{await runtime.logoutCurrentDevice();});expect(readAccountDraft(ACCOUNT,`b53:${TRIP}:delay:${REVIEW_ITEM}`)).toBeNull();f.authClient.signInWithPassword.mockResolvedValue(makeFreshAuthTokens({user:{id:"other-b53",email:"other@example.com"}}));f.apiClient.bootstrapAccount.mockResolvedValue(makeDefaultBootstrapResponse({account_id:"acct-b53-other"}));await act(async()=>{await runtime.signInWithPassword({email:"other@example.com",password:"password123"});});await waitFor(()=>{expect(runtime.accountProfile?.accountId).toBe("acct-b53-other");expect(runtime.isSyncing).toBe(false);});expect(screen.queryByDisplayValue("19")).toBeNull();
    });
    it("Archive and Restore retain Completed history without requiring an unrelated clock anchor",async()=>{
        const {f}=await start(`/trips/${TRIP}/lifecycle`,{},"COMPLETED");await waitFor(()=>expect(screen.getByTestId("lifecycle-trip.archive")).toBeTruthy());fireEvent.press(screen.getByTestId("lifecycle-trip.archive"));fireEvent.press(screen.getByTestId("lifecycle-confirm"));await waitFor(()=>expect(screen.getByTestId("lifecycle-save").props.accessibilityState.disabled).toBe(false));fireEvent.press(screen.getByTestId("lifecycle-save"));await waitFor(()=>expect(screen.getByTestId("trip-overview-screen")).toBeTruthy());expect((await read(f,s=>s.listVisibleTrips())).find(t=>t.id===TRIP)).toMatchObject({status:"ARCHIVED",previousStatus:"COMPLETED"});fireEvent.press(screen.getByTestId("overview-lifecycle"));await waitFor(()=>expect(screen.getByTestId("lifecycle-trip.restore")).toBeTruthy());fireEvent.press(screen.getByTestId("lifecycle-trip.restore"));fireEvent.press(screen.getByTestId("lifecycle-confirm"));await waitFor(()=>expect(screen.getByTestId("lifecycle-save").props.accessibilityState.disabled).toBe(false));fireEvent.press(screen.getByTestId("lifecycle-save"));await waitFor(()=>expect(screen.getByTestId("trip-overview-screen")).toBeTruthy());expect((await read(f,s=>s.listVisibleTrips())).find(t=>t.id===TRIP)?.status).toBe("COMPLETED");expect((await read(f,s=>s.listAllPendingOperations())).map(o=>o.commandType)).toEqual(["trip.archive","trip.restore"]);
    });
    it("money above Number safety remains exact and an overnight local booking requires an explicit end date",async()=>{
        const {f}=await start(`/trips/${TRIP}/records/booking`);await waitFor(()=>expect(screen.getByTestId("record-title")).toBeTruthy());fireEvent.changeText(screen.getByTestId("record-title"),"Overnight supplied booking");fireEvent.press(screen.getByTestId("record-target-tokyo-a"));fireEvent.changeText(screen.getByTestId("record-scheduled_day"),"1");fireEvent.changeText(screen.getByTestId("record-local_date"),"2026-12-01");fireEvent.changeText(screen.getByTestId("record-local_time"),"23:30:17");fireEvent.changeText(screen.getByTestId("record-duration_minutes"),"120");fireEvent.changeText(screen.getByTestId("record-cost-amount"),"9007199254740993");await waitFor(()=>expect(screen.getByTestId("record-explicit-end-date")).toBeTruthy());expect(screen.getByTestId("record-save").props.accessibilityState.disabled).toBe(true);fireEvent.changeText(screen.getByTestId("record-explicit-end-date"),"2026-12-02");await waitFor(()=>expect(screen.getByTestId("record-save").props.accessibilityState.disabled).toBe(false));fireEvent.press(screen.getByTestId("record-save"));await waitFor(()=>expect(screen.getByTestId("booking-list-screen")).toBeTruthy());expect((await read(f,s=>s.listBookingsForTrip(TRIP))).data?.[0]?.data).toMatchObject({source_amount_minor:"9007199254740993",converted_trip_minor:"9007199254740993",start_utc:"2026-12-01T14:30:17Z",end_utc:"2026-12-01T16:30:17Z"});
    });

    it("manual composite tour keeps child identities/meals and is scheduled without a fabricated reservation",async()=>{
        const {f}=await start(`/trips/${TRIP}/execution/tour?${contextParams(context)}`);await waitFor(()=>expect(screen.getByTestId("tour-title")).toBeTruthy());fireEvent.changeText(screen.getByTestId("tour-title"),"Supplied walking tour");fireEvent.changeText(screen.getByTestId("tour-time"),"09:00:17");fireEvent.press(screen.getByTestId(`tour-child-${PLACE}`));fireEvent.press(screen.getByText("Include lunch"));await waitFor(()=>expect(screen.getByTestId("tour-save").props.accessibilityState.disabled).toBe(false));fireEvent.press(screen.getByTestId("tour-save"));await waitFor(()=>expect(screen.getByTestId("day-heading")).toBeTruthy());const rows=(await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data!;expect(rows[0]?.data).toMatchObject({kind:"COMPOSITE_TOUR",child_place_ids:[PLACE],meals_included:["LUNCH"],local_time:"09:00:17",time_basis:"RELATIVE_DAY",start_utc:null});expect((await read(f,s=>s.listBookingsForTrip(TRIP))).data).toHaveLength(0);expect((await read(f,s=>s.listAllPendingOperations())).map(o=>o.commandType)).toEqual(["schedule.item.create"]);
    });
    it("editing a protected tour's booking retains composite stops/meals and exact original timing",async()=>{
        const bookingId="77777777-7777-4777-8777-777777777754";const linked={...museum,kind:"COMPOSITE_TOUR",booking_id:bookingId,booking_key:"protected-tour",child_place_ids:[PLACE],meals_included:["LUNCH"]};
        const {f}=await start(`/trips/${TRIP}/records/booking?recordId=${bookingId}`,{items:[linked],bookings:[{id:bookingId,booking_key:"protected-tour",trip_id:TRIP,plan_id:PLAN,scope_id:scope,title:"Protected tour reservation",is_hard_booking:true,target_kind:"LEG",target_id:"tokyo-a",scheduled_day:2,time_basis:"FIXED_INSTANT",start_utc:museum.start_utc,end_utc:museum.end_utc,local_date:"2026-12-02",local_time:"13:30:17",iana_timezone:"Asia/Tokyo",duration_minutes:60,status:"ACTIVE",...metadata}]});await waitFor(()=>expect(screen.getByTestId("record-title")).toBeTruthy());fireEvent.changeText(screen.getByTestId("record-title"),"Revised supplied tour title");await waitFor(()=>expect(screen.getByTestId("record-save").props.accessibilityState.disabled).toBe(false));fireEvent.press(screen.getByTestId("record-save"));await waitFor(()=>expect(screen.getByTestId("booking-list-screen")).toBeTruthy());expect((await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data?.[0]?.data).toMatchObject({kind:"COMPOSITE_TOUR",fixity:"HARD_BOOKING",child_place_ids:[PLACE],meals_included:["LUNCH"],start_utc:museum.start_utc,end_utc:museum.end_utc});
    });

    it.each(["booking.upsert","lodging.upsert","checklist.item.create","trip.settings.update","trip.complete"] as const)("v3 %s dispatch preserves its actual intended fields and blocks offline reapply without altering the queue",async command=>{
        const entityId=command.startsWith("trip.")?TRIP:WISH;const operationId=`conflict-${command}`;
        const {f}=await start(`/trips/conflict/${operationId}`,{seedExtra:async store=>{
            const common={store,operationId,tripId:TRIP,clientCreatedAtIso:"2026-12-02T00:00:00Z"};
            if(command==="booking.upsert")await queueBookingUpsertOffline({...common,bookingId:entityId,payload:{title:"Preserved reservation draft",target_kind:"LEG",target_id:"tokyo-a",scheduled_day:2,is_hard_booking:false,time_basis:"RELATIVE_DAY",local_time:"13:30:17",duration_minutes:60,iana_timezone:"Asia/Tokyo",source_amount_minor:"9007199254740993",source_currency:"JPY"}});
            if(command==="lodging.upsert")await queueLodgingUpsertOffline({...common,lodgingId:entityId,payload:{name:"Preserved lodging draft",leg_key:"tokyo-a",check_in_local_date:"2026-12-01",check_out_local_date:"2026-12-02",check_in_local_time:"15:00:17",check_out_local_time:"10:00:19",occupants:2,iana_timezone:"Asia/Tokyo"}});
            if(command==="checklist.item.create")await queueChecklistItemCreateOffline({...common,checklistItemId:entityId,title:"Preserved checklist draft",dueDate:"2026-12-02"});
            if(command==="trip.settings.update")await queueTripSettingsUpdateOffline({...common,patch:{long_travel_minutes:90}});
            if(command==="trip.complete")await queueTripCompleteOffline({...common,confirmComplete:true});
            await store.recordConflict({operationId,conflictKind:"VERSION_CONFLICT",entityType:command.startsWith("trip.")?"trip":command==="booking.upsert"?"booking":command==="lodging.upsert"?"trip_lodging":"checklist_item",serverSnapshot:null,serverVersion:1,detail:"Current source changed",recordedAtIso:"2026-12-02T00:00:01Z"});
        }});
        if(command==="booking.upsert"){await waitFor(()=>expect(screen.getByTestId("record-title").props.value).toBe("Preserved reservation draft"));expect(screen.getByTestId("record-cost-amount").props.value).toBe("9007199254740993");}
        if(command==="lodging.upsert"){await waitFor(()=>expect(screen.getByTestId("record-name").props.value).toBe("Preserved lodging draft"));expect(screen.getByTestId("record-check_out_local_time").props.value).toBe("10:00:19");}
        if(command==="checklist.item.create"){await waitFor(()=>expect(screen.getByTestId("record-title").props.value).toBe("Preserved checklist draft"));expect(screen.getByTestId("record-due_date").props.value).toBe("2026-12-02");}
        if(command==="trip.settings.update")await waitFor(()=>expect(screen.getByTestId("settings-long").props.value).toBe("90"));
        if(command==="trip.complete"){await waitFor(()=>expect(screen.getByTestId("lifecycle-confirm")).toBeTruthy());fireEvent.press(screen.getByTestId("lifecycle-confirm"));}
        const save=screen.getByTestId(command==="trip.complete"?"lifecycle-save":command==="trip.settings.update"?"settings-save":"record-save");expect(save.props.accessibilityState.disabled).toBe(true);expect((await read(f,s=>s.listAllPendingOperations())).map(o=>o.operationId)).toEqual([operationId]);expect(screen.queryByTestId("structure-preview-screen")).toBeNull();
    });
    it("busy delay save blocks reset/cancel/repeat; its committed RAM generation is cleared before temporary lock",async()=>{
        const {f}=await start(`/trips/${TRIP}/execution/delay?itemId=${REVIEW_ITEM}`,{items:[item]});await waitFor(()=>expect(screen.getByTestId("delay-minutes")).toBeTruthy());fireEvent.changeText(screen.getByTestId("delay-minutes"),"10");await waitFor(()=>expect(screen.getByTestId("delay-save").props.accessibilityState.disabled).toBe(false));
        const real=runtime.queueRippleShiftApplyLocalFirst;let release!:()=>void;let committed=false;const spy=jest.spyOn(runtime,"queueRippleShiftApplyLocalFirst").mockImplementation(async params=>{const result=await real(params);committed=true;await new Promise<void>(resolve=>{release=resolve;});return result;});fireEvent.press(screen.getByTestId("delay-save"));fireEvent.press(screen.getByTestId("delay-save"));await waitFor(()=>expect(committed).toBe(true));expect(spy).toHaveBeenCalledTimes(1);expect(screen.getByTestId("delay-reset").props.accessibilityState.disabled).toBe(true);expect(screen.getByTestId("delay-cancel").props.accessibilityState.disabled).toBe(true);expect(readAccountDraft(ACCOUNT,`b53:${TRIP}:delay:${REVIEW_ITEM}`)).toBeNull();expect((await read(f,s=>s.listAllPendingOperations())).map(o=>o.commandType)).toEqual(["schedule.ripple_shift.apply"]);
        await persistAuthLockMarkerAtomically({fileSystem:f.fileSystem,nonceHex:"b53123456789abcd",marker:{state:"LOCKED_REAUTH_REQUIRED",account_id:ACCOUNT,session_epoch:1,locked_at_utc:"2026-12-02T00:00:00Z"}});await act(async()=>{await runtime.retryLockedSessionStatus();});await waitFor(()=>expect(screen.getByTestId("locked-reauth-screen")).toBeTruthy());await act(async()=>{release();});expect(readAccountDraft(ACCOUNT,`b53:${TRIP}:delay:${REVIEW_ITEM}`)).toBeNull();expect(screen.queryByTestId("trip-navigation-bar")).toBeNull();spy.mockRestore();
    });

    it("earlier finish requires explicit parking and preserves exact boundary zones/seconds in one atomic change",async()=>{
        const {f}=await start(`/trips/${TRIP}/boundaries`,{items:[item],anchorUtc:"2026-11-30T00:00:00Z",tripPatch:{start_at_utc:"2026-12-01T00:00:17Z",end_at_utc:"2026-12-06T01:00:19Z",start_timezone:"Asia/Tokyo",end_timezone:"America/New_York"}},"PLANNING");
        await waitFor(()=>expect(screen.getByTestId("boundary-end")).toBeTruthy());fireEvent.changeText(screen.getByTestId("boundary-end"),"2026-12-02T01:00:19Z");await waitFor(()=>expect(screen.getByTestId("boundary-park")).toBeTruthy());fireEvent.press(screen.getByTestId("lifecycle-confirm"));await waitFor(()=>expect(screen.getByTestId("lifecycle-save").props.accessibilityState.disabled).toBe(true));expect(await read(f,s=>s.listAllPendingOperations())).toEqual([]);fireEvent.press(screen.getByTestId("boundary-park"));fireEvent.press(screen.getByTestId("lifecycle-confirm"));await waitFor(()=>expect(screen.getByTestId("lifecycle-save").props.accessibilityState.disabled).toBe(false));fireEvent.press(screen.getByTestId("lifecycle-save"));await waitFor(()=>expect(screen.getByTestId("trip-overview-screen")).toBeTruthy());expect((await read(f,s=>s.listVisibleTrips())).find(t=>t.id===TRIP)).toMatchObject({startAtUtc:"2026-12-01T00:00:17Z",endAtUtc:"2026-12-02T01:00:19Z",endTimezone:"America/New_York"});expect((await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data?.[0]?.data.plan_status).toBe("NEEDS_REVIEW");expect((await read(f,s=>s.listAllPendingOperations())).map(o=>o.commandType)).toEqual(["trip.update_boundaries"]);
    });
    it("Trash restore uses the real retention authority and retains Cancelled status",async()=>{
        const {f}=await start(`/trips/${TRIP}/trash`,{anchorUtc:"2026-12-02T00:00:00Z",tripPatch:{deleted_at:"2026-12-01T00:00:00Z"}},"CANCELLED");await waitFor(()=>expect(screen.getByTestId(`trash-restore-${TRIP}`)).toBeTruthy());fireEvent.press(screen.getByTestId(`trash-restore-${TRIP}`));fireEvent.press(screen.getByTestId("trash-restore-confirm"));await waitFor(()=>expect(screen.getByTestId("trip-overview-screen")).toBeTruthy());expect((await read(f,s=>s.listVisibleTrips())).find(t=>t.id===TRIP)).toMatchObject({status:"CANCELLED",deletedAt:null});const ops=await read(f,s=>s.listAllPendingOperations());expect(ops.map(o=>o.commandType)).toEqual(["trip.restore"]);expect(JSON.parse(ops[0]!.payloadJson).restore_kind).toBe("TRASH");
    });
    it("booked-service replacement requires detachment and retains the old reservation in Needs Review",async()=>{
        const bookingId="77777777-7777-4777-8777-777777777755";const from={...item,local_time:"09:00:17",start_utc:"2026-12-02T00:00:17Z",end_utc:"2026-12-02T00:30:17Z",duration_minutes:30};const target={...museum,booking_id:bookingId,booking_key:"booked-train",segment_transport:{mode:"TRAIN",from_item_id:"review-instant",duration_minutes:15,cost_minor:"150000",cost_currency:"VND"}};
        const {f}=await start(`/trips/${TRIP}/execution/transport?itemId=${protectedId}`,{currency:"VND",items:[from,target],planPatch:{inter_leg_transits:[{transit_key:"actual-service",from_leg_key:"tokyo-a",to_leg_key:"kyoto",position:0}]},bookings:[{id:bookingId,booking_key:"booked-train",trip_id:TRIP,plan_id:PLAN,scope_id:scope,title:"Original train reservation",is_hard_booking:true,target_kind:"TRANSIT",target_id:"actual-service",status:"ACTIVE",time_basis:"FIXED_INSTANT",start_utc:museum.start_utc,end_utc:museum.end_utc,local_date:"2026-12-02",local_time:"13:30:17",iana_timezone:"Asia/Tokyo",duration_minutes:60,...metadata}]});await waitFor(()=>expect(screen.getByTestId("transport-duration")).toBeTruthy());fireEvent.press(screen.getByTestId("transport-mode-BUS"));fireEvent.changeText(screen.getByTestId("transport-duration"),"40");fireEvent.press(screen.getByText("Replace booked service: Original train reservation"));await waitFor(()=>expect(screen.getByTestId("transport-detach")).toBeTruthy());await waitFor(()=>expect(screen.getByTestId("transport-save").props.accessibilityState.disabled).toBe(true));fireEvent.press(screen.getByTestId("transport-detach"));await waitFor(()=>expect(screen.getByTestId("transport-save").props.accessibilityState.disabled).toBe(false));fireEvent.press(screen.getByTestId("transport-save"));await waitFor(()=>expect(screen.getByTestId("trip-today-screen")).toBeTruthy());expect((await read(f,s=>s.listBookingsForTrip(TRIP))).data?.[0]?.data).toMatchObject({id:bookingId,status:"NEEDS_REVIEW",title:"Original train reservation",start_utc:museum.start_utc});expect((await read(f,s=>s.listAllPendingOperations())).map(o=>o.commandType)).toEqual(["schedule.transport.switch"]);
    });

    it("disruption swaps only the exact eligible Backup identity and leaves travel/hours unverified",async()=>{
        const {f}=await start(`/trips/${TRIP}/execution/disruption?itemId=${REVIEW_ITEM}`,{items:[item],backupFor:PLACE});await waitFor(()=>expect(screen.getByTestId("disruption-resume")).toBeTruthy());fireEvent.press(screen.getByTestId("disruption-trigger-BAD_WEATHER"));fireEvent.changeText(screen.getByTestId("disruption-resume"),"2026-12-02T03:00:17Z");await waitFor(()=>expect(screen.getByText(/Swap with Cà phê · 東京公園/,{exact:false})).toBeTruthy());fireEvent.press(screen.getByText(/Swap with Cà phê · 東京公園/,{exact:false}));await waitFor(()=>expect(screen.getByTestId("disruption-save").props.accessibilityState.disabled).toBe(false));expect(await read(f,s=>s.listAllPendingOperations())).toEqual([]);fireEvent.press(screen.getByTestId("disruption-save"));await waitFor(()=>expect(screen.getByTestId("trip-today-screen")).toBeTruthy());expect((await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data?.[0]?.data).toMatchObject({id:REVIEW_ITEM,place_id:PLACE,leg_key:"tokyo-a",day_index:2});expect((await read(f,s=>s.listAllPendingOperations())).map(o=>o.commandType)).toEqual(["schedule.disruption.apply"]);
    });

    const coherentBookingId="77777777-7777-4777-8777-777777777756";
    const coherentBooking={id:coherentBookingId,booking_key:"coherent-review",trip_id:TRIP,plan_id:PLAN,scope_id:scope,title:"Exact interval reservation",is_hard_booking:true,target_kind:"LEG",target_id:"tokyo-a",scheduled_day:2,time_basis:"FIXED_INSTANT",start_utc:"2026-12-02T01:00:17Z",end_utc:"2026-12-02T02:00:17Z",local_date:"2026-12-02",local_time:"10:00:17",iana_timezone:"Asia/Tokyo",duration_minutes:60,status:"ACTIVE",...metadata};
    it("B53-F1: duration-only booking edit updates the exact UTC end and saves one coherent booking interval",async()=>{
        const {f}=await start(`/trips/${TRIP}/records/booking?recordId=${coherentBookingId}`,{bookings:[coherentBooking]});await waitFor(()=>expect(screen.getByTestId("record-duration_minutes").props.value).toBe("60"));fireEvent.changeText(screen.getByTestId("record-duration_minutes"),"30");
        expect(screen.getByTestId("record-end_utc").props.value).toBe("2026-12-02T01:30:17Z");await waitFor(()=>expect(screen.getByTestId("record-save").props.accessibilityState.disabled).toBe(false));fireEvent.press(screen.getByTestId("record-save"));await waitFor(()=>expect(screen.getByTestId("booking-list-screen")).toBeTruthy());
        const stored=(await read(f,s=>s.listBookingsForTrip(TRIP))).data!.find(b=>b.id===coherentBookingId)!;expect(stored.data).toMatchObject({duration_minutes:30,start_utc:coherentBooking.start_utc,end_utc:"2026-12-02T01:30:17Z",iana_timezone:"Asia/Tokyo"});const ops=await read(f,s=>s.listAllPendingOperations());expect(ops.map(o=>o.commandType)).toEqual(["booking.upsert"]);expect(JSON.parse(ops[0]!.payloadJson)).toMatchObject({duration_minutes:30,start_utc:coherentBooking.start_utc,end_utc:"2026-12-02T01:30:17Z"});
    });
    it("B53-F1: explicit booking boundaries derive duration without rounding their seconds",async()=>{
        const {f}=await start(`/trips/${TRIP}/records/booking?recordId=${coherentBookingId}`,{bookings:[coherentBooking]});await waitFor(()=>expect(screen.getByTestId("record-duration_minutes")).toBeTruthy());fireEvent.changeText(screen.getByTestId("record-start_utc"),"2026-12-02T01:05:19Z");fireEvent.changeText(screen.getByTestId("record-end_utc"),"2026-12-02T01:50:41Z");expect(screen.getByTestId("record-duration_minutes").props.value).toBe("45");await waitFor(()=>expect(screen.getByTestId("record-save").props.accessibilityState.disabled).toBe(false));fireEvent.press(screen.getByTestId("record-save"));await waitFor(()=>expect(screen.getByTestId("booking-list-screen")).toBeTruthy());expect((await read(f,s=>s.listBookingsForTrip(TRIP))).data!.find(b=>b.id===coherentBookingId)!.data).toMatchObject({duration_minutes:45,start_utc:"2026-12-02T01:05:19Z",end_utc:"2026-12-02T01:50:41Z"});
    });
    it("B53-F1: invalid and restored inconsistent booking drafts remain editable but cannot save",async()=>{
        const {f}=await start(`/trips/${TRIP}/records/booking?recordId=${coherentBookingId}`,{bookings:[coherentBooking],seedExtra:async store=>{
            const record=(await store.listBookingsForTrip(TRIP)).data![0]!;
            writeAccountDraft(ACCOUNT,`b53:${TRIP}:record:booking:${coherentBookingId}`,{id:coherentBookingId,basis:JSON.stringify(record.data),hard:true,fields:{...Object.fromEntries(Object.entries(record.data).filter(([,v])=>typeof v==="string"||typeof v==="number").map(([k,v])=>[k,String(v)])),duration_minutes:"30",check_in_buffer_minutes:"0",ambiguous_policy:"REJECT",nonexistent_policy:"REJECT"},money:{amount:"",currency:"JPY",rate:"",source:"",observed:"",sourceType:"MANUAL_OVERRIDE",rounding:"ROUND_HALF_EVEN"}});
        }});await waitFor(()=>expect(screen.getByTestId("record-validation").props.children).toContain("Duration differs from the UTC interval"));expect(screen.getByTestId("record-duration_minutes").props.value).toBe("30");expect(screen.getByTestId("record-save").props.accessibilityState.disabled).toBe(true);expect(await read(f,s=>s.listAllPendingOperations())).toEqual([]);
        for(const value of ["0","10081","abc"]){fireEvent.changeText(screen.getByTestId("record-duration_minutes"),value);expect(screen.getByTestId("record-duration_minutes").props.value).toBe(value);expect(screen.getByTestId("record-save").props.accessibilityState.disabled).toBe(true);}
        fireEvent.changeText(screen.getByTestId("record-duration_minutes"),"30");await waitFor(()=>expect(screen.getByTestId("record-save").props.accessibilityState.disabled).toBe(false));expect(screen.getByTestId("record-end_utc").props.value).toBe("2026-12-02T01:30:17Z");expect(await read(f,s=>s.listAllPendingOperations())).toEqual([]);
    });

    it("B53-F1: ordinary recovery blocks an inconsistent restored interval and reapplies one corrected duration in its original slot",async()=>{
        const operationId="op-b53-interval-recovery";
        const {f}=await start(`/trips/conflict/${operationId}`,{items:[reviewItem()],seedExtra:async store=>{
            await queueScheduleItemUpdateOffline({store,operationId,tripId:TRIP,itemId:REVIEW_ITEM,patch:{title:"Queued activity edit"},clientCreatedAtIso:"2026-12-02T00:00:00Z"});
            await store.recordConflict({operationId,conflictKind:"REPREVIEW_REQUIRED",entityType:"schedule_item",serverSnapshot:null,serverVersion:1,detail:"Renew interval",recordedAtIso:"2026-12-02T00:00:01Z"});
            const queued=(await store.listAllPendingOperations())[0]!;
            writeAccountDraft(ACCOUNT,`b53:${TRIP}:recovery:${operationId}`,{payload:{...JSON.parse(queued.payloadJson),duration_minutes:30},confirmed:true});
        }});
        await waitFor(()=>expect(screen.getByTestId("recovery-interval-error").props.children).toContain("Duration differs"));
        const before=(await read(f,s=>s.listAllPendingOperations()))[0]!;
        expect(screen.getByTestId("recovery-reapply").props.accessibilityState.disabled).toBe(true);
        fireEvent.changeText(screen.getByTestId("recovery-field-duration_minutes"),"0");
        expect(screen.getByTestId("recovery-interval-error").props.children).toContain("whole minutes");
        fireEvent.changeText(screen.getByTestId("recovery-field-duration_minutes"),"30");
        expect(screen.getByTestId("recovery-field-end_utc").props.value).toBe("2026-12-02T01:30:17Z");
        expect(screen.queryByTestId("recovery-interval-error")).toBeNull();
        expect(screen.getByTestId("recovery-renew").props.accessibilityLabel).toBe("Confirm this specific renewed intent");
        fireEvent.press(screen.getByTestId("recovery-renew"));
        expect(screen.getByTestId("recovery-reapply").props.accessibilityState.disabled).toBe(true);
        expect(await read(f,s=>s.listAllPendingOperations())).toEqual([before]);
        f.apiClient.pullSyncChanges.mockImplementation(async query=>({protocol_version:3,changes:[],next_cursor:query?.cursor??"v3:52:1",entitlement_events:[],next_control_cursor:"0:0",has_more:false,server_time:"2026-12-02T00:00:00Z"}));
        let ack!:(value:unknown)=>void;
        f.apiClient.executeSyncCommand.mockImplementation(async()=>await new Promise(resolve=>{ack=resolve as never;}));
        await act(async()=>{f.connectivityMonitor.setOffline(false);});
        await waitFor(()=>expect(screen.getByTestId("recovery-reapply").props.accessibilityState.disabled).toBe(false));
        fireEvent.press(screen.getByTestId("recovery-reapply"));
        await waitFor(()=>expect(f.apiClient.executeSyncCommand).toHaveBeenCalledTimes(1));
        const operations=await read(f,s=>s.listAllPendingOperations());expect(operations).toHaveLength(1);
        const queued=operations[0]!;expect(queued.operationId).not.toBe(operationId);expect(queued.seq).toBe(before.seq);expect(queued.status).toBe("PENDING");
        // An update is a partial patch: its unchanged start comes from the ordered source.
        expect(JSON.parse(queued.payloadJson)).toMatchObject({duration_minutes:30,end_utc:"2026-12-02T01:30:17Z"});
        const overlay=(await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data!.find(i=>i.id===REVIEW_ITEM)!;
        expect(overlay.data).toMatchObject({duration_minutes:30,start_utc:"2026-12-02T01:00:17Z",end_utc:"2026-12-02T01:30:17Z"});expect(overlay.syncBadge).toBe("Pending sync");
        const plan=(await read(f,s=>s.getTripPlanForTrip(TRIP)))!;
        await act(async()=>{ack({operation_id:queued.operationId,replayed:false,entity_type:"schedule_item",entity_id:REVIEW_ITEM,scope_id:scope,version:2,change_seq:1,applied_at:"2026-12-02T00:00:10Z",server_trip:snapshot("ACTIVE").items[0],affected_entities:[{entity_type:"trip_plan",entity_id:PLAN,scope_id:scope,committed_version:2,change_seq:1,deleted_at:null,snapshot:{...plan.data,version:2}},{entity_type:"schedule_item",entity_id:REVIEW_ITEM,scope_id:scope,committed_version:2,change_seq:2,deleted_at:null,snapshot:{...overlay.data,version:2}}]});});
        await waitFor(()=>expect(runtime.lastSyncResult).toMatchObject({status:"OK",pushedCount:1}));expect(await read(f,s=>s.listAllPendingOperations())).toEqual([]);
    });

});
