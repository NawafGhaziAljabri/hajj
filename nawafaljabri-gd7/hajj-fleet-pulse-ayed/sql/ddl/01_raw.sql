-- =====================================================================
-- Milestone 1 · Raw layer
-- Everything the ingester writes. Nothing here is cleaned: raw keeps
-- exactly what the simulator sent, so every later step can be re-run.
-- =====================================================================
SET client_encoding = 'UTF8';
CREATE SCHEMA IF NOT EXISTS raw;

-- One row per GPS record received over the WebSocket.
-- Typed columns are a convenience copy; payload is the source of truth.
CREATE TABLE IF NOT EXISTS raw.position (
    position_id  bigserial PRIMARY KEY,
    b_id         bigint,
    st           bigint,             -- server send time, epoch ms (wall clock)
    dt           bigint,             -- device time, epoch ms (wall clock)
    lt           double precision,
    ln           double precision,
    sp           real,
    ang          smallint,
    run_no       integer,            -- filled by sql/transform/20_raw_to_silver.sql
    frame_key    text,               -- the key of the record inside the frame's positions map
    batch_id     bigint,             -- -> raw.load_audit
    payload      jsonb       NOT NULL,
    ingested_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS position_batch_idx ON raw.position (batch_id);

-- One row per /status poll (every minute). Needed to know every run's
-- windowStart and speedFactor (handout section 3.3).
CREATE TABLE IF NOT EXISTS raw.sim_status (
    status_id     bigserial PRIMARY KEY,
    polled_at     timestamptz NOT NULL DEFAULT now(),
    running       boolean,
    finished      boolean,
    runs          integer,
    window_start  bigint,
    window_end    bigint,
    run_end       bigint,
    sim_now       bigint,
    speed_factor  double precision,
    active_buses  integer,
    payload       jsonb NOT NULL
);

-- One row per micro-batch written to raw.position.
CREATE TABLE IF NOT EXISTS raw.load_audit (
    batch_id      bigserial PRIMARY KEY,
    batch_at      timestamptz NOT NULL DEFAULT now(),
    rows_loaded   integer     NOT NULL CHECK (rows_loaded >= 0),
    frames        integer     NOT NULL CHECK (frames >= 0),
    first_st      bigint,
    last_st       bigint,
    min_dt        bigint,
    max_dt        bigint,
    write_ms      double precision,      -- time spent in COPY + commit
    connection_no integer                -- which WebSocket connection delivered it
);

-- Connection log: connects, disconnects, retries, end of feed.
CREATE TABLE IF NOT EXISTS raw.ingest_event (
    event_id      bigserial PRIMARY KEY,
    event_at      timestamptz NOT NULL DEFAULT now(),
    event         text NOT NULL,      -- connected | disconnected | retry | feed_finished | stopped | db_error
    connection_no integer,
    detail        text
);

-- One row per run, from the status polls. A run is identified by its
-- windowStart (the simulator's own "runs" counter restarts at 1 if the
-- simulator process is restarted, so we number runs by windowStart).
CREATE OR REPLACE VIEW raw.sim_run AS
SELECT row_number() OVER (ORDER BY window_start)::int AS run_no,
       window_start, window_end, run_end, speed_factor, sim_runs_counter,
       first_seen, last_seen, seen_finished
FROM (SELECT window_start,
             max(window_end)                                       AS window_end,
             max(run_end)                                          AS run_end,
             (array_agg(speed_factor ORDER BY polled_at DESC))[1]  AS speed_factor,
             max(runs)                                             AS sim_runs_counter,
             min(polled_at)                                        AS first_seen,
             max(polled_at)                                        AS last_seen,
             bool_or(finished)                                     AS seen_finished
      FROM raw.sim_status
      WHERE window_start IS NOT NULL
      GROUP BY window_start) r;
