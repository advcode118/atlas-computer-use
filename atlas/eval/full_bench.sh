#!/usr/bin/env sh
# Full dev3 benchmark with the current defaults (warm worker, media blocking, HTTP replay, template slot fill).
# Detached-safe: run with  sh eval/full_bench.sh  from the atlas dir. Writes *_v3 results; never touches heldout3.
# Spend: shape_eval stops at --max-usd (2.5); ATLAS_CAP_USD raises the ledger cap for this run only.
set -u
cd "$(dirname "$0")/.."
export ATLAS_CAP_USD="${ATLAS_CAP_USD:-18}" PYTHONIOENCODING=utf-8
TAG=_v3
date "+start %Y-%m-%dT%H:%M:%S" > eval/results/full_bench$TAG.status
python -X utf8 -m eval.shape_eval --model gpt-6.1-sol --fresh --phases A,B,C,D --max-usd 2.5 --tag $TAG \
  > eval/results/dev3_shape_gpt-6.1-sol$TAG.log 2>&1
echo "shape_eval exit $?" >> eval/results/full_bench$TAG.status
IDS=$(python -X utf8 -c "from eval.dev3 import load_tasks; print(','.join(t['id'] for t in load_tasks()))")
python -X utf8 -m eval.replay_bench --rounds 2 --tasks "$IDS" --tag $TAG > eval/results/replay_bench$TAG.log 2>&1
echo "replay_bench exit $?" >> eval/results/full_bench$TAG.status
date "+done %Y-%m-%dT%H:%M:%S" >> eval/results/full_bench$TAG.status
