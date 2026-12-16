from busim.config import DepartureCfg, load_config
from busim.deviations import congestion_rate
from busim.engine import FOLLOW_GAP_S, Engine
from busim.fleet import departure_offset_s
from busim.geo import haversine_m

W0 = 1_800_000_000_000.0


def engine(env: dict | None = None) -> Engine:
    cfg, _ = load_config({"REPORT_SEED": "7", "FAULT_SEED": "3", "FAULTS_LOG": "", **(env or {})})
    e = Engine(cfg)
    e.load_data()
    return e


def test_sim_clock_mapping_and_records(cfg):
    e = Engine(cfg)
    e.load_data()
    e.start_run(W0)
    recs = []
    for i in range(40):
        recs += e.tick(W0 + i * 250)
    assert recs
    r = recs[-1]
    sim = e.run.window_start + (r["dt"] - e.run.window_start) * e.run.speed_factor
    br = next(b for b in e.run.buses if b.bus.b_id == r["bId"])
    assert br.last_sim == sim
    lon, lat = e.position(br, sim)
    assert haversine_m((lon, lat), (r["ln"], r["lt"])) < 1


def test_feed_runs_once():
    e = engine()
    e.cfg.simulation.filter.plan_ids = [e.plans[0].plan_id]
    e.start_run(W0)
    wall = W0
    while e.run.running and wall < W0 + 4 * 3600e3:
        wall += 30_000
        e.tick(wall)
    s = e.status()
    assert not s["running"] and s["finished"] and s["runs"] == 1 and s["activeBuses"] == 0
    assert e.tick(wall + 60_000) == [] and e.run.run_no == 1


def test_held_back_records_are_sent_after_the_run_ends():
    e = engine({"FAULT_LATE_RATE": "1", "FAULT_LATE_MAX_SEC": "60"})
    e.cfg.simulation.filter.plan_ids = [e.plans[0].plan_id]
    e.start_run(W0)
    wall = W0
    while not e.faults.pending:
        wall += 250
        e.tick(wall)
    e.run.running, e.run.finished = False, True  # the run ends while records are held back
    after = []
    for i in range(1, 400):
        after += e.tick(wall + i * 250)
    assert after and not e.faults.pending


def test_off_route_noise_shifts_north(cfg):
    e = Engine(cfg)
    e.load_data()
    e.start_run(W0)
    br = next(b for b in e.run.buses if b.off_route)
    t = (br.off_route[0] + br.off_route[1]) / 2
    (lon, lat), _ = br.journey.at(br.progress_s)
    lon2, lat2 = e.position(br, t)
    assert abs(haversine_m((lon, lat), (lon2, lat2)) - cfg.noise.off_route_m) < 1
    assert 0.05 < sum(1 for b in e.run.buses if b.off_route) / len(e.run.buses) < 0.15


def test_deviations_applied_and_logged():
    e = engine({"DEVIATION_NO_SHOW_RATE": "0.2", "DEVIATION_LATE_DEPARTURE_RATE": "0.5",
                "DEVIATION_SKIPPED_TRIP_RATE": "1", "DEVIATION_WRONG_ENTRANCE_RATE": "1"})
    e.start_run(W0)
    c, run = e.faults.counts, {b.bus.b_id: b for b in e.run.buses}
    assert c["no_show"] > 0 and len(run) == len(e.fleet) - c["no_show"]
    assert c["late_departure"] > 0 and c["wrong_entrance"] > 0
    assert all(p.trips == 1 for p in e.plans) and c["skipped_trip"] == 0  # the shipped plans are all تقليدي رد

    wrong = [b for b in run.values() if b.bus.plan.plan_id in e.partners]
    assert wrong
    b, partner = wrong[0], e.partners[wrong[0].bus.plan.plan_id]
    assert b.gate == partner.entrance != b.bus.plan.entrance
    assert min(haversine_m(c, partner.entrance) for s in b.journey.segments for c in s.line.coords) < 50

    late = [b for b in run.values() if b.depart_ms - W0 >= e.cfg.deviations.late_departure_min * 60e3]
    assert late


def test_deviations_off_changes_nothing():
    e = engine({"SIM_DEVIATIONS": "false"})
    e.start_run(W0)
    assert len(e.run.buses) == len(e.fleet)
    assert not {"no_show", "late_departure", "skipped_trip", "wrong_entrance"} & set(e.faults.counts)
    assert all(b.speed_mult == 1.0 and b.journey is e.journeys[b.bus.plan.plan_id] for b in e.run.buses)


def test_deviations_are_reproducible():
    picks = []
    for _ in range(2):
        e = engine()
        e.start_run(W0)
        picks.append([(b.bus.b_id, round(b.depart_ms), b.speed_mult, id(b.journey) == id(e.journeys[b.bus.plan.plan_id]))
                      for b in e.run.buses])
    assert picks[0] == picks[1]


def test_congestion_rate():
    cfg, _ = load_config({})
    d = cfg.deviations
    assert congestion_rate(1, d) == 1.0
    assert abs(congestion_rate(int(d.congestion_capacity) + 1, d) - 0.5) < 1e-9
    assert congestion_rate(100_000, d) == d.congestion_min_rate


def test_buses_queue_instead_of_overtaking():
    e = engine({"SIM_DEVIATIONS": "false"})
    p = next(p for p in e.plans if p.number_of_buses >= 2)
    e.cfg.simulation.filter.plan_ids = [p.plan_id]
    e.start_run(W0)
    lead, follow = e.run.buses[0], e.run.buses[1]
    lead.speed_mult, follow.speed_mult = 0.7, 1.3
    t = W0
    while not lead.done and t < W0 + 6 * 3600e3:
        t += 5_000
        e._advance(e.run, t)
        if follow.started(t) and not lead.done:
            assert follow.progress_s <= lead.progress_s - FOLLOW_GAP_S + 1e-6


def test_placeholder_window_still_spaces_departures():
    dep = DepartureCfg()
    assert departure_offset_s(1, 5, 0, dep) == 15.0
    assert departure_offset_s(1, 5, 60, dep) == 15.0


def test_skipped_trip_drops_trips_of_multi_trip_plans():
    import random

    from busim.config import DeviationsCfg, DwellCfg
    from busim.data import parse_plan
    from busim.deviations import choose, variant_plan
    from busim.journey import RouteCache, build_journey

    from .conftest import plan_row
    p, _ = parse_plan(plan_row(transport_type_name="ترددي"))
    c = choose(p, DeviationsCfg(no_show_rate=0, skipped_trip_rate=1), {}, random.Random(1))
    assert c.trips is not None and 1 <= c.trips < p.trips
    j, _ = build_journey(variant_plan(p, trips=c.trips), DwellCfg(), 25, RouteCache())
    assert sum(s.label.startswith("dropoff#") for s in j.segments) == c.trips
