"""Simulation engine: sim clock, bus positions, one run.

Wall clock -> sim clock is exact for the whole run:
    sim_ms = windowStart + (wall_ms - windowStart) * speedFactor
A record's position is sampled at its device time `dt`, so students can map
`dt` to simulated time with the same formula.

The feed runs once: when the window is over and every bus is back at its parking, the run finishes and the
simulator sends no more positions until an admin starts a new run (POST /simulator/start).

Every plan's window starts at windowStart. Each bus advances along its journey every tick at a rate set by
its speed multiplier and by congestion near its gate (see deviations.py), so its position depends on how the
run went so far, not only on the clock.
"""
from __future__ import annotations

import random
import time
from collections import Counter
from dataclasses import dataclass, field

from .config import Config, FilterCfg
from .data import LoadSummary, Plan, load_buses, load_plans
from .deviations import choose, congestion_rate, gate_partners, variant_plan
from .faults import FaultInjector
from .fleet import Bus, build_fleet, departure_offset_s, fnv1a
from .geo import Coord, bearing_deg, haversine_m
from .journey import Journey, JourneyStats, RouteCache, build_journey
from .reporter import Reporter

TICK_MS = 250
NORTH_M_PER_DEG = 111_320.0
FOLLOW_GAP_S = 2.0  # a bus cannot get closer than this (journey time) to the bus ahead on the same route


def now_ms() -> float:
    return time.time() * 1000


class NoMatch(ValueError):
    pass


@dataclass
class BusRun:
    bus: Bus
    journey: Journey
    depart_ms: float  # sim time
    end_ms: float  # sim time; an estimate until the bus is done
    off_route: tuple[float, float] | None = None  # sim [from, to) window shifted north
    gate: Coord | None = None  # the gate this bus drives through (its plan's, or the wrong one)
    speed_mult: float = 1.0
    progress_s: float = 0.0  # journey time covered so far
    last_sim: float | None = None
    done: bool = False
    pos: Coord | None = None  # position after the last tick
    prev: Coord | None = None  # position one tick earlier
    step_ms: float = 0.0  # sim time between prev and pos
    near_gate: bool = False

    def started(self, sim_ms: float) -> bool:
        return sim_ms >= self.depart_ms

    def active(self, sim_ms: float) -> bool:
        return self.started(sim_ms) and not self.done and self.pos is not None


@dataclass
class RunState:
    running: bool = False
    run_no: int = 0
    window_start: float = 0.0  # wall == sim at run start (epoch ms)
    window_end: float = 0.0  # sim
    run_end: float = 0.0  # sim
    speed_factor: float = 1.0
    filter: dict = field(default_factory=dict)
    buses: list[BusRun] = field(default_factory=list)
    finished: bool = False

    def sim_at(self, wall_ms: float) -> float:
        return self.window_start + (wall_ms - self.window_start) * self.speed_factor


class Engine:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.summary = LoadSummary()
        self.plans: list[Plan] = []
        self.fleet: list[Bus] = []
        self.by_bid: dict[int, Bus] = {}
        self.by_key: dict[str, Bus] = {}
        self.journeys: dict[str, Journey] = {}
        self.journey_stats: dict[str, JourneyStats] = {}
        self.cache = RouteCache()
        self.run = RunState()
        self.reporter = Reporter(cfg.reporting)
        self.faults = FaultInjector(cfg.faults, cfg.reporting.mean_sec)
        self.reports_sent = 0
        self.manually_stopped = False
        self.last_start_error: str | None = None
        self._last_wall = 0.0

    # -- data ----------------------------------------------------------------
    def load_data(self) -> None:
        d = self.cfg.data
        self.summary = LoadSummary()
        self.plans = load_plans(d.plans_csv, self.summary)
        rows = load_buses(d.buses_csv, self.summary)
        self.fleet = build_fleet(self.plans, rows)
        self.by_bid = {b.b_id: b for b in self.fleet}
        self.by_key = {b.key: b for b in self.fleet}
        self.cache = RouteCache.load(d.routes_cache)
        self.build_journeys(measure=True)

    def build_journeys(self, measure: bool = False) -> None:
        self.journeys = {}
        self.variants: dict[tuple, Journey] = {}
        self.partners = gate_partners(self.plans)
        for p in self.plans:
            j, st = build_journey(p, self.cfg.dwell, self.cfg.simulation.avg_speed_kmh, self.cache, measure,
                                  self.cfg.simulation.route_mode)
            self.journeys[p.plan_id] = j
            if measure or p.plan_id not in self.journey_stats:
                self.journey_stats[p.plan_id] = st

    def data_summary(self) -> dict:
        sources: Counter = Counter()
        for st in self.journey_stats.values():
            sources += st.sources
        dev = {pid: st.approach_vs_planned_m for pid, st in self.journey_stats.items() if st.approach_vs_planned_m is not None}
        return {
            **self.summary.as_dict(),
            "buses": len(self.fleet),
            "syntheticBuses": sum(b.synthetic for b in self.fleet),
            "routes": {
                "cacheFile": self.cfg.data.routes_cache,
                "cachedLegs": len(self.cache.routes),
                "cacheMeta": self.cache.meta,
                "legSources": dict(sources),
                "approachVsPlannedHausdorffM": {
                    "plans": len(dev),
                    "median": sorted(dev.values())[len(dev) // 2] if dev else None,
                    "max": max(dev.values()) if dev else None,
                    "byPlan": dev,
                },
            },
        }

    def _journey(self, plan: Plan, trips: int | None, partner: Plan | None) -> Journey:
        if trips is None and partner is None:
            return self.journeys[plan.plan_id]
        key = (plan.plan_id, trips, partner.plan_id if partner else None)
        if key not in self.variants:
            self.variants[key], _ = build_journey(variant_plan(plan, trips, partner), self.cfg.dwell,
                                                  self.cfg.simulation.avg_speed_kmh, self.cache,
                                                  route_mode=self.cfg.simulation.route_mode)
        return self.variants[key]

    # -- runs ----------------------------------------------------------------
    def _match(self, p: Plan, f: FilterCfg) -> bool:
        return ((not f.companies or p.company in f.companies)
                and (not f.plan_types or p.plan_type in f.plan_types)
                and (not f.transport_types or p.transport_type in f.transport_types)
                and (not f.plan_ids or p.plan_id in f.plan_ids))

    def start_run(self, wall_ms: float | None = None) -> None:
        wall_ms = now_ms() if wall_ms is None else wall_ms
        sim = self.cfg.simulation
        f = sim.filter
        plans = [p for p in self.plans if self._match(p, f) and p.number_of_buses > 0]
        if not plans:
            self.last_start_error = "no plans match the filter"
            raise NoMatch(self.last_start_error)
        self.last_start_error = None
        wanted = {p.plan_id for p in plans}
        r = RunState(running=True, run_no=self.run.run_no + 1, window_start=wall_ms,
                     speed_factor=sim.speed_factor, filter=f.model_dump())
        r.window_end = wall_ms + max(p.window_min for p in plans) * 60_000
        noise, dev = self.cfg.noise, self.cfg.deviations
        rng = random.Random(f"{dev.seed}:{r.run_no}") if dev.seed is not None else random.Random()
        deviations: list[tuple[str, int, dict]] = []
        for bus in self.fleet:
            p = bus.plan
            if p.plan_id not in wanted:
                continue
            c = choose(p, dev, self.partners, rng)
            if c.no_show:
                deviations.append(("no_show", bus.b_id, {"plan_id": p.plan_id}))
                continue
            j = self._journey(p, c.trips, c.partner)
            dep = wall_ms + departure_offset_s(bus.idx, p.number_of_buses, p.window_min, self.cfg.departure) * 1000
            dep += c.delay_min * 60_000
            br = BusRun(bus, j, dep, dep + j.total_s * 1000, gate=(c.partner or p).entrance, speed_mult=c.speed_mult)
            if c.delay_min:
                deviations.append(("late_departure", bus.b_id, {"delay_min": round(c.delay_min, 1), "depart_sim_ms": int(dep)}))
            if c.trips is not None:
                deviations.append(("skipped_trip", bus.b_id, {"planned_trips": p.trips, "driven_trips": c.trips}))
            if c.partner is not None:
                deviations.append(("wrong_entrance", bus.b_id, {
                    "approved_entrance": [round(v, 6) for v in p.entrance], "used_entrance": [round(v, 6) for v in c.partner.entrance],
                    "used_entrance_of_plan": c.partner.plan_id}))
            if noise.off_route_m > 0 and (fnv1a(bus.key) % 10_000) < noise.off_route_fraction * 10_000:
                mid, half = 0.5 * j.total_s * 1000, 0.5 * noise.off_route_window * j.total_s * 1000
                br.off_route = (dep + mid - half, dep + mid + half)
            r.buses.append(br)
        if not r.buses:
            self.last_start_error = "every bus of the matching plans is a no-show"
            raise NoMatch(self.last_start_error)
        r.run_end = max([r.window_end] + [b.end_ms for b in r.buses])
        self.run = r
        self.manually_stopped = False
        self.reporter = Reporter(self.cfg.reporting)
        self.faults.update(self.cfg.faults, self.cfg.reporting.mean_sec)
        self.faults.start_run(r.run_no, [b.bus.b_id for b in r.buses], wall_ms)
        for kind, b_id, extra in deviations:
            self.faults.log(kind, {"bId": b_id, "dt": None}, wall_ms, run=r.run_no, **extra)
        for b in r.buses:
            if b.off_route:
                self.faults.log("off_route", {"bId": b.bus.b_id, "dt": None}, wall_ms, run=r.run_no,
                                sim_from_ms=int(b.off_route[0]), sim_to_ms=int(b.off_route[1]), offset_m=noise.off_route_m)

    def stop(self) -> None:
        self.run.running = False
        self.manually_stopped = True

    def position(self, br: BusRun, sim_ms: float) -> tuple[float, float]:
        """Where the bus is now (after the last tick), with the off-route shift that applies at `sim_ms`."""
        (lon, lat), _ = br.journey.at(br.progress_s)
        if br.off_route and br.off_route[0] <= sim_ms < br.off_route[1]:
            lat += self.cfg.noise.off_route_m / NORTH_M_PER_DEG
        return lon, lat

    def _advance(self, r: RunState, sim_t: float) -> None:
        """Move every started bus along its journey up to sim time `sim_t`."""
        dev = self.cfg.deviations
        radius = dev.congestion_radius_m if dev.enabled else 0.0
        near = Counter(b.gate for b in r.buses if b.near_gate)  # from the previous tick
        ahead: dict[int, float] = {}  # journey id -> progress of the last bus processed on it
        # Leaders first, so a follower is capped at the leader's new progress: buses queue, they do not overtake.
        for b in sorted(r.buses, key=lambda x: -x.progress_s):
            if b.done or not b.started(sim_t):
                continue
            since = b.depart_ms if b.last_sim is None else b.last_sim
            dt_s = (sim_t - since) / 1000
            if dt_s <= 0:
                continue
            _, seg = b.journey.at(b.progress_s)
            rate = 1.0
            if seg.kind != "dwell":
                rate = b.speed_mult * (congestion_rate(near[b.gate], dev) if b.near_gate else 1.0)
            b.prev = b.pos
            b.step_ms = dt_s * 1000
            new = b.progress_s + dt_s * rate
            lead = ahead.get(id(b.journey))
            if lead is not None and lead < b.journey.total_s:
                new = max(b.progress_s, min(new, lead - FOLLOW_GAP_S))
            b.progress_s = new
            ahead[id(b.journey)] = new
            b.last_sim = sim_t
            if b.progress_s >= b.journey.total_s:
                b.progress_s, b.done, b.end_ms, b.near_gate = b.journey.total_s, True, sim_t, False
            else:
                b.end_ms = sim_t + (b.journey.total_s - b.progress_s) * 1000
                here, seg = b.journey.at(b.progress_s)
                b.near_gate = bool(radius and b.gate and seg.kind != "dwell" and haversine_m(here, b.gate) <= radius)
            b.pos = self.position(b, sim_t)
            if b.prev is None:
                b.prev = b.pos

    def tick(self, wall_ms: float | None = None) -> list[dict]:
        """Advance to `wall_ms` and return this tick's position records (after faults)."""
        wall_ms = now_ms() if wall_ms is None else wall_ms
        self._last_wall = wall_ms
        r = self.run
        if not r.running:
            # Keep releasing records the faults are holding back (late, out of order) after the run ends.
            return self._emit(self.faults.process([], wall_ms)) if self.faults.pending else []
        lag = self.cfg.server.dt_lag_ms
        dt_wall = wall_ms - lag
        sim_t = r.sim_at(dt_wall)
        self._advance(r, sim_t)
        r.run_end = max([r.window_end] + [b.end_ms for b in r.buses])
        if sim_t >= r.run_end and all(b.done for b in r.buses):
            r.running, r.finished = False, True
            return self._emit(self.faults.process([], wall_ms))
        active = {b.bus.b_id: b for b in r.buses if b.active(sim_t)}
        chosen = self.reporter.select(list(active), wall_ms)
        records = []
        for bid in chosen:
            br = active[bid]
            here, prev, step = br.pos, br.prev, br.step_ms or TICK_MS * r.speed_factor
            dist = haversine_m(prev, here)
            moving = dist > 0.01
            records.append({
                "bId": bid,
                "st": int(wall_ms),
                "dt": int(dt_wall),
                "lt": round(here[1], 6),
                "ln": round(here[0], 6),
                "sp": round(dist / (step / 1000) * 3.6, 1) if moving else 0.0,
                "ang": int(round(bearing_deg(prev, here))) % 360 if moving else 0,
            })
        return self._emit(self.faults.process(records, wall_ms))

    def _emit(self, out: list[dict]) -> list[dict]:
        self.reports_sent += len(out)
        return out

    def status(self) -> dict:
        r = self.run
        wall = self._last_wall or now_ms()
        active = sum(1 for b in r.buses if b.active(r.sim_at(wall))) if r.running else 0
        return {
            "running": r.running,
            "simNow": int(r.sim_at(wall)) if r.run_no else None,
            "windowStart": int(r.window_start) if r.run_no else None,
            "windowEnd": int(r.window_end) if r.run_no else None,
            "runEnd": int(r.run_end) if r.run_no else None,
            "speedFactor": r.speed_factor if r.run_no else self.cfg.simulation.speed_factor,
            "activeBuses": active,
            "runBuses": len(r.buses),
            "filter": r.filter,
            "finished": r.finished,
            "manuallyStopped": self.manually_stopped,
            "runs": r.run_no,
            "lastStartError": self.last_start_error,
            "dataset": {"plans": len(self.plans), "buses": len(self.fleet)} if self.plans else None,
            "reportsSent": self.reports_sent,
            "reporting": self.reporter.stats(),
            "faults": self.faults.stats(),
        }
