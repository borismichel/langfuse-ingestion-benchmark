#!/usr/bin/env python3
"""07 - Summarize raw run logs into the tables of RESULTS_TEMPLATE.md.

PURPOSE   Turns the logs of 03 (latency) and 05 (stall) into: lag p50/p95/p99/max per phase,
          timeouts, stall-check status, time-to-alert and time-to-recover, and a PASS/FAIL
          per criterion.
SENDS     Nothing. Reads local files only.
Usage     python scripts/07_summarize.py latency results/<latency dir>
          python scripts/07_summarize.py stall   results/<stall dir>
          python scripts/07_summarize.py compare results/<masking-off dir> results/<masking-on dir>
            -> the same latency run twice, masking callback off vs on: lag p50/p95/p99 per phase
               side by side, the p99 delta (what the callback adds), and timeouts/errors.
ENV       CANARY_THRESHOLD_S  your lag target in seconds, default 60
PASS      latency: per phase p99 <= threshold, 0 timeouts/errors, stall check 200 throughout.
          stall:   stall check non-200 within 4 min, "canary failing" (2 consecutive non-zero
                   exits) within 7 min of the fault, first ok canary within 10 min of recovery.
          compare: per phase masking-on p99 <= threshold and 0 timeouts/errors with masking on.
NOTE      With few canary runs per phase, p99 is simply the slowest run. Lag is quantised by
          CANARY_POLL_S; use 0.25 for the masking comparison.
"""
import datetime as dt
import json
import math
import os
import sys
from collections import defaultdict

THRESHOLD = float(os.getenv("CANARY_THRESHOLD_S", "60"))
STATUS = {0: "ok", 1: "slow", 2: "timeout"}


def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    return xs[max(0, math.ceil(p / 100 * len(xs)) - 1)]


def ts(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def fmt(x):
    return "-" if x is None else f"{x:.2f}"


def read_canary(d):
    with open(os.path.join(d, "canary.jsonl")) as fh:
        return [json.loads(l) for l in fh if l.strip()]


def by_phase(rows):
    """phase -> {"lags": [...], "st": {ok/slow/timeout/error: n}, "n": runs}, in first-seen order."""
    out = {}
    for r in rows:
        ph = out.setdefault(r["phase"], {"lags": [], "st": defaultdict(int), "n": 0})
        ph["n"] += 1
        ph["st"][STATUS.get(r["exit"], "error")] += 1
        if r.get("result") and r["result"].get("lag_s") is not None:
            ph["lags"].append(r["result"]["lag_s"])
    return out


def latency(d):
    phases = by_phase(read_canary(d))
    health = defaultdict(lambda: defaultdict(int))
    with open(os.path.join(d, "health.log")) as fh:
        for l in fh:
            parts = l.split()
            if len(parts) == 3:
                health[parts[1]][parts[2]] += 1
    print("| Phase | Runs | ok / slow / timeout / error | Lag p50 | p95 | p99 | max (s) | Stall check (HTTP: count) |")
    print("| --- | --- | --- | --- | --- | --- | --- | --- |")
    verdict = {}
    for ph, v in phases.items():
        lags, st = v["lags"], v["st"]
        h = ", ".join(f"{k}: {n}" for k, n in sorted(health[ph].items()))
        print(f"| {ph} | {v['n']} | {st['ok']} / {st['slow']} / {st['timeout']} / {st['error']} | {fmt(pct(lags, 50))} | "
              f"{fmt(pct(lags, 95))} | {fmt(pct(lags, 99))} | {fmt(max(lags) if lags else None)} | {h} |")
        p99 = pct(lags, 99)
        verdict[ph] = (st["timeout"] == 0 and st["error"] == 0 and p99 is not None and p99 <= THRESHOLD
                       and set(health[ph]) <= {"200"})
    for ph in phases:
        print(f"{ph}: {'PASS' if verdict[ph] else 'FAIL'}  (p99 <= {THRESHOLD:.0f}s, 0 timeouts/errors, stall check 200)")
    return 0 if verdict and all(verdict.values()) else 1


def stall(d):
    ev = {}
    with open(os.path.join(d, "events.log")) as fh:
        for l in fh:
            p = l.split()
            if len(p) >= 2 and p[1] in ("STOP", "START", "DONE", "ABORT"):
                ev[p[1]] = ts(p[0])
    if "ABORT" in ev or "STOP" not in ev or "START" not in ev:
        print("RESULT FAIL - the run was aborted or the worker was never stopped/started (see events.log)")
        return 1
    t_stop, t_start = ev["STOP"], ev["START"]
    rel = lambda t: (t - t_stop).total_seconds()
    hs = []
    with open(os.path.join(d, "health.log")) as fh:
        for l in fh:
            p = l.split()
            if len(p) >= 2:
                hs.append((ts(p[0]), p[1], p[2] if len(p) > 2 else "-"))
    cs = read_canary(d)
    first503 = next((t for t, c, _ in hs if t >= t_stop and c != "200"), None)
    back200 = next((t for t, c, _ in hs if t >= t_start and c == "200"), None)
    first_fail, page = None, None
    prev_bad = False
    for c in cs:
        t_end = ts(c["end"])
        bad = c["exit"] != 0
        if t_end >= t_stop and bad and first_fail is None:
            first_fail = t_end
        if t_end >= t_stop and bad and prev_bad and page is None:
            page = t_end
        prev_bad = bad if t_end >= t_stop else False
    first_ok = next((ts(c["end"]) for c in cs if ts(c["start"]) >= t_start and c["exit"] == 0), None)
    inflight = [c for c in cs if ts(c["start"]) < t_start <= ts(c["end"])]
    print(f"fault window: {t_stop:%H:%M:%S} -> {t_start:%H:%M:%S} UTC ({rel(t_start)/60:.1f} min)")
    print("| Signal | Time after fault | Pass line |\n| --- | --- | --- |")
    f = lambda t: "-" if t is None else f"{rel(t)/60:.1f} min"
    print(f"| Stall check first non-200 | {f(first503)} | <= 4 min |")
    print(f"| First canary failure (exit != 0) | {f(first_fail)} | - |")
    print(f"| Canary failing = 2 consecutive (page) | {f(page)} | <= 7 min |")
    rs = lambda t: "-" if t is None else f"{(t - t_start).total_seconds():.0f} s after recovery"
    print(f"| Stall check back to 200 | {rs(back200)} | <= 10 min |")
    print(f"| First ok canary started after recovery | {rs(first_ok)} | <= 10 min |")
    for c in inflight:
        print(f"in-flight canary across recovery: exit {c['exit']} {c.get('result')}")
    print("canary runs:")
    for c in cs:
        r = c.get("result") or {}
        print(f"  start {rel(ts(c['start']))/60:+5.1f} min  end {rel(ts(c['end']))/60:+5.1f}  exit {c['exit']}  "
              f"{r.get('status')}  lag {r.get('lag_s')}  {(r.get('last_error') or '')[:60]}")
    ok = (first503 is not None and rel(first503) <= 240 and page is not None and rel(page) <= 420
          and first_ok is not None and (first_ok - t_start).total_seconds() <= 600)
    print("RESULT", "PASS" if ok else "FAIL")
    return 0 if ok else 1


def compare(off, on):
    """The same latency run twice, masking callback off vs on."""
    a, b = by_phase(read_canary(off)), by_phase(read_canary(on))
    print("| Phase | off runs | off p50 | off p95 | off p99 | on runs | on p50 | on p95 | on p99 | p99 delta (s) "
          "| on timeout / error | Verdict |")
    print("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    common = [p for p in a if p in b]
    if not common:
        print("no phase is present in both runs - use the same IDLE_S / LOAD1_S / LOAD2_S for off and on")
        return 1
    ok = True
    for ph in common:
        x, y = a[ph], b[ph]
        p_off, p_on = pct(x["lags"], 99), pct(y["lags"], 99)
        delta = "-" if p_off is None or p_on is None else f"{p_on - p_off:+.2f}"
        bad = y["st"]["timeout"] + y["st"]["error"]
        good = p_on is not None and p_on <= THRESHOLD and bad == 0
        ok &= good
        print(f"| {ph} | {x['n']} | {fmt(pct(x['lags'], 50))} | {fmt(pct(x['lags'], 95))} | {fmt(p_off)} | "
              f"{y['n']} | {fmt(pct(y['lags'], 50))} | {fmt(pct(y['lags'], 95))} | {fmt(p_on)} | {delta} | "
              f"{y['st']['timeout']} / {y['st']['error']} | {'PASS' if good else 'FAIL'} |")
    print(f"PASS = masking-on p99 <= {THRESHOLD:.0f}s and no timeouts/errors with masking on. "
          "Runs that timed out have no lag value and are not in the percentiles.")
    return 0 if ok else 1


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    need = {"latency": 3, "stall": 3, "compare": 4}.get(mode)
    if need is None or len(sys.argv) < need:
        sys.exit(__doc__)
    if mode == "compare":
        sys.exit(compare(sys.argv[2], sys.argv[3]))
    sys.exit(latency(sys.argv[2]) if mode == "latency" else stall(sys.argv[2]))
