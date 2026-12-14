"""Shared helpers for the benchmark scripts (NOT needed by 01_canary.py, which is self-contained
so it can be copied into a CronJob image on its own).

What this module does on the network: only READ calls with the project's own API keys -
GET /api/public/projects (which project do these keys belong to?). It never writes data.
"""
import os
import sys

import httpx

REQUIRED = ("LANGFUSE_BASE_URL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY")


def env_or_die():
    missing = [v for v in REQUIRED if not os.getenv(v)]
    if missing:
        sys.exit(f"missing env: {', '.join(missing)} (cp benchmark.env.example keys/benchmark.env, then . ./load_env.sh)")
    return (os.environ["LANGFUSE_BASE_URL"].rstrip("/"),
            (os.environ["LANGFUSE_PUBLIC_KEY"], os.environ["LANGFUSE_SECRET_KEY"]))


def verify_target(require_expected=True):
    """Safety rail before any write: resolve which project the keys point at.

    A Langfuse project API key pair belongs to exactly one project, and GET /api/public/projects
    returns that project. If LANGFUSE_EXPECT_PROJECT is unset or the names differ, abort -
    this stops a load test landing in a production project by a copy-paste slip.
    """
    base, auth = env_or_die()
    try:
        r = httpx.get(f"{base}/api/public/projects", auth=auth, timeout=10)
    except httpx.HTTPError as exc:
        sys.exit(f"cannot reach {base}: {type(exc).__name__}: {exc} (check LANGFUSE_BASE_URL and network)")
    if r.status_code in (401, 403):
        sys.exit(f"keys rejected by {base} (HTTP {r.status_code})")
    if r.status_code != 200:
        sys.exit(f"{base}/api/public/projects answered HTTP {r.status_code}")
    projects = r.json().get("data", [])
    if len(projects) != 1:
        sys.exit(f"expected exactly one project for these keys, got {len(projects)}")
    p = projects[0]
    expected = os.getenv("LANGFUSE_EXPECT_PROJECT")
    if require_expected and expected and p["name"] != expected:
        sys.exit(f"ABORT: keys point at project '{p['name']}', LANGFUSE_EXPECT_PROJECT='{expected}'")
    if require_expected and not expected:
        sys.exit("ABORT: LANGFUSE_EXPECT_PROJECT not set - refusing to write (set it in keys/benchmark.env)")
    return base, auth, p
