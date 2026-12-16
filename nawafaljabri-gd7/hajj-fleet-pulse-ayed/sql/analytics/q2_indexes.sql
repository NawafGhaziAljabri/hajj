-- =====================================================================
-- Milestone 4 · Question 2: indexes and query performance (manual version)
-- tools/bench_indexes.py runs exactly these steps automatically
-- (warm-up + median of 5, buffers, build time, size) and writes the table
-- for the report. Use this file to look at the plans yourself in psql.
--
-- Rules for a fair measurement:
--   * same query text before and after
--   * one warm-up run, then the median of 5 runs
--   * check the existing indexes first:  \di silver.*
--     silver.position has a PRIMARY KEY (position_id) and a UNIQUE
--     (b_id, run_no, sim_ts) constraint - the UNIQUE one already IS the
--     index for query A, so we drop it inside a transaction and roll back.
--   * the expression in an expression index must match the query exactly
-- =====================================================================
\timing on
\di silver.*

BEGIN;
ALTER TABLE silver.position DROP CONSTRAINT position_b_id_run_no_sim_ts_key;

-- A. the reports of one bus in one run, in time order ------------------
EXPLAIN (ANALYZE, BUFFERS)
SELECT position_id, sim_ts, geom, sp FROM silver.position
WHERE b_id = 100005 AND run_no = 1 ORDER BY sim_ts;

CREATE INDEX position_bus_run_ts_idx ON silver.position (b_id, run_no, sim_ts);   -- B-tree
SELECT pg_size_pretty(pg_relation_size('silver.position_bus_run_ts_idx'));

EXPLAIN (ANALYZE, BUFFERS)
SELECT position_id, sim_ts, geom, sp FROM silver.position
WHERE b_id = 100005 AND run_no = 1 ORDER BY sim_ts;

-- B. buses within 200 m of one entrance gate (metres -> UTM 37N) -------
-- gate: the key point of an entrance zone, e.g.
--   SELECT zone_id, zone_name, ST_AsEWKT(key_point_utm) FROM ref.zone WHERE zone_type = 'entrance';
EXPLAIN (ANALYZE, BUFFERS)
SELECT DISTINCT b_id FROM silver.position
WHERE ST_DWithin(ST_Transform(geom, 32637),
                 (SELECT key_point_utm FROM ref.zone WHERE zone_type = 'entrance' ORDER BY zone_id LIMIT 1), 200);

CREATE INDEX position_geom_utm_gix ON silver.position USING gist (ST_Transform(geom, 32637));  -- GiST, same expression
ANALYZE silver.position;
SELECT pg_size_pretty(pg_relation_size('silver.position_geom_utm_gix'));

EXPLAIN (ANALYZE, BUFFERS)
SELECT DISTINCT b_id FROM silver.position
WHERE ST_DWithin(ST_Transform(geom, 32637),
                 (SELECT key_point_utm FROM ref.zone WHERE zone_type = 'entrance' ORDER BY zone_id LIMIT 1), 200);

-- C. number of reports per bus with a speed above 5 km/h ---------------
EXPLAIN (ANALYZE, BUFFERS)
SELECT b_id, count(*) FROM silver.position WHERE sp > 5 GROUP BY b_id;

CREATE INDEX position_sp_idx ON silver.position (sp);                               -- B-tree
ANALYZE silver.position;
SELECT pg_size_pretty(pg_relation_size('silver.position_sp_idx'));

EXPLAIN (ANALYZE, BUFFERS)
SELECT b_id, count(*) FROM silver.position WHERE sp > 5 GROUP BY b_id;
-- Expected: still a Seq Scan. Most reports are above 5 km/h, so the
-- condition is not selective: reading almost every row through the index
-- costs more random I/O than one sequential pass over the table.

ROLLBACK;   -- restores the UNIQUE constraint, removes the test indexes
