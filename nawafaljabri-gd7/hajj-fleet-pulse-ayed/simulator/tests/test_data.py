import csv

from busim.data import LoadSummary, load_plans

from .conftest import plan_row


def write(path, rows):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def test_latest_plan_version_wins(tmp_path):
    f = tmp_path / "plans.csv"
    write(f, [
        plan_row(plan_id="a", number_of_buses="3", updated_at="2026-05-19 08:00:00.000"),
        plan_row(plan_id="b", number_of_buses="4", updated_at="2026-05-19 08:00:00.000"),
        plan_row(plan_id="a", number_of_buses="5", updated_at="2026-06-01 09:00:00.000"),
        plan_row(plan_id="b", number_of_buses="9", updated_at="2026-01-01 00:00:00.000"),  # older, ignored
    ])
    s = LoadSummary()
    plans = {p.plan_id: p for p in load_plans(f, s)}
    assert plans["a"].number_of_buses == 5 and plans["b"].number_of_buses == 4
    assert s.plans_in_file == 4 and s.plans_loaded == 2 and s.warnings["plan.older_version"] == 2
    assert not s.dropped


def test_shipped_data(tmp_path):
    from pathlib import Path
    root = Path(__file__).resolve().parents[2] / "data"
    s = LoadSummary()
    load_plans(root / "plans.csv", s)
    # 57 plans run. The full data also has 3 plans without a route and 5 older plan versions; the basic kit's
    # simplified plans.csv has neither (tools/basic_data.py).
    assert s.plans_loaded == 57
    assert set(s.dropped) <= {"no_route"}
    assert s.plans_in_file == s.plans_loaded + sum(s.dropped.values()) + s.warnings.get("plan.older_version", 0)
