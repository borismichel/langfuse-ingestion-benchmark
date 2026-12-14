#!/usr/bin/env bash
# 06 - Fault checks: does every failure mode produce the right exit code (= the right alert)?
#
# PURPOSE  Each case runs the canary ONCE with one thing broken and checks the exit code that
#          your alert rules key on. Platform impact: none (only the canary's own call is affected).
# SENDS    Per case at most one tiny canary span (see 01_canary.py). Cases:
#            A healthy            -> exit 0 (ok)
#            B slow threshold     CANARY_THRESHOLD_S=0             -> exit 1 (slow  -> warning route)
#            C bad secret key     LANGFUSE_SECRET_KEY=wrong        -> exit 3 (auth  -> page route;
#                                 caught on the project check, before anything is written)
#            D unreachable host   LANGFUSE_BASE_URL=http://127.0.0.1:9 CANARY_TIMEOUT_S=10 -> exit 2 (timeout)
#            E missing env        LANGFUSE_PUBLIC_KEY unset        -> exit 3 (config_error)
#            F wrong project      LANGFUSE_EXPECT_PROJECT=not-this-project -> exit 3 (wrong_project, nothing written)
# CONFIG   keys/benchmark.env (template: benchmark.env.example), loaded with `. ./load_env.sh`.
# ENV      LANGFUSE_* (benchmark project), PY. OUTPUT one line per case + PASS/FAIL. TIME ~30 s.
# PASS     every case returns its expected exit code.
cd "$(dirname "$0")/.."
PY=${PY:-.venv/bin/python}; fail=0
run(){ exp=$1; label=$2; shift 2
  out=$(env "$@" "$PY" scripts/01_canary.py 2>/dev/null); rc=$?
  [ "$rc" = "$exp" ] && r=PASS || { r=FAIL; fail=1; }
  printf '%-4s %-20s exit=%s (want %s)  %s\n' "$r" "$label" "$rc" "$exp" "$(echo "$out" | cut -c1-140)"; }
run 0 "A healthy"
run 1 "B slow threshold"   CANARY_THRESHOLD_S=0
run 3 "C bad secret key"   LANGFUSE_SECRET_KEY=sk-lf-wrong
run 2 "D unreachable host" LANGFUSE_BASE_URL=http://127.0.0.1:9 CANARY_TIMEOUT_S=10
run 3 "E missing env"      -u LANGFUSE_PUBLIC_KEY
run 3 "F wrong project"    LANGFUSE_EXPECT_PROJECT=not-this-project
exit $fail
