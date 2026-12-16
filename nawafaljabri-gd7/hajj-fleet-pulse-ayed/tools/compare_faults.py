"""Compare dq.rejected_position with the simulator's ground-truth fault log.

Only possible on your LOCAL simulator (the log is written to ./logs/faults.jsonl
by docker compose). The instructor does the same comparison for the graded run.

    python tools/compare_faults.py --faults logs/faults.jsonl [--run 1]

Faults are identified by the record's (bId, dt) as the simulator emitted it.
"""
from __future__ import annotations

import argparse
import json
import os
from collections import Counter, defaultdict

import psycopg

DATA_FAULTS = {"duplicate", "out_of_order", "late", "gps_jump", "null_field", "zero_island",
               "dropout", "clock_skew", "unknown_bus"}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--faults", default="logs/faults.jsonl")
    ap.add_argument("--dsn", default=os.environ.get("DATABASE_URL", "postgresql://student:student@localhost:5432/transit"))
    ap.add_argument("--since-ms", type=int, default=None,
                    help="ignore faults logged before this wall time (default: first windowStart in raw.sim_status)")
    a = ap.parse_args()

    with psycopg.connect(a.dsn) as c:
        rej = {(b, d): r for b, d, r in c.execute(
            "SELECT b_id, dt, reason FROM dq.rejected_position WHERE b_id IS NOT NULL AND dt IS NOT NULL")}
        rej_all = c.execute("SELECT count(*) FROM dq.rejected_position").fetchone()[0]
        skew = {(b, r) for b, r in c.execute("SELECT b_id, run_no FROM dq.clock_skew_device")}
        gaps = defaultdict(list)
        for b, f, t in c.execute(
                "SELECT b_id, extract(epoch FROM silent_from)*1000, extract(epoch FROM silent_to)*1000 FROM dq.tracker_gap"):
            gaps[b].append((f, t))
        last_st = dict(c.execute("SELECT b_id, max(st) FROM raw.position GROUP BY b_id").fetchall())
        bus_first_st = dict(c.execute("SELECT b_id, min(st) FROM raw.position GROUP BY b_id").fetchall())
        raw_n = Counter((b, d) for b, d in c.execute("SELECT b_id, dt FROM raw.position"))
        in_raw = set(raw_n)
        first_st = c.execute("SELECT min(st) FROM raw.position").fetchone()[0] or 0
        has_mob = c.execute("SELECT to_regclass('mob.plan_compliance') IS NOT NULL").fetchone()[0]
        comp = {}
        if has_mob:
            for b, ns, ld, we, seen in c.execute(
                    "SELECT pc.b_id, pc.no_show, coalesce(pc.late_departure, false), pc.wrong_entrance, "
                    "coalesce(t.departure_seen, false) FROM mob.plan_compliance pc "
                    "LEFT JOIN mob.bus_trip t USING (b_id, run_no)"):
                comp[b] = {"no_show": ns, "late_departure": ld, "wrong_entrance": we, "seen": seen}
        runs = c.execute("SELECT run_no, window_start, speed_factor FROM raw.sim_run ORDER BY run_no").fetchall()
        data_run_start = c.execute(
            "SELECT min(r.window_start) FROM raw.sim_run r "
            "WHERE r.run_no IN (SELECT DISTINCT run_no FROM raw.position WHERE run_no IS NOT NULL)").fetchone()[0]
        raw_max_st = c.execute("SELECT max(st) FROM raw.position").fetchone()[0] or 0
    # only the run(s) we actually have records of: raw.sim_status can also hold an
    # older, already finished run that /status reported when the ingester started
    since = a.since_ms if a.since_ms is not None else (data_run_start or (runs[0][1] if runs else 0))

    def sim(ms):
        ws, sf = next(((w, s) for _, w, s in reversed(runs) if w <= ms), (runs[0][1], runs[0][2]))
        return ws + (ms - ws) * sf

    faults = [json.loads(l) for l in open(a.faults, encoding="utf-8")]
    # deviations (no_show, late_departure, off_route, wrong_entrance) are bus BEHAVIOUR,
    # not data errors: those records are correct and must stay in silver.
    all_behaviour = [f for f in faults if f["fault"] not in DATA_FAULTS and since <= f["wall_ms"] <= raw_max_st]
    behaviour = Counter(f["fault"] for f in all_behaviour)
    faults = [f for f in faults if f["fault"] in DATA_FAULTS and since <= f["wall_ms"] <= raw_max_st]

    injected, caught, reasons = Counter(), Counter(), defaultdict(Counter)
    fault_keys = set()
    for f in faults:
        kind = f["fault"]
        injected[kind] += 1
        if kind == "clock_skew":
            ok = (f["bId"], f["run"]) in skew
            reasons[kind]["clock_skew_device" if ok else "MISSED"] += 1
        elif kind == "dropout":
            t = sim(f["wall_ms"])
            ok = any(float(lo) - 60_000 * 10 <= t <= float(hi) for lo, hi in gaps.get(f["bId"], []))
            if not ok and (f["until_ms"] < first_st or bus_first_st.get(f["bId"], 1 << 62) >= f["wall_ms"]):
                # the silence began before we had any record of this bus: no gap to see
                reasons[kind]["before our data began (not detectable)"] += 1
                injected[kind] -= 1
                continue
            if not ok and last_st.get(f["bId"], 0) < f["until_ms"]:
                # the bus finished its trip while silent: the track just ends, there is no gap to see
                reasons[kind]["track ended during the silence (not detectable)"] += 1
                injected[kind] -= 1
                continue
            reasons[kind]["tracker_gap" if ok else "no gap found"] += 1
        else:
            b = f.get("emitted_bId", f["bId"])
            key = (b, f["dt"])
            fault_keys.add(key)
            r = rej.get(key)
            ok = r is not None
            if not ok and (raw_n.get(key, 0) < (2 if kind == "duplicate" else 1)):
                reasons[kind]["record(s) never received (not detectable)"] += 1
                injected[kind] -= 1
                continue
            reasons[kind][r or "MISSED"] += 1
        caught[kind] += ok

    print("(faults whose record never reached us are listed but not counted in 'injected')")
    print(f"{'fault':<14}{'injected':>9}{'caught':>8}{'recall':>8}   rejected as")
    for k in sorted(injected):
        rec = caught[k] / injected[k]
        print(f"{k:<14}{injected[k]:>9}{caught[k]:>8}{rec:>8.1%}   {dict(reasons[k])}")
    print("\nbehaviour deviations in the log (not data errors, kept in silver):", dict(behaviour))
    if comp:
        print("\nplan compliance (mob.plan_compliance) vs the simulator's behaviour log:")
        print(f"{'behaviour':<16}{'in log':>7}{'found':>7}{'missed':>8}{'false alarms':>14}   (only buses whose departure we saw)")
        for kind in ("no_show", "late_departure", "wrong_entrance"):
            truth = {f["bId"] for f in all_behaviour if f["fault"] == kind}
            pool = {b for b, v in comp.items() if kind == "no_show" or v["seen"]}
            t = truth & pool
            flagged = {b for b in pool if comp[b][kind]}
            print(f"{kind:<16}{len(t):>7}{len(t & flagged):>7}{len(t - flagged):>8}{len(flagged - t):>14}")
    fp = [(k, r) for k, r in rej.items() if k not in fault_keys]
    print(f"\nrejected rows: {rej_all}; matching an injected fault: {rej_all - len(fp)}; "
          f"not in the fault log (possible false positives): {len(fp)}")
    if fp:
        print("  by reason:", dict(Counter(r for _, r in fp)))


if __name__ == "__main__":
    main()
