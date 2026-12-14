#!/usr/bin/env python3
"""02 - Load generator: synthetic multi-step agent traces at a fixed rate.

PURPOSE   Puts the instance under a known load while the canary measures lag, and is the source
          for the sent-vs-read-back completeness check (04_completeness.py). If you have your own
          load harness, use it instead - then only the canary (01) is needed from this kit.

WHAT IT SENDS  (synthetic only - random words from a fixed 16-word vocabulary; no real customer
          or personal data; no real LLM is called)
          Per trace, 26 observations (a complex agent run), via the Langfuse Python SDK over OTLP
          to <LANGFUSE_BASE_URL>/api/public/otel:
            synthetic-agent (agent, root)         input {"q": ~400 chars}   output {"answer": ~400 chars}
            ├─ input-guardrail (guardrail)        input {"text": ~300}      output {"pass": true}
            ├─ retrieve-context (retriever)       input {"q": ~200}         output [3 x ~300 chars]
            ├─ plan-step-0..4 (chain) x5
            │   ├─ llm-call (generation)          model "gpt-4.1", input [system ~1.5 KB, user ~0.8 KB],
            │   │                                 output ~600 chars, usage {input: 900, output: 160}
            │   ├─ search_catalog (tool)          input {"args": ~150}      output {"result": ~700}
            │   └─ get_quote (tool)               input {"args": ~150}      output {"result": ~700}
            ├─ decision-record (span)             input {"decision": ~200}
            ├─ output-guardrail (guardrail)       input {"text": ~300}      output {"pass": true}
            └─ format-response (span)             output {"chars": 400}
          Trace attributes: environment "load", session_id "s-<proc>-<1..500>", user_id
          "u-<1..5000>" (fake ids), tags ["benchmark", $LOAD_TAG, <run id>], metadata
          {"app": "benchmark-synthetic", "obs_per_trace": "26", "run": <run id>}. ~40 KB per trace.
          --show-sample prints one complete trace (names, types, inputs, outputs) and sends nothing.

CONFIG    keys/benchmark.env (template: benchmark.env.example), loaded with `. ./load_env.sh`.
ENV       LANGFUSE_BASE_URL / _PUBLIC_KEY / _SECRET_KEY   keys of the BENCHMARK project only
          LANGFUSE_EXPECT_PROJECT  abort unless the keys' project has this name (safety rail)
          LOAD_TPS      traces/s total, default 2.2 (= ~57 observations/s; see README "Choosing
                        your load level" to derive your own)
          LOAD_SECONDS  default 600     LOAD_PROCS  default 1 (add ~1 per 30 t/s)
          LOAD_TAG      scenario label, default "load-1x"
          RESULTS_DIR   where the manifest goes, default results/

OUTPUT    stderr: progress. stdout: one JSON summary. File: $RESULTS_DIR/load-<run>.json manifest
          {run, tag, start/end (UTC), traces_sent, observations_sent, achieved_tps,
           client_drops: {queue_full, export_failed}}  -> input for 04_completeness.py
PASS      achieved_tps within ~5% of LOAD_TPS, behind_schedule ~0, client_drops all 0.
          Non-zero client_drops = spans lost on the CLIENT; no server metric will ever show them.
EXIT      0 ok | 1 a load process failed (manifest is still written, with "errors")
"""
import datetime as dt
import json
import logging
import multiprocessing as mp
import os
import queue
import random
import signal
import sys
import time

TPS = float(os.getenv("LOAD_TPS", "2.2"))
SECS = float(os.getenv("LOAD_SECONDS", "600"))
PROCS = int(os.getenv("LOAD_PROCS", "1"))
TAG = os.getenv("LOAD_TAG", "load-1x")
RESULTS = os.getenv("RESULTS_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "results"))
OBS_PER_TRACE = 26

WORDS = ("order invoice customer account ticket product shipment payment contract report "
         "schedule request policy catalog inventory support").split()


def text(n):
    """~n characters of random vocabulary words - the only 'content' this script ever sends."""
    return " ".join(random.choice(WORDS) for _ in range(max(1, n // 7)))


def build_trace(idx, run):
    """Declarative description of one trace. Used both to send (emit) and to --show-sample."""
    plan = []
    for turn in range(5):
        plan.append(("plan-step-%d" % turn, "chain", {}, None, [
            ("llm-call", "generation", {"model": "gpt-4.1",
             "input": [{"role": "system", "content": text(1500)}, {"role": "user", "content": text(800)}]},
             {"output": text(600), "usage_details": {"input": 900, "output": 160}}, []),
            ("search_catalog", "tool", {"input": {"args": text(150)}}, {"output": {"result": text(700)}}, []),
            ("get_quote", "tool", {"input": {"args": text(150)}}, {"output": {"result": text(700)}}, []),
        ]))
    children = [
        ("input-guardrail", "guardrail", {"input": {"text": text(300)}}, {"output": {"pass": True}}, []),
        ("retrieve-context", "retriever", {"input": {"q": text(200)}}, {"output": [text(300) for _ in range(3)]}, []),
        *plan,
        ("decision-record", "span", {"input": {"decision": text(200)}}, None, []),
        ("output-guardrail", "guardrail", {"input": {"text": text(300)}}, {"output": {"pass": True}}, []),
        ("format-response", "span", {}, {"output": {"chars": 400}}, []),
    ]
    root = ("synthetic-agent", "agent", {"input": {"q": text(400)}}, {"output": {"answer": text(400)}}, children)
    attrs = {"session_id": f"s-{idx}-{random.randint(1, 500)}", "user_id": f"u-{random.randint(1, 5000)}",
             "tags": ["benchmark", TAG, run], "trace_name": "synthetic-agent",
             "metadata": {"app": "benchmark-synthetic", "obs_per_trace": str(OBS_PER_TRACE), "run": run}}
    return root, attrs


def count(node):
    return 1 + sum(count(c) for c in node[4])


def emit(lf, node):
    """Send one node and its children as nested observations; returns the trace id."""
    name, as_type, start_kw, update_kw, kids = node
    with lf.start_as_current_observation(name=name, as_type=as_type, **start_kw) as obs:
        for k in kids:
            emit(lf, k)
        if update_kw:
            obs.update(**update_kw)
        return obs.trace_id


class DropCounter(logging.Handler):
    """The SDK/OTel exporter LOGS client-side drops instead of raising. Count them on the ROOT
    logger - the messages come from opentelemetry loggers, not the 'langfuse' logger."""
    def __init__(self):
        super().__init__(logging.WARNING)
        self.queue_full = 0
        self.export_failed = 0

    def emit(self, record):
        m = record.getMessage()
        if "Queue full" in m or "dropping span" in m.lower():
            self.queue_full += 1
        elif "Failed to export" in m:
            self.export_failed += 1


def worker(idx, tps, run, q):
    res = {"proc": idx, "sample_trace_id": None, "traces": 0, "behind": 0, "queue_full": 0,
           "export_failed": 0, "error": None}
    try:
        from langfuse import Langfuse, propagate_attributes
        h = DropCounter()
        logging.getLogger().addHandler(h)
        lf = Langfuse(base_url=os.environ["LANGFUSE_BASE_URL"], environment="load", flush_at=512, flush_interval=1)
        end = time.monotonic() + SECS
        nxt = time.monotonic()
        while time.monotonic() < end:
            root, attrs = build_trace(idx, run)
            with propagate_attributes(**attrs):
                tid = emit(lf, root)
            res["sample_trace_id"] = res["sample_trace_id"] or tid
            res["traces"] += 1
            nxt += 1 / tps
            d = nxt - time.monotonic()
            if d > 0:
                time.sleep(d)
            else:
                res["behind"] += 1
        lf.flush()
        lf.shutdown()
        res["queue_full"], res["export_failed"] = h.queue_full, h.export_failed
    except Exception as exc:  # noqa: BLE001 - always report back, never leave the parent waiting
        res["error"] = f"{type(exc).__name__}: {exc}"[:300]
    q.put(res)


def main():
    run = dt.datetime.now(dt.timezone.utc).strftime("run-%Y%m%dT%H%M%SZ")
    if "--show-sample" in sys.argv:
        root, attrs = build_trace(0, run)

        def show(node):
            name, as_type, s, u, kids = node
            d = {"name": name, "type": as_type, **s, **(u or {})}
            if kids:
                d["children"] = [show(k) for k in kids]
            return d
        print(json.dumps({"trace_attributes": {**attrs, "environment": "load"}, "observations": count(root),
                          "tree": show(root)}, indent=1))
        return 0

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from lfcommon import verify_target
    _, _, project = verify_target()  # abort before writing if the keys point at the wrong project
    print(f"target project '{project['name']}', {TPS} t/s for {SECS:.0f}s on {PROCS} proc(s), tag {TAG}, {run}", file=sys.stderr)

    start = dt.datetime.now(dt.timezone.utc)
    q = mp.Queue()
    ps = [mp.Process(target=worker, args=(i, TPS / PROCS, run, q)) for i in range(PROCS)]

    def stop(*_):  # SIGTERM / Ctrl-C: take the load processes down with us
        for p in ps:
            if p.is_alive():
                p.terminate()
        sys.exit(143)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    t0 = time.time()
    for p in ps:
        p.start()
    res, errors = [], []
    deadline = time.monotonic() + SECS + 300  # run time + generous flush/shutdown allowance
    for _ in ps:
        try:
            res.append(q.get(timeout=max(1, deadline - time.monotonic())))
        except queue.Empty:
            errors.append("a load process did not report back (crashed or hung)")
            break
    for p in ps:
        p.join(timeout=10)
        if p.is_alive():
            p.terminate()
    errors += [f"proc {r['proc']}: {r['error']}" for r in res if r.get("error")]
    end = dt.datetime.now(dt.timezone.utc)
    traces = sum(r["traces"] for r in res)
    out = {"run": run, "tag": TAG, "project": project["name"], "start": start.isoformat(), "end": end.isoformat(),
           "target_tps": TPS, "seconds": SECS, "procs": PROCS, "traces_sent": traces,
           "observations_sent": traces * OBS_PER_TRACE, "achieved_tps": round(traces / SECS, 2),
           "achieved_obs_per_s": round(traces * OBS_PER_TRACE / SECS, 1),
           "behind_schedule": sum(r["behind"] for r in res),
           "sample_trace_id": next((r["sample_trace_id"] for r in res if r["sample_trace_id"]), None),
           "client_drops": {"queue_full": sum(r["queue_full"] for r in res),
                            "export_failed": sum(r["export_failed"] for r in res)},
           "errors": errors, "wall_s": round(time.time() - t0, 1)}
    os.makedirs(RESULTS, exist_ok=True)
    with open(os.path.join(RESULTS, f"load-{run}.json"), "w") as f:
        json.dump(out, f, indent=1)
    print(json.dumps(out))
    for e in errors:
        print(f"ERROR {e}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
