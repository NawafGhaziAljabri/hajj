-- =====================================================================
-- Milestone 3 · Trajectories (MobilityDB)
-- One trajectory per bus per run, in UTM zone 37N (EPSG:32637, metres).
--
-- Long gaps: a tgeompoint sequence joins consecutive points with a straight
-- line, even across a period when the tracker was silent. We split the
-- trajectory where two consecutive reports are more than 30 s of WALL time
-- apart (= 30 s x speedFactor of simulated time; 300 s at speedFactor 10).
--   * normal reporting: one report every ~5 s wall (Poisson, rarely > 15 s)
--   * injected dropouts: 120 s wall of silence
-- 30 s is twice the longest normal gap we measured and 4x shorter than a
-- dropout, so it separates the two cleanly (see dq.tracker_gap).
-- Inside a gap the bus position is unknown: distance and speed are computed
-- only over the parts we actually observed.
-- =====================================================================
\set ON_ERROR_STOP on
\if :{?gap_wall_sec} \else \set gap_wall_sec 30 \endif

DROP TABLE IF EXISTS mob.bus_run CASCADE;

CREATE TABLE mob.bus_run AS
SELECT s.b_id, s.run_no,
       count(*)                       AS n_points,
       min(s.sim_ts)                  AS first_ts,
       max(s.sim_ts)                  AS last_ts,
       transform(
         tgeompointSeqSetGaps(
           array_agg(tgeompoint(s.geom, s.sim_ts) ORDER BY s.sim_ts),
           make_interval(secs => :gap_wall_sec * r.speed_factor)),   -- maxt: split above this gap
         32637)                       AS traj
FROM silver.position s
JOIN raw.sim_run r USING (run_no)
GROUP BY s.b_id, s.run_no, r.speed_factor;

ALTER TABLE mob.bus_run ADD PRIMARY KEY (b_id, run_no);
CREATE INDEX bus_run_traj_gist ON mob.bus_run USING gist (traj);
ANALYZE mob.bus_run;

-- Also keep the unsplit version, to show in the report what the straight
-- lines across gaps would add (a few km per affected bus).
DROP TABLE IF EXISTS mob.bus_run_nosplit;
CREATE TABLE mob.bus_run_nosplit AS
SELECT b_id, run_no,
       transform(tgeompointSeq(array_agg(tgeompoint(geom, sim_ts) ORDER BY sim_ts)), 32637) AS traj
FROM silver.position
GROUP BY b_id, run_no;

-- check
SELECT count(*)                                  AS trajectories,
       count(*) FILTER (WHERE numSequences(traj) > 1) AS split_at_gaps,
       round(avg(n_points))                      AS avg_points,
       round((sum(length(traj)) / 1000)::numeric) AS total_km
FROM mob.bus_run;

SELECT round((sum(length(n.traj) - length(b.traj)) / 1000)::numeric, 1) AS km_added_by_straight_lines_over_gaps
FROM mob.bus_run b JOIN mob.bus_run_nosplit n USING (b_id, run_no);
