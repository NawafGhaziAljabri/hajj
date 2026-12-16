-- =====================================================================
-- Milestone 3 (extra) · Are the buses following their approved plans?
-- The operations-room question from the scenario, answered per bus:
--   no_show         bus of the plan never reported in the run
--   late_departure  left its parking much later than the other buses of
--                   its plan (Tukey outlier: > Q3 + 1.5 IQR, and > 15 min)
--   wrong_entrance  did NOT pass its own gate but passed another one
--                   (just driving close to another gate on the way is not wrong)
--   missed_pickup   departure seen, reached the drop-off, never at the pickup
--   missed_entrance reached the drop-off without passing any gate
--   missed_dropoff  came back to parking without visiting the drop-off
-- "missed" is only judged when our data shows the part of the trip around
-- it, so a bus we started tracking late is not blamed for it.
-- =====================================================================
\set ON_ERROR_STOP on

-- Entrance gates passed by each bus (all gates, not only the plan's).
DROP TABLE IF EXISTS mob.gate_pass CASCADE;
CREATE TABLE mob.gate_pass AS
SELECT r.b_id, r.run_no, z.zone_id, z.zone_name,
       (pz.zone_id IS NOT NULL)                              AS is_plan_gate,
       lower(whenTrue(tIntersects(r.traj, ST_Buffer(z.geom_utm, 30)))) AS first_inside
FROM mob.bus_run r
JOIN ref.bus_plan bp ON bp.b_id = r.b_id
CROSS JOIN ref.zone z
LEFT JOIN ref.plan_zone pz ON pz.plan_id = bp.plan_id AND pz.zone_id = z.zone_id AND pz.role = 'entrance'
WHERE z.zone_type = 'entrance'
  AND eDwithin(r.traj, z.geom_utm, 30);

DROP TABLE IF EXISTS mob.plan_compliance CASCADE;
CREATE TABLE mob.plan_compliance AS
WITH runs AS (SELECT DISTINCT run_no FROM mob.bus_run),
dep AS (   -- departure quartiles per plan (ordered-set aggregates cannot be window functions)
    SELECT plan_id, run_no,
           percentile_cont(0.25) WITHIN GROUP (ORDER BY EXTRACT(EPOCH FROM left_parking)) AS q1,
           percentile_cont(0.75) WITHIN GROUP (ORDER BY EXTRACT(EPOCH FROM left_parking)) AS q3
    FROM mob.bus_trip WHERE left_parking IS NOT NULL
    GROUP BY plan_id, run_no)
SELECT bp.b_id, ru.run_no, bp.plan_id,
       (t.b_id IS NULL)                                               AS no_show,
       t.left_parking,
       (t.left_parking IS NOT NULL
        AND EXTRACT(EPOCH FROM t.left_parking) > d.q3 + greatest(1.5 * (d.q3 - d.q1), 15 * 60)) AS late_departure,
       round(((EXTRACT(EPOCH FROM t.left_parking) - d.q3) / 60)::numeric, 1) AS minutes_after_plan_q3,
       coalesce(g.other_gates, '{}')                                  AS other_gates_passed,
       (has_gate.plan_id IS NOT NULL AND t.left_parking IS NOT NULL AND coalesce(t.visited_dropoff, false)
        AND NOT coalesce(t.visited_entrance, false) AND g.other_gates IS NOT NULL) AS wrong_entrance,
       (t.left_parking IS NOT NULL AND coalesce(t.visited_dropoff, false)
        AND NOT coalesce(t.visited_pickup, false))                    AS missed_pickup,
       (has_gate.plan_id IS NOT NULL AND t.left_parking IS NOT NULL AND coalesce(t.visited_dropoff, false)
        AND NOT coalesce(t.visited_entrance, false) AND g.other_gates IS NULL) AS missed_entrance,
       (t.returned_parking IS NOT NULL AND NOT coalesce(t.visited_dropoff, false)) AS missed_dropoff
FROM ref.bus_plan bp
CROSS JOIN runs ru
LEFT JOIN mob.bus_trip t ON t.b_id = bp.b_id AND t.run_no = ru.run_no
LEFT JOIN dep d          ON d.plan_id = bp.plan_id AND d.run_no = ru.run_no
LEFT JOIN (SELECT b_id, run_no, array_agg(zone_name ORDER BY first_inside) AS other_gates
           FROM mob.gate_pass WHERE NOT is_plan_gate GROUP BY b_id, run_no) g
       ON g.b_id = bp.b_id AND g.run_no = ru.run_no
LEFT JOIN (SELECT DISTINCT plan_id FROM ref.plan_zone WHERE role = 'entrance') has_gate
       ON has_gate.plan_id = bp.plan_id;

ALTER TABLE mob.plan_compliance ADD PRIMARY KEY (b_id, run_no);

-- Operations-room summary per plan
CREATE OR REPLACE VIEW mob.plan_compliance_summary AS
SELECT c.run_no, c.plan_id, co.company_name, pt.plan_type_name, p.number_of_buses,
       count(*) FILTER (WHERE NOT no_show)       AS buses_reporting,
       count(*) FILTER (WHERE no_show)           AS no_show,
       count(*) FILTER (WHERE late_departure)    AS late_departure,
       count(*) FILTER (WHERE wrong_entrance)    AS wrong_entrance,
       count(*) FILTER (WHERE missed_pickup OR missed_entrance OR missed_dropoff) AS missed_a_stop,
       round(100.0 * count(*) FILTER (WHERE NOT (no_show OR coalesce(late_departure, false) OR wrong_entrance
                                      OR coalesce(missed_pickup OR missed_entrance OR missed_dropoff, false)))
             / count(*), 1)                      AS pct_fully_compliant
FROM mob.plan_compliance c
JOIN ref.plan p       ON p.plan_id = c.plan_id
JOIN ref.office o     ON o.office_id = p.office_id
JOIN ref.company co   ON co.company_id = o.company_id
JOIN ref.plan_type pt ON pt.plan_type_id = p.plan_type_id
GROUP BY c.run_no, c.plan_id, co.company_name, pt.plan_type_name, p.number_of_buses
ORDER BY pct_fully_compliant;

SELECT count(*) AS buses, count(*) FILTER (WHERE no_show) AS no_show,
       count(*) FILTER (WHERE late_departure) AS late_departure,
       count(*) FILTER (WHERE wrong_entrance) AS wrong_entrance,
       count(*) FILTER (WHERE missed_pickup) AS missed_pickup,
       count(*) FILTER (WHERE missed_entrance) AS missed_entrance,
       count(*) FILTER (WHERE missed_dropoff) AS missed_dropoff
FROM mob.plan_compliance;
