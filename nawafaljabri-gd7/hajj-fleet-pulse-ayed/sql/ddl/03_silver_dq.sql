-- =====================================================================
-- Milestone 2 · Cleaned layer (silver) and data-quality layer (dq)
-- Every raw row ends up in exactly one of silver.position or
-- dq.rejected_position (filled by sql/transform/20_raw_to_silver.sql).
-- =====================================================================
SET client_encoding = 'UTF8';
CREATE SCHEMA IF NOT EXISTS silver;
CREATE SCHEMA IF NOT EXISTS dq;

DROP VIEW IF EXISTS dq.summary, dq.summary_by_rule, dq.tracker_gap CASCADE;
DROP TABLE IF EXISTS silver.position, dq.rejected_position, dq.rule, dq.clock_skew_device CASCADE;

-- The rules, in the order they are applied (first failing rule wins).
CREATE TABLE dq.rule (
    reason      text PRIMARY KEY,
    rule_order  smallint NOT NULL UNIQUE,
    description text NOT NULL
);
INSERT INTO dq.rule VALUES
 ('missing_field',   1, 'b_id, st, dt, lt, ln, sp or ang is NULL / not a number'),
 ('out_of_range',    2, 'lat outside [-90, 90], lon outside [-180, 180], speed < 0 or > 250 km/h, or heading outside 0-359'),
 ('zero_position',   3, 'position (0, 0) - "null island"'),
 ('out_of_area',     4, 'more than ~20 km outside the bounding box of all plan geometries'),
 ('unknown_bus',     5, 'b_id not in the bus list (buses.csv / GET /buses)'),
 ('no_run',          6, 'no simulator run started at or before the record (no windowStart)'),
 ('exact_duplicate', 7, 'identical record (all fields) already received'),
 ('duplicate_bdt',   8, 'another record with the same (b_id, dt) already received'),
 ('clock_skew',      9, 'device clock offset > skew threshold (rejected only when skew_action = reject), or device time ahead of server time'),
 ('late',           10, 'arrived far too late: st - dt (clock-corrected) above the late threshold'),
 ('out_of_order',   11, 'arrived after a newer report of the same bus, or delayed above the delay threshold'),
 ('gps_jump',       12, 'implied speed to the previous AND to the next report above the speed limit');

CREATE TABLE dq.rejected_position (
    position_id bigint PRIMARY KEY,               -- raw.position.position_id
    reason      text   NOT NULL REFERENCES dq.rule,
    b_id        bigint,
    run_no      integer,
    st          bigint,
    dt          bigint,
    detail      jsonb
);
CREATE INDEX ON dq.rejected_position (reason);

-- Devices whose clock is off by a constant (measured per bus and run).
CREATE TABLE dq.clock_skew_device (
    b_id           bigint  NOT NULL,
    run_no         integer NOT NULL,
    n_records      integer NOT NULL,
    median_lag_ms  bigint  NOT NULL,   -- median(st - dt) of this device
    fleet_lag_ms   bigint  NOT NULL,   -- median(st - dt) of the whole fleet
    offset_ms      bigint  NOT NULL,   -- median_lag - fleet_lag; corrected dt = dt + offset
    action         text    NOT NULL CHECK (action IN ('correct', 'reject')),
    PRIMARY KEY (b_id, run_no)
);

CREATE TABLE silver.position (
    position_id     bigint      PRIMARY KEY,      -- raw.position.position_id
    b_id            bigint      NOT NULL REFERENCES ref.bus,
    run_no          integer     NOT NULL,
    st              bigint      NOT NULL,
    dt              bigint      NOT NULL,         -- device time after clock correction (wall clock ms)
    dt_raw          bigint      NOT NULL,         -- device time as received
    sim_ts          timestamptz NOT NULL,         -- simulated time (handout 3.3)
    geom            geometry(Point, 4326) NOT NULL,
    sp              real        NOT NULL CHECK (sp >= 0),
    ang             smallint    NOT NULL CHECK (ang BETWEEN 0 AND 359),
    lag_ms          integer     NOT NULL,         -- st - dt (corrected)
    clock_offset_ms integer     NOT NULL DEFAULT 0,
    CHECK (dt <= st + 1000),                      -- nothing from the future after correction
    UNIQUE (b_id, run_no, sim_ts)                 -- tgeompointSeq needs strictly increasing times
);
