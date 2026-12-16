# Schema decisions (Milestone 2)

ER diagram: `er_diagram.png` / `er_diagram.svg` (source `er_diagram.dot`). DDL: `sql/ddl/02_ref.sql`.

## Layers

| Schema | Content | Written by |
|---|---|---|
| `raw` | stream records exactly as received (+ jsonb payload), `/status` polls, load audit, connection log | `ingest/ingester.py` |
| `ref` | staging copies of the CSVs and `/buses`, and the normalized reference model | `load_reference.py`, `10_ref_populate.sql` |
| `silver` | clean, typed, de-duplicated positions with simulated time | `20_raw_to_silver.sql` |
| `dq` | rejected rows with reason, rules, skewed devices, summaries | `20_raw_to_silver.sql` |
| `mob` | trajectories, zone visits, trips, plan compliance | `30_*`, `31_*`, `32_*` |
| `dw` | analytics views | `sql/analytics/*` |

## Normalization (3NF)

`plans.csv` is one wide table of 26 columns. Repeating groups and transitive dependencies were moved out:

* **company / office.** `owner_office_number` is *not* a key on its own: office `132` files plans for two
  companies. So `office` has its own surrogate key and `UNIQUE (company_id, office_number)`. A plan
  stores only `office_id`; storing the company on the plan as well would be a transitive dependency
  (plan -> office -> company).
* **plan_type, phase, transport_type** are lookup tables (Arabic names stored once, UTF-8). The number
  of trips per bus depends on the transport type, not on the plan, so it lives on `transport_type`.
* **carrier.** `carrier_code -> carrier_name` (1:1), so the name is stored once in `carrier`; a bus points
  to its carrier.
* **zone.** 57 plans reference only 4 parking areas, 7 pickup points, 5 gates and 20 drop-off areas.
  Zones are deduplicated by `(zone_type, geometry)` and **not by name**: some pickup names (for example
  `C-036`) are used for two different points. `plan_zone (plan_id, role, zone_id)` links each plan to its
  five roles (get_parking, pickup, entrance, dropoff, set_parking).
* **bus_plan** is the bus-to-plan assignment from `GET /buses` (`busId = planId:index`); `b_id` is the
  primary key because every bus belongs to exactly one plan in this data, and
  `UNIQUE (plan_id, bus_index)` protects the index inside a plan.

## Constraints that protect data quality

* `NOT NULL` on every column the pipeline depends on; `CHECK` on counts (`number_of_buses > 0`,
  `seats BETWEEN 1 AND 120`), Hijri days 1-30, office numbers digits only, enumerated `zone_type` and `role`.
* `ref.zone`: `CHECK (ST_Covers(geom_utm, key_point_utm))` - every zone contains the point where buses
  stop (some drop-off and parking key points lie outside their polygon, so the zone is the polygon plus
  a 50 m disc around the key point); `CHECK (ST_IsValid(geom_utm))`.
* `silver.position`: `UNIQUE (b_id, run_no, sim_ts)` guarantees strictly increasing timestamps per
  trajectory (MobilityDB needs it); `CHECK (ang BETWEEN 0 AND 359)`, `sp >= 0`; FK to `ref.bus`.

## Geometry

Source geometries stay in SRID 4326 (as delivered). Metric copies in EPSG:32637 (UTM 37N) are
computed **once** and stored (`geom_utm`, `key_point_utm`, `path_utm`), with GiST indexes, so queries do
not transform large polygons again and again.

## Key point of a zone

The simulator stops a bus at: the pickup point, the gate point, and the "middle" of the drop-off and
parking areas, which it computes as the mean of the polygon vertices (closing vertex excluded).
`ref.vertex_mean()` reproduces that exactly, so our zones contain the real stop positions.
