-- =====================================================================
-- Milestone 1 deliverable · row-count report
-- Records received per minute compared with what the simulator says it
-- should send: activeBuses / 5 records per second = activeBuses * 12 per minute.
-- (activeBuses comes from the /status polls in raw.sim_status.)
-- =====================================================================

-- per minute (minute of arrival, Riyadh time)
CREATE OR REPLACE VIEW raw.rows_per_minute AS
WITH rec AS (
    SELECT date_trunc('minute', ingested_at) AS minute, count(*) AS records, count(DISTINCT b_id) AS buses
    FROM raw.position GROUP BY 1),
st AS (
    SELECT date_trunc('minute', polled_at) AS minute, avg(active_buses) AS active_buses
    FROM raw.sim_status GROUP BY 1)
SELECT rec.minute AT TIME ZONE 'Asia/Riyadh'               AS minute_riyadh,
       rec.records,
       rec.buses                                            AS distinct_buses,
       round(st.active_buses)                               AS active_buses,
       round(st.active_buses / 5.0 * 60)                    AS expected_records,
       round(100.0 * rec.records / NULLIF(st.active_buses / 5.0 * 60, 0), 1) AS pct_of_expected
FROM rec LEFT JOIN st USING (minute)
ORDER BY 1;

SELECT * FROM raw.rows_per_minute;

-- totals
SELECT count(*)                         AS records,
       count(DISTINCT b_id)             AS buses,
       min(ingested_at)                 AS first_record,
       max(ingested_at)                 AS last_record,
       (SELECT count(*) FROM raw.load_audit) AS batches,
       (SELECT round(avg(rows_loaded))  FROM raw.load_audit) AS avg_rows_per_batch,
       (SELECT round(max(write_ms)::numeric, 1) FROM raw.load_audit) AS max_batch_write_ms,
       (SELECT count(*) FROM raw.ingest_event WHERE event = 'disconnected') AS disconnects,
       (SELECT max((payload->>'reportsSent')::bigint) FROM raw.sim_status) AS simulator_reports_sent
FROM raw.position;

-- the audit table must add up to the raw table
SELECT (SELECT sum(rows_loaded) FROM raw.load_audit) AS audit_rows,
       (SELECT count(*) FROM raw.position)            AS raw_rows;

-- connection log
SELECT event_at AT TIME ZONE 'Asia/Riyadh' AS at_riyadh, event, connection_no, detail
FROM raw.ingest_event ORDER BY event_id;
