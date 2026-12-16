from busim.config import DwellCfg
from busim.data import parse_plan, window_minutes
from busim.geo import Polyline, decode_polyline, haversine_m, route_key
from busim.journey import RouteCache, build_journey, drive_requests, plan_steps

from .conftest import plan_row


def labels(plan, dwell=DwellCfg()):
    return [s.label for s in plan_steps(plan, dwell)]


def test_single_trip_leg_order(plan):
    assert labels(plan) == [
        "parking-to-pickup", "boarding#1", "approach#1", "entrance-inbound#1",
        "inside#1", "dropoff#1", "dropoff-to-parking",
    ]


def test_trips_per_transport_type():
    for transport, trips in (("تقليدي رد", 1), ("تقليدي ردين", 2), ("ترددي", 3), ("قطار", 3)):
        p, _ = parse_plan(plan_row(transport_type_name=transport))
        assert p.trips == trips
        assert sum(1 for l in labels(p) if l.startswith("approach#")) == trips
        assert sum(1 for l in labels(p) if l.startswith("approach-return#")) == trips - 1


def test_return_legs_use_reverse_direction():
    p, _ = parse_plan(plan_row(transport_type_name="تقليدي ردين"))
    steps = {s.label: s for s in plan_steps(p, DwellCfg())}
    assert steps["approach-return#1"].a == steps["approach#1"].b
    assert steps["approach-return#1"].b == steps["approach#1"].a


def test_drive_requests_are_unique_and_directional():
    p, _ = parse_plan(plan_row(transport_type_name="ترددي"))
    reqs = drive_requests(p)
    keys = [route_key(a, b) for _, a, b in reqs]
    assert len(keys) == len(set(keys))
    assert {lbl for lbl, *_ in reqs} == {
        "parking-to-pickup", "approach", "inside", "inside-return", "approach-return", "dropoff-to-parking"}


def test_fallback_without_cache_uses_planned_route(plan):
    j, stats = build_journey(plan, DwellCfg(), 25, RouteCache())
    assert stats.sources["planned"] == 2  # approach + inside
    assert stats.sources["straight"] == 2  # parking legs
    assert j.total_s > 0
    start, _ = j.at(0)
    end, _ = j.at(j.total_s)
    assert haversine_m(start, plan.get_parking) < 1
    assert haversine_m(end, plan.set_parking) < 1


def test_cache_hit_drives_google_polyline(plan):
    a, b = plan.pickup, plan.entrance
    coords = [list(a), [39.93, 21.34], list(b)]
    cache = RouteCache({route_key(a, b): {"coords": coords, "distance_m": 1, "duration_s": 600}})
    j, stats = build_journey(plan, DwellCfg(), 25, cache, measure=True, route_mode="google")
    seg = next(s for s in j.segments if s.label == "approach#1")
    assert seg.source == "google" and seg.duration_s == 600
    mid, _ = j.at(seg.start_s + 300)
    assert Polyline([tuple(c) for c in coords]).length_m > 0
    assert stats.approach_vs_planned_m is not None
    assert haversine_m(mid, (39.93, 21.34)) < 2000


def test_dwell_is_stationary(plan):
    j, _ = build_journey(plan, DwellCfg(), 25, RouteCache())
    d = next(s for s in j.segments if s.label == "boarding#1")
    p1, _ = j.at(d.start_s + 1)
    p2, _ = j.at(d.start_s + d.duration_s - 1)
    assert p1 == p2 == plan.pickup


def test_placeholder_window_is_kept_with_zero_minutes():
    row = plan_row(timing_start_at="01:01:00", timing_end_at="01:01:00",
                   timing_start_at_hijri="1", timing_end_at_hijri="1")
    assert window_minutes(row) == 0
    p, reason = parse_plan(row)
    assert reason is None and p.window_min == 0


def test_route_less_plan_dropped():
    _, reason = parse_plan(plan_row(path_geom="", internal_path=""))
    assert reason == "no_route"


def test_decode_polyline_google_example():
    # Example from Google's encoded polyline documentation
    pts = decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@")
    assert pts == [(-120.2, 38.5), (-120.95, 40.7), (-126.453, 43.252)]


def test_gate_at_pickup_has_no_approach_leg():
    # افاضة-style plan: the bus leaves through the gate at the pickup and the approved route runs gate -> drop-off
    from busim.config import DwellCfg
    from busim.data import parse_plan
    from busim.journey import RouteCache, build_journey, plan_steps

    from .conftest import plan_row
    row = plan_row(transport_type_name="تقليدي ردين", entrance_point_geom="POINT (39.9201 21.3201)",
                   path_geom="LINESTRING (39.92 21.32, 39.95 21.34, 39.98 21.36)", internal_path="")
    p, _ = parse_plan(row)
    labels = [s.label for s in plan_steps(p, DwellCfg()) if s.kind == "drive"]
    assert labels == ["parking-to-pickup", "inside#1", "inside-return#1", "inside#2", "dropoff-to-parking"]
    inside = next(s for s in plan_steps(p, DwellCfg()) if s.label == "inside#1")
    assert inside.approved and inside.fallback == p.path
    j, stats = build_journey(p, DwellCfg(), 25, RouteCache())
    assert stats.sources["planned"] == 3 and not any(s.line.length_m > 20000 for s in j.segments)


def test_approved_mode_drives_approved_route_at_google_speed(plan):
    a, b = plan.pickup, plan.entrance
    coords = [list(a), [39.93, 21.34], list(b)]
    cache = RouteCache({route_key(a, b): {"coords": coords, "distance_m": 1, "duration_s": 600}})
    j, stats = build_journey(plan, DwellCfg(), 25, cache, measure=True)
    seg = next(s for s in j.segments if s.label == "approach#1")
    assert seg.source == "planned" and seg.line.coords == plan.path
    google_mps = Polyline([tuple(c) for c in coords]).length_m / 600
    assert abs(seg.duration_s - seg.line.length_m / google_mps) < 1e-6
    assert stats.approach_vs_planned_m is not None  # deviation still measured against the cached Google route
