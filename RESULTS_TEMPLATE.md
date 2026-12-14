# Langfuse ingestion benchmark - results

Instance: ______  Langfuse server v______  Python SDK 5.3.0  Benchmark project: platform-canary
Run by: ______   Dates: ______   Lag target (CANARY_THRESHOLD_S): ______ s
Instance shape: web ___ x ___ CPU, worker ___ x ___ CPU, ClickHouse ______, Redis ______
Load: 1x = ___ traces/s (___ obs/s), 2x = ___ traces/s
Steps run (RUNBOOK 1-8): ______   Not run, and why: ______

## Lag under load   (paste the `07_summarize.py latency` tables from steps 4 and 5)

| Phase | Runs | ok / slow / timeout / error | Lag p50 | p95 | p99 | max (s) | Stall check (HTTP: count) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| idle (60 min baseline) | | | | | | | |
| load-1x | | | | | | | |
| load-2x | | | | | | | |
| drain | | | | | | | |

Completeness (`04_completeness.py`): sent ___ / read back ___ traces (___ %), client drops ___.
Criteria: p99 <= target in every phase [ ]   0 timeouts [ ]   100% read back [ ]

## Masking off vs on   (paste the `07_summarize.py compare` table from step 6)

| Phase | off runs | off p50 | off p95 | off p99 | on runs | on p50 | on p95 | on p99 | p99 delta (s) | on timeout / error | Verdict |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| load-1x | | | | | | | | | | | |
| load-2x | | | | | | | | | | | |

Callback timeout ___ ms, max retries ___, fail-closed ___, callback location (sidecar / service) ______.
Masking confirmed on a sample trace from the masking-on run [ ]

## Stall test   (paste the `07_summarize.py stall` table from step 7)

| Signal | Pass line | Measured | Alert fired in (tool / channel) |
| --- | --- | --- | --- |
| Stall check non-200 after worker -> 0 | <= 4 min | | |
| Canary failing (2 consecutive) | <= 7 min | | |
| Stall check back to 200 after restart | <= 10 min | | |
| First ok canary after restart | <= 10 min | | |
| In-flight canary across recovery | late, not lost | | |
| Background load read back | 100% | | |

## Fault checks and alert rules   (steps 3 and 8)

Fault checks (`06_fault_checks.sh`): ___ / 6 PASS.

| Alert | Rule in your tool | Fired / cleared in test (time) | Route / channel | Threshold |
| --- | --- | --- | --- | --- |
| Canary slow | | | | |
| Canary failing | | | | |
| Canary missing (CronJob suspended 8 min) | | | | |
| Ingestion stall (failIfNoRecentEvents) | | | | |
| Worker wedged (liveness) | | | | |

No false pages in a 60-minute healthy run [ ]

## Anything odd (logs, errors, timings), and tuning changes made

- 
