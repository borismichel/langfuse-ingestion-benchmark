# Alert rules for ingestion lag

Starting points. Set the thresholds from your own results (RUNBOOK steps 4-7). Every alert is
driven by the canary's result or by an HTTP health probe; no metrics pipeline is needed.

| Alert | Condition | Severity | Tested by |
| --- | --- | --- | --- |
| Canary slow | `status: slow` (exit 1, lag > `CANARY_THRESHOLD_S`) in 3 of the last 5 runs | Warning | `06` case B |
| Canary failing | `status` timeout, auth_error, write_error, config_error, wrong_project or internal_error (exit 2 or 3) in 2 runs in a row | Page | `05`, `06` C-F |
| Canary missing | No successful run for 5 min (dead man's switch) | Page | Suspend the CronJob for 8 min |
| Ingestion stall | `GET /api/public/health?failIfNoRecentEvents=true` returns 503 **or no answer in 5 s**, 2 checks in a row | Page | `05` |
| Worker wedged | Worker liveness `:3030/api/health?failIfQueueConsumptionStuck=true` failing | Restart, then alert | Liveness probe (60-min default threshold) |

Pass lines for the stall test: page within 7 min of the fault, clear within 10 min of recovery,
no false pages during one healthy hour.

## Where the signals come from on Kubernetes

**Slow vs failing.** A Kubernetes Job is failed for any non-zero exit, so Job-status metrics
(`kube_job_status_failed`) cannot tell exit 1 (slow) from exit 2 or 3 (failing). Pick one:

- **Log-based (recommended):** alert on the `status` field of the canary's JSON log line in your
  log platform. This separates slow from failing and gives you `lag_s` as a time series for free.
- **Exit-code-based:** use the container's terminated exit code from your platform's pod metrics.
- **Job-status only:** treat every failed Job as "canary failing" (2 in a row = page) and drop
  the separate warning. Simplest, and still catches every outage.

**Canary missing.** `kube_cronjob_status_last_successful_time` older than 5 minutes (kube-state-metrics),
or your platform's equivalent. This also fires when runs keep failing, which is intended.

**Ingestion stall.** Your HTTP probe or blackbox monitor against the web URL, through the ingress.
The `failIfNoRecentEvents` check needs steady traffic: the 1-minute canary provides it, so run the
CronJob before enabling this alert. Confirm the parameter works on your server version with
`scripts/00_preflight.py` (it is implemented in the server but not listed on the health docs page).

**Worker wedged.** A liveness probe on the worker deployment; documented at
langfuse.com/self-hosting/configuration/health-readiness-endpoints.
