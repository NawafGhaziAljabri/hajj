-- =====================================================================
-- Milestone 2 · Data-quality views
-- =====================================================================
SET client_encoding = 'UTF8';

-- Counts per rule per hour (hour the record was received; wall clock, Riyadh time).
CREATE OR REPLACE VIEW dq.summary AS
WITH all_rows AS (
    SELECT r.position_id, coalesce(q.reason, 'accepted') AS reason, p.ingested_at
    FROM raw.position p
    LEFT JOIN dq.rejected_position q USING (position_id)
    LEFT JOIN silver.position r USING (position_id)
    WHERE q.position_id IS NOT NULL OR r.position_id IS NOT NULL)
SELECT date_trunc('hour', ingested_at AT TIME ZONE 'Asia/Riyadh') AS hour_riyadh,
       reason,
       count(*)                                                   AS n,
       round(100.0 * count(*) / sum(count(*)) OVER (PARTITION BY date_trunc('hour', ingested_at AT TIME ZONE 'Asia/Riyadh')), 3) AS pct_of_hour
FROM all_rows
GROUP BY 1, 2
ORDER BY 1, 2;

-- Same counts per hour of SIMULATED time (useful to relate faults to the plans' timeline).
CREATE OR REPLACE VIEW dq.summary_sim_hour AS
SELECT date_trunc('hour', w.sim_ts AT TIME ZONE 'Asia/Riyadh') AS sim_hour_riyadh,
       coalesce(w.reason, 'accepted') AS reason, count(*) AS n
FROM dq.work w
WHERE w.sim_ts IS NOT NULL OR w.reason IS NOT NULL
GROUP BY 1, 2
ORDER BY 1, 2;

-- Totals per rule.
CREATE OR REPLACE VIEW dq.summary_by_rule AS
SELECT r.rule_order, r.reason, count(q.position_id) AS rejected,
       round(100.0 * count(q.position_id) / NULLIF((SELECT count(*) FROM raw.position), 0), 4) AS pct_of_raw,
       r.description
FROM dq.rule r LEFT JOIN dq.rejected_position q USING (reason)
GROUP BY r.rule_order, r.reason, r.description
UNION ALL
SELECT 99, 'accepted (silver)', (SELECT count(*) FROM silver.position),
       round(100.0 * (SELECT count(*) FROM silver.position) / NULLIF((SELECT count(*) FROM raw.position), 0), 4),
       'clean records'
ORDER BY 1;

-- Tracker gaps: periods where a bus went silent (dropouts). Not rejected -
-- there is no record to reject - but reported, and used to split trajectories.
-- Gap is in SIMULATED seconds; with ~5 s wall between reports and speedFactor
-- 10 a normal gap is ~50 s simulated.
CREATE OR REPLACE VIEW dq.tracker_gap AS
SELECT b_id, run_no, prev_ts AS silent_from, sim_ts AS silent_to,
       EXTRACT(EPOCH FROM sim_ts - prev_ts) AS gap_sim_sec,
       (sim_ts - prev_ts) / NULLIF(r.speed_factor, 0) AS gap_wall
FROM (SELECT b_id, run_no, sim_ts, lag(sim_ts) OVER (PARTITION BY b_id, run_no ORDER BY sim_ts) AS prev_ts
      FROM silver.position) s
JOIN raw.sim_run r USING (run_no)
WHERE sim_ts - prev_ts > (interval '30 seconds') * r.speed_factor;   -- > 30 s of wall time
