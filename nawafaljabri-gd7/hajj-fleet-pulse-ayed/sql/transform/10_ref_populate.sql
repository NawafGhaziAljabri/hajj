-- =====================================================================
-- Milestone 1/2 · Fill the normalized reference model from staging.
-- Re-runnable: truncates the model and rebuilds it.
-- Run after ingest/load_reference.py.
-- =====================================================================
SET client_encoding = 'UTF8';
BEGIN;

TRUNCATE ref.bus_plan, ref.plan_zone, ref.zone, ref.plan, ref.bus, ref.bus_category,
         ref.carrier, ref.office, ref.company, ref.plan_type, ref.phase, ref.transport_type
         RESTART IDENTITY CASCADE;

-- Mean of the polygon vertices (closing vertex excluded). This is the point
-- the simulator uses as the "middle" of the drop-off and parking areas.
CREATE OR REPLACE FUNCTION ref.vertex_mean(g geometry) RETURNS geometry
LANGUAGE sql IMMUTABLE STRICT AS $$
    SELECT CASE WHEN GeometryType(g) = 'POINT' THEN g ELSE (
        SELECT ST_SetSRID(ST_MakePoint(avg(ST_X(p.geom)), avg(ST_Y(p.geom))), ST_SRID(g))
        FROM (SELECT ST_ExteriorRing(d.geom) AS ring FROM ST_Dump(g) d) r,
             LATERAL ST_DumpPoints(r.ring) p
        WHERE p.path[1] < ST_NPoints(r.ring)) END
$$;

-- The latest version of each plan wins (like the simulator).
CREATE TEMP TABLE p ON COMMIT DROP AS
SELECT DISTINCT ON (plan_id) *
FROM ref.stg_plan
ORDER BY plan_id, updated_at::timestamp DESC;

-- ---------------------------------------------------------------- lookups
INSERT INTO ref.company (company_name)
SELECT owner_company_name FROM p
UNION SELECT service_company FROM ref.stg_bus
ORDER BY 1;

INSERT INTO ref.office (company_id, office_number)
SELECT DISTINCT c.company_id, p.owner_office_number
FROM p JOIN ref.company c ON c.company_name = p.owner_company_name
ORDER BY 1, 2;

INSERT INTO ref.carrier (carrier_code, carrier_name)
SELECT DISTINCT carrier_code, carrier_name_en FROM ref.stg_bus ORDER BY 2;

INSERT INTO ref.bus_category (category_name)
SELECT DISTINCT category FROM ref.stg_bus ORDER BY 1;

INSERT INTO ref.plan_type (plan_type_name) SELECT DISTINCT plan_type_name FROM p ORDER BY 1;
INSERT INTO ref.phase (phase_name)         SELECT DISTINCT period FROM p ORDER BY 1;
INSERT INTO ref.transport_type (transport_type_name, trips_per_bus)
SELECT DISTINCT transport_type_name, 1 FROM p ORDER BY 1;   -- every plan here is "رد تقليدي": one trip

-- ---------------------------------------------------------------- buses
INSERT INTO ref.bus (b_id, plate, company_id, carrier_id, category_id, seats)
SELECT b.bus_id::bigint, b.plate, c.company_id, ca.carrier_id, bc.category_id, b.seats::smallint
FROM ref.stg_bus b
JOIN ref.company c       ON c.company_name   = b.service_company
JOIN ref.carrier ca      ON ca.carrier_code  = b.carrier_code
JOIN ref.bus_category bc ON bc.category_name = b.category;

-- ---------------------------------------------------------------- plans
INSERT INTO ref.plan (plan_id, office_id, plan_type_id, phase_id, transport_type_id,
                      number_of_buses, allocated_haj, start_time, start_hijri_day,
                      end_time, end_hijri_day, path_geom, internal_path, path_utm,
                      internal_path_utm, updated_at)
SELECT p.plan_id::uuid, o.office_id, pt.plan_type_id, ph.phase_id, tt.transport_type_id,
       p.number_of_buses::int, p.allocated_haj::int,
       p.timing_start_at::time, p.timing_start_at_hijri::smallint,
       p.timing_end_at::time,   p.timing_end_at_hijri::smallint,
       ST_GeomFromText(p.path_geom, 4326), ST_GeomFromText(p.internal_path, 4326),
       ST_Transform(ST_GeomFromText(p.path_geom, 4326), 32637),
       ST_Transform(ST_GeomFromText(p.internal_path, 4326), 32637),
       p.updated_at::timestamp
FROM p
JOIN ref.company c         ON c.company_name = p.owner_company_name
JOIN ref.office o          ON o.company_id = c.company_id AND o.office_number = p.owner_office_number
JOIN ref.plan_type pt      ON pt.plan_type_name = p.plan_type_name
JOIN ref.phase ph          ON ph.phase_name = p.period
JOIN ref.transport_type tt ON tt.transport_type_name = p.transport_type_name;

-- ---------------------------------------------------------------- zones
-- One row per (plan, role) with its source geometry and key point.
CREATE TEMP TABLE pz ON COMMIT DROP AS
WITH src AS (
    SELECT plan_id, 'get_parking' AS role, 'parking' AS zone_type, get_parking_name AS zone_name,
           ST_GeomFromText(get_parking_geom, 4326) AS geom, NULL::geometry AS kp FROM p
    UNION ALL
    SELECT plan_id, 'set_parking', 'parking', set_parking_name,
           ST_GeomFromText(set_parking_geom, 4326), NULL FROM p
    UNION ALL
    SELECT plan_id, 'pickup', 'pickup', start_point_name,
           ST_GeomFromText(start_point_geom, 4326), NULL FROM p
    UNION ALL
    SELECT plan_id, 'entrance', 'entrance', entrance_name,
           ST_GeomFromText(coalesce(entrance_polygon, entrance_point_geom), 4326),
           ST_GeomFromText(entrance_point_geom, 4326) FROM p
    UNION ALL
    SELECT plan_id, 'dropoff', 'dropoff', end_point_name,
           ST_GeomFromText(end_geom, 4326), NULL FROM p
)
SELECT plan_id::uuid AS plan_id, role, zone_type, zone_name, geom,
       coalesce(kp, ref.vertex_mean(geom)) AS key_point,
       md5(ST_AsEWKB(geom)::text)          AS geom_hash
FROM src
WHERE geom IS NOT NULL AND NOT ST_IsEmpty(geom);

-- Deduplicate by (type, geometry). The metric zone is the polygon plus a
-- 50 m disc around the key point, so it always contains the stop
-- (some drop-off/parking key points lie a little outside their polygon,
-- and a pickup is only a point).
INSERT INTO ref.zone (zone_type, zone_name, geom, key_point, geom_utm, key_point_utm, geom_hash)
SELECT zone_type, zone_name, geom, key_point,
       ST_Multi(ST_CollectionExtract(ST_MakeValid(ST_Union(
           ST_Transform(geom, 32637),
           ST_Buffer(ST_Transform(key_point, 32637), 50))), 3)),
       ST_Transform(key_point, 32637),
       geom_hash
FROM (SELECT DISTINCT ON (zone_type, geom_hash) zone_type, zone_name, geom, key_point, geom_hash
      FROM pz ORDER BY zone_type, geom_hash, zone_name) d
ORDER BY zone_type, zone_name;

INSERT INTO ref.plan_zone (plan_id, role, zone_id)
SELECT pz.plan_id, pz.role, z.zone_id
FROM pz JOIN ref.zone z USING (zone_type, geom_hash);

-- ---------------------------------------------------------------- bus <-> plan
INSERT INTO ref.bus_plan (b_id, plan_id, bus_index, trips)
SELECT a.b_id, a.plan_id::uuid, split_part(a.bus_key, ':', 2)::smallint, coalesce(a.trips, 1)
FROM ref.stg_api_bus a
JOIN ref.bus b ON b.b_id = a.b_id;   -- FK: a bus must exist in buses.csv

COMMIT;

ANALYZE ref.zone; ANALYZE ref.plan_zone; ANALYZE ref.bus_plan;

-- quick check
SELECT 'company' AS t, count(*) FROM ref.company UNION ALL
SELECT 'office', count(*) FROM ref.office UNION ALL
SELECT 'carrier', count(*) FROM ref.carrier UNION ALL
SELECT 'bus', count(*) FROM ref.bus UNION ALL
SELECT 'plan', count(*) FROM ref.plan UNION ALL
SELECT 'zone ' || zone_type, count(*) FROM ref.zone GROUP BY zone_type UNION ALL
SELECT 'plan_zone', count(*) FROM ref.plan_zone UNION ALL
SELECT 'bus_plan', count(*) FROM ref.bus_plan;
