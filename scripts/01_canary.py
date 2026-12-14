#!/usr/bin/env python3
"""01 - Canary: write one tiny trace, read it back, report ingestion-to-query lag.

PURPOSE   One run = one lag measurement. Run it by hand once, in a loop for the latency runs
          (03_latency_run.sh), and every minute as a Kubernetes CronJob for alerting
          (deploy/canary-cronjob.yaml). Self-contained on purpose: this single file is all the
          CronJob image needs.

WHAT IT SENDS (the complete payload - nothing else leaves the runner)
          One OTLP span via the Langfuse Python SDK to <LANGFUSE_BASE_URL>/api/public/otel:
            trace id      : fresh random 32-hex id (Langfuse.create_trace_id())
            name          : "langfuse-canary"   type: span   environment: $CANARY_ENVIRONMENT
            input         : {"run_id": "<UTC timestamp, e.g. 20270115T081500123456Z>"}
            output        : {"ok": true}
            metadata      : {"canary": "true", "host": "<hostname of the runner / pod name>"}
          No prompts, no user data, no PII. sample_rate=1.0 so the SDK never samples it out.

WHAT IT READS
          GET /api/public/v2/observations?traceId=<id>&fromStartTime=<start-1min>&fields=core&limit=1
          - Observations API v2 is the real-time read path on Langfuse v4. Do NOT switch this to
            GET /api/public/traces/{id}: it returns 404 in the default events_only write mode,
            and other read endpoints can lag by minutes, so you'd measure the wrong thing.

LAG DEFINITION
          monotonic time from flush() returning (OTLP export acknowledged by Langfuse) to the first
          poll that returns the span. Clock skew between runner and server doesn't matter.
          Poll granularity adds up to CANARY_POLL_S: a healthy instance reports ~1.05 s at the
          default 1 s poll, because the first poll lands before the data is readable. Use
          CANARY_POLL_S=0.25 when you need sub-second resolution (masking comparison).

ENV       (all from keys/benchmark.env via `. ./load_env.sh`, or the CronJob's secret + env)
          LANGFUSE_BASE_URL, LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY   (benchmark project keys)
          LANGFUSE_EXPECT_PROJECT  safety check: if set, the run aborts (exit 3, "wrong_project")
                                   before writing unless the keys belong to a project of this name.
                                   Costs one GET /api/public/projects per run, outside the lag clock.
          CANARY_THRESHOLD_S  default 60   your lag target: readable but slower -> "slow" (exit 1)
          CANARY_TIMEOUT_S    default 120  give up -> "timeout" (exit 2). Keep 120 with a 1-min
                                           CronJob + concurrencyPolicy Forbid: a longer timeout
                                           delays the second consecutive failure, i.e. the page.
          CANARY_POLL_S       default 1    read-back poll interval
          CANARY_ENVIRONMENT  default "canary"

OUTPUT    Exactly one JSON line on stdout, e.g.
            {"status": "ok", "trace_id": "...", "lag_s": 1.05, "threshold_s": 60, "attempts": 2, ...}
EXIT      0 ok | 1 slow (> threshold) | 2 timeout (never readable) |
          3 write/config/auth/internal error (missing env, wrong project, 401/403 - bad keys show
            up on the read or the project check, because the SDK only LOGS a failed export)
PASS      exit 0 and lag_s well under CANARY_THRESHOLD_S (reference run: 1-2 s).

FLAGS     --show-payload   print the exact span that would be sent, send nothing, exit 0.
Needs     pip install "langfuse==5.3.0" httpx   (server v4.59.0+; older v4: langfuse>=4.7,<5)
"""
import datetime as dt
import json
import os
import socket
import sys
import time

import httpx
from langfuse import Langfuse

THRESHOLD_S = float(os.getenv("CANARY_THRESHOLD_S", "60"))
TIMEOUT_S = float(os.getenv("CANARY_TIMEOUT_S", "120"))
POLL_S = float(os.getenv("CANARY_POLL_S", "1"))
ENVIRONMENT = os.getenv("CANARY_ENVIRONMENT", "canary")


def payload(run_id):
    """Single source of truth for what the canary sends - used by the run and by --show-payload."""
    return {
        "name": "langfuse-canary",
        "as_type": "span",
        "input": {"run_id": run_id},
        "output": {"ok": True},
        "metadata": {"canary": "true", "host": socket.gethostname()},
        "environment": ENVIRONMENT,
    }


def main():
    run_id = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    if "--show-payload" in sys.argv:
        print(json.dumps({"would_send": payload(run_id), "to": os.getenv("LANGFUSE_BASE_URL", "<unset>") + "/api/public/otel"}, indent=2))
        return 0

    # Config error -> exit 3 with a JSON line, not a traceback.
    missing = [v for v in ("LANGFUSE_BASE_URL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY") if not os.getenv(v)]
    if missing:
        print(json.dumps({"status": "config_error", "missing_env": missing}))
        return 3
    base_url = os.environ["LANGFUSE_BASE_URL"].rstrip("/")
    auth = (os.environ["LANGFUSE_PUBLIC_KEY"], os.environ["LANGFUSE_SECRET_KEY"])
    p = payload(run_id)

    # 0. SAFETY CHECK (same rule as lfcommon.verify_target, inlined so this file stays standalone)
    expected = os.getenv("LANGFUSE_EXPECT_PROJECT")
    if expected:
        try:
            r = httpx.get(f"{base_url}/api/public/projects", auth=auth, timeout=10)
            code = r.status_code
            names = [x["name"] for x in r.json().get("data", [])] if code == 200 else None
        except (httpx.HTTPError, ValueError, AttributeError, KeyError, TypeError):
            code, names = None, None
        if code in (401, 403):
            print(json.dumps({"status": "auth_error", "http": code, "stage": "project_check"}))
            return 3
        if names is not None and names != [expected]:
            print(json.dumps({"status": "wrong_project", "expected": expected, "got": names}))
            return 3
        # host unreachable or 5xx (names is None): fall through - an outage is not a config
        # mistake; the write/read below then reports "timeout" (exit 2).

    # 1. WRITE one span with a fresh trace id. base_url is passed explicitly so the write and the
    #    read always hit the same host.
    lf = Langfuse(base_url=base_url, environment=ENVIRONMENT, sample_rate=1.0)
    trace_id = Langfuse.create_trace_id()
    t_start = dt.datetime.now(dt.timezone.utc)
    try:
        with lf.start_as_current_observation(
            name=p["name"], as_type=p["as_type"], trace_context={"trace_id": trace_id},
            input=p["input"], metadata=p["metadata"],
        ) as span:
            span.update(output=p["output"])
        lf.flush()  # blocks until the OTLP batch exporter has sent the span
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"status": "write_error", "trace_id": trace_id, "error": str(exc)}))
        return 3
    t_sent = time.monotonic()  # lag clock starts here

    # 2. READ it back via Observations API v2 until it shows up or TIMEOUT_S passes.
    params = {"traceId": trace_id, "fromStartTime": (t_start - dt.timedelta(minutes=1)).isoformat(),
              "fields": "core", "limit": 1}
    attempts, lag_s, last_err = 0, None, None
    with httpx.Client(base_url=base_url, auth=auth, timeout=10) as http:
        while time.monotonic() - t_sent < TIMEOUT_S:
            attempts += 1
            try:
                r = http.get("/api/public/v2/observations", params=params)
                if r.status_code in (401, 403):  # wrong keys: fail fast instead of waiting for the timeout
                    print(json.dumps({"status": "auth_error", "trace_id": trace_id, "http": r.status_code}))
                    return 3
                if r.status_code == 200 and r.json().get("data"):
                    lag_s = time.monotonic() - t_sent
                    break
                last_err = None if r.status_code == 200 else f"HTTP {r.status_code}"
            except (httpx.HTTPError, ValueError) as exc:  # web down / network: keep polling until timeout
                last_err = f"{type(exc).__name__}: {exc}"[:200]
            time.sleep(POLL_S)

    # 3. REPORT: one JSON line; the exit code drives the alert rules (CronJob failed = alert).
    status = "timeout" if lag_s is None else ("slow" if lag_s > THRESHOLD_S else "ok")
    print(json.dumps({
        "status": status, "trace_id": trace_id, "run_id": run_id,
        "lag_s": None if lag_s is None else round(lag_s, 2), "threshold_s": THRESHOLD_S,
        "timeout_s": TIMEOUT_S, "attempts": attempts, "last_error": last_err,
        "ts": dt.datetime.now(dt.timezone.utc).isoformat(),
    }))
    return {"ok": 0, "slow": 1, "timeout": 2}[status]


if __name__ == "__main__":
    try:
        code = main()
    except Exception as exc:  # noqa: BLE001 - a traceback would exit 1, which means "slow"
        print(json.dumps({"status": "internal_error", "error": f"{type(exc).__name__}: {exc}"[:300]}))
        code = 3
    sys.exit(code)
