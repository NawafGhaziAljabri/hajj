"""Load the reference data into staging tables (Milestone 1, steps 2 and 3).

    python ingest/load_reference.py [--data data] [--base http://localhost:8080] [--token T]

  * data/plans.csv  -> ref.stg_plan    (all columns as text, exactly as in the file)
  * data/buses.csv  -> ref.stg_bus
  * GET /buses      -> ref.stg_api_bus (paged, 5,000 per page; the bus-to-plan bridge)

The normalized (3NF) tables are then filled by sql/transform/10_ref_populate.sql,
which converts WKT with ST_GeomFromText(col, 4326).
Run sql/ddl/02_ref.sql first.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path

import httpx
import psycopg

PAGE = 5000


def load_csv(cur, path: Path, table: str) -> int:
    with open(path, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    cols = list(rows[0].keys())
    cur.execute(f"TRUNCATE {table}")
    with cur.copy(f"COPY {table} ({', '.join(cols)}) FROM STDIN") as cp:
        for r in rows:
            cp.write_row([r[c] if r[c] != "" else None for c in cols])
    return len(rows)


def load_api_buses(cur, base: str, token: str | None) -> int:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    items, offset = [], 0
    with httpx.Client(base_url=base.rstrip("/"), headers=headers, timeout=60) as http:
        while True:
            r = http.get("/buses", params={"limit": PAGE, "offset": offset})
            r.raise_for_status()
            page = r.json()
            items.extend(page["items"])
            offset += len(page["items"])
            print(f"  /buses offset={offset} of {page['total']}")
            if not page["items"] or offset >= page["total"]:
                break
    cur.execute("TRUNCATE ref.stg_api_bus")
    with cur.copy("COPY ref.stg_api_bus (b_id, bus_key, plan_id, plate, seats, category, carrier, company, "
                  "owner_office_number, plan_type, phase, transport_type, trips, synthetic, payload) FROM STDIN") as cp:
        for i in items:
            cp.write_row([i.get("bId"), i.get("busId"), i.get("planId"), i.get("plate"), i.get("seats"),
                          i.get("category"), i.get("carrier"), i.get("company"), i.get("ownerOfficeNumber"),
                          i.get("planType"), i.get("phase"), i.get("transportType"), i.get("trips"),
                          i.get("synthetic"), json.dumps(i, ensure_ascii=False)])
    return len(items)


def main() -> None:
    env = os.environ.get
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data")
    ap.add_argument("--base", default=env("SIM_BASE", "http://localhost:8080"))
    ap.add_argument("--token", default=env("SIM_TOKEN"))
    ap.add_argument("--dsn", default=env("DATABASE_URL", "postgresql://student:student@localhost:5432/transit"))
    a = ap.parse_args()
    with psycopg.connect(a.dsn) as conn, conn.cursor() as cur:
        cur.execute("SET client_encoding = 'UTF8'")
        print("plans.csv:", load_csv(cur, Path(a.data) / "plans.csv", "ref.stg_plan"))
        print("buses.csv:", load_csv(cur, Path(a.data) / "buses.csv", "ref.stg_bus"))
        print("/buses   :", load_api_buses(cur, a.base, a.token))
    print("done. Next: psql -f sql/transform/10_ref_populate.sql")


if __name__ == "__main__":
    main()
