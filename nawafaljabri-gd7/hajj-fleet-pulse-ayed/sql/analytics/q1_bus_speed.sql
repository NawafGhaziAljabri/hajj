-- =====================================================================
-- Milestone 4 · Question 1: bus speed
--   1. one view on top of the trajectory table: distance and average speed per bus
--   2. average speed per plan, the five slowest plans
--   3. why are they slow? where did their buses spend their time (zone visits)
-- All times are SIMULATED time; distances in metres (EPSG:32637).
-- =====================================================================
\set ON_ERROR_STOP on
CREATE SCHEMA IF NOT EXISTS dw;

-- 1 -------------------------------------------------------------------
CREATE OR REPLACE VIEW dw.bus_speed AS
SELECT b_id, run_no,
       round((twAvg(speed(traj)) * 3.6)::numeric, 1) AS avg_kmh,     -- time-weighted, includes stops
       round((length(traj) / 1000)::numeric, 1)      AS km,
       duration(traj)                                AS observed_time   -- excludes split gaps
FROM mob.bus_run;

-- 2 -------------------------------------------------------------------
CREATE OR REPLACE VIEW dw.plan_speed AS
SELECT bp.plan_id, s.run_no, co.company_name, pt.plan_type_name, ph.phase_name,
       ze.zone_name                                AS entrance_name,
       count(*)                                    AS buses,
       round(avg(s.avg_kmh), 1)                    AS avg_kmh,          -- mean of the buses
       round((sum(s.km) / NULLIF(sum(EXTRACT(EPOCH FROM s.observed_time)) / 3600, 0))::numeric, 1)
                                                   AS fleet_kmh,        -- total km / total hours
       round(avg(s.km), 1)                         AS avg_km
FROM dw.bus_speed s
JOIN ref.bus_plan bp   ON bp.b_id = s.b_id
JOIN ref.plan p        ON p.plan_id = bp.plan_id
JOIN ref.office o      ON o.office_id = p.office_id
JOIN ref.company co    ON co.company_id = o.company_id
JOIN ref.plan_type pt  ON pt.plan_type_id = p.plan_type_id
JOIN ref.phase ph      ON ph.phase_id = p.phase_id
LEFT JOIN ref.plan_zone pze ON pze.plan_id = p.plan_id AND pze.role = 'entrance'
LEFT JOIN ref.zone ze       ON ze.zone_id = pze.zone_id
GROUP BY bp.plan_id, s.run_no, co.company_name, pt.plan_type_name, ph.phase_name, ze.zone_name;

\echo '--- average speed per plan'
SELECT * FROM dw.plan_speed ORDER BY avg_kmh;

\echo '--- the five slowest plans'
SELECT * FROM dw.plan_speed ORDER BY avg_kmh LIMIT 5;

-- 3 -------------------------------------------------------------------
-- Where did the buses spend their time? Per bus, split the observed time into
--   parking (both visits), pickup, entrance, drop-off      from mob.zone_visit
--   gate queue: within 1.5 km of the plan's gate and slower than 5 km/h,
--               outside the gate zone itself                 from the trajectory
--   driving   : the rest
CREATE OR REPLACE VIEW dw.bus_time_budget AS
WITH zone_time AS (
    SELECT b_id, run_no,
           coalesce(sum(dwell) FILTER (WHERE zone_type = 'parking'),  '0') AS t_parking,
           coalesce(sum(dwell) FILTER (WHERE zone_type = 'pickup'),   '0') AS t_pickup,
           coalesce(sum(dwell) FILTER (WHERE zone_type = 'entrance'), '0') AS t_entrance,
           coalesce(sum(dwell) FILTER (WHERE zone_type = 'dropoff'),  '0') AS t_dropoff
    FROM mob.zone_visit GROUP BY b_id, run_no),
queue AS (
    SELECT r.b_id, r.run_no,
           coalesce(duration(whenTrue(
               tIntersects(r.traj, ST_Difference(ST_Buffer(z.key_point_utm, 1500), ST_Buffer(z.geom_utm, 30)))
               & (speed(r.traj) #< (5 / 3.6)::float))), '0') AS t_gate_queue
    FROM mob.bus_run r
    JOIN ref.bus_plan bp  ON bp.b_id = r.b_id
    JOIN ref.plan_zone pz ON pz.plan_id = bp.plan_id AND pz.role = 'entrance'
    JOIN ref.zone z       ON z.zone_id = pz.zone_id)
SELECT s.b_id, s.run_no, bp.plan_id, s.avg_kmh, s.km, s.observed_time,
       coalesce(zt.t_parking,  '0') AS t_parking,
       coalesce(zt.t_pickup,   '0') AS t_pickup,
       coalesce(zt.t_entrance, '0') AS t_entrance,
       coalesce(zt.t_dropoff,  '0') AS t_dropoff,
       coalesce(q.t_gate_queue,'0') AS t_gate_queue,
       s.observed_time - coalesce(zt.t_parking, '0') - coalesce(zt.t_pickup, '0') - coalesce(zt.t_entrance, '0')
         - coalesce(zt.t_dropoff, '0') - coalesce(q.t_gate_queue, '0') AS t_driving
FROM dw.bus_speed s
JOIN ref.bus_plan bp USING (b_id)
LEFT JOIN zone_time zt USING (b_id, run_no)
LEFT JOIN queue q      USING (b_id, run_no);

-- Plan-level time budget in minutes (average per bus) and in % of observed time.
CREATE OR REPLACE VIEW dw.plan_time_budget AS
SELECT b.plan_id, b.run_no, count(*) AS buses,
       round(avg(b.avg_kmh), 1) AS avg_kmh,
       round(avg(EXTRACT(EPOCH FROM b.observed_time)) / 60) AS min_observed,
       round(avg(EXTRACT(EPOCH FROM b.t_parking))     / 60) AS min_parking,
       round(avg(EXTRACT(EPOCH FROM b.t_pickup))      / 60) AS min_pickup,
       round(avg(EXTRACT(EPOCH FROM b.t_gate_queue))  / 60) AS min_gate_queue,
       round(avg(EXTRACT(EPOCH FROM b.t_entrance))    / 60) AS min_entrance,
       round(avg(EXTRACT(EPOCH FROM b.t_dropoff))     / 60) AS min_dropoff,
       round(avg(EXTRACT(EPOCH FROM b.t_driving))     / 60) AS min_driving,
       round(100 * sum(EXTRACT(EPOCH FROM b.t_parking))    / sum(EXTRACT(EPOCH FROM b.observed_time))) AS pct_parking,
       round(100 * sum(EXTRACT(EPOCH FROM b.t_gate_queue)) / sum(EXTRACT(EPOCH FROM b.observed_time))) AS pct_gate_queue,
       round(100 * sum(EXTRACT(EPOCH FROM b.t_driving))    / sum(EXTRACT(EPOCH FROM b.observed_time))) AS pct_driving
FROM dw.bus_time_budget b
GROUP BY b.plan_id, b.run_no;

\echo '--- time budget of the five slowest plans vs the fleet'
SELECT ps.entrance_name, ps.company_name, tb.*
FROM dw.plan_time_budget tb
JOIN dw.plan_speed ps USING (plan_id, run_no)
ORDER BY tb.avg_kmh
LIMIT 5;

SELECT 'all plans' AS scope,
       round(avg(avg_kmh), 1) AS avg_kmh,
       round(avg(EXTRACT(EPOCH FROM t_parking)) / 60)    AS min_parking,
       round(avg(EXTRACT(EPOCH FROM t_pickup)) / 60)     AS min_pickup,
       round(avg(EXTRACT(EPOCH FROM t_gate_queue)) / 60) AS min_gate_queue,
       round(avg(EXTRACT(EPOCH FROM t_entrance)) / 60)   AS min_entrance,
       round(avg(EXTRACT(EPOCH FROM t_dropoff)) / 60)    AS min_dropoff,
       round(avg(EXTRACT(EPOCH FROM t_driving)) / 60)    AS min_driving
FROM dw.bus_time_budget;

-- Congestion check: how many buses of ALL plans were at each gate at the same time?
\echo '--- peak number of buses inside each gate zone at the same time'
SELECT z.zone_name, max(n) AS peak_buses_at_gate
FROM (SELECT v.zone_id, t, count(*) AS n
      FROM mob.zone_visit v
      CROSS JOIN LATERAL generate_series(date_trunc('minute', v.enter_ts), v.exit_ts, interval '5 minutes') t
      WHERE v.zone_type = 'entrance'
      GROUP BY v.zone_id, t) x
JOIN ref.zone z USING (zone_id)
GROUP BY z.zone_name ORDER BY 2 DESC;
