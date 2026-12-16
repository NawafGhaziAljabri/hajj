-- =====================================================================
-- Milestone 2 · raw.position -> silver.position | dq.rejected_position
--
--   psql "$DATABASE_URL" -f sql/transform/20_raw_to_silver.sql
--   psql ... -v max_kmh=120 -v skew_action=reject -f ...      (override a setting)
--
-- Full rebuild: every run of this script recomputes silver and dq from raw.
-- Each raw row gets the FIRST rule it fails (order in dq.rule) or goes to silver.
--
-- Thresholds (justified in docs/data_quality_report.md):
--   delay_ms    2000   normal st - dt is exactly 500 ms for every record of a
--                      healthy device; 2 s is 4x that and far below the
--                      smallest re-send delay we observed (~7 s)
--   late_ms    30000   "late" = more than 30 s; between 2 s and 30 s we call it
--                      out_of_order (held back and re-sent after newer reports)
--   skew_ms    30000   a device whose MEDIAN lag differs from the fleet median
--                      by more than 30 s has a wrong clock (a constant offset)
--   max_kmh      150   implied speed limit for a jump (buses average ~25 km/h,
--                      the fastest clean reports are well below 120 km/h)
--   excess_m     500   a segment is also impossible when it is > 500 m longer than
--                      the bus could drive at its own reported speed
--   skew_action correct | reject   what to do with a skewed device's records
-- =====================================================================
\set ON_ERROR_STOP on
SET client_encoding = 'UTF8';
\if :{?delay_ms}    \else \set delay_ms 2000      \endif
\if :{?late_ms}     \else \set late_ms 30000      \endif
\if :{?skew_ms}     \else \set skew_ms 30000      \endif
\if :{?max_kmh}     \else \set max_kmh 150        \endif
\if :{?skew_action} \else \set skew_action correct \endif
\if :{?min_skew_n}  \else \set min_skew_n 5       \endif
\if :{?excess_m}    \else \set excess_m 500       \endif

\echo '== step 0: assign every raw record to a run (latest windowStart at or before dt)'
-- Fallback to st when dt is missing or earlier than every windowStart
-- (a device whose clock runs behind can report a dt before the run started).
UPDATE raw.position p
SET run_no = coalesce(
        (SELECT r.run_no FROM raw.sim_run r WHERE r.window_start <= p.dt ORDER BY r.window_start DESC LIMIT 1),
        (SELECT r.run_no FROM raw.sim_run r WHERE r.window_start <= p.st ORDER BY r.window_start DESC LIMIT 1))
WHERE p.run_no IS NULL;

\echo '== step 1: working copy'
DROP TABLE IF EXISTS dq.work CASCADE;   -- dq.summary_sim_hour is recreated in step 9
CREATE UNLOGGED TABLE dq.work AS
SELECT p.position_id, p.b_id, p.st, p.dt, p.lt, p.ln, p.sp, p.ang, p.run_no,
       NULL::text  AS reason,
       NULL::jsonb AS detail,
       0::bigint   AS clock_offset_ms,
       p.dt        AS dt_c          -- device time after clock correction
FROM raw.position p;
-- (rows that arrive while this script runs are left for the next run)
ALTER TABLE dq.work ADD PRIMARY KEY (position_id);
ANALYZE dq.work;

\echo '== step 2: record-level rules'
UPDATE dq.work SET reason = 'missing_field'
WHERE b_id IS NULL OR st IS NULL OR dt IS NULL OR lt IS NULL OR ln IS NULL OR sp IS NULL OR ang IS NULL
   OR lt = 'NaN' OR ln = 'NaN' OR sp = 'NaN';

UPDATE dq.work SET reason = 'out_of_range'
WHERE reason IS NULL
  AND (lt NOT BETWEEN -90 AND 90 OR ln NOT BETWEEN -180 AND 180
       OR sp < 0 OR sp > 250 OR ang NOT BETWEEN 0 AND 359);

UPDATE dq.work SET reason = 'zero_position'
WHERE reason IS NULL AND abs(lt) < 1e-6 AND abs(ln) < 1e-6;

-- service area: bounding box of every plan geometry, widened by 0.2 degrees (~20 km)
WITH box AS (
    SELECT ST_XMin(e) - 0.2 AS x0, ST_XMax(e) + 0.2 AS x1, ST_YMin(e) - 0.2 AS y0, ST_YMax(e) + 0.2 AS y1
    FROM (SELECT ST_Extent(geom)::box2d AS e FROM ref.zone) z)
UPDATE dq.work w SET reason = 'out_of_area',
       detail = jsonb_build_object('lt', w.lt, 'ln', w.ln)
FROM box
WHERE w.reason IS NULL AND (w.ln NOT BETWEEN box.x0 AND box.x1 OR w.lt NOT BETWEEN box.y0 AND box.y1);

UPDATE dq.work w SET reason = 'unknown_bus'
WHERE reason IS NULL AND NOT EXISTS (SELECT 1 FROM ref.bus b WHERE b.b_id = w.b_id);

UPDATE dq.work SET reason = 'no_run' WHERE reason IS NULL AND run_no IS NULL;

\echo '== step 3: duplicates (the first arrival is kept)'
WITH d AS (
    SELECT position_id, first_value(position_id) OVER w AS first_id, row_number() OVER w AS rn
    FROM dq.work WHERE reason IS NULL
    WINDOW w AS (PARTITION BY b_id, st, dt, lt, ln, sp, ang ORDER BY position_id))
UPDATE dq.work w SET reason = 'exact_duplicate', detail = jsonb_build_object('duplicate_of', d.first_id)
FROM d WHERE d.position_id = w.position_id AND d.rn > 1;

WITH d AS (
    SELECT position_id, first_value(position_id) OVER w AS first_id, row_number() OVER w AS rn
    FROM dq.work WHERE reason IS NULL
    WINDOW w AS (PARTITION BY b_id, dt ORDER BY st, position_id))
UPDATE dq.work w SET reason = 'duplicate_bdt', detail = jsonb_build_object('duplicate_of', d.first_id)
FROM d WHERE d.position_id = w.position_id AND d.rn > 1;

\echo '== step 4: device clock skew'
-- A healthy device: st - dt = network/processing lag (constant ~500 ms here).
-- A skewed device: the SAME lag plus a constant offset on every record.
-- The median is robust: the few late/out-of-order records do not move it.
TRUNCATE dq.clock_skew_device;
WITH fleet AS (
    SELECT percentile_disc(0.5) WITHIN GROUP (ORDER BY st - dt) AS lag FROM dq.work WHERE reason IS NULL),
dev AS (
    SELECT b_id, run_no, count(*) AS n,
           percentile_disc(0.5) WITHIN GROUP (ORDER BY st - dt) AS lag
    FROM dq.work WHERE reason IS NULL GROUP BY b_id, run_no)
INSERT INTO dq.clock_skew_device (b_id, run_no, n_records, median_lag_ms, fleet_lag_ms, offset_ms, action)
SELECT dev.b_id, dev.run_no, dev.n, dev.lag, fleet.lag, dev.lag - fleet.lag, :'skew_action'
FROM dev, fleet
WHERE dev.n >= :min_skew_n AND abs(dev.lag - fleet.lag) > :skew_ms;

UPDATE dq.work w
SET clock_offset_ms = s.offset_ms,
    dt_c            = w.dt + s.offset_ms,     -- e.g. clock 90 s behind: dt + 90 000
    reason          = CASE WHEN :'skew_action' = 'reject' THEN 'clock_skew' END,
    detail          = jsonb_build_object('offset_ms', s.offset_ms)
FROM dq.clock_skew_device s
WHERE w.reason IS NULL AND w.b_id = s.b_id AND w.run_no = s.run_no;

-- A record whose device time is AHEAD of the server's send time cannot be right.
-- (Devices with enough records were corrected above; this catches the rest,
-- e.g. a skewed bus with fewer than min_skew_n reports.)
UPDATE dq.work SET reason = 'clock_skew', detail = coalesce(detail, '{}') || jsonb_build_object('lag_ms', st - dt_c)
WHERE reason IS NULL AND st - dt_c < -:delay_ms;

\echo '== step 5: late and out-of-order arrivals'
UPDATE dq.work SET reason = 'late', detail = coalesce(detail, '{}') || jsonb_build_object('lag_ms', st - dt_c)
WHERE reason IS NULL AND st - dt_c > :late_ms;

-- arrival order = (st, position_id). A record is out of order when a newer
-- report of the same bus arrived before it, or when it was held back > delay_ms.
WITH o AS (
    SELECT position_id, st - dt_c AS lag,
           max(dt_c) OVER (PARTITION BY b_id, run_no ORDER BY st, position_id
                           ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS newest_before
    FROM dq.work WHERE reason IS NULL)
UPDATE dq.work w SET reason = 'out_of_order',
       detail = coalesce(w.detail, '{}') || jsonb_build_object('lag_ms', o.lag, 'newest_before', o.newest_before)
FROM o
WHERE o.position_id = w.position_id AND (o.newest_before >= w.dt_c OR o.lag > :delay_ms);

\echo '== step 6: simulated time'
ALTER TABLE dq.work ADD COLUMN sim_ts timestamptz;
UPDATE dq.work w
SET sim_ts = to_timestamp((r.window_start + (w.dt_c - r.window_start) * r.speed_factor) / 1000.0)
FROM raw.sim_run r
WHERE w.reason IS NULL AND r.run_no = w.run_no;

\echo '== step 7: impossible jumps'
-- A GPS jump is ONE point that is far away from BOTH neighbours (an out-and-back spike).
-- A segment between two consecutive reports is impossible when
--   * its implied speed (distance / SIMULATED time) is above max_kmh, or
--   * the bus would have had to drive more than excess_m metres further than
--     its own reported speed allows: distance - max(sp of both ends) x time > excess_m.
-- The second test matters when reports are far apart in time: a 5 km jump over a
-- 200 s gap is "only" 90 km/h, but the bus itself reported 25 km/h.
-- A point is a jump when the segment into it AND the segment out of it are
-- impossible; the first/last point of a run needs only one side (and the
-- neighbour's segment on the other side must be fine, so we do not flag a
-- good point next to a jump). Two passes catch a second spike right after a first one.
WITH a AS (
    SELECT position_id, b_id, run_no, sim_ts, sp, ST_SetSRID(ST_MakePoint(ln, lt), 4326) AS g
    FROM dq.work WHERE reason IS NULL),
b AS (
    SELECT position_id, b_id, run_no, sim_ts,
           ST_DistanceSphere(g, lag(g) OVER w)                     AS d_in,
           EXTRACT(EPOCH FROM sim_ts - lag(sim_ts) OVER w)         AS t_in,
           greatest(sp, lag(sp) OVER w) / 3.6                      AS vmax_in,    -- m/s
           ST_DistanceSphere(g, lead(g) OVER w)                    AS d_out,
           EXTRACT(EPOCH FROM lead(sim_ts) OVER w - sim_ts)        AS t_out,
           greatest(sp, lead(sp) OVER w) / 3.6                     AS vmax_out
    FROM a WINDOW w AS (PARTITION BY b_id, run_no ORDER BY sim_ts)),
c AS (
    SELECT *,
           d_in  * 3.6 / NULLIF(t_in, 0)  AS v_in_kmh,
           d_out * 3.6 / NULLIF(t_out, 0) AS v_out_kmh,
           (d_in  * 3.6 / NULLIF(t_in, 0)  > :max_kmh OR d_in  - vmax_in  * t_in  > :excess_m) AS bad_in,
           (d_out * 3.6 / NULLIF(t_out, 0) > :max_kmh OR d_out - vmax_out * t_out > :excess_m) AS bad_out
    FROM b),
d AS (
    SELECT *,
           CASE WHEN d_in IS NULL  THEN bad_out AND NOT coalesce(lead(bad_out) OVER w, false)  -- first point
                WHEN d_out IS NULL THEN bad_in  AND NOT coalesce(lag(bad_in)   OVER w, false)  -- last point
                ELSE bad_in AND bad_out END AS is_jump
    FROM c WINDOW w AS (PARTITION BY b_id, run_no ORDER BY sim_ts))
UPDATE dq.work w SET reason = 'gps_jump',
       detail = jsonb_build_object('dist_in_m', round(d.d_in::numeric), 'dist_out_m', round(d.d_out::numeric),
                                   'v_in_kmh', round(d.v_in_kmh::numeric, 1), 'v_out_kmh', round(d.v_out_kmh::numeric, 1))
FROM d
WHERE d.position_id = w.position_id AND d.is_jump;

-- second pass
WITH a AS (
    SELECT position_id, b_id, run_no, sim_ts, sp, ST_SetSRID(ST_MakePoint(ln, lt), 4326) AS g
    FROM dq.work WHERE reason IS NULL),
b AS (
    SELECT position_id, b_id, run_no, sim_ts,
           ST_DistanceSphere(g, lag(g) OVER w)                     AS d_in,
           EXTRACT(EPOCH FROM sim_ts - lag(sim_ts) OVER w)         AS t_in,
           greatest(sp, lag(sp) OVER w) / 3.6                      AS vmax_in,    -- m/s
           ST_DistanceSphere(g, lead(g) OVER w)                    AS d_out,
           EXTRACT(EPOCH FROM lead(sim_ts) OVER w - sim_ts)        AS t_out,
           greatest(sp, lead(sp) OVER w) / 3.6                     AS vmax_out
    FROM a WINDOW w AS (PARTITION BY b_id, run_no ORDER BY sim_ts)),
c AS (
    SELECT *,
           d_in  * 3.6 / NULLIF(t_in, 0)  AS v_in_kmh,
           d_out * 3.6 / NULLIF(t_out, 0) AS v_out_kmh,
           (d_in  * 3.6 / NULLIF(t_in, 0)  > :max_kmh OR d_in  - vmax_in  * t_in  > :excess_m) AS bad_in,
           (d_out * 3.6 / NULLIF(t_out, 0) > :max_kmh OR d_out - vmax_out * t_out > :excess_m) AS bad_out
    FROM b),
d AS (
    SELECT *,
           CASE WHEN d_in IS NULL  THEN bad_out AND NOT coalesce(lead(bad_out) OVER w, false)  -- first point
                WHEN d_out IS NULL THEN bad_in  AND NOT coalesce(lag(bad_in)   OVER w, false)  -- last point
                ELSE bad_in AND bad_out END AS is_jump
    FROM c WINDOW w AS (PARTITION BY b_id, run_no ORDER BY sim_ts))
UPDATE dq.work w SET reason = 'gps_jump',
       detail = jsonb_build_object('dist_in_m', round(d.d_in::numeric), 'dist_out_m', round(d.d_out::numeric),
                                   'v_in_kmh', round(d.v_in_kmh::numeric, 1), 'v_out_kmh', round(d.v_out_kmh::numeric, 1))
FROM d
WHERE d.position_id = w.position_id AND d.is_jump;

\echo '== step 8: publish'
TRUNCATE silver.position, dq.rejected_position;

INSERT INTO dq.rejected_position (position_id, reason, b_id, run_no, st, dt, detail)
SELECT position_id, reason, b_id, run_no, st, dt, detail FROM dq.work WHERE reason IS NOT NULL;

INSERT INTO silver.position (position_id, b_id, run_no, st, dt, dt_raw, sim_ts, geom, sp, ang, lag_ms, clock_offset_ms)
SELECT position_id, b_id, run_no, st, dt_c, dt, sim_ts, ST_SetSRID(ST_MakePoint(ln, lt), 4326),
       sp, ang, st - dt_c, clock_offset_ms
FROM dq.work WHERE reason IS NULL;

ANALYZE silver.position;
ANALYZE dq.rejected_position;

-- every raw row is in exactly one place
SELECT (SELECT count(*) FROM dq.work)               AS raw_rows_processed,
       (SELECT count(*) FROM silver.position)       AS silver_rows,
       (SELECT count(*) FROM dq.rejected_position)  AS rejected_rows,
       (SELECT count(*) FROM dq.work) - (SELECT count(*) FROM silver.position)
         - (SELECT count(*) FROM dq.rejected_position) AS unaccounted;

\echo '== step 9: data-quality views'
\ir 21_dq_views.sql
SELECT * FROM dq.summary_by_rule;
