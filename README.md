# Langfuse ingestion benchmark

Measure ingestion-to-query lag on your own self-hosted Langfuse, under your own load, and set up
alerting on it. You run everything yourself, with keys that never leave your side.

| Question | How the kit answers it | Scripts |
| --- | --- | --- |
| **Lag.** How long until an ingested trace is queryable, idle and under load? | A canary trace is written and polled through the Observations API v2 while a load generator runs at 1x / 2x your rate; then sent vs read-back counts | `01`, `02`, `03`, `04`, `07 latency` |
| **Masking overhead.** What does server-side masking add to that lag? | The same latency run with the masking callback off, then on; p99 delta at the same throughput | `03` (twice), `07 compare` |
| **Alerting.** Will we know when ingestion stalls? | Fault cases per exit code, a stall test with the worker at 0, the canary as a 1-minute CronJob, alert rules | `06`, `05`, `07 stall`, `deploy/` |

There is no built-in "ingestion lag" metric to scrape; the canary is the measurement. It is small
enough to keep running in production as your lag probe.

## Requirements

- Self-hosted Langfuse **v4.59.0 or later** (web + worker). The masking comparison needs the
  Enterprise licence. Use a **non-production** instance for load and stall tests.
- A **dedicated project** for the benchmark, named `platform-canary` (or set your own name in
  `LANGFUSE_EXPECT_PROJECT`), and an API key pair for it.
- A shell that reaches Langfuse **through the same ingress your applications use**, with
  Python 3.11+, `bash` and `curl`. macOS and Linux both work.
- For the stall test: rights to scale the worker. For the CronJob: Docker, a registry, `kubectl`.

## Quick start (10 minutes)

```bash
git clone https://github.com/borismichel/langfuse-ingestion-benchmark.git && cd langfuse-ingestion-benchmark
python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt
cp benchmark.env.example keys/benchmark.env && chmod 600 keys/benchmark.env
# edit keys/benchmark.env: LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY, LANGFUSE_BASE_URL

. ./load_env.sh                              # loads the file, drops any other LANGFUSE_* from your shell
export PY=.venv/bin/python
$PY scripts/00_preflight.py                  # go / no-go, sends nothing
$PY scripts/01_canary.py --show-payload      # what the canary would send
$PY scripts/01_canary.py; echo "exit=$?"     # one lag measurement
```

A healthy instance prints one JSON line with `"status": "ok"` and a `lag_s` of 1-2 seconds, and
exits 0. From here, follow **[RUNBOOK.md](RUNBOOK.md)** for the full runs and
**[deploy/README.md](deploy/README.md)** to run the canary permanently on Kubernetes.

## What you can run alone, and what needs your platform team

| Step (RUNBOOK) | Scripts | Run alone? | Needs |
| --- | --- | --- | --- |
| 1-3 Preflight, canary, fault checks | `00`, `01`, `06` | Yes | Keys, network path to Langfuse |
| 4 Idle baseline (60 min) | `03` | Yes | Time only |
| 5 Lag under load + completeness (~35 min) | `03`, `02`, `04` | Yes, with an OK | Agreement to send synthetic load to a non-production instance |
| 6 Masking off vs on (2 x 10 min) | `03` twice, `07 compare` | No | Masking callback deployed; set / unset `LANGFUSE_INGESTION_MASKING_CALLBACK_URL` on the worker between runs |
| 7 Stall test (15 min) | `05` | No | Rights to scale the worker of a non-production instance; ingestion processing stops there for ~7 min |
| 8 CronJob + alerts | `deploy/` | No | Image in your registry, namespace, key secret, alert rules in your tool |

## What the kit sends

- **Canary:** one span named `langfuse-canary`, input `{run_id}`, output `{ok: true}`, metadata
  `{canary, host}`, environment `canary`.
- **Load generator:** synthetic traces of 26 observations each (agent, guardrails, retriever,
  5 plan steps with one LLM call and two tool calls, spans), about 40 KB per trace. Content is
  random words from a fixed 16-word list, ids are fake (`u-<n>`, `s-<n>`), no LLM is called.
- Preview without sending: `01_canary.py --show-payload`, `02_loadgen.py --show-sample`.
- All other calls are reads: project lookup, health endpoints, Observations API v2, Metrics API v2.

## Safety rails

- Every script that writes first resolves which project the keys belong to and aborts unless its
  name equals `LANGFUSE_EXPECT_PROJECT`. A copy-paste slip cannot load a production project.
- `load_env.sh` removes every `LANGFUSE_*` variable already in your shell before loading the file.
- No keys in any shipped file. `keys/` is git-ignored. `results/` holds run logs only: timings,
  HTTP codes, counts, trace ids of synthetic data.
- The stall test changes nothing except the worker's replica count, and aborts if the stop command fails.

## Choosing your load level

`LOAD_TPS_1X` is your expected production rate in traces per second; `LOAD_TPS_2X` is twice that.
Every synthetic trace has 26 observations, so match on **observations per second**:

```
LOAD_TPS_1X = (observations per month) / 2,592,000 s / 26
```

Example: 150M observations/month = 57.9 observations/s = 2.2 traces/s. That is the default
(1x = 2.2, 2x = 4.4, optional stress at 10x = `STRESS_TPS=22`). If you only know traces per day,
multiply by your average observations per trace first.

## Files

| File | Purpose | Sends data? | Runtime |
| --- | --- | --- | --- |
| `RUNBOOK.md` | Step-by-step runs, pass lines, troubleshooting, findings -> tuning | - | ~3 h of runs |
| `RESULTS_TEMPLATE.md` | Results sheet to fill in | - | - |
| `benchmark.env.example` | Config template for `keys/benchmark.env` | - | - |
| `load_env.sh` | Loads `keys/benchmark.env` into the shell | - | - |
| `scripts/00_preflight.py` | Go / no-go: project behind the keys, server version, health, stall check | no (reads) | 5 s |
| `scripts/01_canary.py` | Canary: write 1 span, read it back, lag + exit code | 1 tiny span | 2 s |
| `scripts/02_loadgen.py` | Synthetic 26-observation agent traces at a fixed rate | synthetic traces | as set |
| `scripts/03_latency_run.sh` | Lag per phase: idle / 1x / 2x (/ stress) / drain | canary + load | 12-35 min |
| `scripts/04_completeness.py` | Sent vs read back per run + sample trace tree | no (reads) | 30 s |
| `scripts/05_stall_test.sh` | Worker to 0, time to alert, recovery | canary + light load | 14 min |
| `scripts/06_fault_checks.sh` | Six fault cases against the canary's exit codes | <= 3 spans | 30 s |
| `scripts/07_summarize.py` | p50/p95/p99 per phase, masking comparison, stall table, PASS/FAIL | no | 1 s |
| `scripts/lfcommon.py` | Project safety check shared by the scripts | no (reads) | - |
| `deploy/README.md` | Deploy the canary as a Kubernetes CronJob | - | 15 min |
| `deploy/Dockerfile.canary`, `deploy/canary-cronjob.yaml` | Canary image and 1-minute CronJob | - | - |
| `deploy/ALERTS.md` | Alert rules for the canary and the stall check | - | - |

## Reference results

Langfuse's own run of this kit: self-hosted v4.94.0, Docker Compose, single web + single worker,
8 vCPU, Python SDK 5.3.0, 7 Dec 2026. Your numbers depend on your sizing; use these as a sanity
check, not a target.

| Scenario | Result |
| --- | --- |
| Canary, single run | ok, 1.04-2.08 s |
| Fault checks (06) | 6/6 PASS |
| Lag, idle / 1x / 2x / 10x / drain | p99 2.08 / 1.05 / 1.05 / 1.05 / 1.05 s; 27 canary runs, 0 timeouts; stall check 200 throughout |
| Completeness (04) | 4,092 traces / 106,392 observations sent, 100.00% read back, 0 client drops |
| Stall test (05), worker down 7.2 min | stall check 503 at +3.0 min; page (2 consecutive canary failures) at +5.6-5.8 min; stall check 200 within 21-22 s of restart; first fresh canary ok 28-37 s after restart; in-flight canary late, not lost; background load 100% read back |
| Masking off vs on | no reference figure: it depends on your callback's latency |

Lag values cluster at about 1.05 s and 2.08 s because the canary polls once per second.

## Getting help

Fill in `RESULTS_TEMPLATE.md` and send it with the zipped `results/` folder to your Langfuse
contact or support. Neither contains keys or payloads.
