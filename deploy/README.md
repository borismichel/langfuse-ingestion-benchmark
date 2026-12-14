# Deploy the canary as a Kubernetes CronJob

Runs `scripts/01_canary.py` every minute. Each run writes one span, reads it back, prints one
JSON line and exits with a code your alerting keys on (0 ok, 1 slow, 2 timeout, 3 error).

## Prerequisites

- Steps 0-3 of the RUNBOOK pass from your shell (keys work, canary exits 0).
- Docker, a container registry your cluster can pull from, `kubectl` access to a namespace.
- Egress from that namespace to Langfuse **through the same ingress your applications use**.
  A canary that talks to the in-cluster service skips the ingress and misses its failures.

## 1. Build and push the image

From the kit root:

```bash
docker build -f deploy/Dockerfile.canary -t <registry>/langfuse-canary:5.3.0 .
docker push <registry>/langfuse-canary:5.3.0
```

The image contains Python, the Langfuse SDK and the canary script. No keys, no config.
Building for a different CPU architecture than your nodes: add `--platform linux/amd64`.

## 2. Create the key secret

```bash
. ./load_env.sh        # keys come from keys/benchmark.env, not from your shell history
kubectl -n <ns> create secret generic langfuse-canary-keys \
  --from-literal=LANGFUSE_PUBLIC_KEY="$LANGFUSE_PUBLIC_KEY" \
  --from-literal=LANGFUSE_SECRET_KEY="$LANGFUSE_SECRET_KEY"
```

If you use a secret manager (External Secrets, Vault, sealed secrets), create a secret with the
same name and the same two keys there instead.

## 3. Fill in and apply the manifest

Edit `deploy/canary-cronjob.yaml`:

| Placeholder | Value |
| --- | --- |
| `<registry>/langfuse-canary:5.3.0` | The image you pushed |
| `LANGFUSE_BASE_URL` | The URL your applications send traces to |
| `LANGFUSE_EXPECT_PROJECT` | `platform-canary`, or your project name |
| `CANARY_THRESHOLD_S` | Your lag target in seconds |

```bash
kubectl -n <ns> apply -f deploy/canary-cronjob.yaml
```

If your registry needs credentials, add `imagePullSecrets` to the pod spec.

## 4. Verify

```bash
kubectl -n <ns> get cronjob langfuse-canary
kubectl -n <ns> get jobs --sort-by=.metadata.creationTimestamp | tail -3     # after 1-2 minutes
kubectl -n <ns> logs job/<latest-job-name>
```

Expected log: one line such as
`{"status": "ok", "trace_id": "...", "lag_s": 1.05, "threshold_s": 60.0, ...}` and a Job with
`COMPLETIONS 1/1`. The canary traces appear in the `platform-canary` project, environment `canary`.

| Job fails with | Cause |
| --- | --- |
| `auth_error` | Wrong keys in the secret, or wrong `LANGFUSE_BASE_URL` for these keys |
| `wrong_project` | Keys belong to another project than `LANGFUSE_EXPECT_PROJECT` |
| `config_error` | Secret missing or key names differ from `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` |
| `timeout` with `last_error: ConnectError` | No egress from the namespace to the ingress (network policy, proxy) |
| `timeout`, no `last_error` | Langfuse accepted the span but it never became queryable: worker down or backlogged |

## 5. Add the alerts

Rules and severities are in [ALERTS.md](ALERTS.md). Test them as in RUNBOOK step 8.

## Operate

```bash
kubectl -n <ns> patch cronjob langfuse-canary -p '{"spec":{"suspend":true}}'    # pause (pages "canary missing" after 5 min)
kubectl -n <ns> patch cronjob langfuse-canary -p '{"spec":{"suspend":false}}'   # resume
kubectl -n <ns> delete cronjob langfuse-canary && kubectl -n <ns> delete secret langfuse-canary-keys   # remove
```

- **Volume:** 1,440 spans per day in the canary project. Set a data retention on that project.
- **Upgrades:** when you upgrade the Langfuse server across a major version, rebuild the image
  with the matching SDK (`deploy/Dockerfile.canary`, and the tag in the manifest).
- **Keep the timeout at 120 s.** With `concurrencyPolicy: Forbid` a longer timeout delays the
  second consecutive failure, which is what pages.

## Without Kubernetes

Any scheduler that runs a command every minute and records its exit code works. Example with cron
on a VM, from the kit root:

```
* * * * * cd /opt/langfuse-ingestion-benchmark && . ./load_env.sh 2>/dev/null && .venv/bin/python scripts/01_canary.py >> /var/log/langfuse-canary.jsonl 2>/dev/null
```

Alert on the `status` field of the JSON lines, and on the log going quiet for 5 minutes.
