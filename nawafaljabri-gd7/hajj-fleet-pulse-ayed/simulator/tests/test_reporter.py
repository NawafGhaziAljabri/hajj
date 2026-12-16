import statistics

from busim.config import ReportingCfg
from busim.reporter import Reporter


def run(cfg, buses=200, seconds=120):
    r = Reporter(cfg)
    counts = {b: 0 for b in range(buses)}
    for i in range(int(seconds * 4)):
        for b in r.select(list(range(buses)), i * 250.0):
            counts[b] += 1
    return r, counts


def test_poisson_gap_mean_and_std():
    r, _ = run(ReportingCfg(distribution="poisson-gap", mean_sec=10, seed=1))
    gaps = list(r.gaps)
    assert abs(statistics.fmean(gaps) - 10) < 0.5
    assert 2.5 < statistics.pstdev(gaps) < 4.0
    assert min(gaps) >= 1


def test_fixed_gap():
    r, _ = run(ReportingCfg(distribution="fixed", mean_sec=5, seed=1))
    assert set(round(g, 2) for g in r.gaps) == {5.0}


def test_every_tick_reports_all():
    r = Reporter(ReportingCfg(distribution="every-tick", mean_sec=5))
    assert r.select([1, 2, 3], 0) == [1, 2, 3]


def test_first_report_is_phased():
    r = Reporter(ReportingCfg(mean_sec=10, seed=3))
    assert r.select([1, 2, 3], 0) == []
    firsts = sorted(r.due.values())
    assert len(set(firsts)) == 3 and all(0 <= f <= 10_000 for f in firsts)


def test_seed_is_reproducible():
    a = run(ReportingCfg(seed=42), buses=20, seconds=30)[1]
    b = run(ReportingCfg(seed=42), buses=20, seconds=30)[1]
    assert a == b


def test_departed_buses_are_forgotten():
    r = Reporter(ReportingCfg(seed=1))
    r.select([1, 2], 0)
    r.select([2], 250)
    assert 1 not in r.due
