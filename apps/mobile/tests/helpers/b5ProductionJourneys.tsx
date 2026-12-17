import type { NativeDraftPort } from "@/platform/drafts/nativeDraftCheckpoint";
import { DraftNavigation } from "@/shared/ui/DraftNavigation";
// Shared production-wrapper fixture for the B5.4 cross-family integration tests.
import Create from "../../app/trips/create";
import More from "../../app/trips/[tripId]/more/index";
import Money from "../../app/trips/[tripId]/money";
import TripDetails from "../../app/trips/[tripId]/details";
import Saved from "../../app/saved";
import Profile from "../../app/profile";
import React from "react";
import { Stack } from "expo-router";
import { getMockContext } from "expo-router/build/testing-library/mock-config";
import { SafeAreaProvider } from "react-native-safe-area-context";
import { QueryClient } from "@tanstack/react-query";
import { act } from "@testing-library/react-native";
import { AppProviders, useAppRuntime, type AppRuntimeContextValue } from "@/bootstrap/providers";
import { computeSnapshotChecksumV3, DEFAULT_TRIP_ALERT_SETTINGS, tripScopeId } from "@/platform/sync/cursor";
import type { SyncSnapshotResponseDto } from "@/platform/api/errors";
import type { SyncStore } from "@/platform/sync/syncStore";
import Home from "../../app/index";
import Overview from "../../app/trips/[tripId]/index";
import Plan from "../../app/trips/[tripId]/plan/index";
import Tools from "../../app/trips/[tripId]/plan/tools";
import Picker from "../../app/trips/[tripId]/plan/choose-place";
import Activity from "../../app/trips/[tripId]/plan/activity";
import Places from "../../app/trips/[tripId]/places/index";
import Detail from "../../app/trips/[tripId]/places/[placeId]";
import Add from "../../app/trips/[tripId]/places/add";
import Explore from "../../app/trips/[tripId]/explore/index";
import Compare from "../../app/trips/[tripId]/explore/compare";
import Tour from "../../app/trips/[tripId]/execution/tour";
import Disruption from "../../app/trips/[tripId]/execution/disruption";
import Transport from "../../app/trips/[tripId]/execution/transport";
import Bookings from "../../app/trips/[tripId]/records/bookings";
import Booking from "../../app/trips/[tripId]/records/booking";
import Lodgings from "../../app/trips/[tripId]/records/lodgings";
import Lodging from "../../app/trips/[tripId]/records/lodging";
import Checklist from "../../app/trips/[tripId]/checklist/index";
import ChecklistEdit from "../../app/trips/[tripId]/checklist/edit";
import Settings from "../../app/trips/[tripId]/settings";
import Lifecycle from "../../app/trips/[tripId]/lifecycle";
import Boundaries from "../../app/trips/[tripId]/boundaries";
import Trash from "../../app/trips/[tripId]/trash";
import Review from "../../app/trips/[tripId]/records/review";
import SyncDetails from "../../app/trips/[tripId]/more/sync";
import Conflict from "../../app/trips/conflict/[operationId]";
import Today from "../../app/trips/[tripId]/today";
import ExecutionActivity from "../../app/trips/[tripId]/execution/activity";
import Delay from "../../app/trips/[tripId]/execution/delay";
import Locked from "../../app/locked-reauth";
import { makeDefaultBootstrapResponse, makeFreshAuthTokens, makeTestTripDto, TEST_MOBILE_CONFIG, type R1TestRuntimeFixture } from "./r1TestHarness";
export const ACCOUNT = "acct-b52";
export const TRIP = "11111111-1111-4111-8111-111111111152";
export const PLAN = "22222222-2222-4222-8222-222222222252";
export const PLACE = "33333333-3333-4333-8333-333333333352";
const OUTSIDE = "33333333-3333-4333-8333-333333333353";
const WISH = "44444444-4444-4444-8444-444444444452";
export const ids = ["55555555-5555-4555-8555-555555555551", "55555555-5555-4555-8555-555555555552", "55555555-5555-4555-8555-555555555553"];
export const scope = tripScopeId(TRIP);
export const context = { planId: PLAN, legKey: "tokyo-a", day: 2, side: "ORIGIN" as const, planRevision: 1 };
export const metadata = { created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z", deleted_at: null, version: 1 };
export interface ReviewFixture { items?: Record<string,unknown>[]; backupFor?: string; bookings?: Record<string,unknown>[]; lodgings?: Record<string,unknown>[]; checklist?: Record<string,unknown>[]; reviews?: Record<string,unknown>[]; currency?: string; planPatch?: Record<string,unknown>; tripPatch?: Record<string,unknown>; anchorUtc?: string; seedExtra?: (store:SyncStore)=>Promise<void>; }
export const REVIEW_ITEM = "66666666-6666-4666-8666-666666666652";
export function reviewItem(patch: Record<string,unknown> = {}): Record<string,unknown> {
    return { id:REVIEW_ITEM, trip_id:TRIP, plan_id:PLAN, scope_id:scope, item_key:"review-instant", title:"Review flexible rest", kind:"FREE_REST", fixity:"FLEXIBLE", leg_key:"tokyo-a", day_index:2, day_trip_key:null,
        time_basis:"FIXED_INSTANT", start_utc:"2026-12-02T01:00:17Z", end_utc:"2026-12-02T02:00:17Z", local_date:"2026-12-02", local_time:"10:00:17", iana_timezone:"Asia/Tokyo", duration_minutes:60, place_id:null,
        plan_status:"SCHEDULED", execution_status:"PLANNED", participants:["owner"], notes:"", ...metadata, ...patch };
}
export function snapshot(status = "PLANNING", review: ReviewFixture = {}): SyncSnapshotResponseDto {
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
export async function seed(f: R1TestRuntimeFixture, status = "PLANNING", review: ReviewFixture = {}) {
    const tokens = makeFreshAuthTokens();
    await f.tokenStore.setAccessToken(tokens.accessToken);
    await f.tokenStore.setRefreshToken(tokens.refreshToken);
    await f.tokenStore.setActiveAccountId(ACCOUNT);
    await f.seedLocalAccountData(ACCOUNT, async (store) => { await store.saveAccountProfile(makeDefaultBootstrapResponse({ account_id: ACCOUNT })); await store.applySnapshotResync(snapshot(status,review)); if(review.items?.length || review.bookings?.length) await store.setServerTzdbVersion("2026b"); if(review.anchorUtc) await store.saveTrustedClockAnchor({serverTimeUtc:review.anchorUtc,monotonicMs:1000,clockEpochId:"boot:1",wallClockAtAnchorUtc:review.anchorUtc,anchorState:"ANCHORED",clockSource:"ANDROID_BOOT_ELAPSED_REALTIME",updatedAt:review.anchorUtc}); if(review.seedExtra) await review.seedExtra(store); });
}
export async function read<T>(f: R1TestRuntimeFixture, fn: (s: SyncStore) => Promise<T>): Promise<T> { let result!: T; await act(async () => { await f.seedLocalAccountData(ACCOUNT, async (s) => { result = await fn(s); }); }); return result; }
export function app(f: R1TestRuntimeFixture, onRuntime: (r: AppRuntimeContextValue) => void, anchorUtc?: string, draftPort?:NativeDraftPort) {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: false } } });
    function Spy() { onRuntime(useAppRuntime()); return null; }
    function Layout() { return <SafeAreaProvider initialMetrics={{ frame: { x: 0, y: 0, width: 360, height: 800 }, insets: { top: 41, left: 0, right: 0, bottom: 24 } }}><AppProviders nativeDraftCheckpoint={draftPort} config={TEST_MOBILE_CONFIG} apiClient={f.apiClient} authClient={f.authClient} tokenStore={f.tokenStore} keyVault={f.keyVault} fileSystem={f.fileSystem} cipher={f.cipher} localDb={f.localDb} connectivityMonitor={f.connectivityMonitor} clockPort={anchorUtc ? {readSample:async()=>({wallClockMs:Date.parse(anchorUtc),monotonicMs:1000,clockEpochId:"boot:1",source:"ANDROID_BOOT_ELAPSED_REALTIME",bootCount:1,hasNativeBootEpoch:true})} : undefined} initialOffline queryClient={queryClient} openAccountStorage={f.openAccountStorage} wipeAccountStorage={f.wipeAccountStorage}><Spy />{draftPort&&<DraftNavigation />}<Stack /></AppProviders></SafeAreaProvider>; }
    return getMockContext({ _layout: Layout, index: Home, "trips/create": Create, "trips/[tripId]/more/index": More, "trips/[tripId]/money": Money, "trips/[tripId]/details": TripDetails, saved: Saved, profile: Profile, "locked-reauth": Locked, "trips/[tripId]/index": Overview, "trips/[tripId]/plan/index": Plan, "trips/[tripId]/today": Today, "trips/[tripId]/execution/disruption": Disruption, "trips/[tripId]/execution/tour": Tour, "trips/[tripId]/execution/transport": Transport, "trips/[tripId]/records/bookings": Bookings, "trips/[tripId]/records/booking": Booking, "trips/[tripId]/records/lodgings": Lodgings, "trips/[tripId]/records/lodging": Lodging, "trips/[tripId]/records/review": Review, "trips/[tripId]/checklist/index": Checklist, "trips/[tripId]/checklist/edit": ChecklistEdit, "trips/[tripId]/settings": Settings, "trips/[tripId]/lifecycle": Lifecycle, "trips/[tripId]/boundaries": Boundaries, "trips/[tripId]/trash": Trash, "trips/[tripId]/more/sync": SyncDetails, "trips/conflict/[operationId]": Conflict, "trips/[tripId]/execution/activity": ExecutionActivity, "trips/[tripId]/execution/delay": Delay, "trips/[tripId]/plan/tools": Tools, "trips/[tripId]/plan/choose-place": Picker, "trips/[tripId]/plan/activity": Activity, "trips/[tripId]/places/index": Places, "trips/[tripId]/places/[placeId]": Detail, "trips/[tripId]/places/add": Add, "trips/[tripId]/explore/index": Explore, "trips/[tripId]/explore/compare": Compare });
}
