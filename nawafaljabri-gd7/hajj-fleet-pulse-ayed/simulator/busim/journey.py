"""Turn a plan into a timed journey of drive legs and dwells.

route_mode "approved" (default): a leg that the plan's approved route (path_geom /
internal_path) covers is driven along that route; every other leg (parking legs,
legs with no fitting approved route) uses the Google road route from
data/directions-cache.json. route_mode "google": every leg uses the Google route.
Either way a cache miss falls back to the approved route when one fits, else a
straight line.
"""
from __future__ import annotations

import json
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .config import DwellCfg
from .data import Plan
from .geo import Coord, Polyline, haversine_m, hausdorff_m, route_key

STITCH_GAP_M = 30.0
INSIDE_LEG_MAX_GAP_M = 1500.0  # an approved route "fits" a leg when both ends are this close
GATE_AT_PICKUP_M = 300.0  # entrance this close to the pickup: the bus leaves through the gate (e.g. افاضة)


@dataclass
class Step:
    kind: str  # "drive" | "dwell"
    label: str
    a: Coord
    b: Coord
    fallback: list[Coord] = field(default_factory=list)
    dwell_s: float = 0.0
    approved: bool = False  # the fallback is the plan's approved path_geom


@dataclass
class Segment:
    kind: str  # "drive" | "dwell" | "stitch"
    label: str
    line: Polyline
    duration_s: float
    source: str  # "google" | "planned" | "straight" | "dwell"
    start_s: float = 0.0


@dataclass
class Journey:
    segments: list[Segment]
    total_s: float
    _starts: list[float] = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:
        self._starts = [s.start_s for s in self.segments]

    def at(self, t_s: float) -> tuple[Coord, Segment]:
        """Position at `t_s` seconds after departure (clamped to the journey)."""
        t_s = min(max(t_s, 0.0), self.total_s)
        i = max(0, bisect_right(self._starts, t_s) - 1)
        seg = self.segments[i]
        if seg.kind == "dwell" or seg.duration_s <= 0:
            return seg.line.coords[0], seg
        frac = (t_s - seg.start_s) / seg.duration_s
        return seg.line.at(frac * seg.line.length_m), seg

    @property
    def drive_length_m(self) -> float:
        return sum(s.line.length_m for s in self.segments if s.kind != "dwell")


class RouteCache:
    def __init__(self, routes: dict | None = None, meta: dict | None = None):
        self.routes = routes or {}
        self.meta = meta or {}

    @classmethod
    def load(cls, path: str | Path) -> "RouteCache":
        p = Path(path)
        if not p.exists():
            return cls()
        data = json.loads(p.read_text(encoding="utf-8"))
        return cls(data.get("routes", {}), data.get("meta", {}))

    def get(self, a: Coord, b: Coord) -> dict | None:
        r = self.routes.get(route_key(a, b))
        if r and len(r.get("coords", [])) >= 2:
            return r
        return None


def plan_steps(plan: Plan, dwell: DwellCfg) -> list[Step]:
    """The ordered drive legs and dwells for one bus of `plan`."""
    steps: list[Step] = []
    pickup, dest, gate = plan.pickup, plan.destination, plan.entrance
    assert pickup is not None and dest is not None

    def drive(label: str, a: Coord | None, b: Coord | None, fallback: list[Coord] | None = None) -> None:
        if a is None or b is None or haversine_m(a, b) < 1:
            return
        approved = bool(fallback) and bool(plan.path) and fallback in (plan.path, plan.path[::-1])
        steps.append(Step("drive", label, a, b, fallback or [a, b], approved=approved))

    def pause(label: str, at: Coord, secs: float) -> None:
        if secs > 0:
            steps.append(Step("dwell", label, at, at, dwell_s=secs))

    def fits(line: list[Coord], a: Coord, b: Coord) -> bool:
        return len(line) >= 2 and haversine_m(line[0], a) <= INSIDE_LEG_MAX_GAP_M \
            and haversine_m(line[-1], b) <= INSIDE_LEG_MAX_GAP_M

    def best(a: Coord, b: Coord, *candidates: list[Coord]) -> list[Coord]:
        return next((c for c in candidates if fits(c, a, b)), [a, b])

    gate_at_pickup = gate is not None and haversine_m(pickup, gate) <= GATE_AT_PICKUP_M
    if gate is not None:
        approach_fb = best(pickup, gate, plan.path)
        inside_fb = best(gate, dest, plan.internal, plan.path)
    else:
        approach_fb = best(pickup, dest, plan.path + plan.internal, plan.path, plan.internal)
        inside_fb = []

    drive("parking-to-pickup", plan.get_parking, pickup)
    for trip in range(1, plan.trips + 1):
        pause(f"boarding#{trip}", pickup, dwell.boarding_sec)
        if gate is not None:
            if not gate_at_pickup:
                drive(f"approach#{trip}", pickup, gate, approach_fb)
            pause(f"entrance-inbound#{trip}", gate, dwell.entrance_in_sec)
            drive(f"inside#{trip}", gate, dest, inside_fb)
        else:
            drive(f"approach#{trip}", pickup, dest, approach_fb)
        pause(f"dropoff#{trip}", dest, dwell.dropoff_sec)
        if trip < plan.trips:
            if gate is not None:
                drive(f"inside-return#{trip}", dest, gate, inside_fb[::-1])
                pause(f"entrance-outbound#{trip}", gate, dwell.entrance_out_sec)
                if not gate_at_pickup:
                    drive(f"approach-return#{trip}", gate, pickup, approach_fb[::-1])
            else:
                drive(f"approach-return#{trip}", dest, pickup, approach_fb[::-1])
    drive("dropoff-to-parking", dest, plan.set_parking)
    return steps


def drive_requests(plan: Plan, dwell: DwellCfg | None = None) -> list[tuple[str, Coord, Coord]]:
    """Unique (label, origin, destination) drive legs, for fetching road routes."""
    seen: set[str] = set()
    out = []
    for s in plan_steps(plan, dwell or DwellCfg()):
        if s.kind != "drive":
            continue
        k = route_key(s.a, s.b)
        if k not in seen:
            seen.add(k)
            out.append((s.label.split("#")[0], s.a, s.b))
    return out


@dataclass
class JourneyStats:
    sources: Counter = field(default_factory=Counter)
    approach_vs_planned_m: float | None = None


def build_journey(plan: Plan, dwell: DwellCfg, avg_speed_kmh: float, cache: RouteCache,
                  measure: bool = False, route_mode: str = "approved") -> tuple[Journey, JourneyStats]:
    mps = avg_speed_kmh / 3.6
    segments: list[Segment] = []
    stats = JourneyStats()
    t = 0.0
    cur: Coord | None = None

    def add(seg: Segment) -> None:
        nonlocal t, cur
        seg.start_s = t
        segments.append(seg)
        t += seg.duration_s
        cur = seg.line.coords[-1]

    def stitch_to(p: Coord) -> None:
        if cur is not None and haversine_m(cur, p) > STITCH_GAP_M:
            line = Polyline([cur, p])
            add(Segment("stitch", "stitch", line, line.length_m / mps, "straight"))
            stats.sources["stitch"] += 1

    for step in plan_steps(plan, dwell):
        if step.kind == "dwell":
            stitch_to(step.a)
            add(Segment("dwell", step.label, Polyline([step.a]), step.dwell_s, "dwell"))
            continue
        hit = cache.get(step.a, step.b)
        has_approved = step.fallback != [step.a, step.b]
        google_line = Polyline([tuple(c) for c in hit["coords"]]) if hit else None
        google_dur = float(hit.get("duration_s") or 0) if hit else 0.0
        if has_approved and (route_mode == "approved" or not hit):
            line = Polyline(list(step.fallback))
            # drive at the speed Google expects on this leg when we know it
            leg_mps = google_line.length_m / google_dur if google_line and google_dur > 0 else mps
            dur = line.length_m / leg_mps
            source = "planned"
        elif hit:
            line = google_line
            dur = google_dur or line.length_m / mps
            source = "google"
        else:
            line = Polyline(list(step.fallback))
            dur = line.length_m / mps
            source = "planned" if step.fallback != [step.a, step.b] else "straight"
        stitch_to(line.coords[0])
        add(Segment("drive", step.label, line, dur, source))
        stats.sources[source] += 1
        if measure and step.approved and google_line and stats.approach_vs_planned_m is None:
            stats.approach_vs_planned_m = round(hausdorff_m(_sample(google_line.coords, 120), _sample(plan.path, 120)), 1)

    if not segments:
        p = plan.pickup
        assert p is not None
        segments.append(Segment("dwell", "idle", Polyline([p]), 0.0, "dwell"))
    return Journey(segments, t), stats


def _sample(coords: list[Coord], n: int = 200) -> list[Coord]:
    if len(coords) <= n:
        return coords
    step = len(coords) / n
    return [coords[int(i * step)] for i in range(n)] + [coords[-1]]
