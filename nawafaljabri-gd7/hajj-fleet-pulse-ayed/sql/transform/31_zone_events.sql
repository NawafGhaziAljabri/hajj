-- =====================================================================
-- Milestone 3 · Zone events: when was each bus inside each zone of its plan?
-- One row per visit: enter time, exit time, dwell (simulated time).
--
-- * a bus is joined only to its own plan's zones (ref.bus_plan -> ref.plan_zone)
-- * the zone is the metric polygon from ref.zone (polygon + 50 m around the
--   key point where buses stop) widened by 30 m of GPS tolerance
-- * tDwithin accepts only points, so we buffer the zone and use tIntersects
-- * get_parking and set_parking are the same zone in every plan of this data:
--   we compute visits per distinct zone and keep all its roles in "roles"
-- =====================================================================
\set ON_ERROR_STOP on
\if :{?tol_m} \else \set tol_m 30 \endif

DROP TABLE IF EXISTS mob.zone_visit CASCADE;

CREATE TABLE mob.zone_visit AS
WITH bus_zone AS (                      -- distinct zones of each bus's plan
    SELECT bp.b_id, bp.plan_id, pz.zone_id, z.zone_type,
           array_agg(pz.role ORDER BY pz.role) AS roles,
           ST_Buffer(z.geom_utm, :tol_m)      AS area
    FROM ref.bus_plan bp
    JOIN ref.plan_zone pz ON pz.plan_id = bp.plan_id
    JOIN ref.zone z       ON z.zone_id  = pz.zone_id
    GROUP BY bp.b_id, bp.plan_id, pz.zone_id, z.zone_type, z.geom_utm),
inside AS (
    SELECT r.b_id, r.run_no, bz.plan_id, bz.zone_id, bz.zone_type, bz.roles,
           whenTrue(tIntersects(r.traj, bz.area)) AS periods_inside   -- tstzspanset
    FROM mob.bus_run r
    JOIN bus_zone bz ON bz.b_id = r.b_id
    WHERE eDwithin(r.traj, bz.area, 0))                              -- cheap filter (GiST-friendly)
SELECT i.b_id, i.run_no, i.plan_id, i.zone_id, i.zone_type, i.roles,
       v.visit_no::int                AS visit_no,
       lower(v.span)                  AS enter_ts,
       upper(v.span)                  AS exit_ts,
       upper(v.span) - lower(v.span)  AS dwell
FROM inside i
CROSS JOIN LATERAL unnest(spans(i.periods_inside)) WITH ORDINALITY AS v(span, visit_no)
WHERE i.periods_inside IS NOT NULL;

ALTER TABLE mob.zone_visit ADD PRIMARY KEY (b_id, run_no, zone_id, visit_no);
CREATE INDEX ON mob.zone_visit (plan_id);
ANALYZE mob.zone_visit;

-- ---------------------------------------------------------------------
-- One row per bus and run: the trip as a sequence of zone events.
-- A bus starts reporting only AFTER it has left its parking (up to ~50 s of
-- simulated time later) and stops reporting when it is back. So the first
-- and the last report are often already outside the parking zone. We use:
--   departure_seen   = we were connected when the run started (our first record
--                      is within 30 s of wall time of windowStart), or else the
--                      bus's first report came more than 30 s after our first
--                      record (so it was not already driving when we connected)
--   left_parking     = last exit from the parking zone before the first stop,
--                      or the first report if the bus was never seen inside
--   returned_parking = first entry into parking after the last drop-off,
--                      or the last report if it ends within 1.5 km of parking
-- ---------------------------------------------------------------------
DROP TABLE IF EXISTS mob.bus_trip;
CREATE TABLE mob.bus_trip AS
WITH s AS (
    SELECT b_id, run_no,
           min(enter_ts) FILTER (WHERE zone_type = 'pickup')   AS pickup_enter,
           sum(dwell)    FILTER (WHERE zone_type = 'pickup')   AS pickup_dwell,
           min(enter_ts) FILTER (WHERE zone_type = 'entrance') AS entrance_enter,
           sum(dwell)    FILTER (WHERE zone_type = 'entrance') AS entrance_dwell,
           min(enter_ts) FILTER (WHERE zone_type = 'dropoff')  AS dropoff_enter,
           max(exit_ts)  FILTER (WHERE zone_type = 'dropoff')  AS dropoff_exit,
           sum(dwell)    FILTER (WHERE zone_type = 'dropoff')  AS dropoff_dwell
    FROM mob.zone_visit GROUP BY b_id, run_no),
run_start AS (   -- first record we have of each run, and whether we were connected from the start
    SELECT b.run_no, min(b.first_ts) AS first_ts, max(sr.speed_factor) AS speed_factor,
           min(b.first_ts) <= to_timestamp(max(sr.window_start) / 1000.0)
                              + make_interval(secs => 30 * max(sr.speed_factor)) AS from_start
    FROM mob.bus_run b JOIN raw.sim_run sr USING (run_no) GROUP BY b.run_no),
ends AS (   -- distance of the first / last report to the plan's parking stops
    SELECT r.b_id, r.run_no,
           ST_Distance(startValue(r.traj), gp.key_point_utm) AS start_to_parking_m,
           ST_Distance(endValue(r.traj),   sp.key_point_utm) AS end_to_parking_m
    FROM mob.bus_run r
    JOIN ref.bus_plan bp   ON bp.b_id = r.b_id
    JOIN ref.plan_zone gpz ON gpz.plan_id = bp.plan_id AND gpz.role = 'get_parking'
    JOIN ref.zone gp       ON gp.zone_id = gpz.zone_id
    JOIN ref.plan_zone spz ON spz.plan_id = bp.plan_id AND spz.role = 'set_parking'
    JOIN ref.zone sp       ON sp.zone_id = spz.zone_id)
SELECT r.b_id, r.run_no, bp.plan_id,
       r.first_ts AS first_report,
       (rs.from_start OR r.first_ts > rs.first_ts + make_interval(secs => 30 * rs.speed_factor)) AS departure_seen,
       CASE WHEN rs.from_start OR r.first_ts > rs.first_ts + make_interval(secs => 30 * rs.speed_factor) THEN coalesce(
           (SELECT max(v.exit_ts) FROM mob.zone_visit v
             WHERE v.b_id = r.b_id AND v.run_no = r.run_no AND v.zone_type = 'parking'
               AND v.exit_ts <= coalesce(s.pickup_enter, s.entrance_enter, s.dropoff_enter, 'infinity')),
           r.first_ts) END                                           AS left_parking,
       s.pickup_enter, s.pickup_dwell, s.entrance_enter, s.entrance_dwell,
       s.dropoff_enter, s.dropoff_dwell,
       CASE WHEN s.dropoff_exit IS NOT NULL THEN coalesce(
           (SELECT min(v.enter_ts) FROM mob.zone_visit v
             WHERE v.b_id = r.b_id AND v.run_no = r.run_no AND v.zone_type = 'parking'
               AND v.enter_ts >= s.dropoff_exit),
           CASE WHEN e.end_to_parking_m <= 1500 THEN r.last_ts END) END AS returned_parking,
       r.last_ts AS last_report,
       round(e.start_to_parking_m::numeric) AS start_to_parking_m,
       round(e.end_to_parking_m::numeric)   AS end_to_parking_m,
       (s.pickup_enter   IS NOT NULL) AS visited_pickup,
       (s.entrance_enter IS NOT NULL) AS visited_entrance,
       (s.dropoff_enter  IS NOT NULL) AS visited_dropoff
FROM mob.bus_run r
JOIN ref.bus_plan bp USING (b_id)
JOIN run_start rs ON rs.run_no = r.run_no
LEFT JOIN s    ON s.b_id = r.b_id AND s.run_no = r.run_no
LEFT JOIN ends e ON e.b_id = r.b_id AND e.run_no = r.run_no;

ALTER TABLE mob.bus_trip ADD PRIMARY KEY (b_id, run_no);

-- check
SELECT count(*)                                         AS buses,
       count(*) FILTER (WHERE departure_seen)           AS departure_seen,
       count(*) FILTER (WHERE visited_pickup)           AS reached_pickup,
       count(*) FILTER (WHERE visited_entrance)         AS reached_entrance,
       count(*) FILTER (WHERE visited_dropoff)          AS reached_dropoff,
       count(*) FILTER (WHERE returned_parking IS NOT NULL) AS returned
FROM mob.bus_trip;
