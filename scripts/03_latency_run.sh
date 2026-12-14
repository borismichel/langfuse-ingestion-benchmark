#!/usr/bin/env bash
# 03 - Latency run: ingestion-to-query lag, idle vs 1x vs 2x load
#
# PURPOSE  Runs the canary on a fixed cadence while 02_loadgen.py adds load, one phase at a time,
#          tags every canary result with its phase, then hands off to 04 (completeness) and
#          07 (p50/p95/p99 + pass/fail). For the masking comparison, run it twice (masking off,
#          masking on) and feed both result folders to `07_summarize.py compare`.
# SENDS    Canary: one tiny span per run (see 01_canary.py header).
#          Load:   synthetic 26-observation agent traces (see 02_loadgen.py header / --show-sample).
#          Reads:  /api/public/health?failIfNoRecentEvents=true every 15 s (stall check).
# PHASES   idle  -> canary only, IDLE_S
#          1x    -> LOAD_TPS_1X for LOAD1_S      (default 2.2 t/s = 57 obs/s)
#          2x    -> LOAD_TPS_2X for LOAD2_S      (default 4.4 t/s)
#          drain -> canary only, DRAIN_S        (backlog must drain; canary back to baseline)
#          Optional extra phase: STRESS_TPS>0 adds a "stress" phase (e.g. 22 = 10x) for STRESS_S.
#          A phase with 0 seconds is skipped.
# CONFIG   keys/benchmark.env (template: benchmark.env.example), loaded with `. ./load_env.sh`;
#          inline VAR=value before the command overrides the file for one run.
# ENV      LANGFUSE_* (benchmark project), LANGFUSE_EXPECT_PROJECT, PY (python, default .venv/bin/python)
#          CANARY_EVERY (30 s), IDLE_S (300), LOAD1_S (600), LOAD2_S (300), DRAIN_S (120),
#          LOAD_TPS_1X (2.2), LOAD_TPS_2X (4.4), STRESS_TPS (0), STRESS_S (180), OUT (results/<ts>)
# OUTPUT   $OUT/canary.jsonl  one line per canary run: {"t","phase","exit","result":{...}}
#          $OUT/health.log    stall-check HTTP code every 15 s
#          $OUT/events.log    phase start/end      $OUT/load-run-*.json  loadgen manifests
#          then prints the 04 (completeness) and 07 (latency) reports.
# PASS     per phase: canary p99 <= CANARY_THRESHOLD_S (default 60 s), 0 timeouts/errors,
#          stall check 200 throughout; completeness 100% read back, 0 client drops.
# TIME     defaults = 5 + 10 + 5 + 2 min = ~22 min. Quick trial: IDLE_S=120 LOAD1_S=300 LOAD2_S=180.
#          Idle-only baseline (60 min, canary every minute): IDLE_S=3600 LOAD1_S=0 LOAD2_S=0 DRAIN_S=0 CANARY_EVERY=60
set -uo pipefail
cd "$(dirname "$0")/.."
PY=${PY:-.venv/bin/python}
: "${LANGFUSE_BASE_URL:?not set - run '. ./load_env.sh' first}"
BASE=${LANGFUSE_BASE_URL%/}
OUT=${OUT:-results/latency-$(date -u +%Y%m%dT%H%M%SZ)}; mkdir -p "$OUT"
CANARY_EVERY=${CANARY_EVERY:-30}; IDLE_S=${IDLE_S:-300}; LOAD1_S=${LOAD1_S:-600}; LOAD2_S=${LOAD2_S:-300}
DRAIN_S=${DRAIN_S:-120}; STRESS_TPS=${STRESS_TPS:-0}; STRESS_S=${STRESS_S:-180}
"$PY" scripts/00_preflight.py >/dev/null || { echo "preflight FAILED - run scripts/00_preflight.py"; exit 1; }
# "setup" = no phase yet: the loops below wait until the first real phase starts.
echo setup > "$OUT/phase"; STOP="$OUT/.stop"; rm -f "$STOP"
# warm-up canary (not recorded): on an idle instance the stall check is 503 until something was
# written in the last 3 min - write once first so the health poll measures the run, not the past.
"$PY" scripts/01_canary.py >/dev/null 2>&1; sleep 2
ts(){ date -u +%FT%TZ; }
pos(){ [ "${1%.*}" -gt 0 ] 2>/dev/null; }   # true if $1 is a number > 0

# canary loop (background): one run every CANARY_EVERY s, each line tagged with the current phase
( while [ ! -f "$STOP" ]; do s=$(ts); ph=$(cat "$OUT/phase")
    [ "$ph" = setup ] && { sleep 1; continue; }
    out=$("$PY" scripts/01_canary.py 2>/dev/null); rc=$?   # canary self-limits (CANARY_TIMEOUT_S)
    echo "{\"t\":\"$s\",\"phase\":\"$ph\",\"exit\":$rc,\"result\":${out:-null}}" >> "$OUT/canary.jsonl"
    sleep "$CANARY_EVERY"; done ) &
# stall-check poll (background)
( while [ ! -f "$STOP" ]; do ph=$(cat "$OUT/phase")
    [ "$ph" = setup ] && { sleep 1; continue; }
    echo "$(ts) $ph $(curl -s -m 5 -o /dev/null -w '%{http_code}' \
      "$BASE/api/public/health?failIfNoRecentEvents=true")" >> "$OUT/health.log"; sleep 15; done ) &

phase(){ echo "$1" > "$OUT/phase"; echo "$(ts) START $1 ${2:+tps=$2} secs=$3" | tee -a "$OUT/events.log"; }
load(){  # $1 phase, $2 tps, $3 seconds (0 = skip the phase, e.g. for an idle-only baseline)
  pos "$3" || return 0
  phase "$1" "$2" "$3"
  procs=$(( ${2%.*} / 30 + 1 ))
  LOAD_TAG="$1" LOAD_TPS="$2" LOAD_SECONDS="$3" LOAD_PROCS=$procs RESULTS_DIR="$OUT" \
    "$PY" scripts/02_loadgen.py >> "$OUT/load.jsonl" 2>> "$OUT/load.stderr"
  echo "$(ts) END $1 rc=$?" | tee -a "$OUT/events.log"; }

if pos "$IDLE_S"; then phase idle "" "$IDLE_S"; sleep "$IDLE_S"; fi
load load-1x "${LOAD_TPS_1X:-2.2}" "$LOAD1_S"
load load-2x "${LOAD_TPS_2X:-4.4}" "$LOAD2_S"
if [ "$STRESS_TPS" != "0" ]; then load stress "$STRESS_TPS" "$STRESS_S"; fi
if pos "$DRAIN_S"; then phase drain "" "$DRAIN_S"; sleep "$DRAIN_S"; fi
touch "$STOP"; wait; echo "$(ts) DONE" | tee -a "$OUT/events.log"

if ls "$OUT"/load-run-*.json >/dev/null 2>&1; then
  echo; echo "### completeness (sent vs read back)"; "$PY" scripts/04_completeness.py "$OUT"/load-run-*.json | grep -v '^{'
fi
echo; echo "### latency summary"; "$PY" scripts/07_summarize.py latency "$OUT"
