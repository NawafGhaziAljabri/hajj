#!/usr/bin/env bash
# Run the batch part of the pipeline, in order, after the ingester has captured the feed.
#   ./run_pipeline.sh            all steps
#   ./run_pipeline.sh dq         only raw -> silver (data quality)
#   ./run_pipeline.sh mob        only trajectories + zone events + compliance
#   ./run_pipeline.sh analytics  only the two questions
set -euo pipefail
cd "$(dirname "$0")"
DB="${DATABASE_URL:-postgresql://student:student@localhost:5432/transit}"
PSQL=(psql "$DB" -v ON_ERROR_STOP=1 -X -q)
step=${1:-all}

if [[ $step == all || $step == dq ]]; then
  echo "== raw -> silver | dq.rejected_position";   "${PSQL[@]}" -f sql/transform/20_raw_to_silver.sql
fi
if [[ $step == all || $step == mob ]]; then
  echo "== trajectories";                           "${PSQL[@]}" -f sql/transform/30_trajectories.sql
  echo "== zone events";                            "${PSQL[@]}" -f sql/transform/31_zone_events.sql
  echo "== plan compliance";                        "${PSQL[@]}" -f sql/transform/32_plan_compliance.sql
fi
if [[ $step == all || $step == analytics ]]; then
  echo "== M1 row-count report";                    "${PSQL[@]}" -f sql/analytics/m1_row_count_report.sql > docs/m1_row_count_report.txt
  echo "== Q1 bus speed";                           "${PSQL[@]}" -f sql/analytics/q1_bus_speed.sql > docs/q1_bus_speed.txt
  echo "== Q2 indexes";                             python tools/bench_indexes.py --out docs/index_benchmark.md
  echo "results in docs/"
fi
