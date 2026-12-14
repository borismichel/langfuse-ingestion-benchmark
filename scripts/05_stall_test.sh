#!/usr/bin/env bash
# 05 - Stall test: worker scaled to 0 -> do the alarms fire, and does everything recover?
#
# PURPOSE  Simulates the canary CronJob (1-min schedule, concurrencyPolicy Forbid = a still-running
#          canary blocks the next tick) next to a 15 s health poll, stops the Langfuse worker,
#          starts it again, and reports time-to-alert / time-to-recover.
#          With the worker down, the web pods still ACCEPT OTLP (HTTP 200 - events queue in Redis and
#          blob storage) but nothing gets written to ClickHouse: exactly the "silent stall" the
#          canary + failIfNoRecentEvents check exist to catch.
# SENDS    Canary every minute (one tiny span - see 01_canary.py). Light background load
#          (STALL_LOAD_TPS, default 0.5 t/s synthetic agent traces, see 02_loadgen.py) so the
#          backlog/drain is realistic. Health reads only otherwise.
# FAULT    STOP_CMD / START_CMD - REQUIRED, your platform's way to stop and start the worker:
#            Docker Compose : STOP_CMD="docker stop <compose-project>-langfuse-worker-1"
#                             START_CMD="docker start <compose-project>-langfuse-worker-1"
#            Kubernetes     : STOP_CMD="kubectl -n <ns> scale deploy/<langfuse-worker> --replicas=0"
#                             START_CMD="kubectl -n <ns> scale deploy/<langfuse-worker> --replicas=<N>"
#          NON-PRODUCTION ONLY (or an approved window): ingestion processing stops for the whole
#          instance while the worker is down. Nothing is changed except the replica count.
#          If a GitOps controller (Argo CD self-heal, Flux) or KEDA manages the worker, it will
#          undo the scale-down - pause it for the test.
# CONFIG   keys/benchmark.env (template: benchmark.env.example), loaded with `. ./load_env.sh`;
#          inline VAR=value before the command overrides the file for one run.
# ENV      LANGFUSE_* (benchmark project), LANGFUSE_EXPECT_PROJECT, STOP_AT (s after start, default 120),
#          DOWN_S (worker down for, default 420 = 7 min), AFTER_S (observe after restart, 300),
#          CANARY_TIMEOUT_S (120, as in the CronJob), WORKER_HEALTH_URL (optional), OUT
# OUTPUT   $OUT/canary.jsonl (start/end/exit/result per run), $OUT/health.log, $OUT/events.log
#          then 07_summarize.py stall: time to first 503, first canary failure, "canary failing"
#          page (2 consecutive), recovery, and what happened to the in-flight canary.
# PASS     stall check non-200 <= 4 min; page (2 consecutive canary failures) <= 7 min;
#          stall check back to 200 and first ok canary <= 10 min after restart; in-flight canary
#          comes back late, not lost; 04 completeness 100% for the background load.
# TIME     default 2 + 7 + 5 = 14 min.
set -uo pipefail
cd "$(dirname "$0")/.."
PY=${PY:-.venv/bin/python}
: "${LANGFUSE_BASE_URL:?not set - run '. ./load_env.sh' first}"
: "${STOP_CMD:?set STOP_CMD (see header)}"; : "${START_CMD:?set START_CMD (see header)}"
BASE=${LANGFUSE_BASE_URL%/}
OUT=${OUT:-results/stall-$(date -u +%Y%m%dT%H%M%SZ)}; mkdir -p "$OUT"
STOP_AT=${STOP_AT:-120}; DOWN_S=${DOWN_S:-420}; AFTER_S=${AFTER_S:-300}
export CANARY_TIMEOUT_S=${CANARY_TIMEOUT_S:-120}
TOTAL=$(( STOP_AT + DOWN_S + AFTER_S ))
# Loops stop on a flag file written AFTER_S after the restart - not at a fixed clock time, so a slow
# `docker stop`/`kubectl scale` or a stalled host can't eat the recovery window.
DONEF="$OUT/.done"; rm -f "$DONEF"
"$PY" scripts/00_preflight.py >/dev/null || { echo "preflight FAILED - run scripts/00_preflight.py"; exit 1; }
ts(){ date -u +%FT%TZ; }
"$PY" scripts/01_canary.py >/dev/null 2>&1; sleep 2   # warm-up write so the stall check starts at 200
echo "$(ts) BEGIN total=${TOTAL}s stop_at=+${STOP_AT}s down=${DOWN_S}s" | tee "$OUT/events.log"

( while [ ! -f "$DONEF" ]; do   # health poll every 15 s
    w=$(curl -s -m 5 -o /dev/null -w '%{http_code}' "$BASE/api/public/health?failIfNoRecentEvents=true")
    k=-; [ -n "${WORKER_HEALTH_URL:-}" ] && k=$(curl -s -m 5 -o /dev/null -w '%{http_code}' "$WORKER_HEALTH_URL?failIfQueueConsumptionStuck=true")
    echo "$(ts) $w $k" >> "$OUT/health.log"; sleep 15; done ) &

LOAD_TAG=stall-bg LOAD_TPS=${STALL_LOAD_TPS:-0.5} LOAD_SECONDS=$TOTAL RESULTS_DIR="$OUT" \
  "$PY" scripts/02_loadgen.py >> "$OUT/load.jsonl" 2>> "$OUT/load.stderr" &   # runs ~TOTAL s
LOAD_PID=$!

( while [ ! -f "$DONEF" ]; do   # CronJob "* * * * *" + Forbid: next run on the next free minute tick
    s=$(ts); out=$("$PY" scripts/01_canary.py 2>/dev/null); rc=$?
    echo "{\"start\":\"$s\",\"end\":\"$(ts)\",\"exit\":$rc,\"result\":${out:-null}}" >> "$OUT/canary.jsonl"
    [ -f "$DONEF" ] || sleep $(( 60 - $(date +%s) % 60 )); done ) &

abort(){ echo "$(ts) ABORT $1" | tee -a "$OUT/events.log"; touch "$DONEF"; kill "$LOAD_PID" 2>/dev/null; wait; exit 1; }

sleep "$STOP_AT"; echo "$(ts) STOP worker: $STOP_CMD" | tee -a "$OUT/events.log"
eval "$STOP_CMD" >/dev/null || abort "STOP_CMD failed - worker not stopped, nothing was tested (check rights / command)"
sleep "$DOWN_S"; echo "$(ts) START worker: $START_CMD" | tee -a "$OUT/events.log"
if ! eval "$START_CMD" >/dev/null; then
  echo "!!! START_CMD FAILED - THE WORKER IS STILL DOWN. Start it by hand now: $START_CMD" | tee -a "$OUT/events.log"
fi
sleep "$AFTER_S"; touch "$DONEF"
wait; echo "$(ts) DONE" | tee -a "$OUT/events.log"
"$PY" scripts/07_summarize.py stall "$OUT"
echo; echo "### background load completeness"; SETTLE_S=60 "$PY" scripts/04_completeness.py "$OUT"/load-run-*.json | grep -v '^{'
