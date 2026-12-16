"""Load plans.csv and buses.csv into plain dataclasses."""
from __future__ import annotations

import csv
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from shapely import wkt
from shapely.errors import ShapelyError
from shapely.geometry import LineString, MultiLineString, MultiPolygon, Point, Polygon

from .geo import Coord, vertex_mean

csv.field_size_limit(sys.maxsize)

TRIPS_BY_TRANSPORT = {"تقليدي رد": 1, "تقليدي ردين": 2, "ترددي": 3, "قطار": 3}


@dataclass
class Plan:
    plan_id: str
    company: str
    office: str
    plan_type: str
    phase: str
    transport_type: str
    trips: int
    number_of_buses: int
    window_min: float
    get_parking: Coord | None
    pickup: Coord | None
    entrance: Coord | None
    destination: Coord | None
    set_parking: Coord | None
    path: list[Coord] = field(default_factory=list)  # approved approach route (path_geom)
    internal: list[Coord] = field(default_factory=list)  # approved inside route (internal_path)


@dataclass
class BusRow:
    bus_id: int
    company: str
    carrier: str
    plate: str
    seats: int
    category: str


@dataclass
class LoadSummary:
    plans_in_file: int = 0
    plans_loaded: int = 0
    buses_in_file: int = 0
    dropped: Counter = field(default_factory=Counter)
    warnings: Counter = field(default_factory=Counter)

    def as_dict(self) -> dict:
        return {
            "plansInFile": self.plans_in_file,
            "plansLoaded": self.plans_loaded,
            "busesInFile": self.buses_in_file,
            "dropped": dict(self.dropped),
            "warnings": dict(self.warnings),
        }


def _geom(text: str):
    text = (text or "").strip()
    if not text:
        return None
    try:
        return wkt.loads(text)
    except (ShapelyError, ValueError):
        return None


def _line_coords(g) -> list[Coord]:
    if isinstance(g, LineString):
        return [(x, y) for x, y, *_ in g.coords]
    if isinstance(g, MultiLineString):
        out: list[Coord] = []
        for part in g.geoms:
            out.extend((x, y) for x, y, *_ in part.coords)
        return out
    return []


def _point(g) -> Coord | None:
    if isinstance(g, Point):
        return (g.x, g.y)
    if isinstance(g, Polygon):
        return vertex_mean([list(g.exterior.coords)])
    if isinstance(g, MultiPolygon):
        return vertex_mean([list(p.exterior.coords) for p in g.geoms])
    return None


def _minutes(hms: str) -> int:
    parts = [int(x) for x in hms.split(":")[:2]]
    return parts[0] * 60 + parts[1]


def window_minutes(row: dict) -> float:
    """(endDay - startDay) * 1440 + (endTime - startTime), as in the TS simulator."""
    try:
        days = int(row["timing_end_at_hijri"]) - int(row["timing_start_at_hijri"])
        return days * 1440 + _minutes(row["timing_end_at"]) - _minutes(row["timing_start_at"])
    except (KeyError, ValueError):
        return -1


def parse_plan(row: dict, warnings: Counter | None = None) -> tuple[Plan | None, str | None]:
    path = _line_coords(_geom(row.get("path_geom", "")))
    internal = _line_coords(_geom(row.get("internal_path", "")))
    if not path and not internal:
        return None, "no_route"
    win = window_minutes(row)
    if win <= 0:
        # Like the TS simulator: keep the plan (all buses depart at once) and flag it.
        # The sample has placeholder rows "01:01:00 day 1 -> 01:01:00 day 1".
        if warnings is not None:
            warnings["window.nonpositive"] += 1
        win = 0.0
    try:
        n_buses = int(row["number_of_buses"])
    except (KeyError, ValueError):
        return None, "invalid_bus_count"
    pickup = _point(_geom(row.get("start_point_geom", ""))) or _point(_geom(row.get("start_geom", "")))
    if pickup is None:
        pickup = (path or internal)[0]
    destination = _point(_geom(row.get("end_geom", ""))) or _point(_geom(row.get("end_point_geom", "")))
    if destination is None:
        destination = (internal or path)[-1]
    entrance = _point(_geom(row.get("entrance_point_geom", ""))) or _point(_geom(row.get("entrance_polygon", "")))
    transport = row.get("transport_type_name", "")
    return Plan(
        plan_id=row["plan_id"],
        company=row.get("owner_company_name", ""),
        office=row.get("owner_office_number", ""),
        plan_type=row.get("plan_type_name", ""),
        phase=row.get("period", ""),
        transport_type=transport,
        trips=TRIPS_BY_TRANSPORT.get(transport, 1),
        number_of_buses=n_buses,
        window_min=win,
        get_parking=_point(_geom(row.get("get_parking_geom", ""))),
        pickup=pickup,
        entrance=entrance,
        destination=destination,
        set_parking=_point(_geom(row.get("set_parking_geom", ""))),
        path=path,
        internal=internal,
    ), None


def load_plans(path: str | Path, summary: LoadSummary | None = None) -> list[Plan]:
    """Load plans; a plan_id may appear several times (versions). The latest updated_at wins, ties go to the later row."""
    summary = summary or LoadSummary()
    latest: dict[str, dict] = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            summary.plans_in_file += 1
            pid = row.get("plan_id", "")
            prev = latest.get(pid)
            if prev is not None:
                summary.warnings["plan.older_version"] += 1
                if row.get("updated_at", "") < prev.get("updated_at", ""):
                    continue
                del latest[pid]  # re-insert so file order follows the latest version
            latest[pid] = row
    plans: list[Plan] = []
    for row in latest.values():
        plan, reason = parse_plan(row, summary.warnings)
        if plan is None:
            summary.dropped[reason or "invalid"] += 1
            continue
        plans.append(plan)
    summary.plans_loaded = len(plans)
    return plans


def load_buses(path: str | Path, summary: LoadSummary | None = None) -> list[BusRow]:
    summary = summary or LoadSummary()
    rows: list[BusRow] = []
    p = Path(path)
    if not p.exists():
        return rows
    with open(p, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            summary.buses_in_file += 1
            try:
                rows.append(BusRow(
                    bus_id=int(r["bus_id"]),
                    company=r.get("service_company", ""),
                    carrier=r.get("carrier_name_en") or r.get("carrier_code", ""),
                    plate=r.get("plate", ""),
                    seats=int(r.get("seats") or 0),
                    category=r.get("category", ""),
                ))
            except (KeyError, ValueError):
                summary.dropped["invalid_bus"] += 1
    return rows
