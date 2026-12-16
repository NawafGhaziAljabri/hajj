-- =====================================================================
-- Milestone 2 · Reference model (3NF)
--   staging tables  : exact copies of the CSV files and of GET /buses
--   normalized model: company, office, carrier, bus_category, bus,
--                     plan_type, phase, transport_type, plan,
--                     zone, plan_zone, bus_plan
-- Design notes (see docs/schema_decisions.md):
--   * office numbers are NOT unique on their own: office 132 files plans
--     for two companies, so an office is identified by (company, number)
--     and a plan points only to its office (company follows from it;
--     storing it on plan too would be a transitive dependency).
--   * zones are deduplicated by (type, geometry), not by name: some
--     pickup names (e.g. C-036) are used for two different points.
--   * every zone stores its key point (where buses stop) and a metric
--     (EPSG:32637) polygon that is guaranteed to contain that key point.
-- =====================================================================
SET client_encoding = 'UTF8';
CREATE SCHEMA IF NOT EXISTS ref;

-- ---------------------------------------------------------------- staging
DROP TABLE IF EXISTS ref.stg_plan, ref.stg_bus, ref.stg_api_bus;
CREATE TABLE ref.stg_plan (
    plan_id text, owner_company_name text, owner_office_number text, plan_type_name text,
    period text, transport_type_name text, number_of_buses text, allocated_haj text,
    timing_start_at text, timing_start_at_hijri text, timing_end_at text, timing_end_at_hijri text,
    get_parking_name text, get_parking_geom text, set_parking_name text, set_parking_geom text,
    start_point_name text, start_point_geom text, entrance_name text, entrance_point_geom text,
    entrance_polygon text, end_point_name text, end_geom text, path_geom text, internal_path text,
    updated_at text
);
CREATE TABLE ref.stg_bus (
    service_company text, bus_id text, carrier_code text, carrier_name_en text,
    plate text, category text, seats text
);
CREATE TABLE ref.stg_api_bus (
    b_id bigint, bus_key text, plan_id text, plate text, seats integer, category text,
    carrier text, company text, owner_office_number text, plan_type text, phase text,
    transport_type text, trips integer, synthetic boolean, payload jsonb
);

-- ---------------------------------------------------------------- model
DROP TABLE IF EXISTS ref.bus_plan, ref.plan_zone, ref.zone, ref.plan, ref.bus,
                     ref.bus_category, ref.carrier, ref.office, ref.company,
                     ref.plan_type, ref.phase, ref.transport_type CASCADE;

CREATE TABLE ref.company (
    company_id   smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    company_name text NOT NULL UNIQUE CHECK (btrim(company_name) <> '')
);

CREATE TABLE ref.office (
    office_id     smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    company_id    smallint NOT NULL REFERENCES ref.company,
    office_number text     NOT NULL CHECK (office_number ~ '^[0-9]+$'),
    UNIQUE (company_id, office_number)
);

CREATE TABLE ref.carrier (
    carrier_id   smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    carrier_code text NOT NULL UNIQUE,
    carrier_name text NOT NULL UNIQUE
);

CREATE TABLE ref.bus_category (
    category_id   smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    category_name text NOT NULL UNIQUE
);

CREATE TABLE ref.bus (
    b_id        bigint   PRIMARY KEY CHECK (b_id > 0),
    plate       text     NOT NULL UNIQUE,
    company_id  smallint NOT NULL REFERENCES ref.company,   -- service company
    carrier_id  smallint NOT NULL REFERENCES ref.carrier,
    category_id smallint NOT NULL REFERENCES ref.bus_category,
    seats       smallint NOT NULL CHECK (seats BETWEEN 1 AND 120)
);

CREATE TABLE ref.plan_type (
    plan_type_id   smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    plan_type_name text NOT NULL UNIQUE
);

CREATE TABLE ref.phase (
    phase_id   smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    phase_name text NOT NULL UNIQUE
);

CREATE TABLE ref.transport_type (
    transport_type_id   smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    transport_type_name text     NOT NULL UNIQUE,
    trips_per_bus       smallint NOT NULL DEFAULT 1 CHECK (trips_per_bus >= 1)
);

CREATE TABLE ref.plan (
    plan_id             uuid     PRIMARY KEY,
    office_id           smallint NOT NULL REFERENCES ref.office,
    plan_type_id        smallint NOT NULL REFERENCES ref.plan_type,
    phase_id            smallint NOT NULL REFERENCES ref.phase,
    transport_type_id   smallint NOT NULL REFERENCES ref.transport_type,
    number_of_buses     integer  NOT NULL CHECK (number_of_buses > 0),
    allocated_haj       integer  NOT NULL CHECK (allocated_haj >= 0),
    start_time          time     NOT NULL,
    start_hijri_day     smallint NOT NULL CHECK (start_hijri_day BETWEEN 1 AND 30),
    end_time            time     NOT NULL,
    end_hijri_day       smallint NOT NULL CHECK (end_hijri_day BETWEEN 1 AND 30),
    path_geom           geometry(LineString, 4326),
    internal_path       geometry(LineString, 4326),
    path_utm            geometry(LineString, 32637),
    internal_path_utm   geometry(LineString, 32637),
    updated_at          timestamp NOT NULL,
    CHECK (path_geom IS NOT NULL OR internal_path IS NOT NULL)
);

-- A place buses visit. Shared by many plans, so stored once.
CREATE TABLE ref.zone (
    zone_id       integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    zone_type     text    NOT NULL CHECK (zone_type IN ('parking', 'pickup', 'entrance', 'dropoff')),
    zone_name     text,
    geom          geometry(Geometry, 4326) NOT NULL,        -- source geometry, as in plans.csv
    key_point     geometry(Point, 4326)    NOT NULL,        -- where buses stop
    geom_utm      geometry(MultiPolygon, 32637) NOT NULL,   -- metric zone, contains key point
    key_point_utm geometry(Point, 32637)   NOT NULL,
    geom_hash     text    NOT NULL,
    UNIQUE (zone_type, geom_hash),
    CHECK (ST_IsValid(geom_utm)),
    CHECK (ST_Covers(geom_utm, key_point_utm))
);
CREATE INDEX zone_geom_utm_gix ON ref.zone USING gist (geom_utm);
CREATE INDEX zone_geom_gix     ON ref.zone USING gist (geom);

CREATE TABLE ref.plan_zone (
    plan_id uuid    NOT NULL REFERENCES ref.plan ON DELETE CASCADE,
    role    text    NOT NULL CHECK (role IN ('get_parking', 'pickup', 'entrance', 'dropoff', 'set_parking')),
    zone_id integer NOT NULL REFERENCES ref.zone,
    PRIMARY KEY (plan_id, role)
);
CREATE INDEX ON ref.plan_zone (zone_id);

-- Bus <-> plan assignment (from GET /buses: busId = "planId:index").
CREATE TABLE ref.bus_plan (
    b_id      bigint   PRIMARY KEY REFERENCES ref.bus,
    plan_id   uuid     NOT NULL REFERENCES ref.plan,
    bus_index smallint NOT NULL CHECK (bus_index >= 0),
    trips     smallint NOT NULL DEFAULT 1 CHECK (trips >= 1),
    UNIQUE (plan_id, bus_index)
);
CREATE INDEX ON ref.bus_plan (plan_id);
