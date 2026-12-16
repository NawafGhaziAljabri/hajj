#!/usr/bin/env bash
# Same as run_pipeline.sh, but runs psql INSIDE the db container, so nothing
# needs to be installed on Windows. Works in Git Bash.
#   bash run_pipeline_docker.sh            all steps
#   bash run_pipeline_docker.sh dq | mob | analytics
set -euo pipefail
cd "$(dirname "$0")"
export MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*'   # stop Git Bash from rewriting /sql/... paths
PSQL=(docker compose exec -T db psql -U student -d transit -v ON_ERROR_STOP=1 -X)
PY=$(command -v py || command -v python3 || command -v python)
step=${1:-all}
mkdir -p docs/results

if [[ $step == all || $step == dq ]]; then
  echo "== raw -> silver | dq.rejected_position"; "${PSQL[@]}" -f /sql/transform/20_raw_to_silver.sql
fi
if [[ $step == all || $step == mob ]]; then
  echo "== trajectories";    "${PSQL[@]}" -f /sql/transform/30_trajectories.sql
  echo "== zone events";     "${PSQL[@]}" -f /sql/transform/31_zone_events.sql
  echo "== plan compliance"; "${PSQL[@]}" -f /sql/transform/32_plan_compliance.sql
fi
if [[ $step == all || $step == analytics ]]; then
  echo "== M1 row-count report"; "${PSQL[@]}" -f /sql/analytics/m1_row_count_report.sql > docs/results/m1_row_count_report.txt
  echo "== Q1 bus speed";        "${PSQL[@]}" -f /sql/analytics/q1_bus_speed.sql > docs/results/q1_bus_speed.txt
  echo "== Q2 indexes";          "$PY" tools/bench_indexes.py --out docs/results/index_benchmark.md
  echo "results in docs/results/"
fi
