# Hajj Fleet Pulse - bus tracking data platform

CEN2901 Data Engineering · Umm Al-Qura University · Term 481

**Team**

Name	                   ID
Moutaz Ayman Al-Ghamdi-	446004121
Mohammed Bajubair	-445005626
Alghazi Wessam Suruji-	44512076
Meshari Aburuzaiza-	445004924
Nawaf Aljabri	-44510031
```
GPS stream (WebSocket) -> ingest/ingester.py -> raw -> silver (+ dq) -> mob (MobilityDB) -> dw (analytics)
```

| Folder | What is in it |
|---|---|
| `ingest/` | `ingester.py` (WebSocket -> `raw`), `load_reference.py` (CSV files + `GET /buses` -> `ref` staging), `requirements.txt` |
| `sql/ddl/` | `01_raw.sql`, `02_ref.sql` (3NF reference model), `03_silver_dq.sql` |
| `sql/transform/` | `10_ref_populate.sql`, `20_raw_to_silver.sql` (+ `21_dq_views.sql`), `30_trajectories.sql`, `31_zone_events.sql`, `32_plan_compliance.sql` |
| `sql/analytics/` | `m1_row_count_report.sql`, `q1_bus_speed.sql`, `q2_indexes.sql` |
| `tools/` | `bench_indexes.py` (Q2 measurements), `compare_faults.py` (check DQ against the simulator's fault log), `peek.py` |
| `docs/` | `report.pdf`, ER diagram, schema decisions, data-quality report, `results/` (outputs of our run) |
| `simulator/`, `data/`, `docker-compose.yml` | the course kit (unchanged) - see `KIT_README.md` |

## How to run everything, in order

### 0. Start the stack (once)

```bash
docker compose up -d --build
curl localhost:8080/status
pip install -r ingest/requirements.txt
export DATABASE_URL=postgresql://student:student@localhost:5432/transit
```

### 1. Create the tables

```bash
psql "$DATABASE_URL" -f sql/ddl/01_raw.sql
psql "$DATABASE_URL" -f sql/ddl/02_ref.sql
psql "$DATABASE_URL" -f sql/ddl/03_silver_dq.sql
```

### 2. Reference data (Milestone 1, steps 2-3)

```bash
python ingest/load_reference.py                       # local simulator for /buses
# shared simulator: python ingest/load_reference.py --base http://HOST:8080 --token TOKEN
psql "$DATABASE_URL" -f sql/transform/10_ref_populate.sql
```

`10_ref_populate.sql` rebuilds the reference model; because `silver.position` has a foreign key to
`ref.bus`, re-running it later also empties silver - just run `./run_pipeline.sh` again afterwards.

### 3. Ingest the feed (Milestone 1, step 4)

Start it **before** the feed starts and leave it alone. It stops by itself after the run
has finished plus 6 minutes for late records.

```bash
# graded run on the shared simulator (URL and token from the instructor)
nohup python ingest/ingester.py --base http://HOST:8080 --token TOKEN > ingest.out 2>&1 &

# development on the local simulator (never stops; restart the feed with POST /simulator/start)
python ingest/ingester.py --keep-waiting
```

Run it on a machine that will not sleep (disable sleep, or use a lab PC / server). Check it with
`tail -f ingest.log` and `psql "$DATABASE_URL" -c "select count(*) from raw.position"`.

| Option | Default | Meaning |
|---|---|---|
| `--flush-sec` / `--batch-rows` | 1.5 s / 2000 | micro-batch size (COPY) |
| `--status-sec` | 60 | `/status` poll interval -> `raw.sim_status` |
| `--grace-sec` | 360 | keep reading after the feed ends (late records are up to 300 s late) |
| `--max-backoff` | 60 | reconnect backoff 1, 2, 4 ... 60 s |

### 4. The batch pipeline (Milestones 2-4)

```bash
./run_pipeline.sh                 # needs psql installed on your machine
bash run_pipeline_docker.sh       # Windows / no psql: runs psql inside the db container
```

**Windows (Git Bash) notes:** Git Bash rewrites arguments that start with `/` into Windows paths,
so `SIM_CONFIG_FILE=/config/course.json docker compose up -d sim` breaks the simulator. Put settings in
a `.env` file instead (`echo "SIM_CONFIG_FILE=/config/course.json" > .env`). Use `py` instead of
`python` if `python` opens the Microsoft Store.

Order: `20_raw_to_silver.sql` -> `30_trajectories.sql` -> `31_zone_events.sql` ->
`32_plan_compliance.sql` -> `sql/analytics/*` -> `tools/bench_indexes.py`.
Outputs are written to `docs/`. Every SQL step is a full rebuild, so it can be re-run at any time.

Thresholds can be changed without editing the files, e.g.
`psql "$DATABASE_URL" -v max_kmh=120 -v skew_action=reject -f sql/transform/20_raw_to_silver.sql`.

### 5. Practising data quality locally

```bash
SIM_CONFIG_FILE=/config/course.json docker compose up -d sim   # simulator with injected faults
# ... ingest a run, run 20_raw_to_silver.sql, then:
python tools/compare_faults.py --faults logs/faults.jsonl
```

`compare_faults.py` shows, per fault type, how many injected faults we caught and how many rows we
rejected that were not faults (false positives). This is the same comparison the instructor makes.

## Design in one paragraph each

**Ingestion.** Two asyncio tasks share a buffer: the reader never waits for the database, and the
writer flushes every 1.5 s with `COPY`. Each batch is one transaction that also writes its
`raw.load_audit` row, so the audit always matches `raw.position`. If the database is down, the batch
stays in memory and is retried (nothing is dropped). WebSocket disconnects are logged to
`raw.ingest_event` and retried with exponential backoff. The original JSON of every record is kept in
`payload`; malformed values become NULL in the typed columns and are rejected later, never lost.

**Data quality.** Every raw row goes to exactly one of `silver.position` or `dq.rejected_position`, with
the first rule it fails (`dq.rule` lists the order). Device clock skew is measured per bus and run as
the median of `st - dt` against the fleet median; by default the offset is *corrected* (the positions
are good, only the clock is wrong) and the device is listed in `dq.clock_skew_device`. Run with
`-v skew_action=reject` to reject those records instead. Dropouts have no record to reject; they are
listed in `dq.tracker_gap` and used to split trajectories. Details and thresholds:
`docs/data_quality_report.md`.

**Trajectories.** One `tgeompoint` per bus and run in EPSG:32637, split with `tgeompointSeqSetGaps` at gaps
longer than 30 s of wall time (x speedFactor in simulated time), so silent periods are not drawn as
straight lines.

## Tools used

The first version of the code, the SQL and the report was drafted with an AI assistant (Claude).
The team ran every step, found and fixed the problems that came up (Windows setup, run detection,
zone-visit rules) and checked the results against the simulator's fault log. Every member can explain
every file. <!-- edit this paragraph so it matches what your team actually did -->

## Results of our run (15 Dec 2026)

Local simulator with the course fault profile (`.env`: `SIM_CONFIG_FILE=/config/course.json`,
`SIM_AUTOSTART=false`), full fleet, speedFactor 10, PostgreSQL 17 + PostGIS 3.5 + MobilityDB 1.3.
The ingester was started before the feed. Full results: `docs/results/` and `docs/report.pdf`.

| Part | Result |
|---|---|
| Ingestion | 154,058 of 154,058 records the simulator sent; 690 batches; audit = raw; 0 disconnects |
| Data quality | 149,796 clean, 4,262 rejected, 0 unaccounted; 100 % recall for every fault type; 1 false positive |
| Trajectories | 2,044 trajectories, 45 split at tracker gaps, 12,586 zone visits |
| Plan compliance | no-show 46/46, late departure 126/130 (1 false alarm), wrong entrance 17/36 (8 false alarms) |
| Q1 bus speed | fleet 30.5 km/h; five slowest plans 16.9-22.1 km/h, all short (15-18 km) trips |
| Q2 indexes | A 5.69 -> 0.11 ms, B 101 -> 19 ms, C no change (95.3 % of rows have sp > 5) |

Rehearsals before that run also tested a 15 s simulator outage (reconnected after 1, 2, 4, 8 s, no lost
batch) and the automatic stop after the feed ends.
