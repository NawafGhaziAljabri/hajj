import pytest

from busim.config import load_config
from busim.data import parse_plan

SQUARE = "POLYGON (({x0} {y0}, {x1} {y0}, {x1} {y1}, {x0} {y1}, {x0} {y0}))"


def poly(x, y, d=0.001):
    return SQUARE.format(x0=x - d, y0=y - d, x1=x + d, y1=y + d)


def plan_row(**over):
    row = {
        "plan_id": "p1", "owner_company_name": "شركة أ", "owner_office_number": "101",
        "plan_type_name": "افاضة", "period": "فترة اولى", "transport_type_name": "تقليدي رد",
        "number_of_buses": "3", "timing_start_at": "04:00:00", "timing_start_at_hijri": "9",
        "timing_end_at": "06:00:00", "timing_end_at_hijri": "9",
        "get_parking_geom": poly(39.90, 21.30), "set_parking_geom": poly(39.90, 21.30),
        "start_point_geom": "POINT (39.92 21.32)", "start_geom": "",
        "end_geom": poly(39.98, 21.36), "end_point_geom": "",
        "entrance_point_geom": "POINT (39.96 21.35)", "entrance_polygon": poly(39.96, 21.35),
        "path_geom": "LINESTRING (39.92 21.32, 39.94 21.33, 39.96 21.35)",
        "internal_path": "LINESTRING (39.96 21.35, 39.97 21.355, 39.98 21.36)",
    }
    row.update(over)
    return row


@pytest.fixture
def plan():
    p, reason = parse_plan(plan_row())
    assert reason is None
    return p


@pytest.fixture
def cfg():
    c, _ = load_config({"REPORT_SEED": "7", "FAULT_SEED": "3", "FAULTS_LOG": ""})
    return c
