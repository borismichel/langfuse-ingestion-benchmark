#!/usr/bin/env python3
"""00 - Preflight: is everything in place before a single trace is sent?

PURPOSE   Ten-second go / no-go before any run.
SENDS     Nothing. Read-only calls with the benchmark project's keys:
            GET /api/public/projects                       -> which project the keys belong to
            GET /api/public/health                         -> web up + server version
            GET /api/public/health?failIfNoRecentEvents=true -> stall check (503 = nothing written
                                                              to ClickHouse in the last 3 min)
            GET <WORKER_HEALTH_URL>?failIfQueueConsumptionStuck=true (only if WORKER_HEALTH_URL set)
CONFIG    keys/benchmark.env (template: benchmark.env.example), loaded with `. ./load_env.sh`.
ENV       LANGFUSE_BASE_URL, LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY, LANGFUSE_EXPECT_PROJECT,
          optional WORKER_HEALTH_URL.
OUTPUT    One line per check: PASS / WARN / FAIL, then a JSON summary line.
PASS      No FAIL lines. Expect WARN on the stall check before any data was written (fresh
          project / idle instance) - it turns green once the canary has run.
"""
import json
import os
import sys
from importlib.metadata import version

import httpx

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lfcommon import verify_target  # noqa: E402

MIN_SERVER_FOR_SDK5 = (4, 59, 0)
results = []


def check(name, status, detail):
    results.append({"check": name, "status": status, "detail": detail})
    print(f"{status:<4}  {name}: {detail}")


def vtuple(v):
    return tuple(int(x) for x in v.split("-")[0].split(".")[:3])


base, auth, project = verify_target()
org = (project.get("organization") or {}).get("name", "?")
check("target project", "PASS", f"keys -> project '{project['name']}' ({project['id']}), org '{org}'")

sdk = version("langfuse")
check("python SDK", "PASS", f"langfuse {sdk} (python {sys.version.split()[0]})")

srv = None
try:
    r = httpx.get(f"{base}/api/public/health", timeout=10)
    srv = r.json().get("version", "?") if r.status_code == 200 else None
    detail = f"HTTP {r.status_code}"
except (httpx.HTTPError, ValueError) as e:
    detail = f"{type(e).__name__}: {e}"
if not srv:
    check("web health", "FAIL", detail)
else:
    ok = vtuple(srv) >= MIN_SERVER_FOR_SDK5 if srv[0].isdigit() else True
    check("web health", "PASS" if ok else "FAIL",
          f"server v{srv}" + ("" if ok else " < 4.59.0: use langfuse>=4.7,<5 instead of SDK v5"))

try:
    r = httpx.get(f"{base}/api/public/health", params={"failIfNoRecentEvents": "true"}, timeout=5)
    check("stall check (failIfNoRecentEvents)", "PASS" if r.status_code == 200 else "WARN",
          f"HTTP {r.status_code} {r.text[:80]}" + ("" if r.status_code == 200 else
          " - normal on an idle instance; must be 200 once the canary runs every minute"))
except httpx.HTTPError as e:
    check("stall check (failIfNoRecentEvents)", "FAIL", f"no answer within 5 s ({type(e).__name__})")

wh = os.getenv("WORKER_HEALTH_URL")
if wh:
    try:
        r = httpx.get(wh, params={"failIfQueueConsumptionStuck": "true"}, timeout=5)
        check("worker health", "PASS" if r.status_code == 200 else "FAIL", f"HTTP {r.status_code}")
    except httpx.HTTPError as e:
        check("worker health", "FAIL", str(e))
else:
    check("worker health", "INFO", "WORKER_HEALTH_URL not set - skipped (fine outside the cluster)")


fails = [x for x in results if x["status"] == "FAIL"]
print(json.dumps({"preflight": "FAIL" if fails else "PASS", "server_version": srv, "sdk": sdk,
                  "project": project["name"], "checks": results}))
sys.exit(1 if fails else 0)
