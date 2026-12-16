import React from "react";
import { ScrollView, StyleSheet, Text, TextInput, Pressable } from "react-native";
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
import { computeSnapshotChecksumV3, DEFAULT_TRIP_ALERT_SETTINGS, tripScopeId } from "@/platform/sync/cursor";
import type { SyncSnapshotResponseDto } from "@/platform/api/errors";
import type { SyncStore } from "@/platform/sync/syncStore";
import { previewScheduleItemCreateOffline, queueScheduleItemCreateOffline } from "@/platform/sync/offlineExecution";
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
interface ReviewFixture { items?: Record<string,unknown>[]; backupFor?: string; }
const REVIEW_ITEM = "66666666-6666-4666-8666-666666666652";
function reviewItem(patch: Record<string,unknown> = {}): Record<string,unknown> {
    return { id:REVIEW_ITEM, trip_id:TRIP, plan_id:PLAN, scope_id:scope, item_key:"review-instant", title:"Review flexible rest", kind:"FREE_REST", fixity:"FLEXIBLE", leg_key:"tokyo-a", day_index:2, day_trip_key:null,
        time_basis:"FIXED_INSTANT", start_utc:"2026-12-02T01:00:17Z", end_utc:"2026-12-02T02:00:17Z", local_date:"2026-12-02", local_time:"10:00:17", iana_timezone:"Asia/Tokyo", duration_minutes:60, place_id:null,
        plan_status:"SCHEDULED", execution_status:"PLANNED", participants:["owner"], notes:"", ...metadata, ...patch };
}
function snapshot(status = "PLANNING", review: ReviewFixture = {}): SyncSnapshotResponseDto {
    const base = { protocol_version: 3 as const, snapshot_cursor: "v3:52:1", latest_control_cursor: "0:0", generated_at: "2026-12-15T00:00:00Z",
        authorized_scopes: [{ scope_id: `account:${ACCOUNT}`, key_epoch: 1, scope_version: 1 }, { scope_id: scope, key_epoch: 1, scope_version: 1 }],
        items: [{ ...makeTestTripDto({ id: TRIP, scope_id: scope, title: "京都 → 東京 · Long Unicode journey", status: status as "PLANNING", base_currency: "JPY", expected_travelers: 2, start_at_utc: null, end_at_utc: null, start_timezone: null, end_timezone: null }), previous_status: null, alert_settings: { ...DEFAULT_TRIP_ALERT_SETTINGS } }], tombstones: [],
        candidate_routes: ids.map((id, i) => ({ id, trip_id: TRIP, scope_id: scope, title: `Idea ${i + 1}`, is_anchor: i === 0, day_budget_contexts: Array.from({ length: 5 + i }, (_, d) => [d + 1, "s1"]), total_days: 5 + i, expected_travelers: 2, start_boundary: { location_code: "TYO", country_code: "JP", timezone: "Asia/Tokyo" }, end_boundary: { location_code: "TYO", country_code: "JP", timezone: "Asia/Tokyo" }, main_stops: [{ stop_key: "s1", city_code: "tokyo", country_code: "JP", timezone: "Asia/Tokyo", nights: 4 + i, estimated_minor: "900719925474099301", overlap_lodging_minor: "0" }], transits: [], day_trips: [], cost_lines: [], ...metadata })), candidate_route_tombstones: [],
        trip_plans: [{ id: PLAN, trip_id: TRIP, scope_id: scope, source_candidate_route_id: ids[1], plan_revision: 1, total_days: 5, expected_travelers: 2, time_basis: "RELATIVE_DAY", legs: [
                    { leg_key: "tokyo-a", position: 0, city_code: "tokyo", country_code: "JP", timezone: "Asia/Tokyo", start_day: 1, end_day: 2, nights: 1 },
                    { leg_key: "kyoto", position: 1, city_code: "kyoto", country_code: "JP", timezone: "Asia/Tokyo", start_day: 2, end_day: 4, nights: 2 },
                    { leg_key: "tokyo-b", position: 2, city_code: "tokyo", country_code: "JP", timezone: "Asia/Tokyo", start_day: 4, end_day: 5, nights: 1 }
                ],
                inter_leg_transits: [], boundary_transits: [], day_trips: [{ day_trip_key: "dt-correct", base_leg_key: "tokyo-a", city_code: "nikko", country_code: "JP", scheduled_day: 2, return_minute_of_day: 1080 }, { day_trip_key: "dt-wrong", base_leg_key: "tokyo-b", city_code: "nikko", country_code: "JP", scheduled_day: 4, return_minute_of_day: 1080 }], needs_review: [], schedule_items: [{ title: "Legacy ghost must not render" }], ...metadata }],
        trip_budgets: [], places: [{ id: PLACE, scope_id: `account:${ACCOUNT}`, display_name: "Cà phê · 東京公園", city: "tokyo", country_code: "JP", category: "NATURE", iana_timezone: "Asia/Tokyo", source_type: "MANUAL", opening_hours: null, ...metadata }, { id: OUTSIDE, scope_id: `account:${ACCOUNT}`, display_name: "Nikko private walk", city: "nikko", country_code: "JP", category: "CULTURE", iana_timezone: "Asia/Tokyo", source_type: "MANUAL", ...metadata }],
        wishlist_items: [{ id: WISH, trip_id: TRIP, scope_id: scope, place_id: review.backupFor ?? PLACE, priority: review.backupFor ? "BACKUP" : "MUST_GO", notes: "", ...metadata }], wishlist_item_tombstones: [], bookings: [], booking_tombstones: [], schedule_items: review.items ?? [], schedule_item_tombstones: [], trip_lodgings: [], trip_lodging_tombstones: [], checklist_items: [], checklist_item_tombstones: [] };
    return { ...base, checksum_sha256: computeSnapshotChecksumV3(base as never) } as unknown as SyncSnapshotResponseDto;
}
async function seed(f: R1TestRuntimeFixture, status = "PLANNING", review: ReviewFixture = {}) {
    const tokens = makeFreshAuthTokens();
    await f.tokenStore.setAccessToken(tokens.accessToken);
    await f.tokenStore.setRefreshToken(tokens.refreshToken);
    await f.tokenStore.setActiveAccountId(ACCOUNT);
    await f.seedLocalAccountData(ACCOUNT, async (store) => { await store.saveAccountProfile(makeDefaultBootstrapResponse({ account_id: ACCOUNT })); await store.applySnapshotResync(snapshot(status,review)); if(review.items?.length) await store.setServerTzdbVersion("2026b"); });
}
async function read<T>(f: R1TestRuntimeFixture, fn: (s: SyncStore) => Promise<T>): Promise<T> { let result!: T; await act(async () => { await f.seedLocalAccountData(ACCOUNT, async (s) => { result = await fn(s); }); }); return result; }
function app(f: R1TestRuntimeFixture, onRuntime: (r: AppRuntimeContextValue) => void) {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: false } } });
    function Spy() { onRuntime(useAppRuntime()); return null; }
    function Layout() { return <SafeAreaProvider initialMetrics={{ frame: { x: 0, y: 0, width: 360, height: 800 }, insets: { top: 41, left: 0, right: 0, bottom: 24 } }}><AppProviders config={TEST_MOBILE_CONFIG} apiClient={f.apiClient} authClient={f.authClient} tokenStore={f.tokenStore} keyVault={f.keyVault} fileSystem={f.fileSystem} cipher={f.cipher} localDb={f.localDb} connectivityMonitor={f.connectivityMonitor} initialOffline queryClient={queryClient} openAccountStorage={f.openAccountStorage} wipeAccountStorage={f.wipeAccountStorage}><Spy /><Stack /></AppProviders></SafeAreaProvider>; }
    return getMockContext({ _layout: Layout, index: Home, "locked-reauth": Locked, "trips/[tripId]/index": Overview, "trips/[tripId]/plan/index": Plan, "trips/[tripId]/plan/tools": Tools, "trips/[tripId]/plan/choose-place": Picker, "trips/[tripId]/plan/activity": Activity, "trips/[tripId]/places/index": Places, "trips/[tripId]/places/[placeId]": Detail, "trips/[tripId]/places/add": Add, "trips/[tripId]/explore/index": Explore, "trips/[tripId]/explore/compare": Compare });
}
beforeAll(() => notifyManager.setNotifyFunction(cb => { act(() => { cb(); }); }));
afterAll(() => notifyManager.setNotifyFunction(cb => cb()));
describe("B5.2 actual routes, AppProviders and real SQLite", () => {
    let fixtures: R1TestRuntimeFixture[] = [];
    let runtime: AppRuntimeContextValue;
    let guard: ReturnType<typeof installActWarningGuard>;
    beforeEach(() => { clearAllAccountDrafts(); routerStore.cleanup(); guard = installActWarningGuard(); mockedDimensions = { width: 360, height: 800, scale: 3, fontScale: 1 }; });
    afterEach(async () => { cleanup(); routerStore.cleanup(); for (const f of fixtures)
        await f.cleanup(); fixtures = []; try {
        guard.assertNoActWarnings();
    }
    finally {
        guard.restore();
        clearAllAccountDrafts();
    } });
    async function start(path: string, status = "PLANNING", review: ReviewFixture = {}) { const f = createR1TestFixture({ initialOffline: true }); fixtures.push(f); await seed(f, status, review); const ctx = app(f, r => { runtime = r; }); const view = render(<ExpoRoot context={ctx} location={`http://localhost${path}`}/>); await waitFor(() => expect(runtime?.accountProfile?.accountId).toBe(ACCOUNT), { timeout: 10000 }); return { f, view, ctx }; }
    async function settled() { await waitFor(() => { expect(runtime.isSyncing).toBe(false); const plan = screen.queryByTestId("trip-plan-screen"); if (plan)
        expect(plan.props.accessibilityState?.busy).toBe(false); }); }
    it("compares exactly two of three, explicitly replaces a slot, retains pair after Back; no domain write or adoption", async () => {
        const { f } = await start(`/trips/${TRIP}/explore`);
        await waitFor(() => expect(screen.getByTestId("ideas-current-identity").props.children).toBe("Current route: Idea 2"));
        fireEvent.press(screen.getByTestId(`pair-toggle-${ids[2]}`));
        expect(screen.getByTestId("pair-replacement")).toBeTruthy();
        fireEvent.press(screen.getByTestId("pair-replace-0"));
        fireEvent.press(screen.getByTestId("explore-compare-routes-button"));
        await waitFor(() => expect(screen.getByTestId("aligned-comparison")).toBeTruthy());
        expect(screen.queryByTestId(`compare-route-card-${ids[0]}`)).toBeNull();
        expect(screen.getByTestId(`compare-route-card-${ids[2]}`)).toBeTruthy();
        expect(screen.getAllByText(/900719925474099301 JPY/, { exact: false })[0]).toBeTruthy();
        fireEvent.press(screen.getByTestId("compare-back-button"));
        await waitFor(() => expect(screen.getByTestId("ideas-current-identity")).toBeTruthy());
        expect(screen.getByTestId(`pair-toggle-${ids[2]}`).props.accessibilityState.disabled).toBe(false);
        expect(await read(f, s => s.listAllPendingOperations())).toEqual([]);
        expect((await read(f, s => s.getTripPlanForTrip(TRIP)))?.data.source_candidate_route_id).toBe(ids[1]);
        await settled();
    });
    it("all-days keeps repeated visits and transfer side; Plan picker opens time directly; one rapid repeated save yields one normalized item and operation", async () => {
        const { f } = await start(`/trips/${TRIP}/plan`);
        await waitFor(() => expect(screen.getByTestId("day-empty")).toBeTruthy());
        expect(screen.queryByText("Legacy ghost must not render")).toBeNull();
        fireEvent.press(screen.getByTestId("day-heading"));
        fireEvent.press(screen.getByTestId("choose-day-tokyo-a-2"));
        fireEvent.press(screen.getByTestId("day-add-place"));
        await waitFor(() => expect(screen.getByTestId(`places-open-${PLACE}`)).toBeTruthy());
        fireEvent.press(screen.getByTestId(`places-open-${PLACE}`));
        await waitFor(() => expect(screen.getByTestId("activity-time")).toBeTruthy());
        expect(screen.queryByTestId("place-eligible-days")).toBeNull();
        fireEvent.changeText(screen.getByTestId("activity-time"), "09:10:37");
        fireEvent.changeText(screen.getByTestId("activity-duration"), "45");
        await waitFor(() => expect(screen.getByTestId("activity-save").props.accessibilityState.disabled).toBe(false));
        fireEvent.press(screen.getByTestId("activity-save"));
        fireEvent.press(screen.getByTestId("activity-save"));
        await waitFor(() => expect(screen.getByTestId("day-heading").props.accessibilityLabel).toContain("Day 2 of 5"));
        await settled();
        const ops = await read(f, s => s.listAllPendingOperations());
        expect(ops.filter(o => o.commandType === "schedule.item.create")).toHaveLength(1);
        const result = await read(f, s => s.listScheduleItemsForTrip(TRIP));
        expect(result.data).toHaveLength(1);
        expect(result.data?.[0]?.data).toMatchObject({ leg_key: "tokyo-a", day_index: 2, local_time: "09:10:37", start_utc: null, end_utc: null, time_basis: "RELATIVE_DAY", place_id: PLACE });
        expect(screen.getByText(/Saved on this device/, { exact: false })).toBeTruthy();
        await settled();
    });
    it("Places save-only creates intent without a schedule; eligible-day entry converges on the same form and Cancel writes nothing further", async () => {
        const { f } = await start(`/trips/${TRIP}/places/${OUTSIDE}`);
        await waitFor(() => expect(screen.getByTestId("place-unscheduled")).toBeTruthy());
        fireEvent.press(screen.getByTestId("place-save-backup"));
        await waitFor(() => expect(screen.getByText("Saved on this device · Waiting to sync")).toBeTruthy());
        expect((await read(f, s => s.listScheduleItemsForTrip(TRIP))).data).toHaveLength(0);
        expect((await read(f, s => s.listAllPendingOperations())).map(o => o.commandType)).toEqual(["wishlist.upsert"]);
        fireEvent.press(screen.getByTestId("place-schedule"));
        await waitFor(() => expect(screen.getByTestId("place-eligible-days")).toBeTruthy());
        expect(screen.queryByTestId("place-day-tokyo-a-1")).toBeNull();
        expect(screen.getByTestId("place-day-tokyo-a-2-dt-correct")).toBeTruthy();
        fireEvent.press(screen.getByTestId("place-day-tokyo-a-2-dt-correct"));
        await waitFor(() => expect(screen.getByTestId("activity-time")).toBeTruthy());
        fireEvent.changeText(screen.getByTestId("activity-time"), "17:50:30");
        fireEvent.changeText(screen.getByTestId("activity-duration"), "30");
        await waitFor(() => expect(screen.getByText(/DAY TRIP RETURN WINDOW EXCEEDED/, { exact: false })).toBeTruthy());
        expect(screen.getByTestId("activity-time").props.value).toBe("17:50:30");
        fireEvent.press(screen.getByTestId("activity-cancel"));
        await waitFor(() => expect(screen.getByTestId("place-detail-screen")).toBeTruthy());
        expect((await read(f, s => s.listAllPendingOperations()))).toHaveLength(1);
        await settled();
    });
    it("read-only proposal is zero-write and exact source drift rejects atomic save; wrong exact DayTrip never reuses another day", async () => {
        const f = createR1TestFixture({ initialOffline: true });
        fixtures.push(f);
        await seed(f);
        await read(f, async (store) => {
            const input = { store, tripId: TRIP, itemId: "66666666-6666-4666-8666-666666666652", payload: { title: "Rest", kind: "FREE_REST", leg_key: "tokyo-a", day_index: 2, time_basis: "RELATIVE_DAY", local_time: "10:00:59", duration_minutes: 30, iana_timezone: "Asia/Tokyo" } };
            const preview = await previewScheduleItemCreateOffline(input);
            expect(await store.listAllPendingOperations()).toEqual([]);
            await store.queueCommand({ operationId: "op-intent-drift", commandType: "wishlist.upsert", entityType: "wishlist_item", entityId: WISH, scopeId: scope, payload: { trip_id: TRIP, place_id: PLACE, priority: "BACKUP" }, clientCreatedAtIso: "2026-12-15T00:00:00Z" });
            await expect(queueScheduleItemCreateOffline({ ...input, operationId: "op-stale", clientCreatedAtIso: "2026-12-15T00:00:00Z", expectedSourceKey: preview.sourceKey })).rejects.toMatchObject({ code: "STALE_SCHEDULE_DRAFT" });
            expect((await store.listScheduleItemsForTrip(TRIP)).data).toHaveLength(0);
            await expect(previewScheduleItemCreateOffline({ ...input, payload: { ...input.payload, day_trip_key: "dt-wrong" } })).rejects.toMatchObject({ code: "DAY_TRIP_LEG_MISMATCH" });
            return null;
        });
    });
    it("keeps draft and field identity across live 360/407dp × 100/145/200% reflow; category and Must-go filters remain independent", async () => {
        const { f, view, ctx } = await start(`/trips/${TRIP}/plan/activity?${contextParams(context)}&placeId=${PLACE}`);
        await waitFor(() => expect(screen.getByTestId("activity-time")).toBeTruthy());
        fireEvent.changeText(screen.getByTestId("activity-time"), "11:20:41");
        fireEvent.changeText(screen.getByTestId("activity-notes"), "長い名前 · Hà Nội · giữ nguyên");
        const field = screen.getByTestId("activity-notes");
        for (const width of [360, 407])
            for (const fontScale of [1, 1.45, 2]) {
                act(() => { mockedDimensions = { ...mockedDimensions, width, fontScale }; for (const cb of mockedDimensionListeners)
                    cb(); });
                expect(screen.getByTestId("activity-notes")).toBe(field);
                expect(field.props.value).toBe("長い名前 · Hà Nội · giữ nguyên");
                for (const text of view.UNSAFE_getAllByType(Text)) {
                    expect(text.props.allowFontScaling).toBe(true);
                    expect(StyleSheet.flatten(text.props.style)?.lineHeight).toBeUndefined();
                }
                for (const control of view.UNSAFE_getAllByType(Pressable)) {
                    const style = StyleSheet.flatten(typeof control.props.style === "function" ? control.props.style({ pressed: false }) : control.props.style);
                    expect(Number(style?.minHeight)).toBeGreaterThanOrEqual(48);
                }
                expect(view.UNSAFE_getAllByType(ScrollView).length).toBeGreaterThan(0);
                expect(view.UNSAFE_getAllByType(TextInput).length).toBeGreaterThan(0);
            }
        expect(await read(f, s => s.listAllPendingOperations())).toEqual([]);
        await settled();
    });
    it("supports actual 90 days / 30 visits with repeated-city identity and no prototype cap", () => {
        const plan = normalizeTripPlanWire({ total_days: 90, plan_revision: 7, legs: Array.from({ length: 30 }, (_, i) => ({ leg_key: `visit-${i}`, city_code: i % 2 ? "kyoto" : "tokyo", country_code: "JP", timezone: "Asia/Tokyo", start_day: i * 3 + 1, end_day: (i + 1) * 3, nights: 2 })) });
        const contexts = dayContexts(plan, PLAN);
        expect(contexts).toHaveLength(90);
        expect(contexts.at(-1)).toMatchObject({ legKey: "visit-29", day: 90 });
    });
    it("private creation and explicit duplicate reuse return to the exact selected-day time form, preserving pending identity dependencies", async () => {
        const { f } = await start(`/trips/${TRIP}/plan/choose-place?${contextParams(context)}`);
        await waitFor(() => expect(screen.getByTestId("places-search-private")).toBeTruthy());
        fireEvent.press(screen.getByTestId("places-search-private"));
        await waitFor(() => expect(screen.getByTestId("manual-place-name-input")).toBeTruthy());
        fireEvent.changeText(screen.getByTestId("manual-place-name-input"), "My private tea spot");
        fireEvent.changeText(screen.getByTestId("manual-place-city-input"), "tokyo");
        fireEvent.press(screen.getByTestId("manual-place-save-button"));
        await waitFor(() => expect(screen.getByTestId("activity-time")).toBeTruthy());
        expect(screen.getByText("My private tea spot")).toBeTruthy();
        const ops = await read(f, s => s.listAllPendingOperations());
        expect(ops.map(o => o.commandType)).toEqual(["place.create_manual", "wishlist.upsert"]);
        fireEvent.changeText(screen.getByTestId("activity-time"), "13:00:13");
        fireEvent.changeText(screen.getByTestId("activity-duration"), "30");
        await waitFor(() => expect(screen.getByTestId("activity-save").props.accessibilityState.disabled).toBe(false));
        fireEvent.press(screen.getByTestId("activity-save"));
        await waitFor(() => expect(screen.getByTestId("day-heading")).toBeTruthy());
        const all = await read(f, s => s.listAllPendingOperations());
        expect(all.map(o => o.commandType)).toEqual(["place.create_manual", "wishlist.upsert", "schedule.item.create"]);
        expect(JSON.parse(all[2]!.payloadJson).place_id).toBe(all[0]!.entityId);
        // Re-enter through the actual private form and explicitly choose the existing local identity.
        act(() => routerStore.push(`/trips/${TRIP}/places/add?${contextParams(context)}`));
        await waitFor(() => expect(screen.getByTestId("manual-place-name-input")).toBeTruthy());
        fireEvent.changeText(screen.getByTestId("manual-place-name-input"), "My private tea spot");
        fireEvent.changeText(screen.getByTestId("manual-place-city-input"), "tokyo");
        fireEvent.press(screen.getByTestId("manual-place-save-button"));
        await waitFor(() => expect(screen.getByTestId("add-place-duplicate-modal")).toBeTruthy());
        fireEvent.press(screen.getByTestId(`duplicate-use-existing-${all[0]!.entityId}`));
        await waitFor(() => expect(screen.getByTestId("activity-time")).toBeTruthy());
        expect((await read(f, s => s.listAllPendingOperations())).filter(o => o.commandType === "place.create_manual")).toHaveLength(1);
        await settled();
    });
    it("ordinary rest, edit, pin and flexible removal use B4 atomic operations and return its linked place to Backup without deleting it", async () => {
        const { f } = await start(`/trips/${TRIP}/plan/activity?${contextParams(context)}&placeId=${PLACE}`);
        await waitFor(() => expect(screen.getByTestId("activity-time")).toBeTruthy());
        fireEvent.changeText(screen.getByTestId("activity-time"), "10:15:43");
        fireEvent.changeText(screen.getByTestId("activity-duration"), "40");
        await waitFor(() => expect(screen.getByTestId("activity-save").props.accessibilityState.disabled).toBe(false));
        fireEvent.press(screen.getByTestId("activity-save"));
        await waitFor(() => expect(screen.getByTestId("day-heading")).toBeTruthy());
        let item = (await read(f, s => s.listScheduleItemsForTrip(TRIP))).data![0]!;
        fireEvent.press(screen.getByTestId(`day-edit-${item.id}`));
        await waitFor(() => expect(screen.getByTestId("activity-duration").props.value).toBe("40"));
        fireEvent.changeText(screen.getByTestId("activity-duration"), "25");
        await waitFor(() => expect(screen.getByTestId("activity-save").props.accessibilityState.disabled).toBe(false));
        fireEvent.press(screen.getByTestId("activity-save"));
        await waitFor(() => expect(screen.getByTestId(`day-edit-${item.id}`)).toBeTruthy());
        fireEvent.press(screen.getByTestId(`day-edit-${item.id}`));
        await waitFor(() => expect(screen.getByTestId("activity-pin")).toBeTruthy());
        fireEvent.press(screen.getByTestId("activity-pin"));
        await waitFor(() => expect(screen.getByTestId(`day-edit-${item.id}`)).toBeTruthy());
        expect((await read(f, s => s.listScheduleItemsForTrip(TRIP))).data![0]!.data.fixity).toBe("PINNED");
        fireEvent.press(screen.getByTestId(`day-edit-${item.id}`));
        await waitFor(() => expect(screen.getByTestId("activity-remove")).toBeTruthy());
        fireEvent.press(screen.getByTestId("activity-remove"));
        fireEvent.press(screen.getByTestId("activity-confirm-remove"));
        await waitFor(() => expect(screen.getByTestId("day-empty")).toBeTruthy());
        expect((await read(f, s => s.listScheduleItemsForTrip(TRIP))).data).toHaveLength(0);
        expect((await read(f, s => s.listWishlistItemsForTrip(TRIP))).find(w => w.id === WISH)?.data.priority).toBe("BACKUP");
        expect((await read(f, s => s.listPlaces())).find(p => p.id === PLACE)).toBeTruthy();
        fireEvent.press(screen.getByTestId("day-add-rest"));
        await waitFor(() => expect(screen.getByTestId("activity-time")).toBeTruthy());
        fireEvent.changeText(screen.getByTestId("activity-time"), "14:00:01");
        fireEvent.changeText(screen.getByTestId("activity-duration"), "20");
        await waitFor(() => expect(screen.getByTestId("activity-save").props.accessibilityState.disabled).toBe(false));
        fireEvent.press(screen.getByTestId("activity-save"));
        await waitFor(() => expect(screen.getByTestId("day-heading")).toBeTruthy());
        item = (await read(f, s => s.listScheduleItemsForTrip(TRIP))).data![0]!;
        expect(item.data).toMatchObject({ kind: "FREE_REST", place_id: null, local_time: "14:00:01" });
        expect((await read(f, s => s.listAllPendingOperations())).map(o => o.commandType)).toEqual(["schedule.item.create", "schedule.item.update", "schedule.item.pin_toggle", "schedule.item.delete", "schedule.item.create"]);
        await settled();
    });
    it("temporary lock hides the form/navigation immediately and restores its account draft; logout purges it before another account", async () => {
        const { f } = await start(`/trips/${TRIP}/plan/activity?${contextParams(context)}&placeId=${PLACE}`);
        await waitFor(() => expect(screen.getByTestId("activity-notes")).toBeTruthy());
        fireEvent.changeText(screen.getByTestId("activity-notes"), "Account private draft");
        fireEvent.changeText(screen.getByTestId("activity-time"), "15:20:19");
        await persistAuthLockMarkerAtomically({ fileSystem: f.fileSystem, nonceHex: "b5201234567890ab", marker: { state: "LOCKED_REAUTH_REQUIRED", account_id: ACCOUNT, session_epoch: 1, locked_at_utc: "2026-12-15T00:00:00Z" } });
        await act(async () => { await runtime.retryLockedSessionStatus(); });
        await waitFor(() => expect(screen.getByTestId("locked-reauth-screen")).toBeTruthy());
        expect(screen.queryByTestId("activity-notes")).toBeNull();
        expect(screen.queryByTestId("trip-navigation-bar")).toBeNull();
        f.authClient.signInWithPassword.mockResolvedValue(makeFreshAuthTokens());
        f.apiClient.bootstrapAccount.mockResolvedValue(makeDefaultBootstrapResponse({ account_id: ACCOUNT }));
        await act(async () => { f.connectivityMonitor.setOffline(false); await runtime.signInWithPassword({ email: "same@example.com", password: "password123" }); });
        await waitFor(() => { expect(screen.getByTestId("activity-notes").props.value).toBe("Account private draft"); expect(screen.getByTestId("activity-time").props.value).toBe("15:20:19"); expect(runtime.isSyncing).toBe(false); expect(runtime.lastSyncResult).not.toBeNull(); }, { timeout: 10000 });
        await act(async () => { await runtime.logoutCurrentDevice(); });
        expect(screen.queryByTestId("activity-notes")).toBeNull();
        f.authClient.signInWithPassword.mockResolvedValue(makeFreshAuthTokens({ user: { id: "other-account", email: "other@example.com" } }));
        f.apiClient.bootstrapAccount.mockResolvedValue(makeDefaultBootstrapResponse({ account_id: "acct-b52-other" }));
        await act(async () => { await runtime.signInWithPassword({ email: "other@example.com", password: "password123" }); });
        await waitFor(() => { expect(runtime.accountProfile?.accountId).toBe("acct-b52-other"); expect(runtime.isSyncing).toBe(false); expect(runtime.lastSyncResult).not.toBeNull(); });
        expect(screen.queryByDisplayValue("Account private draft")).toBeNull();
    });
    it("real route adoption uses current inline consequences and transactionally rejects an obsolete candidate basis", async () => {
        const { f } = await start(`/trips/${TRIP}/explore/compare`, "EXPLORING");
        await waitFor(() => expect(screen.getByTestId(`compare-finalize-button-${ids[0]}`).props.accessibilityState.disabled).toBe(false));
        expect(screen.getByTestId(`compare-consequences-${ids[0]}`)).toBeTruthy();
        fireEvent.press(screen.getByTestId(`compare-finalize-button-${ids[0]}`));
        await waitFor(() => expect(screen.getByTestId("day-heading")).toBeTruthy());
        await settled();
        expect((await read(f, s => s.listAllPendingOperations())).map(o => o.commandType)).toEqual(["trip.finalize_route"]);
        expect((await read(f, s => s.getTripPlanForTrip(TRIP)))?.data.source_candidate_route_id).toBe(ids[0]);
        const other = createR1TestFixture({ initialOffline: true });
        fixtures.push(other);
        await seed(other, "EXPLORING");
        await read(other, async (store) => {
            const candidate = await store.getCandidateRoute(ids[0]!);
            const plan = await store.getTripPlanForTrip(TRIP);
            await store.queueCommand({ operationId: "edit-before-confirm", entityType: "candidate_route", entityId: ids[0]!, commandType: "route.update_meta", scopeId: scope, payload: { title: "Changed title" }, clientCreatedAtIso: "2026-12-15T00:00:00Z" });
            await expect(store.queueCommand({ operationId: "obsolete-adoption", entityId: TRIP, commandType: "trip.finalize_route", scopeId: scope, payload: { candidate_route_id: ids[0] }, expectedRouteSelection: { candidateId: ids[0]!, candidateData: candidate!.data, planData: plan?.data ?? null }, clientCreatedAtIso: "2026-12-15T00:00:00Z" })).rejects.toThrow(/changed/);
            expect((await store.listAllPendingOperations()).map(o => o.operationId)).toEqual(["edit-before-confirm"]);
            return null;
        });
    });
    it("a late validation cannot replace a newer time; the actual one-save operation uses the latest input", async () => {
        const { f } = await start(`/trips/${TRIP}/plan/activity?${contextParams(context)}&placeId=${PLACE}`);
        await waitFor(() => expect(screen.getByTestId("activity-time")).toBeTruthy());
        const original = runtime.previewScheduleItemCreateLocalFirst;
        let release!: (v: Awaited<ReturnType<typeof original>>) => void;
        let oldResult: Awaited<ReturnType<typeof original>> | undefined;
        const spy = jest.spyOn(runtime, "previewScheduleItemCreateLocalFirst").mockImplementationOnce(async (p) => { oldResult = await original(p); return new Promise(resolve => { release = resolve; }); });
        fireEvent.changeText(screen.getByTestId("activity-time"), "09:01:17");
        fireEvent.changeText(screen.getByTestId("activity-duration"), "30");
        await waitFor(() => expect(oldResult).toBeDefined());
        fireEvent.changeText(screen.getByTestId("activity-time"), "11:59:59");
        await waitFor(() => expect(screen.getByTestId("activity-save").props.accessibilityState.disabled).toBe(false));
        await act(async () => { release(oldResult!); });
        expect(screen.getByTestId("activity-time").props.value).toBe("11:59:59");
        fireEvent.press(screen.getByTestId("activity-save"));
        await waitFor(() => expect(screen.getByTestId("day-heading")).toBeTruthy());
        await settled();
        expect(JSON.parse((await read(f, s => s.listAllPendingOperations()))[0]!.payloadJson).local_time).toBe("11:59:59");
        spy.mockRestore();
    });
    it("valid outside-city scheduling uses only the exact selected-day DayTrip and preserves its return cutoff", async () => {
        const { f } = await start(`/trips/${TRIP}/places/${OUTSIDE}`);
        await waitFor(() => expect(screen.getByTestId("place-unscheduled")).toBeTruthy());
        fireEvent.press(screen.getByTestId("place-schedule"));
        fireEvent.press(screen.getByTestId("place-day-tokyo-a-2-dt-correct"));
        await waitFor(() => expect(screen.getByTestId("activity-time")).toBeTruthy());
        fireEvent.changeText(screen.getByTestId("activity-time"), "12:00:29");
        fireEvent.changeText(screen.getByTestId("activity-duration"), "90");
        await waitFor(() => expect(screen.getByTestId("activity-save").props.accessibilityState.disabled).toBe(false));
        fireEvent.press(screen.getByTestId("activity-save"));
        await waitFor(() => expect(screen.getByTestId("day-heading")).toBeTruthy());
        await settled();
        expect((await read(f, s => s.listScheduleItemsForTrip(TRIP))).data![0]!.data).toMatchObject({ leg_key: "tokyo-a", day_index: 2, day_trip_key: "dt-correct", place_id: OUTSIDE });
        const plan = await read(f, s => s.getTripPlanForTrip(TRIP));
        expect((plan!.data.day_trips as Record<string, unknown>[]).find(d => d.day_trip_key === "dt-correct")?.return_minute_of_day).toBe(1080);
    });
    it.each([
        [`/trips/${TRIP}/explore/compare`, "aligned-comparison"],
        [`/trips/${TRIP}/plan`, "day-empty"],
        [`/trips/${TRIP}/places`, `places-open-${PLACE}`],
        [`/trips/${TRIP}/places/${PLACE}`, "place-unscheduled"],
        [`/trips/${TRIP}/plan/choose-place?${contextParams(context)}`, `places-open-${PLACE}`],
        [`/trips/${TRIP}/plan/activity?${contextParams(context)}&placeId=${PLACE}`, "activity-time"],
    ])("production hierarchy and controls at 360/407dp × 100/145/200%: %s", async (path, marker) => {
        const { view } = await start(path!);
        await waitFor(() => expect(screen.getByTestId(marker!)).toBeTruthy());
        await settled();
        for (const width of [360, 407])
            for (const fontScale of [1, 1.45, 2]) {
                act(() => { mockedDimensions = { ...mockedDimensions, width, fontScale }; for (const cb of mockedDimensionListeners)
                    cb(); });
                expect(screen.getAllByTestId("trip-navigation-bar")).toHaveLength(1);
                expect(screen.queryByTestId("global-navigation-bar")).toBeNull();
                for (const text of view.UNSAFE_getAllByType(Text)) {
                    expect(text.props.allowFontScaling).toBe(true);
                    expect(StyleSheet.flatten(text.props.style)?.lineHeight).toBeUndefined();
                    expect(text.props.numberOfLines).toBeUndefined();
                }
                for (const control of view.UNSAFE_getAllByType(Pressable)) {
                    const style = StyleSheet.flatten(typeof control.props.style === "function" ? control.props.style({ pressed: false }) : control.props.style);
                    expect(Number(style?.minHeight)).toBeGreaterThanOrEqual(48);
                }
                const scroll = view.UNSAFE_getAllByType(ScrollView)[0]!;
                expect(scroll.props.keyboardShouldPersistTaps).toBe("handled");
                expect(StyleSheet.flatten(scroll.props.contentContainerStyle).paddingBottom).toBeGreaterThanOrEqual(48);
                const host = JSON.stringify(view.toJSON());
                const hierarchy = path!.endsWith("/plan") ? ["day-navigation", "day-context", "day-empty", "day-add-place", "plan-tools", "sync-status-line", "trip-navigation-bar"] : marker === "place-unscheduled" ? ["place-neutral-cover", "place-facts", "place-intent-state", "place-schedule", "sync-status-line", "trip-navigation-bar"] : marker === "aligned-comparison" ? ["route-pair-picker", "aligned-comparison", `compare-route-card-${ids[0]}`, "sync-status-line", "trip-navigation-bar"] : [];
                for (let i = 1; i < hierarchy.length; i++)
                    expect(host.indexOf(`"testID":"${hierarchy[i]}"`)).toBeGreaterThan(host.indexOf(`"testID":"${hierarchy[i - 1]}"`));
            }
    });
    it("fixed-local gap choice retains exact seconds and display actual validated UTC/offset/TZDB before one save", async () => {
        const f = createR1TestFixture({ initialOffline: true });
        fixtures.push(f);
        await seed(f);
        await read(f, async (store) => {
            const raw = JSON.parse(JSON.stringify(snapshot()));
            raw.items[0].start_at_utc = "2026-03-07T05:00:00Z";
            raw.items[0].end_at_utc = "2026-03-12T04:00:00Z";
            raw.items[0].start_timezone = "America/New_York";
            raw.items[0].end_timezone = "America/New_York";
            raw.trip_plans[0].trip_start_date = "2026-03-07";
            raw.trip_plans[0].legs[0].timezone = "America/New_York";
            raw.checksum_sha256 = computeSnapshotChecksumV3(raw);
            await store.applySnapshotResync(raw);
            await store.setServerTzdbVersion("2026b");
            return null;
        });
        render(<ExpoRoot context={app(f, r => { runtime = r; })} location={`http://localhost/trips/${TRIP}/plan/activity?${contextParams(context)}&placeId=${PLACE}`}/>);
        await waitFor(() => expect(screen.getByTestId("activity-date").props.value).toBe("2026-03-08"));
        fireEvent.changeText(screen.getByTestId("activity-time"), "02:30:11");
        fireEvent.changeText(screen.getByTestId("activity-duration"), "30");
        await waitFor(() => expect(screen.getByText(/NONEXISTENT LOCAL TIME/, { exact: false })).toBeTruthy());
        expect(screen.getByTestId("activity-save").props.accessibilityState.disabled).toBe(true);
        fireEvent.press(screen.getByText("Missing time: Shift by gap"));
        await waitFor(() => expect(screen.getByTestId("activity-save").props.accessibilityState.disabled).toBe(false));
        expect(screen.getByText(/2026-03-08T07:30:11Z/, { exact: false })).toBeTruthy();
        fireEvent.press(screen.getByTestId("activity-save"));
        await waitFor(() => expect(screen.getByTestId("day-heading")).toBeTruthy());
        await settled();
        const saved = (await read(f, s => s.listScheduleItemsForTrip(TRIP))).data![0]!;
        expect(saved.data).toMatchObject({ time_basis: "FIXED_LOCAL", start_utc: "2026-03-08T07:30:11Z", local_time: "03:30:11", offset_seconds: -14400, tzdb_version: "2026b" });
    });
    it("received scope revocation hides draft/navigation and clears only trip-scoped RAM intent through the real coordinator", async () => {
        const { f } = await start(`/trips/${TRIP}/plan/activity?${contextParams(context)}&placeId=${PLACE}`);
        await waitFor(() => expect(screen.getByTestId("activity-notes")).toBeTruthy());
        fireEvent.changeText(screen.getByTestId("activity-notes"), "Scope private draft");
        f.apiClient.pullSyncChanges.mockResolvedValue({ protocol_version: 3, entitlement_events: [{ control_seq: 1, control_cursor: "53:1", scope_id: scope, scope_version: 2, key_epoch: 2, status: "REVOKED", occurred_at: "2026-12-15T00:00:01Z" }], next_control_cursor: "53:1", changes: [], next_cursor: "v3:53:1", has_more: false, server_time: "2026-12-15T00:00:02Z" });
        await act(async () => { f.connectivityMonitor.setOffline(false); await runtime.syncNow({ trigger: "manual" }); });
        await waitFor(() => expect(screen.getByTestId("planning-trip-unavailable")).toBeTruthy());
        expect(screen.queryByTestId("trip-navigation-bar")).toBeNull();
        expect(screen.queryByDisplayValue("Scope private draft")).toBeNull();
        expect(readAccountDraft(ACCOUNT, `activity:${TRIP}:${PLACE}:${contextParams(context)}`)).toBeNull();
        expect(await read(f, s => s.isScopeAccessible(scope))).toBe(false);
        await settled();
    });
    it("B52-F1: duration-only FIXED_INSTANT edit previews and stores 30 minutes with a coherent end, preserving seconds", async()=>{
        const {f}=await start(`/trips/${TRIP}/plan/activity?${contextParams(context)}&itemId=${REVIEW_ITEM}`,"PLANNING",{items:[reviewItem()]});
        await waitFor(()=>expect(screen.getByTestId("activity-duration").props.value).toBe("60"));
        fireEvent.changeText(screen.getByTestId("activity-duration"),"0");
        expect(screen.getByTestId("activity-save").props.accessibilityState.disabled).toBe(true);
        fireEvent.changeText(screen.getByTestId("activity-duration"),"30");
        await waitFor(()=>expect(screen.getByTestId("activity-save").props.accessibilityState.disabled).toBe(false));
        expect(within(screen.getByTestId("activity-review")).getByText(/30 min/)).toBeTruthy();
        expect(screen.getByDisplayValue("2026-12-02T01:30:17Z")).toBeTruthy();
        fireEvent.press(screen.getByTestId("activity-save"));await waitFor(()=>expect(screen.getByTestId("day-heading")).toBeTruthy());await settled();
        const saved=(await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data![0]!;
        expect(saved.data).toMatchObject({duration_minutes:30,start_utc:"2026-12-02T01:00:17Z",end_utc:"2026-12-02T01:30:17Z",time_basis:"FIXED_INSTANT",iana_timezone:"Asia/Tokyo"});
        const ops=await read(f,s=>s.listAllPendingOperations());expect(ops).toHaveLength(1);expect(ops[0]!.commandType).toBe("schedule.item.update");
        expect(JSON.parse(ops[0]!.payloadJson)).toMatchObject({duration_minutes:30,start_utc:"2026-12-02T01:00:17Z",end_utc:"2026-12-02T01:30:17Z"});
    });
    it("B52-F1: explicit UTC start/end edits derive the adapter's duration and preserve both exact instants",async()=>{
        const {f}=await start(`/trips/${TRIP}/plan/activity?${contextParams(context)}&itemId=${REVIEW_ITEM}`,"PLANNING",{items:[reviewItem()]});
        await waitFor(()=>expect(screen.getByTestId("activity-start-utc")).toBeTruthy());
        fireEvent.changeText(screen.getByTestId("activity-start-utc"),"2026-12-02T01:05:19Z");
        fireEvent.changeText(screen.getByDisplayValue("2026-12-02T02:00:17Z"),"2026-12-02T01:50:41Z");
        expect(screen.getByTestId("activity-duration").props.value).toBe("45");
        await waitFor(()=>expect(screen.getByTestId("activity-save").props.accessibilityState.disabled).toBe(false));
        expect(within(screen.getByTestId("activity-review")).getByText(/01:05:19Z.*01:50:41Z/)).toBeTruthy();
        fireEvent.press(screen.getByTestId("activity-save"));await waitFor(()=>expect(screen.getByTestId("day-heading")).toBeTruthy());await settled();
        expect((await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data![0]!.data).toMatchObject({duration_minutes:45,start_utc:"2026-12-02T01:05:19Z",end_utc:"2026-12-02T01:50:41Z"});
        expect((await read(f,s=>s.listAllPendingOperations()))).toHaveLength(1);
    });
    it.each([false,true])("B52-F2: history-only versus surviving exact DayTrip visit in Places list/detail (live=%s), with zero writes",async(live)=>{
        const history=reviewItem({place_id:OUTSIDE,kind:"SINGLE_PLACE",title:"Skipped Nikko history",day_trip_key:"dt-correct",plan_status:"UNSCHEDULED",execution_status:"SKIPPED"});
        const current=reviewItem({id:"66666666-6666-4666-8666-666666666653",item_key:"current-nikko",place_id:OUTSIDE,kind:"SINGLE_PLACE",title:"Live Nikko",leg_key:"tokyo-b",day_index:4,day_trip_key:"dt-wrong",start_utc:"2026-12-04T02:00:31Z",end_utc:"2026-12-04T03:00:31Z",local_date:"2026-12-04",local_time:"11:00:31"});
        const {f}=await start(`/trips/${TRIP}/places/${OUTSIDE}`,"PLANNING",{items:live?[history,current]:[history],backupFor:OUTSIDE});
        await waitFor(()=>expect(screen.getByTestId("place-intent-state")).toBeTruthy());
        expect(screen.getByText("Backup")).toBeTruthy();
        if(live){expect(screen.queryByTestId("place-unscheduled")).toBeNull();expect(screen.getAllByText(/^Scheduled:/)).toHaveLength(1);expect(screen.getByText(/^Scheduled: Day 4.*tokyo-b.*dt-wrong/)).toBeTruthy();}
        else expect(screen.getByTestId("place-unscheduled")).toBeTruthy();
        expect(screen.queryByText(/^Scheduled: Day 2/)).toBeNull();
        expect(screen.getByText(/History: Skipped.*Unscheduled.*Day 2.*dt-correct/)).toBeTruthy();
        act(()=>routerStore.push(`/trips/${TRIP}/places`));await waitFor(()=>expect(screen.getByTestId(`places-open-${OUTSIDE}`)).toBeTruthy());
        const listRow=screen.getByTestId(`place-schedule-state-${OUTSIDE}`);
        expect(listRow.props.children).toBe(live?"Scheduled Day 4 · tokyo-b · Return day trip dt-wrong":"Not in your day plan");
        expect((await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data).toHaveLength(live?2:1);
        expect((await read(f,s=>s.listAllPendingOperations()))).toEqual([]);await settled();
    });
    it.each(["ordinary","private","duplicate"])("B52-F3: explicit Plan-entry Cancel returns to original day/visit/scroll through %s, without a schedule write",async(entry)=>{
        const {f}=await start(`/trips/${TRIP}/plan`);await waitFor(()=>expect(screen.getByTestId("day-empty")).toBeTruthy());
        fireEvent.press(screen.getByTestId("day-heading"));fireEvent.press(screen.getByTestId("choose-day-tokyo-a-2"));
        fireEvent.scroll(screen.getByTestId("trip-plan-screen"),{nativeEvent:{contentOffset:{x:0,y:180}}});
        fireEvent.press(screen.getByTestId("day-add-place"));await waitFor(()=>expect(screen.getByTestId(`places-open-${PLACE}`)).toBeTruthy());
        if(entry==="ordinary")fireEvent.press(screen.getByTestId(`places-open-${PLACE}`));
        else {
            fireEvent.press(screen.getByTestId("places-search-private"));await waitFor(()=>expect(screen.getByTestId("manual-place-name-input")).toBeTruthy());
            fireEvent.changeText(screen.getByTestId("manual-place-name-input"),entry==="private"?"Private cancel continuation":"Cà phê · 東京公園");
            fireEvent.changeText(screen.getByTestId("manual-place-city-input"),"tokyo");fireEvent.press(screen.getByTestId("manual-place-save-button"));
            if(entry==="duplicate"){await waitFor(()=>expect(screen.getByTestId(`duplicate-use-existing-${PLACE}`)).toBeTruthy());fireEvent.press(screen.getByTestId(`duplicate-use-existing-${PLACE}`));}
        }
        await waitFor(()=>expect(screen.getByTestId("activity-time")).toBeTruthy());fireEvent.changeText(screen.getByTestId("activity-notes"),"Cancelled activity draft");
        fireEvent.press(screen.getByTestId("activity-cancel"));await waitFor(()=>expect(screen.getByTestId("day-heading").props.accessibilityLabel).toContain("Day 2 of 5"));await settled();
        expect(screen.queryByTestId("picker-day-context")).toBeNull();expect(within(screen.getByTestId("day-context")).getAllByText(/Day 2 · tokyo · Visit 1 · Transfer origin/).length).toBeGreaterThan(0);
        expect(readAccountDraft(ACCOUNT,`plan-day:${TRIP}`)).toMatchObject({legKey:"tokyo-a",day:2,side:"ORIGIN"});
        expect(readAccountDraft(ACCOUNT,`day-scroll:${TRIP}:2`)).toBe(180);
        expect((await read(f,s=>s.listScheduleItemsForTrip(TRIP))).data).toEqual([]);
        const ops=await read(f,s=>s.listAllPendingOperations());expect(ops.map(o=>o.commandType)).toEqual(entry==="ordinary"?[]:entry==="private"?["place.create_manual","wishlist.upsert"]:["wishlist.upsert"]);
    });

    it("B52-F1: an incoherent retained instant draft cannot save until its duration/end are reconciled",async()=>{
        const f=createR1TestFixture({initialOffline:true});fixtures.push(f);await seed(f,"PLANNING",{items:[reviewItem()]});
        writeAccountDraft(ACCOUNT,`activity:${TRIP}:${REVIEW_ITEM}:${contextParams(context)}`,{context,id:REVIEW_ITEM,title:"Retained rest draft",time:"10:00:17",duration:"30",notes:"Retained input",basis:"FIXED_INSTANT",date:"2026-12-02",timezone:"Asia/Tokyo",startUtc:"2026-12-02T01:00:17Z",endUtc:"2026-12-02T02:00:17Z",fold:"REJECT",gap:"REJECT"});
        render(<ExpoRoot context={app(f,r=>{runtime=r;})} location={`http://localhost/trips/${TRIP}/plan/activity?${contextParams(context)}&itemId=${REVIEW_ITEM}`}/>);
        await waitFor(()=>expect(screen.getByTestId("activity-duration").props.value).toBe("30"));
        expect(screen.getByTestId("activity-save").props.accessibilityState.disabled).toBe(true);expect(screen.getByText(/Duration differs from the UTC interval/)).toBeTruthy();
        expect(screen.getByTestId("activity-notes").props.value).toBe("Retained input");
        fireEvent.changeText(screen.getByTestId("activity-duration"),"30");await waitFor(()=>expect(screen.getByTestId("activity-save").props.accessibilityState.disabled).toBe(false));
        expect(screen.getByTestId("activity-end-utc").props.value).toBe("2026-12-02T01:30:17Z");expect(await read(f,s=>s.listAllPendingOperations())).toEqual([]);await settled();
    });
    it("B52-F3: router Back preserves the Plan-entry draft; explicit Cancel then returns to the day and discards it",async()=>{
        const {f}=await start(`/trips/${TRIP}/plan`);await waitFor(()=>expect(screen.getByTestId("day-empty")).toBeTruthy());
        fireEvent.press(screen.getByTestId("day-heading"));fireEvent.press(screen.getByTestId("choose-day-tokyo-a-2"));fireEvent.press(screen.getByTestId("day-add-place"));
        await waitFor(()=>expect(screen.getByTestId(`places-open-${PLACE}`)).toBeTruthy());fireEvent.press(screen.getByTestId(`places-open-${PLACE}`));
        await waitFor(()=>expect(screen.getByTestId("activity-notes")).toBeTruthy());fireEvent.changeText(screen.getByTestId("activity-notes"),"Draft kept on Back");
        act(()=>routerStore.goBack());await waitFor(()=>expect(screen.getByTestId("picker-day-context")).toBeTruthy());
        fireEvent.press(screen.getByTestId(`places-open-${PLACE}`));await waitFor(()=>expect(screen.getByTestId("activity-notes").props.value).toBe("Draft kept on Back"));
        fireEvent.press(screen.getByTestId("activity-cancel"));await waitFor(()=>expect(screen.getByTestId("day-heading")).toBeTruthy());await settled();
        expect(readAccountDraft(ACCOUNT,`activity:${TRIP}:${PLACE}:${contextParams(context)}`)).toBeNull();expect(await read(f,s=>s.listAllPendingOperations())).toEqual([]);
    });

});
