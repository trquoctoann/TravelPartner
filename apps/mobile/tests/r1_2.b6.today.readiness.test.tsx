import React from "react";
import { act, cleanupAsync, render, screen, waitFor } from "@testing-library/react-native";
let mockRuntime: Record<string, unknown>;
let mockRenderedActions: string[] = [];
const mockTranslate = (key: string) => key;
jest.mock("@/bootstrap/providers", () => ({ useAppRuntime: () => mockRuntime }));
jest.mock("react-i18next", () => ({ useTranslation: () => ({ t: mockTranslate }) }));
jest.mock("@/shared/ui/ScalablePrimitives", () => {
    const actual = jest.requireActual("@/shared/ui/ScalablePrimitives");
    const React = require("react");
    return { ...actual, ActionButton: (props: { testID?: string }) => {
        if (props.testID?.startsWith("today-open-")) mockRenderedActions.push(props.testID);
        return React.createElement(actual.ActionButton, props);
    } };
});
import { TripTodayScreen } from "@/features/trips/screens/TripTodayScreen";
import { installActWarningGuard } from "./helpers/r1TestHarness";

const trip = { id: "today-trip", scopeId: "trip:today-trip", title: "Readiness trip", status: "ACTIVE", version: 1, deletedAt: null, pendingCount: 0, syncBadge: "Synced", startAtUtc: "2026-12-18T00:00:00Z", endAtUtc: "2026-12-20T00:00:00Z", startTimezone: "Asia/Bangkok", endTimezone: "Asia/Bangkok" };
const projection = { availability: "READY", data: { storedTripState: "ACTIVE", effectiveTripState: "ACTIVE", deviceTimezone: "Asia/Bangkok", activeLegKey: "leg-one", clock: { anchorState: "ANCHORED", deviceClockSkewWarning: false }, timezoneDividers: [], orderedItems: [{ id: "current-item", itemKey: "current-item", title: "Current saved activity", timeBasis: "RELATIVE_DAY", dayIndex: 1, localTime: "10:00:17", ianaTimezone: "Asia/Bangkok", executionStatus: "PLANNED", planStatus: "SCHEDULED", fixity: "PINNED", hasPendingSync: false, legKey: "leg-one" }] } };
describe("B6 Today current-read readiness", () => {
    let guard: ReturnType<typeof installActWarningGuard>;
    let load: jest.Mock;
    beforeEach(() => {
        guard = installActWarningGuard(); mockRenderedActions = []; load = jest.fn(async () => projection);
        mockRuntime = { sessionPhase: "AUTHENTICATED", accountProfile: { accountId: "today-account" }, isOffline: true, authSyncState: "OFFLINE", protocolState: "SUPPORTED", trips: [{ ...trip }], conflicts: [], lastSyncedAt: null, isSyncing: false, localDataRevision: 0, loadTripTodayLocalFirst: load };
    });
    afterEach(async () => { await cleanupAsync(); try { guard.assertNoActWarnings(); } finally { guard.restore(); } });
    const element = (focused = true) => <TripTodayScreen tripId={trip.id} isFocused={focused} onOpenActivity={() => undefined}/>;
    it("does not restart guarded encrypted reads for a value-identical trip object refresh", async () => {
        const view = render(element()); await waitFor(() => expect(screen.getByTestId("today-open-current-item")).toBeTruthy());
        expect(load).toHaveBeenCalledTimes(1);
        mockRuntime = { ...mockRuntime, trips: [{ ...trip }], isSyncing: true }; view.rerender(element());
        await act(async () => { await Promise.resolve(); });
        expect(load).toHaveBeenCalledTimes(1);
        expect(screen.getByTestId("today-open-current-item")).toBeTruthy();
    });
    it.each(["refocus", "source revision"])("never paints an old actionable result before the fresh %s read finishes", async reason => {
        const view = render(element()); await waitFor(() => expect(screen.getByTestId("today-open-current-item")).toBeTruthy());
        let finish!: (value: typeof projection) => void;
        load.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
        if (reason === "refocus") view.rerender(element(false));
        else mockRuntime = { ...mockRuntime, localDataRevision: 1 };
        mockRenderedActions = []; view.rerender(element());
        expect(mockRenderedActions).toEqual([]);
        expect(screen.queryByTestId("today-open-current-item")).toBeNull();
        expect(screen.getByTestId("today-loading-card")).toBeTruthy();
        await act(async () => { finish(projection); });
        expect(screen.getByTestId("today-open-current-item")).toBeTruthy();
        expect(load).toHaveBeenCalledTimes(2);
    });
});
