"""Deterministic offline Haversine routing duration estimator (`ADR-008` §3.2).

Pure Python with zero external network or SDK imports. Calibrated against MAP-01 OSRM probes
(road detour 1.25x, rail 1.15x, air/ferry 1.0x) with conservative speed bands and terminal buffers.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

from travel_partner.modules.places.domain.deduplication import haversine_distance_meters
from travel_partner.modules.places.domain.entities import (
    RouteDurationEstimate,
    RoutingTransportMode,
)


@dataclass(frozen=True, slots=True)
class _ModeRoutingProfile:
    detour_factor: float
    speed_kmh: float
    terminal_buffer_minutes: int


_MODE_PROFILES: dict[RoutingTransportMode, _ModeRoutingProfile] = {
    "CAR": _ModeRoutingProfile(detour_factor=1.25, speed_kmh=60.0, terminal_buffer_minutes=10),
    "BUS": _ModeRoutingProfile(detour_factor=1.25, speed_kmh=45.0, terminal_buffer_minutes=20),
    "TRAIN": _ModeRoutingProfile(detour_factor=1.15, speed_kmh=90.0, terminal_buffer_minutes=30),
    "PLANE": _ModeRoutingProfile(detour_factor=1.00, speed_kmh=750.0, terminal_buffer_minutes=120),
    "FERRY": _ModeRoutingProfile(detour_factor=1.00, speed_kmh=30.0, terminal_buffer_minutes=45),
    "WALK": _ModeRoutingProfile(detour_factor=1.25, speed_kmh=4.8, terminal_buffer_minutes=0),
    "BIKE": _ModeRoutingProfile(detour_factor=1.20, speed_kmh=15.0, terminal_buffer_minutes=5),
}


def estimate_haversine_route(
    *,
    origin_lat: float,
    origin_lon: float,
    destination_lat: float,
    destination_lon: float,
    mode: RoutingTransportMode,
    observed_at_utc: datetime,
    is_fallback: bool = True,
) -> RouteDurationEstimate:
    """Compute deterministic great-circle distance & duration estimate for any mode."""
    profile = _MODE_PROFILES[mode]
    straight_km = (
        haversine_distance_meters(origin_lat, origin_lon, destination_lat, destination_lon) / 1000.0
    )
    effective_km = round(straight_km * profile.detour_factor, 2)
    travel_minutes = (effective_km / profile.speed_kmh) * 60.0
    total_minutes = max(1, math.ceil(travel_minutes + profile.terminal_buffer_minutes))
    return RouteDurationEstimate(
        mode=mode,
        distance_km=effective_km,
        duration_minutes=total_minutes,
        source_type="HAVERSINE_OFFLINE",
        source_ref=f"haversine:{mode.lower()}",
        attribution_text="Offline great-circle estimate (editable)",
        observed_at_utc=observed_at_utc,
        expires_at_utc=None,
        is_fallback=is_fallback,
    )
