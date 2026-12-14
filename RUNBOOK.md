# Runbook

Run everything from the kit root. Steps 0-5 need only keys and a shell. Steps 6-8 need your
platform team (masking service, worker, cluster). Reference numbers come from Langfuse's own run
(self-hosted v4.94.0, Docker Compose, single web + worker, 8 vCPU).

**Config, one file:** `keys/benchmark.env`, created from `benchmark.env.example`, loaded with
`. ./load_env.sh`. Every script and the CronJob use the same variable names. Inline `VAR=value`
before a command overrides the file for that run.

**Pass lines** use `CANARY_THRESHOLD_S` (default 60 s) as the lag target. Set it to your own
target in `keys/benchmark.env` before you start.

| Step | What | Time | Run alone? |
| --- | --- | --- | --- |
| 0 | Setup | 10 min | Yes |
| 1 | Preflight | 1 min | Yes |
| 2 | Check what is sent | 5 min | Yes |
| 3 | Canary once + fault checks | 1 min | Yes |
| 4 | Idle baseline | 60 min, unattended | Yes |
| 5 | Lag under load + completeness | ~35 min | Yes, with an OK to load the instance |
| 6 | Masking off vs on | 2 x 10 min | No - worker config change |
| 7 | Stall test | 15 min | No - scale rights, non-production |
| 8 | CronJob and alerts | 1-2 h | No - cluster deploy, alerting owner |
| 9 | Record results | 10 min | Yes |

## 0. Setup - 10 min

1. In Langfuse, create a project named `platform-canary` and an API key pair for it.
2. On a machine that reaches Langfuse through the same ingress as your applications:

```bash
git clone https://github.com/borismichel/langfuse-ingestion-benchmark.git && cd langfuse-ingestion-benchmark
python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt     # langfuse 5.3.0, Python 3.11+
cp benchmark.env.example keys/benchmark.env && chmod 600 keys/benchmark.env
mkdir -p results
```

3. Edit `keys/benchmark.env`:
   - `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`: the `platform-canary` keys.
   - `LANGFUSE_BASE_URL`: the URL your applications send traces to.
   - `LANGFUSE_EXPECT_PROJECT`: keep `platform-canary`, or the name you chose.
   - `CANARY_THRESHOLD_S`: your lag target in seconds.
   - `LOAD_TPS_1X` / `LOAD_TPS_2X`: your rate (README, "Choosing your load level").
   - For step 7 only: `STOP_CMD` / `START_CMD`.

## 1. Preflight - 1 min

```bash
. ./load_env.sh                        # drops stray LANGFUSE_* from your shell, loads keys/benchmark.env
export PY=.venv/bin/python
$PY scripts/00_preflight.py
```

Pass: last line `"preflight": "PASS"`, the line `target project: keys -> project 'platform-canary'`,
and the server version. `WARN stall check ... 503` is normal before the first write. A different
project name means wrong keys: stop.

Run `. ./load_env.sh` and `export PY=...` again in every new shell.

## 2. Check what is sent - 5 min, sends nothing

```bash
$PY scripts/01_canary.py --show-payload            # the one span the canary sends
$PY scripts/02_loadgen.py --show-sample | less      # one full 26-observation synthetic trace
```

## 3. Canary once + fault checks - 1 min

```bash
$PY scripts/01_canary.py; echo "exit=$?"
scripts/06_fault_checks.sh 2>&1 | tee results/faults.txt
```

Pass: canary exit 0, then six `PASS` lines. Each exit code is one alert route:

| Case | Exit | Status |
| --- | --- | --- |
| A healthy | 0 | `ok` |
| B slow threshold | 1 | `slow` |
| C bad secret key | 3 | `auth_error` (caught before writing) |
| D unreachable host | 2 | `timeout` |
| E missing env | 3 | `config_error` |
| F wrong project | 3 | `wrong_project` (nothing written) |

Reference: canary lag 1.04 s; 6/6 PASS.

## 4. Idle baseline - 60 min, unattended

```bash
OUT=results/baseline IDLE_S=3600 LOAD1_S=0 LOAD2_S=0 DRAIN_S=0 CANARY_EVERY=60 scripts/03_latency_run.sh
```

Pass: `idle: PASS` (p99 <= your threshold, 0 timeouts, stall check 200). Reference: p50 1.04 s,
p99 2.08 s. If the CronJob from step 8 already runs, 60 minutes of its JSON log lines do the same job.

## 5. Lag under load + completeness - ~35 min

```bash
OUT=results/latency IDLE_S=0 LOAD1_S=1200 LOAD2_S=600 scripts/03_latency_run.sh
```

Runs 20 min at `LOAD_TPS_1X`, 10 min at `LOAD_TPS_2X`, 2 min drain, then prints the completeness
and latency reports. Optional stress phase: add `STRESS_TPS=22 STRESS_S=180`.

Pass: every phase `PASS`; completeness `RESULT PASS` (100% read back); `client drops` all 0.

| Reference | Runs | p50 | p99 | Read back |
| --- | --- | --- | --- | --- |
| load-1x (2.2 t/s) | 10 | 1.04 | 1.05 | 100% |
| load-2x (4.4 t/s) | 6 | 1.04 | 1.05 | 100% |
| stress (22 t/s, 572 obs/s) | 3 | 1.05 | 1.05 | 100% |

## 6. Masking off vs on - 2 x 10 min, platform team

Needs the Enterprise licence and a deployed masking callback. Masking applies to OpenTelemetry
ingestion, which is what the canary and the load generator use.

```bash
# OFF: worker without LANGFUSE_INGESTION_MASKING_CALLBACK_URL
OUT=results/masking-off IDLE_S=0 LOAD1_S=300 LOAD2_S=180 DRAIN_S=60 CANARY_POLL_S=0.25 CANARY_EVERY=10 scripts/03_latency_run.sh
# ON: set the callback URL on the worker, restart it, then
OUT=results/masking-on  IDLE_S=0 LOAD1_S=300 LOAD2_S=180 DRAIN_S=60 CANARY_POLL_S=0.25 CANARY_EVERY=10 scripts/03_latency_run.sh
$PY scripts/07_summarize.py compare results/masking-off results/masking-on | tee results/masking-compare.md
```

`CANARY_POLL_S=0.25` gives sub-second resolution; at the default 1 s poll a callback that adds a
few hundred milliseconds is invisible. `CANARY_EVERY=10` gives about 27 and 16 samples per phase.

The table shows per phase off/on p50, p95, p99, the p99 delta (what the callback adds), and
timeouts/errors with masking on. PASS = masking-on p99 <= your threshold and no timeouts or errors.

Also record:
- `LANGFUSE_INGESTION_MASKING_CALLBACK_TIMEOUT_MS` (default 500),
  `LANGFUSE_INGESTION_MASKING_MAX_RETRIES` (default 1),
  `LANGFUSE_INGESTION_MASKING_CALLBACK_FAIL_CLOSED` (default false).
- **Whether masking actually ran.** The default is fail-open: if the callback fails or times out,
  events are stored unmasked and lag looks fine. Open one synthetic trace from the masking-on run
  in the UI and confirm it went through your callback (for example, have the callback add a marker).

## 7. Stall test - 15 min, non-production + change window

Stops the worker for 7 minutes. Ingestion is accepted but not processed for the whole instance
during that time, then catches up.

```bash
OUT=results/stall scripts/05_stall_test.sh     # needs STOP_CMD / START_CMD in keys/benchmark.env
```

Kubernetes: `STOP_CMD="kubectl -n <ns> scale deploy/<worker> --replicas=0"`,
`START_CMD="kubectl -n <ns> scale deploy/<worker> --replicas=<N>"`. Pause any GitOps self-heal or
autoscaler on the worker first, or it undoes the scale-down. If `STOP_CMD` fails the script aborts;
if `START_CMD` fails it says so loudly and you start the worker by hand.

| Signal | Reference (2 runs) | Pass line |
| --- | --- | --- |
| Stall check first non-200 | +3.0 min | <= 4 min |
| Page: 2 consecutive canary failures | +5.6-5.8 min | <= 7 min |
| Stall check back to 200 | 21-22 s after restart | <= 10 min |
| First fresh canary ok | 28-37 s after restart | <= 10 min |
| In-flight canary / background load | late, not lost / 100% read back | not lost |

With the worker down the web pods still answer 200 to the SDK. Only the canary and the
`failIfNoRecentEvents` health check see the stall.

## 8. CronJob and alerts - cluster deploy + alerting owner

Follow [deploy/README.md](deploy/README.md) to build the image, create the secret and apply the
CronJob, then add the rules from [deploy/ALERTS.md](deploy/ALERTS.md) to your alerting tool.

Test them:
1. Leave the CronJob running for one healthy hour: no pages.
2. Suspend it for 8 minutes: the "canary missing" alert pages. Resume.
3. If you run step 7 after this, note when each alert fired and cleared.

## 9. Record results - 10 min

Fill in `RESULTS_TEMPLATE.md`: paste the tables printed at the end of steps 4-7 and add your
instance shape (web / worker replicas and CPU, ClickHouse and Redis sizing, server version).
To reprint a table: `$PY scripts/07_summarize.py latency results/latency`.

The `results/` folder holds only run logs: timings, HTTP codes, trace ids of synthetic data,
counts. No keys, no payloads.

## Clean up

- Synthetic traces carry the tag `benchmark` and environment `load`; the canary uses environment
  `canary`. Delete the `platform-canary` project to remove everything, or keep it for the CronJob
  and set a data retention on it.
- Delete `keys/benchmark.env` when you are done, and revoke the key pair if the canary does not
  keep using it.

## Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `ABORT: keys point at project 'X'` / `wrong_project` | Shell still has other `LANGFUSE_*`, or wrong keys in the file | `. ./load_env.sh` again; check `keys/benchmark.env` |
| `ABORT: LANGFUSE_EXPECT_PROJECT not set` | Line missing in `keys/benchmark.env` | Add `LANGFUSE_EXPECT_PROJECT=platform-canary` |
| `missing keys/benchmark.env` | File not created | `cp benchmark.env.example keys/benchmark.env` |
| `LANGFUSE_BASE_URL: not set` | New shell without the config | `. ./load_env.sh` |
| `cannot reach https://...` | Wrong URL, proxy, or no network path | Check `LANGFUSE_BASE_URL`; `curl -s $LANGFUSE_BASE_URL/api/public/health` |
| Canary exit 3 `auth_error` 401 | Wrong key pair, or wrong host for these keys | Recreate keys in the project; check `LANGFUSE_BASE_URL` |
| Canary exit 2 on a stack that looks healthy | Worker not running or not consuming | Worker pod / container status and logs; worker health on `:3030/api/health` |
| Preflight FAIL `server v... < 4.59.0` | Server older than SDK v5 supports | Upgrade, or set `langfuse>=4.7,<5` in `requirements.txt` and reinstall |
| `compare` says no phase in both runs | Different phases in the two runs | Use the same `IDLE_S` / `LOAD1_S` / `LOAD2_S` for off and on |
| Lag ~2.08 s on single runs | First poll missed twice (cold start) | Normal; settles to ~1.05 s |
| Stall check 503 when idle | Nothing written in 3 min | Normal until the canary runs every minute |
| `client drops` > 0 | SDK export queue full or export timeouts on the client | Lower the rate or raise `LOAD_PROCS`; check network. Nothing server-side shows it |
| `05` exits "set STOP_CMD" | `STOP_CMD` / `START_CMD` still commented out | Uncomment them in `keys/benchmark.env` |
| `05` prints `ABORT STOP_CMD failed` | No rights to scale, or wrong command | Run the command by hand first |

## Findings -> tuning

Documented settings, from langfuse.com/self-hosting/configuration/scaling,
health-readiness-endpoints and security/data-masking. Change only what your results point to,
then re-run the step that showed the problem.

| If the results show | Lever |
| --- | --- |
| Lag grows with load, worker CPU high | Add worker replicas; the docs treat > 50% CPU on a 2-CPU worker as saturated |
| Ingestion slows the UI / public API reads | Separate web deployment for `/api/public/ingestion*`, `/api/public/otel*`, `/api/public/media*` |
| Heavy ClickHouse reads during ingestion | `LANGFUSE_SKIP_INGESTION_CLICKHOUSE_READ_MIN_PROJECT_CREATE_DATE` (only for projects not migrated from an older version) |
| Slow canary reads (poll side) while ingesting | `CLICKHOUSE_READ_ONLY_URL`: UI and public-API reads go to separate ClickHouse compute |
| `socket usage at capacity` in web logs | `LANGFUSE_S3_CONCURRENT_WRITES` (default 50), raise gradually |
| Redis CPU > 90% | Redis >= 4 CPU, cluster mode; then queue sharding (`LANGFUSE_INGESTION_QUEUE_SHARD_COUNT`, `LANGFUSE_TRACE_UPSERT_QUEUE_SHARD_COUNT`) with `LANGFUSE_INGESTION_QUEUE_PROCESSING_CONCURRENCY` / `LANGFUSE_TRACE_UPSERT_WORKER_CONCURRENCY` scaled per shard. Never reduce the shard count afterwards |
| Masking adds most of the lag | Callback colocated with the worker (sidecar recommended), ideally < 100 ms per call; review the timeout, retries and fail-closed settings from step 6 |
| Worker stops consuming | Liveness probe on `:3030/api/health?failIfQueueConsumptionStuck=true` (`LANGFUSE_QUEUE_CONSUMPTION_STUCK_THRESHOLD_MINUTES`, default 60) |

ClickHouse write batching has no documented setting. If your data points there, take the results
to Langfuse support rather than guess.

The web stall check `GET /api/public/health?failIfNoRecentEvents=true` (503 when nothing was
written in the last 3 minutes) is implemented in the server but not listed on the health
endpoints docs page. Step 1 confirms it works on your version before you alert on it.
