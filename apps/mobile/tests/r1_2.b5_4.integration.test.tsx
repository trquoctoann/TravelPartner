import React from "react";
import { Pressable, ScrollView, StyleSheet, Text, TextInput, View } from "react-native";
import { ExpoRoot } from "expo-router/build/ExpoRoot";
import { store as routerStore } from "expo-router/build/global-state/router-store";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react-native";
import { notifyManager } from "@tanstack/react-query";
let mockedDimensions = { width: 360, height: 800, scale: 3, fontScale: 1 };
const mockedListeners = new Set<() => void>();
jest.mock("react-native/Libraries/Utilities/useWindowDimensions", () => ({ __esModule: true, default: () => require("react").useSyncExternalStore((cb: () => void) => { mockedListeners.add(cb); return () => mockedListeners.delete(cb); }, () => mockedDimensions) }));
jest.mock("expo-linking", () => ({ createURL: jest.fn((p: string) => `travelpartner://${p.replace(/^\/+/, "")}`), getInitialURL: jest.fn(async () => null), addEventListener: jest.fn(() => ({ remove: jest.fn() })) }));
import type { AppRuntimeContextValue } from "@/bootstrap/providers";
import { colors, radii } from "@/shared/ui/tokens";
import { clearAllAccountDrafts, readAccountDraft, writeAccountDraft } from "@/shared/ui/accountDraftStore";
import { queueRippleShiftApplyOffline, queueScheduleItemUpdateOffline } from "@/platform/sync/offlineExecution";
import { createR1TestFixture, installActWarningGuard, type R1TestRuntimeFixture } from "./helpers/r1TestHarness";
import { ACCOUNT, TRIP, PLAN, PLACE, REVIEW_ITEM, scope, context, metadata, ids, app, seed, read, reviewItem, type ReviewFixture } from "./helpers/b5ProductionJourneys";
import { contextParams } from "@/features/plan/planningContext";
import { ApiProblemError } from "@/platform/api/errors";
import { DEFAULT_TRIP_ALERT_SETTINGS } from "@/platform/sync/cursor";
import { persistAuthLockMarkerAtomically } from "@/platform/security/startupBootstrap";
import { makeDefaultBootstrapResponse, makeFreshAuthTokens, makeUpsertSyncChange } from "./helpers/r1TestHarness";
import { snapshot } from "./helpers/b5ProductionJourneys";
import { SyncStore } from "@/platform/sync/syncStore";

beforeAll(() => notifyManager.setNotifyFunction(cb => { act(() => cb()); }));
afterAll(() => notifyManager.setNotifyFunction(cb => cb()));
describe("B5.4 cross-family production integration", () => {
    let fixtures: R1TestRuntimeFixture[] = [];
    let runtime: AppRuntimeContextValue;
    let guard: ReturnType<typeof installActWarningGuard>;
    beforeEach(() => { clearAllAccountDrafts(); routerStore.cleanup(); mockedDimensions = { width: 360, height: 800, scale: 3, fontScale: 1 }; guard = installActWarningGuard(); });
    afterEach(async () => { cleanup(); routerStore.cleanup(); for (const f of fixtures) await f.cleanup(); fixtures = []; try { guard.assertNoActWarnings(); } finally { guard.restore(); clearAllAccountDrafts(); } });
    async function start(path: string, fixture: ReviewFixture = {}, status = "ACTIVE") {
        const f = createR1TestFixture({ initialOffline: true }); fixtures.push(f); await seed(f, status, fixture);
        const view = render(<ExpoRoot context={app(f, value => { runtime = value; }, fixture.anchorUtc)} location={`http://localhost${path}`} />);
        await waitFor(() => expect(runtime?.accountProfile?.accountId).toBe(ACCOUNT), { timeout: 10000 });
        return { f, view };
    }
    const base = `/trips/${TRIP}`;
    const flexible = reviewItem({ kind: "SINGLE_PLACE", place_id: PLACE, time_basis: "FIXED_LOCAL", local_time: "12:15:17", start_utc: "2026-12-02T03:15:17Z", end_utc: "2026-12-02T04:15:17Z" });
    // Observe the real record mutation and its provider refresh; no queue effects are mocked.
    async function saveRecord(buttonId = "record-save") {
        const queue = runtime.queueReviewedRecordLocalFirst;
        let saved!: () => void; let failed!: (error: unknown) => void;
        const completion = new Promise<void>((resolve, reject) => { saved = resolve; failed = reject; });
        const spy = jest.spyOn(runtime, "queueReviewedRecordLocalFirst").mockImplementation(params => {
            const work = queue(params); void work.then(() => saved(), failed); return work;
        });
        try { await act(async () => { fireEvent.press(screen.getByTestId(buttonId)); await completion; }); }
        finally { spy.mockRestore(); }
    }

    it("D54-01 / J03: saved delay Skip is history consistently in Plan, Today and Places", async () => {
        const { f } = await start(`${base}/execution/delay?itemId=${REVIEW_ITEM}`, { items: [flexible] });
        await waitFor(() => expect(screen.getByTestId("delay-minutes")).toBeTruthy());
        fireEvent.press(screen.getByTestId(`delay-skip-${REVIEW_ITEM}`));
        expect(await read(f, s => s.listAllPendingOperations())).toEqual([]);
        await waitFor(() => expect(screen.getByTestId("delay-save").props.accessibilityState.disabled).toBe(false));
        fireEvent.press(screen.getByTestId("delay-save"));
        await waitFor(() => expect(screen.getByTestId("trip-today-screen")).toBeTruthy());
        await waitFor(() => expect(screen.getByText("Done and skipped history")).toBeTruthy());
        fireEvent.press(screen.getByTestId("trip-nav-plan"));
        await waitFor(() => expect(screen.getByTestId("day-heading")).toBeTruthy());
        fireEvent.press(screen.getByTestId("day-heading")); fireEvent.press(screen.getByTestId("choose-day-tokyo-a-2"));
        await waitFor(() => expect(within(screen.getByTestId("day-history")).getByTestId(`day-item-${REVIEW_ITEM}`)).toBeTruthy());
        expect(screen.queryByTestId(`day-edit-${REVIEW_ITEM}`)).toBeNull();
        fireEvent.press(screen.getByTestId("trip-nav-places"));
        await waitFor(() => expect(screen.getByTestId(`place-schedule-state-${PLACE}`).props.children).toBe("Not in your day plan"));
        fireEvent.press(screen.getByTestId(`places-open-${PLACE}`));
        await waitFor(() => expect(screen.getByText(/History: Skipped/)).toBeTruthy());
        expect(screen.getByText("Backup")).toBeTruthy();
        const operations = await read(f, s => s.listAllPendingOperations());
        expect(operations.map(o => o.commandType)).toEqual(["schedule.ripple_shift.apply"]);
        expect((await read(f, s => s.listScheduleItemsForTrip(TRIP))).data![0]!.data).toMatchObject({ execution_status: "SKIPPED", plan_status: "UNSCHEDULED", local_time: "12:15:17" });
    });
    it("D54-02 / J05: density validation belongs to its field and retains other input", async () => {
        const { f } = await start(`${base}/settings`);
        await waitFor(() => expect(screen.getByTestId("settings-density")).toBeTruthy());
        fireEvent.changeText(screen.getByTestId("settings-long"), "45");
        fireEvent.changeText(screen.getByTestId("settings-density"), "13");
        expect(screen.getByTestId("settings-density").props.accessibilityHint).toContain("2–12");
        expect(screen.queryByTestId("settings-long-error")).toBeNull();
        expect(screen.getByTestId("settings-long").props.value).toBe("45");
        expect(screen.getByTestId("settings-save").props.accessibilityState.disabled).toBe(true);
        expect(await read(f, s => s.listAllPendingOperations())).toEqual([]);
    });
    it("D54-03 / J08: missing ordinary record edit is unavailable rather than a new upsert", async () => {
        const { f } = await start(`${base}/records/booking?recordId=77777777-7777-4777-8777-777777777799`);
        await waitFor(() => expect(screen.getByTestId("record-missing")).toBeTruthy());
        expect(screen.queryByTestId("record-save")).toBeNull();
        fireEvent.press(screen.getByRole("button", { name: "Return to saved records" }));
        await waitFor(() => expect(screen.getByTestId("booking-list-screen")).toBeTruthy());
        expect(await read(f, s => s.listAllPendingOperations())).toEqual([]);
    });

    it("J01: Overview to explicit comparison replacement to actual adopted Plan and chosen identity", async () => {
        const { f } = await start(base, {}, "EXPLORING");
        await waitFor(() => expect(screen.getByTestId("trip-overview-row-ideas")).toBeTruthy());
        const beforeBudget = await read(f, s => s.getTripBudgetForTrip(TRIP));
        fireEvent.press(screen.getByTestId("trip-overview-row-ideas"));
        await waitFor(() => expect(screen.getByTestId(`pair-toggle-${ids[2]}`)).toBeTruthy());
        fireEvent.press(screen.getByTestId(`pair-toggle-${ids[2]}`));
        expect(screen.getByTestId("pair-replacement")).toBeTruthy();
        fireEvent.press(screen.getByTestId("pair-replace-0"));
        fireEvent.press(screen.getByTestId("explore-compare-routes-button"));
        await waitFor(() => expect(screen.getByTestId(`compare-consequences-${ids[2]}`)).toBeTruthy());
        expect(await read(f, s => s.listAllPendingOperations())).toEqual([]);
        expect(await read(f, s => s.getTripBudgetForTrip(TRIP))).toEqual(beforeBudget);
        await waitFor(() => expect(screen.getByTestId(`compare-finalize-button-${ids[2]}`).props.accessibilityState.disabled).toBe(false));
        fireEvent.press(screen.getByTestId(`compare-finalize-button-${ids[2]}`));
        await waitFor(() => expect(screen.getByTestId("day-heading")).toBeTruthy());
        expect((await read(f, s => s.getTripPlanForTrip(TRIP)))?.data.source_candidate_route_id).toBe(ids[2]);
        fireEvent.press(screen.getByTestId("trip-nav-overview"));
        await waitFor(() => expect(screen.getByTestId("trip-overview-chosen-route-name").props.children).toBe("Idea 3"));
        expect((await read(f, s => s.listAllPendingOperations())).map(o => o.commandType)).toEqual(["trip.finalize_route"]);
    });

    it("J02: saved intent to exact transfer-origin picker, Cancel and single-save return agree", async () => {
        const { f } = await start(`${base}/places/${PLACE}`);
        await waitFor(() => expect(screen.getByTestId("place-save-must")).toBeTruthy());
        fireEvent.press(screen.getByTestId("place-save-must"));
        await waitFor(() => expect(screen.getByText("Saved on this device · Waiting to sync")).toBeTruthy());
        expect((await read(f, s => s.listScheduleItemsForTrip(TRIP))).data).toEqual([]);
        fireEvent.press(screen.getByTestId("trip-nav-plan"));
        await waitFor(() => expect(screen.getByTestId("day-heading")).toBeTruthy());
        fireEvent.press(screen.getByTestId("day-heading")); fireEvent.press(screen.getByTestId("choose-day-tokyo-a-2"));
        fireEvent.press(screen.getByTestId("day-add-place"));
        await waitFor(() => expect(screen.getByTestId(`places-open-${PLACE}`)).toBeTruthy());
        expect(screen.getByText("Categories")).toBeTruthy(); expect(screen.getByTestId("places-must-filter")).toBeTruthy();
        fireEvent.press(screen.getByTestId(`places-open-${PLACE}`));
        await waitFor(() => expect(screen.getByTestId("activity-time")).toBeTruthy());
        fireEvent.changeText(screen.getByTestId("activity-notes"), "Unsaved private note · 京都");
        fireEvent.press(screen.getByTestId("activity-cancel"));
        await waitFor(() => expect(screen.getByTestId("day-heading")).toBeTruthy());
        expect(screen.getByTestId("day-heading").props.accessibilityLabel).toContain("Day 2");
        fireEvent.press(screen.getByTestId("day-add-place"));
        await waitFor(() => expect(screen.getByTestId(`places-open-${PLACE}`)).toBeTruthy());
        fireEvent.press(screen.getByTestId(`places-open-${PLACE}`));
        await waitFor(() => expect(screen.getByTestId("activity-time")).toBeTruthy());
        expect(screen.getByTestId("activity-notes").props.value).toBe("");
        fireEvent.changeText(screen.getByTestId("activity-time"), "10:01:17"); fireEvent.changeText(screen.getByTestId("activity-duration"), "30");
        await waitFor(() => expect(screen.getByTestId("activity-save").props.accessibilityState.disabled).toBe(false));
        fireEvent.press(screen.getByTestId("activity-save"));
        await waitFor(() => expect(screen.getByTestId("day-heading")).toBeTruthy());
        const item = (await read(f, s => s.listScheduleItemsForTrip(TRIP))).data![0]!;
        expect(item.data).toMatchObject({ place_id: PLACE, leg_key: "tokyo-a", day_index: 2, day_trip_key: null, local_time: "10:01:17", time_basis: "RELATIVE_DAY", start_utc: null });
        expect((await read(f, s => s.listAllPendingOperations())).map(o => o.commandType)).toEqual(["wishlist.upsert", "schedule.item.create"]);
        fireEvent.press(screen.getByTestId("trip-nav-places"));
        await waitFor(() => expect(screen.getByTestId(`place-schedule-state-${PLACE}`).props.children).toContain("Scheduled Day 2 · tokyo-a"));
    });

    const bookingId = "77777777-7777-4777-8777-777777777754";
    const booking = { id: bookingId, booking_key: "b54-protected", trip_id: TRIP, plan_id: PLAN, scope_id: scope, title: "Supplied protected reservation", is_hard_booking: true, target_kind: "LEG", target_id: "tokyo-a", scheduled_day: 2, time_basis: "FIXED_INSTANT", start_utc: "2026-12-02T01:00:17Z", end_utc: "2026-12-02T02:00:17Z", local_date: "2026-12-02", local_time: "10:00:17", iana_timezone: "Asia/Tokyo", duration_minutes: 60, status: "ACTIVE", ...metadata };
    it("J04: protected Plan row opens its actual booking; coherent edit updates linked timing across records and Plan", async () => {
        const linked = reviewItem({ fixity: "HARD_BOOKING", booking_id: bookingId, booking_key: "b54-protected" });
        const { f } = await start(`${base}/plan`, { items: [linked], bookings: [booking] });
        await waitFor(() => expect(screen.getByTestId("day-heading")).toBeTruthy());
        fireEvent.press(screen.getByTestId("day-heading")); fireEvent.press(screen.getByTestId("choose-day-tokyo-a-2"));
        fireEvent.press(screen.getByTestId(`day-booking-${REVIEW_ITEM}`));
        await waitFor(() => expect(screen.getByTestId("record-duration_minutes")).toBeTruthy());
        fireEvent.changeText(screen.getByTestId("record-duration_minutes"), "30");
        await waitFor(() => expect(screen.getByTestId("record-save").props.accessibilityState.disabled).toBe(false)); await saveRecord();
        await waitFor(() => expect(screen.getByTestId(`booking-open-${bookingId}`)).toBeTruthy());
        const stored = (await read(f, s => s.listBookingsForTrip(TRIP))).data!.find(b => b.id === bookingId)!;
        expect(stored.data).toMatchObject({ duration_minutes: 30, end_utc: "2026-12-02T01:30:17Z", status: "ACTIVE" });
        const items = (await read(f, s => s.listScheduleItemsForTrip(TRIP))).data!;
        expect(items.filter(i => i.data.booking_id === bookingId)).toHaveLength(1);
        expect(items.find(i => i.data.booking_id === bookingId)!.data).toMatchObject({ fixity: "HARD_BOOKING", duration_minutes: 30, end_utc: "2026-12-02T01:30:17Z" });
        fireEvent.press(screen.getByTestId("trip-nav-more")); await waitFor(() => expect(screen.getByTestId("more-tool-records/lodgings")).toBeTruthy());
        fireEvent.press(screen.getByTestId("more-tool-records/lodgings")); await waitFor(() => expect(screen.getByTestId("lodging-list-screen")).toBeTruthy());
        await waitFor(() => expect(screen.getByText(/Linked bookings are not counted twice/, { exact: false })).toBeTruthy());
        fireEvent.press(screen.getByTestId("trip-nav-money")); await waitFor(() => expect(screen.getByTestId("trip-money-screen")).toBeTruthy());
        expect((await read(f, s => s.listAllPendingOperations())).map(o => o.commandType)).toEqual(["booking.upsert"]);
    });

    const conflictId = "op-b54-head";
    const conflictFixture: ReviewFixture = { items: [flexible], seedExtra: async store => {
        await queueRippleShiftApplyOffline({ store, operationId: conflictId, tripId: TRIP, request: { anchor_item_id: "review-instant", delta_minutes: 10, scope_leg_id: "tokyo-a", scope_day_index: 2 }, clientCreatedAtIso: "2026-12-02T00:00:00Z" });
        await store.recordConflict({ operationId: conflictId, conflictKind: "REPREVIEW_REQUIRED", entityType: "trip_plan", serverSnapshot: null, serverVersion: 1, detail: "Renew current basis", recordedAtIso: "2026-12-02T00:00:01Z" });
        await queueScheduleItemUpdateOffline({ store, operationId: "op-b54-following", tripId: TRIP, itemId: REVIEW_ITEM, patch: { notes: "Dependent intent retained" }, clientCreatedAtIso: "2026-12-02T00:00:02Z" });
    } };
    it("J05: More checklist and preferences remain usable during a plan conflict, preserving DATE_ONLY and typed errors", async () => {
        const { f } = await start(`${base}/more`, conflictFixture);
        await waitFor(() => expect(screen.getByTestId("more-tool-checklist")).toBeTruthy()); fireEvent.press(screen.getByTestId("more-tool-checklist"));
        await waitFor(() => expect(screen.getByTestId("checklist-add")).toBeTruthy()); fireEvent.press(screen.getByTestId("checklist-add"));
        await waitFor(() => expect(screen.getByTestId("record-title")).toBeTruthy());
        fireEvent.changeText(screen.getByTestId("record-title"), "Independent date-only task"); fireEvent.changeText(screen.getByTestId("record-due_date"), "2026-12-03");
        await waitFor(() => expect(screen.getByTestId("record-save").props.accessibilityState.disabled).toBe(false)); await saveRecord();
        await waitFor(() => expect(screen.getByTestId("checklist-list-screen")).toBeTruthy());
        const task = (await read(f, s => s.listChecklistItemsForTrip(TRIP))).data![0]!;
        expect(task.data).toMatchObject({ due_date: "2026-12-03", status: "NOT_STARTED" });
        expect(task.data.due_at_utc).toBeUndefined();
        expect((await read(f, s => s.getNextUploadableOperation()))?.commandType).toBe("checklist.item.create");
        fireEvent.press(screen.getByTestId("trip-nav-more")); await waitFor(() => expect(screen.getByTestId("more-tool-settings")).toBeTruthy()); fireEvent.press(screen.getByTestId("more-tool-settings"));
        await waitFor(() => expect(screen.getByTestId("settings-density")).toBeTruthy()); fireEvent.changeText(screen.getByTestId("settings-density"), "13");
        expect(screen.getByTestId("settings-density-error")).toBeTruthy(); fireEvent.changeText(screen.getByTestId("settings-density"), "3");
        await waitFor(() => expect(screen.getByTestId("settings-save").props.accessibilityState.disabled).toBe(false)); await saveRecord("settings-save");
        await waitFor(() => expect(screen.getByTestId("settings-save").props.accessibilityState.busy).toBe(false));
        expect({ commands: (await read(f, s => s.listAllPendingOperations())).map(o => o.commandType), alerts: screen.queryAllByRole("alert").map(n => n.props.accessibilityLabel ?? n.props.children) }).toEqual({ commands: ["schedule.ripple_shift.apply", "schedule.item.update", "checklist.item.create", "trip.settings.update"], alerts: [] });
        expect(JSON.parse((await read(f, s => s.listAllPendingOperations())).at(-1)!.payloadJson)).toMatchObject({ continuous_density_hours: 3 });
        await waitFor(() => expect(screen.getByTestId("settings-saved")).toBeTruthy());
        expect(screen.getByTestId("settings-save").props.accessibilityState.disabled).toBe(true);
        fireEvent.press(screen.getByTestId("settings-save")); fireEvent.press(screen.getByTestId("settings-save"));
        expect((await read(f, s => s.listAllPendingOperations())).map(o => o.commandType)).toEqual(["schedule.ripple_shift.apply", "schedule.item.update", "checklist.item.create", "trip.settings.update"]);
        // The actual aggregate remains conflicted; queued preferences do not bypass its barrier.
        expect((await read(f, s => s.listVisibleTrips())).find(t => t.id === TRIP)?.alertSettings).toMatchObject({ continuous_density_hours: 6 });
        fireEvent.press(screen.getByTestId("settings-reset"));
        await waitFor(() => expect(screen.getByTestId("settings-save").props.accessibilityState.disabled).toBe(false)); await saveRecord("settings-save");
        await waitFor(() => expect(screen.getByTestId("settings-saved")).toBeTruthy());
        const queued = await read(f, s => s.listAllPendingOperations()); expect(queued).toHaveLength(5); expect(JSON.parse(queued.at(-1)!.payloadJson)).toMatchObject({ reset_to_defaults: true });
        expect((await read(f, s => s.listBookingsForTrip(TRIP))).data).toEqual([]);
    });

    it("J06: explicit Complete through More leaves terminal history readable and independent tasks usable", async () => {
        const { f } = await start(`${base}/more`, { items: [reviewItem({ execution_status: "DONE" })] });
        await waitFor(() => expect(screen.getByTestId("more-tool-lifecycle")).toBeTruthy()); fireEvent.press(screen.getByTestId("more-tool-lifecycle"));
        await waitFor(() => expect(screen.getByTestId("lifecycle-trip.complete")).toBeTruthy());
        expect(await read(f, s => s.listAllPendingOperations())).toEqual([]);
        fireEvent.press(screen.getByTestId("lifecycle-trip.complete")); fireEvent.press(screen.getByTestId("lifecycle-confirm"));
        await waitFor(() => expect(screen.getByTestId("lifecycle-save").props.accessibilityState.disabled).toBe(false)); fireEvent.press(screen.getByTestId("lifecycle-save"));
        await waitFor(() => expect(screen.getByTestId("trip-overview-screen")).toBeTruthy());
        fireEvent.press(screen.getByTestId("trip-nav-plan")); await waitFor(() => expect(screen.getByTestId("day-heading")).toBeTruthy());
        fireEvent.press(screen.getByTestId("day-heading")); fireEvent.press(screen.getByTestId("choose-day-tokyo-a-2"));
        expect(screen.getByTestId("day-history")).toBeTruthy(); expect(screen.queryByTestId("day-add-place")).toBeNull();
        fireEvent.press(screen.getByTestId(`day-execution-${REVIEW_ITEM}`)); await waitFor(() => expect(screen.getByTestId("execution-retained-records")).toBeTruthy());
        await waitFor(() => expect(screen.getByTestId("execution-pin").props.accessibilityState.disabled).toBe(true));
        fireEvent.press(screen.getByTestId("trip-nav-more")); await waitFor(() => expect(screen.getByTestId("more-tool-checklist")).toBeTruthy()); fireEvent.press(screen.getByTestId("more-tool-checklist"));
        await waitFor(() => expect(screen.getByTestId("checklist-add")).toBeTruthy()); expect(screen.getByTestId("checklist-add").props.accessibilityState.disabled).toBe(false);
        expect((await read(f, s => s.listAllPendingOperations())).map(o => o.commandType)).toEqual(["trip.complete"]);
        expect((await read(f, s => s.listVisibleTrips())).find(t => t.id === TRIP)?.status).toBe("COMPLETED");
    });

    it("J07: Sync list to identified recovery Keep and discard preserves following and independent intent", async () => {
        const { f } = await start(`${base}/more/sync`, conflictFixture);
        await act(async () => { await runtime.queueChecklistItemCreateLocalFirst({ tripId: TRIP, checklistItemId: "88888888-8888-4888-8888-888888888854", title: "Independent task", phase: "OTHER" }); });
        await waitFor(() => expect(screen.getByTestId(`sync-op-review-${conflictId}`)).toBeTruthy());
        const before = await read(f, s => s.listAllPendingOperations()); expect(before).toHaveLength(3);
        fireEvent.press(screen.getByTestId(`sync-op-review-${conflictId}`)); await waitFor(() => expect(screen.getByTestId("delay-minutes").props.value).toBe("10"));
        fireEvent.press(screen.getByTestId("recovery-keep")); await waitFor(() => expect(screen.getByTestId("sync-details-screen")).toBeTruthy());
        expect(await read(f, s => s.listAllPendingOperations())).toEqual(before);
        fireEvent.press(screen.getByTestId(`sync-op-review-${conflictId}`)); await waitFor(() => expect(screen.getByTestId("recovery-discard").props.accessibilityState.disabled).toBe(false));
        const discard = jest.spyOn(runtime, "resolveRepreviewDiscardLocalFirst");
        fireEvent.press(screen.getByTestId("recovery-discard")); fireEvent.press(screen.getByTestId("recovery-discard-confirm"));
        try { expect(discard).toHaveBeenCalledWith(conflictId); await act(async () => { await discard.mock.results[0]!.value; }); }
        finally { discard.mockRestore(); }
        await waitFor(() => expect(screen.getByTestId("sync-details-screen")).toBeTruthy());
        expect((await read(f, s => s.listAllPendingOperations())).map(o => o.commandType)).toEqual(["schedule.item.update", "checklist.item.create"]);
        expect(await read(f, s => s.getExecutionPreimage(conflictId))).toBeNull();
    });

    it("J08: source refresh and cross-family navigation retain the same settings draft without enabling invalid Save", async () => {
        const { f } = await start(`${base}/settings`, { items: [flexible] });
        await waitFor(() => expect(screen.getByTestId("settings-density")).toBeTruthy());
        const field = screen.getByTestId("settings-density"); fireEvent.changeText(field, "13");
        await act(async () => { await runtime.queueScheduleItemUpdateLocalFirst({ tripId: TRIP, itemId: REVIEW_ITEM, patch: { notes: "New authorized saved source" } }); });
        expect(screen.getByTestId("settings-density")).toBe(field); expect(field.props.value).toBe("13");
        expect(screen.getByTestId("settings-save").props.accessibilityState.disabled).toBe(true);
        fireEvent.press(screen.getByTestId("trip-nav-plan")); await waitFor(() => expect(screen.getByTestId("day-heading")).toBeTruthy());
        fireEvent.press(screen.getByTestId("trip-nav-more")); await waitFor(() => expect(screen.getByTestId("more-tool-settings")).toBeTruthy()); fireEvent.press(screen.getByTestId("more-tool-settings"));
        await waitFor(() => expect(screen.getByTestId("settings-density").props.value).toBe("13"));
        expect(screen.getByTestId("settings-save").props.accessibilityState.disabled).toBe(true);
        expect((await read(f, s => s.listAllPendingOperations())).map(o => o.commandType)).toEqual(["schedule.item.update"]);
    });

    function emptyPull(f: R1TestRuntimeFixture) {
        f.apiClient.pullSyncChanges.mockImplementation(async query => ({ protocol_version: 3, changes: [], next_cursor: query?.cursor ?? "v3:52:1", entitlement_events: [], next_control_cursor: "0:0", has_more: false, server_time: "2026-12-02T00:00:00Z" }));
    }
    async function proposeDensity(value: string) {
        fireEvent.changeText(screen.getByTestId("settings-density"), value);
        await waitFor(() => expect(screen.getByTestId("settings-save").props.accessibilityState.disabled).toBe(false));
        await saveRecord("settings-save");
        await waitFor(() => expect(screen.getByTestId("settings-saved")).toBeTruthy());
    }
    it("B54-F1: actual 409, identified Sync discard and Back permit one renewed settings intent", async () => {
        const { f } = await start(`${base}/settings`);
        await waitFor(() => expect(screen.getByTestId("settings-density").props.value).toBe("6"));
        await proposeDensity("3");
        const first = (await read(f, s => s.listAllPendingOperations()))[0]!;
        expect(first.commandType).toBe("trip.settings.update");
        emptyPull(f);
        const serverTrip = { ...snapshot("ACTIVE").items[0], version: 2 };
        f.apiClient.executeSyncCommand.mockRejectedValueOnce(new ApiProblemError({ type: "https://travelpartner.app/problems/sync-conflict", title: "Version conflict", status: 409, detail: "Current preferences changed", instance: "urn:travel-partner:b54-f1", code: "VERSION_CONFLICT", request_id: "b54-f1", server_version: 2, server_snapshot: serverTrip }));
        await act(async () => { f.connectivityMonitor.setOffline(false); });
        await waitFor(() => { expect(runtime.conflicts.some(c => c.operationId === first.operationId)).toBe(true); expect(runtime.isSyncing).toBe(false); });
        fireEvent.press(screen.getByTestId("sync-status-line"));
        await waitFor(() => expect(screen.getByTestId(`sync-op-review-${first.operationId}`)).toBeTruthy());
        fireEvent.press(screen.getByTestId(`sync-op-review-${first.operationId}`));
        await waitFor(() => expect(screen.getByTestId("recovery-discard").props.accessibilityState.disabled).toBe(false));
        const discard = jest.spyOn(runtime, "resolveRepreviewDiscardLocalFirst");
        fireEvent.press(screen.getByTestId("recovery-discard")); fireEvent.press(screen.getByTestId("recovery-discard-confirm"));
        try { expect(discard).toHaveBeenCalledWith(first.operationId); await act(async () => { await discard.mock.results[0]!.value; }); }
        finally { discard.mockRestore(); }
        await waitFor(() => expect(screen.getByTestId("sync-details-back-button")).toBeTruthy());
        fireEvent.press(screen.getByTestId("sync-details-back-button"));
        await waitFor(() => expect(screen.getByTestId("settings-density").props.value).toBe("3"));
        expect(await read(f, s => s.listAllPendingOperations())).toEqual([]);
        expect(await read(f, s => s.getExecutionPreimage(first.operationId))).toBeNull();
        expect(runtime.trips.find(t => t.id === TRIP)?.alertSettings?.continuous_density_hours).toBe(6);
        fireEvent.changeText(screen.getByTestId("settings-density"), "4"); fireEvent.changeText(screen.getByTestId("settings-density"), "3");
        await waitFor(() => expect(screen.getByTestId("settings-save").props.accessibilityState.disabled).toBe(false));
        expect(screen.queryByTestId("settings-saved")).toBeNull();
        await act(async () => { f.connectivityMonitor.setOffline(true); });
        await saveRecord("settings-save");
        await waitFor(() => expect(screen.getByTestId("settings-saved")).toBeTruthy());
        const renewed = await read(f, s => s.listAllPendingOperations()); expect(renewed).toHaveLength(1);
        expect(renewed[0]!.operationId).not.toBe(first.operationId); expect(renewed[0]!.status).toBe("PENDING");
        expect(JSON.parse(renewed[0]!.payloadJson)).toMatchObject({ continuous_density_hours: 3 });
        expect(await read(f, s => s.getExecutionPreimage(renewed[0]!.operationId))).not.toBeNull();
        expect((await read(f, s => s.listVisibleTrips())).find(t => t.id === TRIP)?.alertSettings).toMatchObject({ continuous_density_hours: 3 });
    });
    it("B54-F1: genuine ACK then later authoritative settings change permits the same desired value again", async () => {
        const { f } = await start(`${base}/settings`);
        await waitFor(() => expect(screen.getByTestId("settings-density")).toBeTruthy()); await proposeDensity("3");
        const first = (await read(f, s => s.listAllPendingOperations()))[0]!;
        const confirmedTrip = { ...snapshot("ACTIVE").items[0]!, version: 2, alert_settings: { ...DEFAULT_TRIP_ALERT_SETTINGS, continuous_density_hours: 3 } };
        emptyPull(f);
        f.apiClient.executeSyncCommand.mockImplementation(async body => ({ operation_id: body.operation_id, entity_type: "trip", entity_id: TRIP, scope_id: scope, version: 2, change_seq: 1, applied_at: "2026-12-02T00:00:10Z", replayed: false, server_trip: confirmedTrip, affected_entities: [{ entity_type: "trip", entity_id: TRIP, scope_id: scope, committed_version: 2, change_seq: 1, deleted_at: null, snapshot: confirmedTrip }] }));
        await act(async () => { f.connectivityMonitor.setOffline(false); });
        await waitFor(() => { expect(runtime.isSyncing).toBe(false); expect(runtime.lastSyncResult).toMatchObject({ status: "OK", pushedCount: 1 }); });
        expect(await read(f, s => s.listAllPendingOperations())).toEqual([]); expect(await read(f, s => s.getExecutionPreimage(first.operationId))).toBeNull();
        expect(runtime.trips.find(t => t.id === TRIP)?.alertSettings?.continuous_density_hours).toBe(3);
        expect(screen.getByTestId("settings-save").props.accessibilityState.disabled).toBe(true);
        const remoteTrip = { ...confirmedTrip, version: 3, alert_settings: { ...DEFAULT_TRIP_ALERT_SETTINGS, continuous_density_hours: 6 } };
        f.apiClient.pullSyncChanges.mockResolvedValueOnce({ protocol_version: 3, changes: [makeUpsertSyncChange(remoteTrip, 2, "remote-preference-change")], next_cursor: "v3:102:2", entitlement_events: [], next_control_cursor: "0:0", has_more: false, server_time: "2026-12-02T00:00:20Z" });
        await act(async () => { await runtime.syncNow({ force: true, trigger: "manual" }); });
        await waitFor(() => expect(runtime.trips.find(t => t.id === TRIP)?.alertSettings?.continuous_density_hours).toBe(6));
        expect(screen.getByTestId("settings-density").props.value).toBe("3");
        await waitFor(() => expect(screen.getByTestId("settings-save").props.accessibilityState.disabled).toBe(false));
        expect(screen.queryByTestId("settings-saved")).toBeNull();
        await act(async () => { f.connectivityMonitor.setOffline(true); }); await saveRecord("settings-save");
        expect((await read(f, s => s.listAllPendingOperations())).map(o => JSON.parse(o.payloadJson).continuous_density_hours)).toEqual([3]);
    });
    it("B54-F1: navigation, unrelated refresh and same-account reauth preserve real pending-barrier duplicate prevention", async () => {
        const { f } = await start(`${base}/settings`, conflictFixture);
        await waitFor(() => expect(screen.getByTestId("settings-density")).toBeTruthy()); await proposeDensity("3");
        const before = await read(f, s => s.listAllPendingOperations()); expect(before).toHaveLength(3);
        await act(async () => { await runtime.queueChecklistItemCreateLocalFirst({ tripId: TRIP, title: "Independent refresh", skipAutoSync: true }); });
        await waitFor(() => expect(screen.getByTestId("settings-save").props.accessibilityState.disabled).toBe(true));
        fireEvent.press(screen.getByTestId("trip-nav-more")); await waitFor(() => expect(screen.getByTestId("more-tool-settings")).toBeTruthy()); fireEvent.press(screen.getByTestId("more-tool-settings"));
        await waitFor(() => expect(screen.getByTestId("settings-density")).toBeTruthy()); fireEvent.changeText(screen.getByTestId("settings-density"), "3");
        await act(async () => { await runtime.loadTripPendingChanges(TRIP); });
        expect(screen.getByTestId("settings-save").props.accessibilityState.disabled).toBe(true);
        fireEvent.changeText(screen.getByTestId("settings-density"), "4");
        await persistAuthLockMarkerAtomically({ fileSystem: f.fileSystem, nonceHex: "b54f1234567890ab", marker: { state: "LOCKED_REAUTH_REQUIRED", account_id: ACCOUNT, session_epoch: 1, locked_at_utc: "2026-12-02T00:00:00Z" } });
        await act(async () => { await runtime.retryLockedSessionStatus(); }); await waitFor(() => expect(screen.getByTestId("locked-reauth-screen")).toBeTruthy());
        expect(screen.queryByTestId("settings-density")).toBeNull(); expect(screen.queryByTestId("trip-navigation-bar")).toBeNull();
        f.authClient.signInWithPassword.mockResolvedValue(makeFreshAuthTokens()); f.apiClient.bootstrapAccount.mockResolvedValue(makeDefaultBootstrapResponse({ account_id: ACCOUNT })); emptyPull(f);
        await act(async () => { f.connectivityMonitor.setOffline(false); await runtime.signInWithPassword({ email: "same@example.com", password: "password123" }); });
        await waitFor(() => { expect(screen.getByTestId("settings-density").props.value).toBe("4"); expect(runtime.isSyncing).toBe(false); });
        await waitFor(() => expect(screen.getByTestId("settings-save").props.accessibilityState.disabled).toBe(false));
        fireEvent.changeText(screen.getByTestId("settings-density"), "3");
        await waitFor(() => expect(screen.getByTestId("settings-save").props.accessibilityState.disabled).toBe(true));
        fireEvent.press(screen.getByTestId("settings-save")); fireEvent.press(screen.getByTestId("settings-save"));
        const after = await read(f, s => s.listAllPendingOperations()); expect(after.filter(o => o.commandType === "trip.settings.update")).toHaveLength(1);
        expect(after.filter(o => o.commandType !== "checklist.item.create").map(o => o.operationId)).toEqual(before.map(o => o.operationId));
    });
    it("B54-F1: failed or late pending reads cannot re-enable duplicates or revive a discarded receipt", async () => {
        const { f } = await start(`${base}/settings`);
        await waitFor(() => expect(screen.getByTestId("settings-density")).toBeTruthy()); await proposeDensity("3");
        const old = (await read(f, s => s.listAllPendingOperations()))[0]!;
        // Fault the store read seam so a new provider value cannot replace a runtime-only spy.
        const failure = jest.spyOn(SyncStore.prototype, "listTripPendingChanges").mockRejectedValue(new Error("Controlled read unavailable"));
        try {
        await act(async () => { await runtime.queueChecklistItemCreateLocalFirst({ tripId: TRIP, title: "Independent read refresh", skipAutoSync: true }); });
        await waitFor(() => expect(screen.getByTestId("settings-retry-pending")).toBeTruthy());
        fireEvent.changeText(screen.getByTestId("settings-density"), "4");
        expect(screen.getByTestId("settings-save").props.accessibilityState.disabled).toBe(true); expect(screen.getByTestId("settings-density").props.value).toBe("4");
        failure.mockRestore(); fireEvent.press(screen.getByTestId("settings-retry-pending"));
        await waitFor(() => expect(screen.getByTestId("settings-save").props.accessibilityState.disabled).toBe(false));
        fireEvent.changeText(screen.getByTestId("settings-density"), "3");
        const releases: ((value: Awaited<ReturnType<SyncStore["listTripPendingChanges"]>>) => void)[] = [];
        const late = jest.spyOn(SyncStore.prototype, "listTripPendingChanges").mockImplementation(() => new Promise(resolve => { releases.push(resolve); }));
        await act(async () => { await runtime.queueChecklistItemCreateLocalFirst({ tripId: TRIP, title: "Another independent refresh", skipAutoSync: true }); });
        await waitFor(() => expect(releases.length).toBeGreaterThan(0));
        late.mockRestore();
        await read(f, s => s.recordConflict({ operationId: old.operationId, conflictKind: "VERSION_CONFLICT", entityType: "trip", serverSnapshot: null, serverVersion: 1, detail: "Review the identified preference intent", recordedAtIso: "2026-12-02T00:00:01Z" }));
        // Discard is the real resolver; the held earlier read will report the removed intent.
        await act(async () => { await runtime.resolveRepreviewDiscardLocalFirst(old.operationId); });
        await waitFor(() => expect(screen.getByTestId("settings-save").props.accessibilityState.disabled).toBe(false));
        await act(async () => { for (const release of releases) release([old]); });
        expect(screen.queryByTestId("settings-saved")).toBeNull();
        expect(screen.getByTestId("settings-save").props.accessibilityState.disabled).toBe(false);
        expect((await read(f, s => s.listAllPendingOperations())).map(o => o.commandType)).toEqual(["checklist.item.create", "checklist.item.create"]);
        expect(await read(f, s => s.getExecutionPreimage(old.operationId))).toBeNull();
        } finally { failure.mockRestore(); }
    });

    it("S1: a real pending planning read and read failure stay distinct from empty, with a working Retry", async () => {
        const { f } = await start(`${base}/more`);
        await waitFor(() => expect(screen.getByTestId("trip-nav-plan")).toBeTruthy());
        let rejectRead!: (error: Error) => void;
        const spy = jest.spyOn(runtime, "loadTripScheduleItems").mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectRead = reject; }));
        fireEvent.press(screen.getByTestId("trip-nav-plan"));
        await waitFor(() => expect(rejectRead).toBeDefined());
        expect(screen.getByText("Loading your saved plan…")).toBeTruthy(); expect(screen.queryByTestId("day-empty")).toBeNull();
        await act(async () => { rejectRead(new Error("Controlled local read failure")); });
        await waitFor(() => expect(screen.getByText("Planning unavailable")).toBeTruthy());
        expect(screen.queryByTestId("day-empty")).toBeNull();
        spy.mockRestore(); fireEvent.press(screen.getByRole("button", { name: "Retry" }));
        await waitFor(() => expect(screen.getByTestId("day-empty")).toBeTruthy());
        expect(await read(f, s => s.listAllPendingOperations())).toEqual([]);
    });
    it("S6: protocol update requirement explains blocked save and preserves the typed preference draft", async () => {
        const { f } = await start(`${base}/settings`, { seedExtra: store => store.setProtocolState("UPGRADE_REQUIRED") });
        await waitFor(() => expect(screen.getByTestId("settings-density")).toBeTruthy());
        expect(screen.getByTestId("execution-upgrade-required")).toBeTruthy();
        fireEvent.changeText(screen.getByTestId("settings-density"), "3");
        await act(async () => { await runtime.loadTripChecklist(TRIP); });
        expect(screen.getByTestId("settings-save").props.accessibilityState.disabled).toBe(true);
        expect(screen.getByTestId("settings-density").props.value).toBe("3");
        expect(await read(f, s => s.listAllPendingOperations())).toEqual([]);
    });

    it.each([
        ["/plan", "day-history", "history"],
        ["/settings", "settings-density", "invalid"],
        ["/execution/activity?itemId=" + REVIEW_ITEM, "execution-pin", "terminal"],
        ["/records/booking?recordId=" + bookingId, "record-missing", "missing"],
        ["/more", "more-execution-tools", "normal"],
        ["/explore/compare", "compare-finalize-button-" + ids[0], "normal"],
        ["/places", "places-query", "normal"],
        ["/plan/choose-place?" + contextParams(context), "places-query", "normal"],
        ["/plan/activity?" + contextParams(context), "activity-title", "normal"],
    ])("host hierarchy, style roles, fields and actions at 360/407 × 1/1.45/2: %s (%s)", async (path, marker, mode) => {
        const records = Array.from({ length: 12 }, (_, i) => reviewItem({ id: `66666666-6666-4666-8666-${String(800 + i).padStart(12, "0")}`, item_key: `history-${i}`, execution_status: "SKIPPED", plan_status: "UNSCHEDULED", title: `Long Unicode · 京都 · Cà phê · Retained history ${i}` }));
        const fixture: ReviewFixture = { items: mode === "history" ? records : [reviewItem()], seedExtra: async () => { writeAccountDraft(ACCOUNT, `plan-day:${TRIP}`, context); } };
        const { f, view } = await start(base + path, fixture, mode === "terminal" ? "COMPLETED" : "ACTIVE");
        await waitFor(() => expect(screen.getByTestId(marker!)).toBeTruthy());
        if (mode === "invalid") fireEvent.changeText(screen.getByTestId("settings-density"), "Long Unicode · 京都 · invalid hours");
        const input = view.UNSAFE_queryAllByType(TextInput).find(i => i.props.editable !== false);
        if (input && mode !== "invalid") fireEvent.changeText(input, "Long Unicode · 京都 · Cà phê");
        const value = input?.props.value;
        for (const width of [360, 407]) for (const fontScale of [1, 1.45, 2]) {
            act(() => { mockedDimensions = { ...mockedDimensions, width, fontScale }; for (const cb of mockedListeners) cb(); });
            const nav = screen.getByTestId("trip-navigation-bar");
            expect(screen.getAllByTestId("trip-navigation-bar")).toHaveLength(1); expect(screen.queryByTestId("global-navigation-bar")).toBeNull();
            const navStyle = StyleSheet.flatten(nav.props.style);
            expect(navStyle).toMatchObject({ backgroundColor: colors.navBg, borderRadius: radii.xl, flexWrap: fontScale > 1 ? "wrap" : "nowrap" });
            const navButtons = within(nav).getAllByRole("button"); expect(navButtons).toHaveLength(5);
            expect(navButtons.filter(b => b.props.accessibilityState.selected)).toHaveLength(1);
            expect(navButtons.map(b => b.props.accessibilityLabel)).toEqual(["Navigation Overview", "Navigation Plan", "Navigation Places", "Navigation Money", "Navigation More"]);
            const scroll = view.UNSAFE_getAllByType(ScrollView)[0]!;
            expect(scroll.props.keyboardShouldPersistTaps).toBe("handled"); expect(StyleSheet.flatten(scroll.props.contentContainerStyle).paddingBottom).toBeGreaterThanOrEqual(48);
            const header = view.UNSAFE_getAllByType(Text).find(t => t.props.accessibilityRole === "header"); expect(header).toBeDefined();
            const hierarchy = scroll.findAll((n: { props: { accessibilityRole?: string; testID?: string } }) => n.props.accessibilityRole === "header" || n.props.testID === "trip-navigation-bar");
            expect(hierarchy[0]!.props.accessibilityRole).toBe("header");
            expect(hierarchy.at(-1)!.props.testID).toBe("trip-navigation-bar");
            const styles = [...view.UNSAFE_getAllByType(View), scroll].map(v => StyleSheet.flatten(v.props.style));
            expect(styles.some(s => s?.backgroundColor === colors.background)).toBe(true);
            if (mode !== "missing") expect(styles.some(s => s?.borderRadius === radii.lg && s?.backgroundColor === colors.surface)).toBe(true);
            for (const text of view.UNSAFE_getAllByType(Text)) { expect(text.props.allowFontScaling).toBe(true); expect(text.props.numberOfLines).toBeUndefined(); expect(StyleSheet.flatten(text.props.style)?.lineHeight).toBeUndefined(); }
            for (const button of view.UNSAFE_getAllByType(Pressable)) {
                const style = StyleSheet.flatten(typeof button.props.style === "function" ? button.props.style({ pressed: false }) : button.props.style);
                expect(Number(style?.minHeight)).toBeGreaterThanOrEqual(48);
                expect(button.props.accessibilityRole).toBe("button"); expect(button.props.accessibilityLabel).toBeTruthy();
            }
            if (input) { expect(view.UNSAFE_getAllByType(TextInput)).toContain(input); expect(input.props.value).toBe(value); expect(input.props.accessibilityLabel).toBeTruthy(); }
            if (mode === "invalid") {
                const field = screen.getByTestId("settings-density"); expect(field.props.accessibilityHint).toContain("2–12");
                expect(StyleSheet.flatten(field.props.style).borderColor).toBe(colors.errorBorder);
                expect(screen.getByTestId("settings-density-error").props.accessibilityRole).toBe("alert");
            }
            if (mode === "history") expect(within(screen.getByTestId("day-history")).getAllByTestId(/^day-item-/)).toHaveLength(12);
        }
        // Await the serialized real reader while still mounted, then cancel all test-owned work.
        await act(async () => { await runtime.loadTripScheduleItems(TRIP); });
        expect(await read(f, s => s.listAllPendingOperations())).toEqual([]);
    });
});
