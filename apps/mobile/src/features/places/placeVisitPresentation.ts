import type { VisibleEntityOverlay } from "@/platform/sync/syncStore";

export function visitsForPlace(items: readonly VisibleEntityOverlay[], placeId: string | undefined): readonly VisibleEntityOverlay[] {
    if (!placeId) return [];
    return items.filter(({ data }) => data.place_id === placeId ||
        Array.isArray(data.child_place_ids) && data.child_place_ids.includes(placeId));
}

/** Same current-visit status semantics as B4 wishlist reconciliation, with actual day context. */
export function isScheduledPlaceVisit({ data }: VisibleEntityOverlay): boolean {
    return data.deleted_at == null && data.plan_status === "SCHEDULED" && data.execution_status !== "SKIPPED" &&
        typeof data.leg_key === "string" && data.leg_key.length > 0 && Number.isInteger(data.day_index) && Number(data.day_index) >= 1;
}
