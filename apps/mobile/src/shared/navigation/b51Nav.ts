import type { Router } from "expo-router";

import type { GlobalNavDestination, TripNavDestination } from "@/shared/ui/NavigationBar";

export function navigateGlobalDestination(
  router: Pick<Router, "replace">,
  current: GlobalNavDestination,
  target: GlobalNavDestination
): void {
  if (target === current) {
    return;
  }
  switch (target) {
    case "trips":
      router.replace("/");
      break;
    case "saved":
      router.replace("/saved");
      break;
    case "profile":
      router.replace("/profile");
      break;
  }
}

export function navigateTripDestination(
  router: Pick<Router, "push" | "replace">,
  tripId: string,
  current: TripNavDestination | "today" | "sync",
  target: TripNavDestination
): void {
  if (target === current) {
    return;
  }
  const encoded = encodeURIComponent(tripId);
  switch (target) {
    case "overview":
      router.replace(`/trips/${encoded}`);
      break;
    case "plan":
      // Push existing R1.1 Plan continuation so Android Back returns cleanly to the caller.
      router.push(`/trips/${encoded}/plan`);
      break;
    case "places":
      // Push existing R1.1 Wishlist/Places continuation so Android Back returns cleanly.
      router.push(`/trips/${encoded}/wishlist`);
      break;
    case "money":
      if (current === "overview") {
        router.push(`/trips/${encoded}/money`);
      } else {
        router.replace(`/trips/${encoded}/money`);
      }
      break;
    case "more":
      if (current === "overview") {
        router.push(`/trips/${encoded}/more`);
      } else {
        router.replace(`/trips/${encoded}/more`);
      }
      break;
  }
}
