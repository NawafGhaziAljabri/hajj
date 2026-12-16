"""Assign physical buses to plans and compute departure offsets."""
from __future__ import annotations

from dataclasses import dataclass

from .config import DepartureCfg
from .data import BusRow, Plan

SYNTHETIC_BASE = 2_000_000_000


def fnv1a(s: str) -> int:
    h = 0x811C9DC5
    for byte in s.encode("utf-8"):
        h ^= byte
        h = (h * 0x01000193) & 0xFFFFFFFF
    return h


@dataclass
class Bus:
    key: str  # "<planId>:<idx>"
    b_id: int
    plate: str
    seats: int
    category: str
    carrier: str
    plan: Plan
    idx: int
    synthetic: bool
    service_fallback: bool = False

    def as_api(self) -> dict:
        p = self.plan
        return {
            "busId": self.key,
            "bId": self.b_id,
            "plate": self.plate,
            "seats": self.seats,
            "category": self.category,
            "carrier": self.carrier,
            "company": p.company,
            "planId": p.plan_id,
            "ownerOfficeNumber": p.office,
            "planType": p.plan_type,
            "phase": p.phase,
            "transportType": p.transport_type,
            "trips": p.trips,
            "synthetic": self.synthetic,
        }


def build_fleet(plans: list[Plan], rows: list[BusRow]) -> list[Bus]:
    """Each plan gets `number_of_buses` buses: same-company rows first, then any unused row, then synthetic."""
    by_company: dict[str, list[BusRow]] = {}
    for r in rows:
        by_company.setdefault(r.company, []).append(r)
    used: set[int] = set()
    pool_iter = iter(rows)

    def take_company(company: str) -> BusRow | None:
        lst = by_company.get(company, [])
        while lst:
            r = lst.pop(0)
            if r.bus_id not in used:
                return r
        return None

    def take_any() -> BusRow | None:
        for r in pool_iter:
            if r.bus_id not in used:
                return r
        return None

    fleet: list[Bus] = []
    for plan in plans:
        for i in range(plan.number_of_buses):
            key = f"{plan.plan_id}:{i}"
            row = take_company(plan.company)
            fallback = False
            if row is None:
                row = take_any()
                fallback = row is not None
            if row is not None:
                used.add(row.bus_id)
                fleet.append(Bus(key, row.bus_id, row.plate, row.seats, row.category, row.carrier, plan, i, False, fallback))
            else:
                fleet.append(Bus(key, SYNTHETIC_BASE + fnv1a(key) % 1_000_000_000, f"SIM-{len(fleet)}", 0, "unknown", "", plan, i, True))
    return fleet


def departure_offset_s(idx: int, n: int, window_min: float, dep: DepartureCfg) -> float:
    if n <= 1:
        return 0.0
    if dep.mode == "headway":
        return idx * dep.headway_sec
    if dep.mode == "spread":
        return idx / (n - 1) * dep.spread_min * 60
    window_s = window_min * 60
    spread = (n - 1) * 15.0
    if window_s > 0:  # a placeholder (zero) window must not send every bus off at the same moment
        spread = min(0.5 * window_s, spread)
    return idx / (n - 1) * spread
