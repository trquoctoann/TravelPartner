import React from "react";
import { DeviceEventEmitter } from "react-native";
import { ExpoRoot } from "expo-router/build/ExpoRoot";
import { store as routerStore } from "expo-router/build/global-state/router-store";
import { act, cleanupAsync, fireEvent, render, screen, waitFor } from "@testing-library/react-native";
import { notifyManager } from "@tanstack/react-query";
jest.mock("expo-linking", () => ({ createURL: jest.fn((p: string) => `travelpartner://${p.replace(/^\/+/, "")}`), getInitialURL: jest.fn(async () => null), addEventListener: jest.fn(() => ({ remove: jest.fn() })) }));
import type { AppRuntimeContextValue } from "@/bootstrap/providers";
import { clearAllAccountDrafts, readAccountDraft } from "@/shared/ui/accountDraftStore";
import { createR1TestFixture, installActWarningGuard, type R1TestRuntimeFixture } from "./helpers/r1TestHarness";
import { ACCOUNT, TRIP, app, seed, read, context } from "./helpers/b5ProductionJourneys";
import { ProcessHolder } from "./helpers/nativeDraftHolder";
import { contextParams } from "@/features/plan/planningContext";

beforeAll(() => notifyManager.setNotifyFunction(cb => { act(() => { cb(); }); }));
afterAll(() => notifyManager.setNotifyFunction(cb => cb()));

describe("ADR-009 production forms with independent process holder", () => {
    let f: R1TestRuntimeFixture;
    let holder: ProcessHolder;
    let runtime: AppRuntimeContextValue;
    let guard: ReturnType<typeof installActWarningGuard>;
    beforeEach(async () => {
        clearAllAccountDrafts(); routerStore.cleanup(); guard = installActWarningGuard();
        holder = new ProcessHolder((name, value) => DeviceEventEmitter.emit(name, value));
        f = createR1TestFixture({ initialOffline: true }); await seed(f, "PLANNING");
    });
    afterEach(async () => {
        await cleanupAsync(); routerStore.cleanup(); await f.cleanup();
        try { guard.assertNoActWarnings(); } finally { guard.restore(); clearAllAccountDrafts(); }
    });
    async function start(path: string) {
        const view = render(<ExpoRoot context={app(f, value => { runtime = value; }, undefined, holder)} location={`http://localhost${path}`} />);
        await waitFor(() => expect(runtime?.sessionPhase).toBe("AUTHENTICATED"), { timeout: 10000 });
        return view;
    }
    async function checkpoint() {
        await act(async () => { holder.request([]); });
        await waitFor(() => expect(holder.state.status).toBe("SEALED"));
        expect(holder.transfer).not.toBeNull();
    }
    it.each([
        { route: "checklist/edit", input: "record-title", value: "Task · 東京", key: `b53:${TRIP}:record:checklist:new` },
        { route: "records/booking", input: "record-title", value: "Booking · Cà phê", key: `b53:${TRIP}:record:booking:new` },
        { route: "records/lodging", input: "record-name", value: "Lodging · 京都", key: `b53:${TRIP}:record:lodging:new` },
        { route: "settings", input: "settings-long", value: "3", key: `b53:${TRIP}:settings:ordinary` },
        { route: "/trips/create", input: "create-trip-title-input", value: "Unsaved creation", key: "create-trip-form" },
        { route: "details", input: "trip-detail-title-input", value: "Unsaved metadata", key: `trip-detail:${TRIP}` },
        { route: "places/add", input: "manual-place-name-input", value: "Unsaved private place", key: `private-place:${TRIP}:discover` },
        { route: `plan/activity?${contextParams(context)}`, input: "activity-title", value: "Unsaved ordinary activity", key: `activity:${TRIP}:rest:${contextParams(context)}` },
    ])("recreates $route from lawful storage and unsaved intent without an automatic queue write", async ({ route, input, value, key }) => {
        await start(route.startsWith("/") ? route : `/trips/${TRIP}/${route}`);
        await waitFor(() => expect(screen.getByTestId(input)).toBeTruthy());
        fireEvent.changeText(screen.getByTestId(input), value);
        await checkpoint();
        expect(await read(f, s => s.listAllPendingOperations())).toEqual([]);
        await cleanupAsync(); routerStore.cleanup();
        expect(readAccountDraft(ACCOUNT, key)).toBeNull();
        expect(holder.transfer).not.toBeNull();
        // Start at Home: the actual DraftNavigation restores the opaque editor identity.
        await start("/");
        await waitFor(() => expect(screen.getByTestId(input).props.value).toBe(value), { timeout: 10000 });
        expect(holder.transfer).toBeNull();
        expect(holder.state.runtime).toBe("runtime-2");
        expect(await read(f, s => s.listAllPendingOperations())).toEqual([]);
    });
    it("Save after hydration creates one real SQLite intent; another reload does not repeat it", async () => {
        const key = `b53:${TRIP}:record:checklist:new`;
        await start(`/trips/${TRIP}/checklist/edit`);
        await waitFor(() => expect(screen.getByTestId("record-title")).toBeTruthy());
        fireEvent.changeText(screen.getByTestId("record-title"), "One saved task");
        await checkpoint(); await cleanupAsync(); routerStore.cleanup();
        await start("/");
        await waitFor(() => expect(screen.getByTestId("record-save").props.accessibilityState.disabled).toBe(false));
        fireEvent.press(screen.getByTestId("record-save"));
        await waitFor(() => expect(screen.getByTestId("checklist-list-screen")).toBeTruthy());
        expect((await read(f, s => s.listAllPendingOperations())).map(o => o.commandType)).toEqual(["checklist.item.create"]);
        expect(readAccountDraft(ACCOUNT, key)).toBeNull();
        await checkpoint();
        expect(JSON.parse(holder.transfer!).entries.some((e: { key: string }) => e.key === key)).toBe(false);
        await cleanupAsync(); routerStore.cleanup(); await start("/");
        await waitFor(() => expect(screen.getByTestId("checklist-list-screen")).toBeTruthy());
        expect((await read(f, s => s.listAllPendingOperations())).map(o => o.commandType)).toEqual(["checklist.item.create"]);
    });
    it("explicit Cancel erases unsaved intent from both tiers before a subsequent reload", async () => {
        const key = `b53:${TRIP}:record:checklist:new`;
        await start(`/trips/${TRIP}/checklist/edit`);
        await waitFor(() => expect(screen.getByTestId("record-title")).toBeTruthy());
        fireEvent.changeText(screen.getByTestId("record-title"), "Cancelled task");
        fireEvent.press(screen.getByTestId("record-cancel"));
        await waitFor(() => expect(screen.getByTestId("checklist-list-screen")).toBeTruthy());
        await checkpoint();
        expect(readAccountDraft(ACCOUNT, key)).toBeNull();
        expect(JSON.parse(holder.transfer!).entries.some((e: { key: string }) => e.key === key)).toBe(false);
        await cleanupAsync(); routerStore.cleanup(); await start("/");
        await waitFor(() => expect(screen.getByTestId("checklist-list-screen")).toBeTruthy());
        expect(await read(f, s => s.listAllPendingOperations())).toEqual([]);
    });
});
