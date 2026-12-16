# Data-quality report (Milestone 2)

Run of 15 Dec 2026 · local simulator, course fault profile, full fleet, speedFactor 10.
Source: `SELECT * FROM dq.summary_by_rule;` and `python tools/compare_faults.py --faults logs/faults.jsonl`.

Of **154,058** raw records, **149,796 (97.2 %)** reached `silver.position` and **4,262** went to
`dq.rejected_position`, with **0** unaccounted. Every fault type the simulator injected was caught at
**100 % recall**, and only **1** of the 4,262 rejected rows was not an injected fault.

## How it works

`sql/transform/20_raw_to_silver.sql` applies the rules in a fixed order (`dq.rule`). Each raw row gets
the first rule it fails and goes to `dq.rejected_position` with a `detail` jsonb (lag, distances,
duplicate-of id), or it goes to `silver.position`. `dq.summary` gives counts per rule per hour.

## Rules, thresholds and results

| # | Rule | Test and threshold | Rejected | Injected | Recall |
|---|---|---|---:|---:|---:|
| 1 | missing_field | any of `b_id, st, dt, lt, ln, sp, ang` NULL | 278 | 276 | 100 % |
| 2 | out_of_range | lat/lon outside WGS84, `sp` < 0 or > 250, `ang` outside 0-359 | 0 | – | – |
| 3 | zero_position | lat = lon = 0 | 154 | 153 | 100 % |
| 4 | out_of_area | > 0.2° (~20 km) outside the box of all plan geometries | 0 | – | – |
| 5 | unknown_bus | `b_id` not in `ref.bus` | 159 | 156 | 100 % |
| 6 | no_run | no `windowStart` at or before the record | 0 | – | – |
| 7 | exact_duplicate | same record already received; first arrival kept | 1,550 | 1,556 | 100 % |
| 8 | duplicate_bdt | same `(b_id, dt)` already received | 0 | – | – |
| 9 | clock skew | device median `st − dt` differs from fleet median by > 30 s | corrected | 5 devices | 100 % |
| 10 | late | `st − dt` (clock-corrected) > 30 s | 304 | 307 | 100 % |
| 11 | out_of_order | a newer report of the bus arrived first, or `st − dt` > 2 s | 1,516 | 1,523 | 100 % |
| 12 | gps_jump | segment into the point AND out of it impossible | 301 | 302 | 100 % |
| | **accepted (silver)** | | **149,796** | | |

A record that carried two faults is counted under the first rule it fails, which explains the small
differences between the "Rejected" and "Injected" columns.

## Why these thresholds

- **Lag.** A healthy device's `st − dt` is exactly 500 ms on every record. Re-sent records keep their device
  time but get a new send time, so their lag jumps to 7-15 s (out of order) or 60-300 s (late). 2 s is four
  times the normal lag and far below the smallest re-send delay; 30 s separates "late" from "out of order".
- **Clock skew.** A wrong device clock shifts every record of that bus by the same amount, so its median lag
  is far from the fleet's; the median ignores the few delayed records. Five devices were off by exactly
  ±90 s (389 records). Their positions are correct, so `dt` is shifted by the measured offset and the
  devices are listed in `dq.clock_skew_device` instead of losing five whole trajectories
  (`-v skew_action=reject` switches to rejection).
- **GPS jumps.** A segment is impossible when its implied speed in **simulated** time is above 150 km/h, or
  when it is more than 500 m longer than the bus could drive at its own reported speed. The second test is
  needed when reports are far apart (a 5 km jump over a 200 s gap is only 90 km/h). Both segments must be
  impossible, so the good point after a jump is kept.
- **Dropouts** have no record to reject. `dq.tracker_gap` lists silences longer than 30 s of wall time; all 45
  dropouts visible in the data were found (19 more happened at the end of a trip, where the track simply
  ends). Trajectories are split at these gaps.

## What was not rejected

The simulator also makes buses misbehave: no-shows, late departures, wrong entrance, off-route driving.
Those records are true positions of buses not following their plan, exactly what the operations room
wants to see, so they stay in silver and are reported by `sql/transform/32_plan_compliance.sql`.
