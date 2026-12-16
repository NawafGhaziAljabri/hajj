"""Milestone 4, question 2: measure what an index changes on silver.position.

    python tools/bench_indexes.py [--runs 5] [--out docs/index_benchmark.md]

For each of the three queries:
  1. inside a transaction, drop any existing index that would answer it
     (the UNIQUE (b_id, run_no, sim_ts) constraint)            -> rolled back at the end
  2. one warm-up run, then EXPLAIN (ANALYZE, BUFFERS) 5 times -> median time, plan, buffers
  3. CREATE INDEX (timed), ANALYZE, pg_relation_size
  4. warm-up + 5 runs again
It also measures what the indexes cost the ingester: the time to insert the
same rows into a copy of the table with and without each index.
Nothing is changed permanently (every step ends in ROLLBACK).
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import time

import psycopg


# The UNIQUE (b_id, run_no, sim_ts) constraint is itself a B-tree index: it would answer query A
# and the planner also uses it for B's DISTINCT. Drop it (inside the rolled-back transaction) so
# every "before" is measured on the table with only its primary key.
DROP_UNIQUE = ["ALTER TABLE silver.position DROP CONSTRAINT IF EXISTS position_b_id_run_no_sim_ts_key"]


def plan_nodes(node: dict, out: list) -> list:
    out.append(node["Node Type"] + (f" on {node['Index Name']}" if "Index Name" in node else ""))
    for c in node.get("Plans", []):
        plan_nodes(c, out)
    return out


def explain(cur, sql: str, params: dict, runs: int) -> dict:
    cur.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql, params)  # warm-up
    times, plans = [], []
    for _ in range(runs):
        cur.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql, params)
        p = cur.fetchone()[0][0]
        times.append(p["Execution Time"])
        plans.append(p)
    med = sorted(zip(times, range(runs)))[runs // 2][1]
    p = plans[med]
    top = p["Plan"]
    scans = [n for n in plan_nodes(top, []) if "Scan" in n]
    return {"ms": statistics.median(times), "all_ms": [round(t, 2) for t in times],
            "scan": ", ".join(dict.fromkeys(scans)),
            "shared_hit": top.get("Shared Hit Blocks", 0), "shared_read": top.get("Shared Read Blocks", 0),
            "rows": top.get("Actual Rows")}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dsn", default=os.environ.get("DATABASE_URL", "postgresql://student:student@localhost:5432/transit"))
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--insert-rows", type=int, default=200_000)
    ap.add_argument("--out", default="docs/index_benchmark.md")
    a = ap.parse_args()

    conn = psycopg.connect(a.dsn)
    cur = conn.cursor()
    cur.execute("SELECT b_id, run_no FROM silver.position GROUP BY 1, 2 ORDER BY count(*) DESC LIMIT 1")
    b_id, run_no = cur.fetchone()
    cur.execute("SELECT zone_id, zone_name, ST_AsEWKT(key_point_utm) FROM ref.zone WHERE zone_type = 'entrance' "
                "ORDER BY (SELECT count(*) FROM ref.plan_zone pz WHERE pz.zone_id = ref.zone.zone_id) DESC LIMIT 1")
    gate_id, gate_name, gate_wkt = cur.fetchone()
    cur.execute("SELECT count(*), pg_size_pretty(pg_relation_size('silver.position')) FROM silver.position")
    n_rows, table_size = cur.fetchone()
    cur.execute("SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'silver' AND tablename = 'position'")
    existing = cur.fetchall()
    conn.rollback()

    queries = [
        {"name": "A. one bus, one run, in time order",
         "sql": "SELECT position_id, sim_ts, geom, sp FROM silver.position "
                "WHERE b_id = %(b)s AND run_no = %(r)s ORDER BY sim_ts",
         "index": "CREATE INDEX bench_idx ON silver.position (b_id, run_no, sim_ts)",
         "kind": "B-tree (b_id, run_no, sim_ts)",
         "drop": DROP_UNIQUE},
        {"name": f"B. buses within 200 m of gate '{gate_name}'",
         "sql": "SELECT DISTINCT b_id FROM silver.position "
                "WHERE ST_DWithin(ST_Transform(geom, 32637), ST_GeomFromEWKT(%(g)s), 200)",
         "index": "CREATE INDEX bench_idx ON silver.position USING gist (ST_Transform(geom, 32637))",
         "kind": "GiST on ST_Transform(geom, 32637)", "drop": DROP_UNIQUE},
        {"name": "C. reports per bus with speed > 5 km/h",
         "sql": "SELECT b_id, count(*) FROM silver.position WHERE sp > 5 GROUP BY b_id",
         "index": "CREATE INDEX bench_idx ON silver.position (sp)",
         "kind": "B-tree (sp)", "drop": DROP_UNIQUE},
    ]
    params = {"b": b_id, "r": run_no, "g": gate_wkt}
    results = []
    for q in queries:
        with conn.transaction(force_rollback=True):
            for d in q["drop"]:
                cur.execute(d)
            before = explain(cur, q["sql"], params, a.runs)
            t0 = time.perf_counter()
            cur.execute(q["index"])
            build_ms = (time.perf_counter() - t0) * 1000
            cur.execute("ANALYZE silver.position")
            cur.execute("SELECT pg_relation_size('silver.bench_idx'), pg_size_pretty(pg_relation_size('silver.bench_idx'))")
            size_b, size = cur.fetchone()
            after = explain(cur, q["sql"], params, a.runs)
        cur.execute("SELECT count(*) FROM silver.position WHERE sp > 5")
        sel = cur.fetchone()[0] / max(n_rows, 1)
        conn.rollback()
        results.append({**q, "before": before, "after": after, "build_ms": build_ms, "size": size,
                        "size_bytes": size_b, "sp_selectivity": sel})
        print(f"{q['name']}: {before['ms']:.2f} ms ({before['scan']}) -> {after['ms']:.2f} ms ({after['scan']}), "
              f"build {build_ms:.0f} ms, {size}")

    # cost of indexes for the ingester: insert the same rows into a copy with / without each index
    insert = []
    n_ins = min(a.insert_rows, n_rows)
    variants = [("no index", [])] + [(q["kind"], [q["index"].replace("silver.position", "bench_copy")
                                                   .replace("bench_idx", "bench_copy_idx")]) for q in queries]
    variants.append(("all three", [q["index"].replace("silver.position", "bench_copy")
                                   .replace("bench_idx", f"bench_copy_idx{i}") for i, q in enumerate(queries)]))
    for label, ddl in variants:
        times = []
        for _ in range(3):
            with conn.transaction(force_rollback=True):
                cur.execute("CREATE TEMP TABLE bench_copy (LIKE silver.position INCLUDING DEFAULTS)")
                for d in ddl:
                    cur.execute(d)
                t0 = time.perf_counter()
                cur.execute("INSERT INTO bench_copy SELECT * FROM silver.position LIMIT %s", (a.insert_rows,))
                times.append((time.perf_counter() - t0) * 1000)
            conn.rollback()
        insert.append((label, statistics.median(times)))
        print(f"insert {n_ins} rows, {label}: {statistics.median(times):.0f} ms")

    base = insert[0][1]
    lines = [
        "# Index benchmark (silver.position)", "",
        f"Table: {n_rows:,} rows, {table_size}. Bus {b_id} run {run_no}; gate {gate_name} (zone {gate_id}). "
        f"Median of {a.runs} runs after one warm-up. Buffers = shared hit + read of the whole plan.", "",
        "Existing indexes before the test: " + "; ".join(f"`{n}`" for n, _ in existing), "",
        "| Query | Index | Plan before | ms before | buffers before | Plan after | ms after | buffers after | build ms | index size |",
        "|---|---|---|---:|---:|---|---:|---:|---:|---:|"]
    for r in results:
        b, f = r["before"], r["after"]
        lines.append(f"| {r['name']} | {r['kind']} | {b['scan']} | {b['ms']:.2f} | {b['shared_hit'] + b['shared_read']} "
                     f"| {f['scan']} | {f['ms']:.2f} | {f['shared_hit'] + f['shared_read']} | {r['build_ms']:.0f} | {r['size']} |")
    lines += ["", f"Selectivity of `sp > 5`: {results[2]['sp_selectivity']:.1%} of all rows.", "",
              f"## Cost for the ingester (insert {n_ins:,} rows, median of 3)", "",
              "| Indexes on the table | ms | vs no index |", "|---|---:|---:|"]
    lines += [f"| {label} | {ms:.0f} | {ms / base:.2f}x |" for label, ms in insert]
    lines += ["", "Raw timings: `" + json.dumps({r["name"]: [r["before"]["all_ms"], r["after"]["all_ms"]] for r in results}, ensure_ascii=False) + "`"]
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("written", a.out)


if __name__ == "__main__":
    main()
