"""Small geodesy helpers. Coordinates are (lon, lat) in WGS84 degrees."""
from __future__ import annotations

import math
from bisect import bisect_right

Coord = tuple[float, float]
EARTH_R_M = 6_371_008.8


def haversine_m(a: Coord, b: Coord) -> float:
    lon1, lat1, lon2, lat2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_R_M * math.asin(min(1.0, math.sqrt(h)))


def bearing_deg(a: Coord, b: Coord) -> float:
    lon1, lat1, lon2, lat2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    y = math.sin(lon2 - lon1) * math.cos(lat2)
    x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(lon2 - lon1)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def destination(a: Coord, bearing: float, dist_m: float) -> Coord:
    lon1, lat1 = math.radians(a[0]), math.radians(a[1])
    br = math.radians(bearing)
    d = dist_m / EARTH_R_M
    lat2 = math.asin(math.sin(lat1) * math.cos(d) + math.cos(lat1) * math.sin(d) * math.cos(br))
    lon2 = lon1 + math.atan2(math.sin(br) * math.sin(d) * math.cos(lat1), math.cos(d) - math.sin(lat1) * math.sin(lat2))
    return (math.degrees(lon2), math.degrees(lat2))


class Polyline:
    """A line with cumulative distances for fast interpolation by distance."""

    __slots__ = ("coords", "cum")

    def __init__(self, coords: list[Coord]):
        if not coords:
            raise ValueError("empty polyline")
        self.coords = coords
        cum = [0.0]
        for p, q in zip(coords, coords[1:]):
            cum.append(cum[-1] + haversine_m(p, q))
        self.cum = cum

    @property
    def length_m(self) -> float:
        return self.cum[-1]

    def at(self, dist_m: float) -> Coord:
        if dist_m <= 0 or len(self.coords) == 1:
            return self.coords[0]
        if dist_m >= self.cum[-1]:
            return self.coords[-1]
        i = bisect_right(self.cum, dist_m) - 1
        seg = self.cum[i + 1] - self.cum[i]
        t = 0.0 if seg == 0 else (dist_m - self.cum[i]) / seg
        (x1, y1), (x2, y2) = self.coords[i], self.coords[i + 1]
        return (x1 + (x2 - x1) * t, y1 + (y2 - y1) * t)


def vertex_mean(rings: list[list[Coord]]) -> Coord:
    """Mean of polygon vertices (closing vertex excluded), like turf's centroid."""
    pts: list[Coord] = []
    for ring in rings:
        pts.extend(ring[:-1] if len(ring) > 1 and ring[0] == ring[-1] else ring)
    return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))


def hausdorff_m(a: list[Coord], b: list[Coord], step: int = 1) -> float:
    """Discrete Hausdorff distance in meters (vertex-to-vertex, sampled every `step`)."""
    sa, sb = a[::step] or a, b[::step] or b

    def directed(x: list[Coord], y: list[Coord]) -> float:
        return max(min(haversine_m(p, q) for q in y) for p in x)

    return max(directed(sa, sb), directed(sb, sa))


def encode_key(c: Coord) -> str:
    return f"{c[0]:.5f},{c[1]:.5f}"


def route_key(a: Coord, b: Coord) -> str:
    return f"{encode_key(a)}:{encode_key(b)}"


def decode_polyline(s: str) -> list[Coord]:
    """Decode a Google encoded polyline (precision 5) into (lon, lat) pairs."""
    coords: list[Coord] = []
    index = lat = lng = 0
    while index < len(s):
        for which in (0, 1):
            shift = result = 0
            while True:
                b = ord(s[index]) - 63
                index += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            delta = ~(result >> 1) if result & 1 else result >> 1
            if which == 0:
                lat += delta
            else:
                lng += delta
        coords.append((lng / 1e5, lat / 1e5))
    return coords
