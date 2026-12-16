# Hajj Fleet Pulse: Bus Tracking Data Platform

**Course project · CEN2901 Data Engineering · Team project (up to 5 students) · 3 weeks**

## 1. Scenario

You are the data team of a transport authority that runs thousands of buses during Hajj. Every transport company files an approved **transport plan**. A plan states which buses leave which parking area, which camp they pick pilgrims up from, which road and holy-site **entrance** they must use, where they drop pilgrims off, and in which time window.

Buses carry GPS trackers that report their position every few seconds. Your job is to build the data platform that answers one question for the operations room: **are the buses following their approved plans?**

You will build a small but complete pipeline:

`GPS stream → Python ingester → raw layer → cleaned layer → trajectories (MobilityDB) → analytics`

## 2. Learning outcomes

| # | By the end of the project you can… | Track course |
|---|---|---|
| LO1 | Explain where ingestion, storage, transformation and serving fit in a pipeline, and compare batch with streaming | Understanding Data Engineering; Introduction to Data Engineering |
| LO2 | Write a Python program that consumes a live stream and loads it into PostgreSQL reliably | Introduction to Python; Intermediate Python |
| LO3 | Design a normalized relational schema with keys and constraints that protect data quality | Introduction to Relational Databases in SQL; Database Design |
| LO4 | Clean data with SQL using filtering, aggregation, joins, subqueries and window functions | Intermediate SQL; Joining Data in SQL |
| LO5 | Analyze moving-object data with spatial and temporal types and present the results | Understanding Data Visualization; Exploring London's Travel Network (project) |

## 3. What you are given

### 3.1 The stack

The project folder contains a `docker-compose.yml` with two services:

| Service | What it is | Address |
|---|---|---|
| `sim` | The bus simulator. It replays real plans with road-following routes and streams GPS positions | `http://localhost:8080`, `ws://localhost:8080/ws/positions` |
| `db` | PostgreSQL 17 + PostGIS 3.5 + MobilityDB 1.3 | `postgresql://student:student@localhost:5432/transit` |

Start both with:

```bash
docker compose up -d --build
curl localhost:8080/status
```

The database starts with the `mobilitydb` extension (which includes PostGIS) and empty schemas `raw`, `ref`, `silver`, `dq`, `mob` and `dw`.

> **Note:** Your instructor may also run a shared simulator. Use it for the graded ingestion run (Milestone 1) because it injects data-quality faults. Use your local copy for development.

### 3.2 The position stream

Connect any WebSocket client to `/ws/positions`. A frame arrives every 250 ms. It contains only the buses whose tracker reported in that tick:

```json
{ "manifests": {}, "events": {},
  "positions": { "100831": { "bId": 100831, "st": 1794215460440, "dt": 1794215459940,
                             "lt": 21.342449, "ln": 39.952489, "sp": 25.0, "ang": 139 } } }
```

| Field | Meaning |
|---|---|
| `bId` | Bus id. Matches `bId` in `/buses` and `bus_id` in `buses.csv` |
| `st` | Server send time, Unix epoch milliseconds (wall clock) |
| `dt` | Device time when the position was taken, Unix epoch milliseconds (wall clock) |
| `lt`, `ln` | Latitude and longitude, WGS84 degrees |
| `sp` | Speed in km/h |
| `ang` | Heading in degrees, 0–359 |

Each bus reports independently, on average every 5 seconds, with random jitter. `manifests` and `events` are always empty. Expect about `activeBuses / 5` records per second, which is several hundred per second for the full fleet.

### 3.3 Simulated time

Plans last hours, so the simulator runs faster than real time. Read `windowStart` (epoch ms) and `speedFactor` from `GET /status`. Convert any device time to simulated time with:

```text
sim_ms = windowStart + (dt - windowStart) * speedFactor
```

All plan analysis (on-time arrival, dwell, speed) must use simulated time.

The feed runs **once**. When the plans' window is over and every bus is back at its parking area, the run ends: `/status` shows `"running": false` and `"finished": true`, and frames arrive with an empty `positions` map. A few late records can still arrive just after the end. Your ingester should notice the end and stop cleanly, or keep waiting without errors.

On your local simulator you can start the feed again with `POST /simulator/start`. Each new run increases `runs` in `/status`, gets a new `windowStart`, and starts every bus again from its parking. Frames do not carry the run number, so log `runs`, `windowStart` and `speedFactor` from `/status`, and give each record the run whose `windowStart` is the latest one at or before the record's `dt`. Use that run's `windowStart` and `speedFactor` in the formula.

### 3.4 The REST API

| Route | Method | Returns |
|---|---|---|
| `/health` | GET | `{ "ok": true }` |
| `/status` | GET | Running flag, `simNow`, `windowStart`, `windowEnd`, `speedFactor`, `activeBuses`, `runs`, reporting statistics |
| `/buses` | GET | `{ total, offset, limit, items }`. Filters: `planId`, `company`, `carrier`, `office`. Paging: `limit` (≤ 5000), `offset` |
| `/buses/{id}` | GET | One bus, by numeric `bId` or by key `planId:index` |
| `/data` | GET | Load summary: plans loaded and dropped, route statistics |

Your local simulator also accepts `PUT /config`, `POST /simulator/start` and `POST /simulator/stop`, which you can use to restart the feed, change settings or filter the fleet while you develop. The shared instance is read-only: these requests return `403` there.

A bus record links each tracker to its plan:

```json
{ "busId": "b74f746e-8930-4836-9b89-02abb3557dc6:3", "bId": 100084, "plate": "BUS-100084",
  "seats": 49, "category": "COATCH", "carrier": "Carrier 15 Transport Co.", "company": "شركة أ",
  "planId": "b74f746e-8930-4836-9b89-02abb3557dc6", "ownerOfficeNumber": "124",
  "planType": "تصعيد تروية", "phase": "فترة اولى", "transportType": "تقليدي رد",
  "trips": 1, "synthetic": false }
```

### 3.5 Reference data (folder `data/`)

| File | Rows | Contents |
|---|---|---|
| `plans.csv` | 57 | One row per transport plan, 26 columns. Geometry columns are WKT in WGS84 (SRID 4326) |
| `buses.csv` | 2,090 | One row per bus: company, carrier code and name, plate, category, seats |

Key `plans.csv` columns:

| Column | Meaning |
|---|---|
| `plan_id`, `owner_company_name`, `owner_office_number` | Plan identity and owner |
| `plan_type_name`, `period`, `transport_type_name` | Plan type (e.g. افاضة), phase, and trip pattern. Every plan in this data is تقليدي رد: each bus makes one trip, from the pickup to the drop-off |
| `number_of_buses`, `allocated_haj` | Planned fleet size and pilgrims |
| `timing_start_at`, `timing_start_at_hijri`, `timing_end_at`, `timing_end_at_hijri` | Approved time window: time of day plus Hijri day of the month. This edition's questions do not use it |
| `get_parking_geom`, `set_parking_geom` | Pickup and return parking areas (MULTIPOLYGON) |
| `start_point_geom` | Pickup point, where buses stop to board pilgrims |
| `entrance_polygon`, `entrance_point_geom`, `entrance_name` | The approved entrance gate |
| `end_geom` | Drop-off area; buses stop in its middle |
| `path_geom`, `internal_path` | The **approved** route to the entrance and inside the holy site (LINESTRING) |
| `get_parking_name`, `set_parking_name`, `start_point_name`, `entrance_name`, `end_point_name` | Names of the parking areas, camp, entrance and drop-off |
| `updated_at` | When the plan was issued |

### 3.6 What the buses do

The buses do not always follow their plan, just as in real operations. In every run some buses never leave their parking and some leave late. Traffic builds up near the entrance gates when many buses arrive together, so buses slow down there and close up on each other. You will see this in your speed results (Milestone 4): queuing near the gates is a large part of why some plans are slow.

## 4. Milestones

### Milestone 1: Ingestion (days 1–4)

Build a Python ingester and load the reference data.

1. Write a WebSocket consumer (for example with `websockets` and `psycopg`). It must:
   - flatten each frame's `positions` map into rows;
   - insert in micro-batches (every 1–2 seconds or every N rows) using `COPY` or batched `INSERT`;
   - keep the original JSON of each record in a `jsonb` column;
   - reconnect automatically with exponential backoff, and log disconnects;
   - poll `/status` every minute into `raw.sim_status` (you need every run's `windowStart`; see 3.3);
   - write one row per batch to `raw.load_audit` (batch time, rows, first and last `st`).
2. Load `plans.csv` and `buses.csv` into `ref` tables. Convert WKT with `ST_GeomFromText(col, 4326)`.
3. Page through `/buses` (5,000 per page) to build the bus-to-plan bridge table.
4. Run the ingester against the shared simulator for its **whole feed**, from the first record to the end of the run (about 2 hours). It must run unattended.

Starting point for the raw table (you may extend it):

```sql
CREATE TABLE raw.position (
    position_id  bigserial PRIMARY KEY,
    b_id         bigint,
    st           bigint,
    dt           bigint,
    lt           double precision,
    ln           double precision,
    sp           real,
    ang          smallint,
    run_no       integer,
    payload      jsonb NOT NULL,
    ingested_at  timestamptz NOT NULL DEFAULT now()
);
```

> **Deliverable:** Ingester source code, DDL, a row-count report (records per minute compared with `activeBuses / 5`), and the load-audit table.

### Milestone 2: Relational model and data quality (days 5–8)

1. Design a **normalized (3NF) schema** for the reference data: company, office, carrier, bus, plan, plan type, transport type, zone (parking, pickup, entrance and drop-off areas, deduplicated because many plans share them) and bus-plan assignment. Use primary keys, foreign keys, `NOT NULL` and `CHECK` constraints. Draw an ER diagram.
2. Write SQL that moves raw rows to `silver.position` or to `dq.rejected_position(position_id, reason)`. Your rules must catch at least:
   - exact duplicates and repeated `(b_id, dt)`;
   - missing fields, coordinates out of range, and `(0, 0)` positions;
   - records that arrive late (`st − dt` far above normal) or out of order for a bus;
   - impossible jumps: the distance to the previous position divided by the time gap is above a speed you justify (use `LAG` and `ST_DistanceSphere`);
   - unknown bus ids (not in `/buses`);
   - devices with a skewed clock.
3. Add `run_no` and a `sim_ts timestamptz` column, computed as described in 3.3.
4. Build a view `dq.summary` with counts per rule per hour.

```sql
-- Example: implied speed between consecutive reports of the same bus.
-- Use simulated time: with wall-clock dt every speed is speedFactor times too high.
SELECT b_id, sim_ts,
       ST_DistanceSphere(geom, LAG(geom) OVER w) /
       NULLIF(EXTRACT(EPOCH FROM sim_ts - LAG(sim_ts) OVER w), 0) * 3.6 AS implied_kmh
FROM   silver.position
WINDOW w AS (PARTITION BY b_id, run_no ORDER BY sim_ts);
```

> **Deliverable:** DDL with constraints, ER diagram, data-quality SQL and a one-page data-quality report. Your rejected rows are compared with the simulator's record of the faults it injected.

### Milestone 3: Trajectories and zone events (days 9–13)

1. **Trajectories.** Build one MobilityDB trajectory per bus per run. Work in a metric projection (UTM zone 37N, EPSG:32637) so distances are in meters:

```sql
CREATE TABLE mob.bus_run AS
SELECT b_id, run_no,
       transform(
         tgeompointSeq(array_agg(tgeompoint(geom, sim_ts) ORDER BY sim_ts)),
         32637) AS traj
FROM   silver.position
GROUP  BY b_id, run_no;

CREATE INDEX ON mob.bus_run USING gist (traj);
```

   `tgeompointSeq` needs strictly increasing timestamps. Make sure your silver layer guarantees this.

   A sequence joins consecutive points with straight lines, even across a long gap when a tracker went silent. Consider splitting the trajectory at long gaps with `tgeompointSeqSetGaps` and explain the threshold you chose.

2. **Zone events.** For each bus and zone (parking, pickup, entrance, drop-off), find when the bus was inside:

```sql
-- Join each bus only to its own plan's zones: every bus with every zone is very slow.
-- ref.plan_zone links plans to the shared (deduplicated) zones from Milestone 2.
SELECT r.b_id, r.run_no, z.zone_id, pz.role,
       whenTrue(tIntersects(r.traj, ST_Buffer(z.geom_utm, 30))) AS periods_inside  -- within 30 m
FROM   mob.bus_run r
JOIN   ref.bus_plan  bp ON bp.b_id = r.b_id
JOIN   ref.plan_zone pz ON pz.plan_id = bp.plan_id
JOIN   ref.zone      z  ON z.zone_id = pz.zone_id
WHERE  eDwithin(r.traj, z.geom_utm, 30);
```

   `tDwithin` accepts only point geometries, so buffer the zone and use `tIntersects`. Turn each period of the resulting `tstzspanset` into enter time, exit time and dwell (`spans`, `lower`, `upper`, `duration`).

   Buses stop at the plan's key points: the pickup point (`start_point_geom`), the gate point, and the middle of the drop-off and parking areas. Build each zone so that it contains its key point. Some drop-off and parking key points lie a little outside their polygon, so add a margin round the key point, for example 50 m.

> **Deliverable:** Trajectory and zone-event SQL.

### Milestone 4: Analytics and report (days 14–15)

Answer two questions:

1. **Bus speed.** One view on top of your trajectory table. For each bus, report the distance it drove and its average speed with the query below. Then give the average speed per plan and name the five slowest plans. Use your zone visits to explain why they are slow: where did their buses spend their time?

```sql
SELECT b_id, run_no,
       round((twAvg(speed(traj)) * 3.6)::numeric, 1) AS avg_kmh,
       round((length(traj) / 1000)::numeric, 1)       AS km
FROM   mob.bus_run;
```

2. **Indexes and query performance.** Measure what an index changes. Take three queries on `silver.position`:
   - the reports of one bus in one run, in time order;
   - the buses that reported within 200 m of one entrance gate (a spatial query in meters, for example `ST_DWithin(ST_Transform(geom, 32637), gate_utm, 200)`);
   - the number of reports per bus with a speed above 5 km/h.

   Run each query with `EXPLAIN (ANALYZE, BUFFERS)` without an index. Check first which indexes already exist (`\di silver.*` in psql): a `PRIMARY KEY` or `UNIQUE` constraint creates one, so drop it for the measurement or measure inside a transaction that you roll back. Then create the index that should help it (a B-tree for the first and third, a GiST index for the second; an index on an expression must use the same expression as the query) and run the query again. For each query, report the plan (Seq Scan, Index Scan, Bitmap Heap Scan, ...), the execution time (the median of 5 runs, after one warm-up run), the shared buffers read, how long the index took to build and its size (`pg_relation_size`). One of the three indexes does not help: explain why, and what every index costs when the ingester inserts rows.

Write a report of at most 6 pages and give a 10-minute demo. The report covers the architecture diagram, the schema decisions, data-quality findings, the answers to the two questions with one chart or table each, and a reflection: what would change if this ran in real time for the whole Hajj, and how you handled late data and the gap between wall-clock and simulated time.

> **Deliverable:** Analytics SQL, the report (PDF) and the demo.

## 5. Submission structure

Submit one Git repository per team:

```text
README.md            how to run everything, in order
ingest/              Python ingester (requirements.txt included)
sql/ddl/             schemas, tables, constraints
sql/transform/       raw → silver → mob
sql/analytics/       one file per question
docs/                ER diagram, report.pdf
```

## 6. Grading

| Component | Points | What we look for |
|---|---|---|
| Ingestion | 25 | Captures the whole feed unattended, reconnects, batching, audit table, raw payload kept |
| Relational schema | 15 | 3NF, keys, constraints, ER diagram matches the DDL |
| Data quality | 20 | Every fault type caught, few false positives, clear report |
| Trajectories and zone events | 20 | Correct MobilityDB usage, metric projection, a justified way of handling long gaps, zone visits for every bus |
| Analytics | 15 | Bus speed: distance and speed per bus and per plan correct, the five slowest plans explained with the zone visits. Indexes: fair measurements (same query, warm cache, median of 5), plans read correctly, the index that does not help explained |
| Report and demo | 5 | Clear, honest, well-argued |
| **Total** | **100** | |

## 7. Hints and rules

- **Arabic text.** Company names, plan types and place names are in Arabic. Keep everything UTF-8 (`client_encoding = UTF8`), and use `encoding="utf-8"` when reading the CSVs in Python.
- **Degrees vs meters.** Distances in SRID 4326 are in degrees. Transform to EPSG:32637 or use `geography` / `ST_DistanceSphere` for meters.
- **Large polygons.** Index geometry columns with GiST, and transform reference geometries once into stored columns.
- **Start small.** Filter to one company while developing: `curl -X POST localhost:8080/simulator/start -H 'content-type: application/json' -d '{"filter":{"companies":["شركة أ"]}}'`
- **MobilityDB documentation:** https://mobilitydb.github.io/MobilityDB/master/
- **Academic integrity.** You may use any documentation and AI assistants, but every team member must be able to explain every line you submit. State in your README which tools you used and for what.
