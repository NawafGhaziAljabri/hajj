"""Plan deviations: the ways real buses depart from their approved plan.

Chosen per bus at the start of each run, from a seeded RNG:
- no-show: the bus never leaves its parking;
- late departure: the bus leaves `late_departure_min`-`late_departure_max` sim minutes late;
- skipped trips: a multi-trip bus stops after fewer trips than its plan's pattern;
- wrong entrance: a bus of a plan that has a "partner" plan (nearly the same pickup and drop-off, another gate)
  drives the partner's approved route through the partner's gate;
- speed spread: every bus drives a little faster or slower than the route's normal speed.

Congestion is emergent: a bus driving within `congestion_radius_m` of its gate slows down as more buses drive
near the same gate. The engine applies it every tick.
"""
from __future__ import annotations

import dataclasses
import random
from dataclasses import dataclass

from .config import DeviationsCfg
from .data import Plan
from .geo import haversine_m

PARTNER_MAX_M = 1500.0  # the partner plan's pickup and drop-off must each be this close
SAME_GATE_M = 300.0
SPEED_MULT_RANGE = (0.6, 1.4)


def gate_partners(plans: list[Plan]) -> dict[str, Plan]:
    """For each plan, the closest plan with (nearly) the same pickup and drop-off that uses another gate."""
    out: dict[str, Plan] = {}
    for p in plans:
        if p.entrance is None:
            continue
        best: tuple[float, Plan] | None = None
        for q in plans:
            if q.entrance is None or haversine_m(q.entrance, p.entrance) <= SAME_GATE_M:
                continue
            dp, dd = haversine_m(q.pickup, p.pickup), haversine_m(q.destination, p.destination)
            if dp <= PARTNER_MAX_M and dd <= PARTNER_MAX_M and (best is None or dp + dd < best[0]):
                best = (dp + dd, q)
        if best:
            out[p.plan_id] = best[1]
    return out


def variant_plan(plan: Plan, trips: int | None = None, partner: Plan | None = None) -> Plan:
    changes: dict = {}
    if trips is not None:
        changes["trips"] = trips
    if partner is not None:
        changes.update(entrance=partner.entrance, path=partner.path, internal=partner.internal)
    return dataclasses.replace(plan, **changes) if changes else plan


@dataclass
class Choice:
    no_show: bool = False
    delay_min: float = 0.0
    trips: int | None = None  # None: as planned
    partner: Plan | None = None  # set: wrong entrance
    speed_mult: float = 1.0


def choose(plan: Plan, cfg: DeviationsCfg, partners: dict[str, Plan], rng: random.Random) -> Choice:
    if not cfg.enabled:
        return Choice()
    # Draw every number in a fixed order, so changing one rate does not reshuffle the others.
    r_no_show, r_late, r_skip, r_wrong = rng.random(), rng.random(), rng.random(), rng.random()
    delay = rng.uniform(cfg.late_departure_min, cfg.late_departure_max)
    keep = rng.randint(1, plan.trips - 1) if plan.trips > 1 else plan.trips
    mult = rng.gauss(1.0, cfg.speed_spread) if cfg.speed_spread else 1.0
    c = Choice(speed_mult=min(SPEED_MULT_RANGE[1], max(SPEED_MULT_RANGE[0], mult)))
    if r_no_show < cfg.no_show_rate:
        c.no_show = True
        return c
    if r_late < cfg.late_departure_rate:
        c.delay_min = delay
    if plan.trips > 1 and r_skip < cfg.skipped_trip_rate:
        c.trips = keep
    if plan.plan_id in partners and r_wrong < cfg.wrong_entrance_rate:
        c.partner = partners[plan.plan_id]
    return c


def congestion_rate(n_near: int, cfg: DeviationsCfg) -> float:
    """Share of normal speed for a bus near a gate where `n_near` buses (including itself) are driving."""
    if not cfg.enabled or cfg.congestion_radius_m <= 0:
        return 1.0
    return max(cfg.congestion_min_rate, 1.0 / (1.0 + max(0, n_near - 1) / cfg.congestion_capacity))
