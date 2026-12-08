"""Thin binary EWKB PostGIS `geometry(Point, 4326)` SQLAlchemy type (zero GeoAlchemy2)."""

from __future__ import annotations

import math
import struct
from collections.abc import Callable
from typing import Any

from sqlalchemy import LargeBinary, cast, func
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.types import UserDefinedType

from travel_partner.modules.places.domain.entities import GeoPoint

_WKB_LITTLE_ENDIAN = 1
_WKB_BIG_ENDIAN = 0
_EWKB_POINT_WITH_SRID = 0x20000001
_WGS84_SRID = 4326
_EWKB_POINT_BYTE_LEN = 25


def encode_ewkb_point(point: GeoPoint) -> bytes:
    """Encode a WGS-84 `GeoPoint` into 25-byte little-endian binary EWKB (`Point, SRID=4326`)."""
    return struct.pack(
        "<BII2d",
        _WKB_LITTLE_ENDIAN,
        _EWKB_POINT_WITH_SRID,
        _WGS84_SRID,
        point.longitude,
        point.latitude,
    )


def decode_ewkb_point(raw: bytes | bytearray | memoryview | str) -> GeoPoint:
    """Decode binary (or hex) EWKB `Point, SRID=4326` strictly into a validated `GeoPoint`."""
    if isinstance(raw, str):
        try:
            buf = bytes.fromhex(raw.strip())
        except ValueError as exc:
            raise ValueError("Invalid hex EWKB point payload.") from exc
    elif isinstance(raw, memoryview):
        buf = raw.tobytes()
    elif isinstance(raw, (bytes, bytearray)):
        buf = bytes(raw)
    else:
        raise TypeError("Expected bytes, memoryview, or hex string for EWKB point.")

    if len(buf) != _EWKB_POINT_BYTE_LEN:
        raise ValueError(
            f"Invalid EWKB 2D Point length: expected {_EWKB_POINT_BYTE_LEN}, got {len(buf)}."
        )

    byte_order = buf[0]
    if byte_order == _WKB_LITTLE_ENDIAN:
        fmt = "<II2d"
    elif byte_order == _WKB_BIG_ENDIAN:
        fmt = ">II2d"
    else:
        raise ValueError(f"Unsupported EWKB byte order marker: {byte_order!r}.")

    geom_type, srid, lon, lat = struct.unpack(fmt, buf[1:])
    if geom_type != _EWKB_POINT_WITH_SRID:
        raise ValueError(f"Unsupported EWKB geometry type/flags: {geom_type:#x}.")
    if srid != _WGS84_SRID:
        raise ValueError(f"Unsupported EWKB SRID: expected {_WGS84_SRID}, got {srid}.")
    if not math.isfinite(lat) or not math.isfinite(lon):
        raise ValueError("EWKB point coordinates must be finite IEEE-754 floats.")
    return GeoPoint(latitude=lat, longitude=lon)


class EwkbPointType(UserDefinedType[GeoPoint]):
    """SQLAlchemy `UserDefinedType` binding PostGIS `geometry(Point, 4326)` via binary EWKB."""

    cache_ok = True

    def get_col_spec(self, **kw: Any) -> str:
        _ = kw
        return "geometry(Point, 4326)"

    def bind_expression(self, bindvalue: Any) -> Any:
        return func.ST_GeomFromEWKB(cast(bindvalue, LargeBinary))

    def column_expression(self, col: Any) -> Any:
        return func.ST_AsEWKB(col)

    def bind_processor(
        self,
        dialect: Dialect,
    ) -> Callable[[GeoPoint | None], bytes | None]:
        _ = dialect

        def _process(value: GeoPoint | None) -> bytes | None:
            if value is None:
                return None
            return encode_ewkb_point(value)

        return _process

    def result_processor(
        self,
        dialect: Dialect,
        coltype: object,
    ) -> Callable[[Any], GeoPoint | None]:
        _ = (dialect, coltype)

        def _process(value: Any) -> GeoPoint | None:
            if value is None:
                return None
            return decode_ewkb_point(value)

        return _process
