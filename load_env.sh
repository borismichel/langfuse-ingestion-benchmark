# load_env.sh - source me from the kit root:   . ./load_env.sh
# Loads keys/benchmark.env (another file: BENCHMARK_ENV=path/to/file . ./load_env.sh).
# 1. Drops EVERY LANGFUSE_* var already in your shell (e.g. production or Cloud keys from your
#    profile), so no script can write to the wrong instance by accident.
# 2. Exports every variable in the file (set -a).
# 3. Warns if LANGFUSE_EXPECT_PROJECT is missing (the safety check in lfcommon.py / 01_canary.py).
for v in $(env | grep -o '^LANGFUSE_[A-Z0-9_]*'); do unset "$v"; done
if [ ! -f "${BENCHMARK_ENV:-keys/benchmark.env}" ]; then
  echo "missing ${BENCHMARK_ENV:-keys/benchmark.env} - cp benchmark.env.example keys/benchmark.env" >&2
else
  set -a; . "${BENCHMARK_ENV:-keys/benchmark.env}"; set +a
  [ -z "${LANGFUSE_EXPECT_PROJECT:-}" ] && echo "WARNING: LANGFUSE_EXPECT_PROJECT not set - writing scripts will refuse to run" >&2
  echo "loaded ${BENCHMARK_ENV:-keys/benchmark.env}: LANGFUSE_BASE_URL=${LANGFUSE_BASE_URL:-<unset>}  LANGFUSE_EXPECT_PROJECT=${LANGFUSE_EXPECT_PROJECT:-<unset>}" >&2
fi
