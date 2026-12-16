import json

from busim.config import FaultsCfg
from busim.faults import UNKNOWN_BASE, FaultInjector


def frames(inj, n_ticks=400, buses=50):
    out = []
    for i in range(n_ticks):
        now = 1_000_000.0 + i * 250
        recs = [{"bId": b, "st": int(now), "dt": int(now) - 500, "lt": 21.4, "ln": 39.9, "sp": 20.0, "ang": 90}
                for b in range(buses) if (i + b) % 20 == 0]
        out.append(inj.process(recs, now))
    return out


def test_no_faults_is_passthrough():
    inj = FaultInjector(FaultsCfg(log_file=""))
    recs = [{"bId": 1, "st": 1, "dt": 0, "lt": 1.0, "ln": 2.0, "sp": 3.0, "ang": 4}]
    assert inj.process(recs, 0) is recs


def test_every_fault_type_appears_and_is_logged(tmp_path):
    log = tmp_path / "faults.jsonl"
    cfg = FaultsCfg(seed=5, log_file=str(log), duplicate_rate=0.05, out_of_order_rate=0.05, late_rate=0.05,
                    late_max_sec=60, gps_jump_rate=0.05, null_field_rate=0.05, zero_island_rate=0.05,
                    dropout_rate=0.02, dropout_sec=10, clock_skew_buses=2, clock_skew_sec=90, unknown_bus_rate=0.05)
    inj = FaultInjector(cfg, report_mean_sec=5)
    inj.start_run(1, list(range(50)), 1_000_000)
    out = [r for f in frames(inj) for r in f]
    inj.close()
    kinds = {json.loads(l)["fault"] for l in log.read_text().splitlines()}
    assert kinds == {"duplicate", "out_of_order", "late", "gps_jump", "null_field", "zero_island",
                     "dropout", "clock_skew", "unknown_bus"}
    assert any(r["bId"] >= UNKNOWN_BASE for r in out)
    assert any(r["lt"] is None or r["ln"] is None or r["sp"] is None for r in out)
    assert any(r["lt"] == 0.0 and r["ln"] == 0.0 for r in out)
    assert any(r["st"] - r["dt"] > 30_000 for r in out)  # late arrivals
    keys = [(r["bId"], r["dt"], r["st"]) for r in out]
    assert len(keys) != len(set(keys))  # exact duplicates


def test_one_record_per_bus_per_frame():
    cfg = FaultsCfg(seed=1, log_file="", duplicate_rate=0.5, out_of_order_rate=0.3)
    inj = FaultInjector(cfg, report_mean_sec=1)
    for f in frames(inj):
        ids = [r["bId"] for r in f]
        assert len(ids) == len(set(ids))
