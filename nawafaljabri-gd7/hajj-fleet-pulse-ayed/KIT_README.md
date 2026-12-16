# Hajj Fleet Pulse: student kit

This folder contains everything you need for the project. The full specification is in [ASSIGNMENT.md](ASSIGNMENT.md); `Hajj-Fleet-Pulse-Handout.pdf` is the same document as a PDF.

## Contents

| Path | What it is |
|---|---|
| `ASSIGNMENT.md`, `Hajj-Fleet-Pulse-Handout.pdf` | The project specification |
| `docker-compose.yml` | Starts the simulator (`sim`) and the database (`db`) |
| `simulator/` | Source code of the bus simulator. You may read it, but do not change it for graded work |
| `data/` | Reference data: `plans.csv` (with plan versions for the optional SCD Type 2 extension), `buses.csv` and `directions-cache.json` (road routes the simulator uses for legs without an approved route) |
| `sql/00-init.sql` | Runs once when the database is created: MobilityDB extension and empty schemas |
| `tools/peek.py` | A small script that checks the stream is working |

## Requirements

- Docker Desktop (or Docker Engine with the Compose plugin), with at least 4 GB of memory for Docker.
- Python 3.11 or newer for your ingester.
- A SQL client such as `psql`, DBeaver or pgAdmin.

On Apple Silicon Macs the database image runs under emulation. It works, but heavy queries are slower. Filter the simulator to one company while you develop (see below).

## Quick start

```bash
docker compose up -d --build
curl localhost:8080/status
```

Check the stream (needs `pip install websockets`):

```bash
python tools/peek.py --seconds 10
```

Connect to the database:

```bash
psql postgresql://student:student@localhost:5432/transit
```

The `data/` folder is mounted read-only in the database container at `/data`, so you can load the CSVs with `COPY ... FROM '/data/plans.csv'`.

Stop everything with `docker compose down`. Add `-v` to also delete the database volume and start from an empty database next time.

## Simulator settings

The defaults suit the project: 10× simulated speed and one report per bus every 5 seconds on average. You can change settings in a `.env` file next to `docker-compose.yml`, then run `docker compose up -d` again:

```
SIM_SPEED_FACTOR=10
REPORT_MEAN_SEC=5
REPORT_SEED=2901
```

You can also change most settings at runtime with `PUT /config`, or restart a run on a subset of plans with `POST /simulator/start` (see section 3.4 and the hints in the specification). Runtime changes are lost when the container restarts.

### Practising with data-quality faults

Your local simulator sends clean data by default. To practise the data-quality milestone, start it with the course fault profile, which injects duplicates, late and out-of-order records, GPS jumps, nulls and the other fault types at low rates:

```bash
SIM_CONFIG_FILE=/config/course.json docker compose up -d sim
```

The graded ingestion run uses your instructor's shared simulator, with its own fault settings. Your instructor gives you its URL and access token. Pass the token as `?token=<token>` on the WebSocket URL or as an `Authorization: Bearer <token>` header. The shared instance is read-only: `PUT /config` and `/simulator/*` return `403` there.

## Troubleshooting

| Problem | Fix |
|---|---|
| Port 5432 or 8080 already in use | Stop the local PostgreSQL or other service using it, or change the left-hand port in `docker-compose.yml` |
| `/status` shows `activeBuses: 0` | The run has not started yet, or it has finished (`"finished": true`). The feed runs once; start it again with `curl -X POST localhost:8080/simulator/start -H 'content-type: application/json' -d '{}'`. Check `docker compose logs sim` |
| The database has no `mobilitydb` extension | The init script runs only on an empty volume. Run `docker compose down -v` and start again |
| Arabic text looks garbled | Use UTF-8 everywhere: `SET client_encoding = 'UTF8';` and `encoding="utf-8"` in Python |
