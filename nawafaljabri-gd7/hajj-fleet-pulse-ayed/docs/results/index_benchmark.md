# Index benchmark (silver.position)

Table: 149,796 rows, 19 MB. Bus 100050 run 2; gate مدخل مواقف حجاج البر (zone 25). Median of 5 runs after one warm-up. Buffers = shared hit + read of the whole plan.

Existing indexes before the test: `position_pkey`; `position_b_id_run_no_sim_ts_key`

| Query | Index | Plan before | ms before | buffers before | Plan after | ms after | buffers after | build ms | index size |
|---|---|---|---:|---:|---|---:|---:|---:|---:|
| A. one bus, one run, in time order | B-tree (b_id, run_no, sim_ts) | Seq Scan | 5.69 | 2456 | Bitmap Heap Scan, Bitmap Index Scan on bench_idx | 0.11 | 132 | 53 | 5960 kB |
| B. buses within 200 m of gate 'مدخل مواقف حجاج البر' | GiST on ST_Transform(geom, 32637) | Seq Scan | 101.33 | 2852 | Bitmap Heap Scan, Bitmap Index Scan on bench_idx | 18.98 | 1771 | 213 | 6072 kB |
| C. reports per bus with speed > 5 km/h | B-tree (sp) | Seq Scan | 25.62 | 2456 | Seq Scan | 24.32 | 2456 | 58 | 3320 kB |

Selectivity of `sp > 5`: 95.3% of all rows.

## Cost for the ingester (insert 149,796 rows, median of 3)

| Indexes on the table | ms | vs no index |
|---|---:|---:|
| no index | 50 | 1.00x |
| B-tree (b_id, run_no, sim_ts) | 183 | 3.67x |
| GiST on ST_Transform(geom, 32637) | 556 | 11.12x |
| B-tree (sp) | 136 | 2.73x |
| all three | 844 | 16.88x |

Raw timings: `{"A. one bus, one run, in time order": [[5.88, 5.97, 5.47, 5.42, 5.69], [0.12, 0.11, 0.11, 0.08, 0.15]], "B. buses within 200 m of gate 'مدخل مواقف حجاج البر'": [[107.56, 103.61, 101.33, 97.67, 101.2], [18.98, 18.36, 17.92, 20.46, 20.43]], "C. reports per bus with speed > 5 km/h": [[26.36, 24.13, 23.25, 26.94, 25.62], [23.9, 25.15, 24.85, 24.32, 23.68]]}`
