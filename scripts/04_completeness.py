#!/usr/bin/env python3
"""04 - Completeness: did every trace the load generator sent arrive and become queryable?

PURPOSE   The canary sends ONE span, so it stays green even when the SDK drops thousands of spans
          on the client (export queue full / export timeout). This script closes that gap:
          compares what 02_loadgen.py says it sent with what Langfuse can return for that run,
          and prints the observation tree of one sample trace to prove the structure arrived intact.
SENDS     Nothing. Read-only:
            GET /api/public/v2/metrics  view=observations, count, filtered by the run's tag
                                        (tags any-of [<run id>]) and environment "load",
                                        grouped by observation type; plus a root-only count
                                        (isRootObservation=true) = number of traces
            GET /api/public/v2/observations?traceId=<one trace of the run>   (tree check)
INPUT     One or more manifests written by 02_loadgen.py:  results/<dir>/load-run-*.json
CONFIG    keys/benchmark.env (template: benchmark.env.example), loaded with `. ./load_env.sh`.
ENV       LANGFUSE_BASE_URL / _PUBLIC_KEY / _SECRET_KEY (same benchmark project)
          SETTLE_S  seconds to wait before counting, default 30 (lets the last batch land)
OUTPUT    Per manifest: sent vs read-back traces and observations, %, client drops, by-type
          counts, sample tree. Last line: JSON summary.
PASS      read-back == sent (100.0%) and client_drops 0. Anything below 100% with client drops
          > 0 = loss on the CLIENT (fix SDK queue/flush/network); below 100% with 0 client drops
          = look at the server (worker errors, dead-letter queue) - that should never happen.
Usage     python scripts/04_completeness.py results/<run dir>/load-run-*.json
"""
import datetime as dt
import json
import os
import sys
import time

import httpx

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lfcommon import verify_target  # noqa: E402


def metrics(http, query):
    r = http.get("/api/public/v2/metrics", params={"query": json.dumps(query)})
    r.raise_for_status()
    return r.json()["data"]


def tree_of(http, trace_id, start):
    r = http.get("/api/public/v2/observations", params={"traceId": trace_id, "fromStartTime": start,
                                                         "limit": 100, "fields": "core,basic"})
    r.raise_for_status()
    obs = r.json()["data"]
    kids = {}
    for o in obs:
        kids.setdefault(o.get("parentObservationId"), []).append(o)
    lines, depth = [], [0]

    def walk(pid, d):
        for o in sorted(kids.get(pid, []), key=lambda x: x["startTime"]):
            depth[0] = max(depth[0], d)
            lines.append("  " * d + f"{o.get('name')} ({o['type'].lower()})")
            walk(o["id"], d + 1)
    walk(None, 0)
    return len(obs), depth[0] + 1, lines


def main(paths):
    base, auth, project = verify_target(require_expected=False)
    time.sleep(float(os.getenv("SETTLE_S", "30")))
    summary = []
    with httpx.Client(base_url=base, auth=auth, timeout=60) as http:
        for p in paths:
            with open(p) as fh:
                m = json.load(fh)
            t0 = (dt.datetime.fromisoformat(m["start"]) - dt.timedelta(minutes=1)).isoformat()
            t1 = (dt.datetime.fromisoformat(m["end"]) + dt.timedelta(minutes=10)).isoformat()
            f = [{"column": "tags", "operator": "any of", "value": [m["run"]], "type": "arrayOptions"},
                 {"column": "environment", "operator": "=", "value": "load", "type": "string"}]
            base_q = {"view": "observations", "metrics": [{"measure": "count", "aggregation": "count"}],
                      "fromTimestamp": t0, "toTimestamp": t1}
            by_type = metrics(http, {**base_q, "dimensions": [{"field": "type"}], "filters": f})
            obs = sum(int(r["count_count"]) for r in by_type)
            roots = metrics(http, {**base_q, "dimensions": [], "filters": f + [
                {"column": "isRootObservation", "operator": "=", "value": True, "type": "boolean"}]})
            traces = int(roots[0]["count_count"]) if roots else 0
            # one sample trace for the tree check (recorded by 02_loadgen.py in the manifest)
            sample = m.get("sample_trace_id")
            n, depth, lines = tree_of(http, sample, t0) if sample else (0, 0, [])
            pct_t = 100 * traces / m["traces_sent"] if m["traces_sent"] else 0
            pct_o = 100 * obs / m["observations_sent"] if m["observations_sent"] else 0
            ok = (traces == m["traces_sent"] and obs == m["observations_sent"]
                  and not any(m["client_drops"].values()) and not m.get("errors"))
            types = ", ".join("{}: {}".format(str(x["type"]).lower(), x["count_count"]) for x in by_type)
            print(f"\n== {m['tag']}  {m['run']}  ({m['start'][:19]}Z .. {m['end'][11:19]}Z)")
            print(f"traces       sent {m['traces_sent']:>7}  read back {traces:>7}  {pct_t:6.2f}%")
            print(f"observations sent {m['observations_sent']:>7}  read back {obs:>7}  {pct_o:6.2f}%")
            print(f"client drops {m['client_drops']}   by type {{{types}}}")
            if m.get("errors"):
                print(f"load generator errors: {m['errors']}")
            print(f"sample trace {sample}: {n} observations, depth {depth}")
            for ln in lines[:12]:
                print("   " + ln)
            if len(lines) > 12:
                print(f"   ... {len(lines) - 12} more")
            print("RESULT", "PASS" if ok else "FAIL")
            summary.append({"run": m["run"], "tag": m["tag"], "traces_sent": m["traces_sent"], "traces_read": traces,
                            "obs_sent": m["observations_sent"], "obs_read": obs, "client_drops": m["client_drops"],
                            "sample_tree_obs": n, "sample_tree_depth": depth, "pass": ok})
    print(json.dumps({"completeness": summary}))
    return 0 if all(s["pass"] for s in summary) else 1


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1:]))
