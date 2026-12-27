"""Phase 10.7 follow-up: observe a Render cold start of the deployed backend through GET /health only.

No users, no orders, no MCP calls, no database access, no Gemini: /health answers {"status": "ok"} without touching the database.
It records every attempt (status, elapsed time, the routing headers Render adds, and the first characters of any non-JSON body) until
the endpoint answers 200 over HTTPS or the time budget runs out, then three warm requests. Redirects are not followed.

    python evals/production_health_coldstart.py --out <file.json> [--idle-minutes-before N]
"""
import argparse
import asyncio
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

DEFAULT_BASE = "https://twiggy-genie-api-498s.onrender.com"
KEEP_HEADERS = ("content-type", "server", "x-render-origin-server", "x-render-routing", "retry-after", "location")


def describe(r: httpx.Response, ms: float) -> dict:
    body = r.text[:120]
    try:
        parsed = r.json()
    except ValueError:
        parsed = None
    return {"status": r.status_code, "ms": round(ms), "scheme": r.url.scheme, "http_version": r.http_version, "is_redirect": r.is_redirect,
            "headers": {h: r.headers.get(h) for h in KEEP_HEADERS if r.headers.get(h) is not None},
            "json": parsed if isinstance(parsed, dict) and len(json.dumps(parsed)) < 200 else None,
            "body_start": None if parsed is not None else body}


async def run(base: str, budget_s: float, gap_s: float) -> dict:
    attempts, warm = [], []
    started = datetime.now(timezone.utc)
    t_start = time.perf_counter()
    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=180.0), follow_redirects=False) as http:
        while True:
            t0 = time.perf_counter()
            try:
                r = await http.get(base + "/health")
                attempts.append({"at_s": round(t0 - t_start, 1), **describe(r, (time.perf_counter() - t0) * 1000)})
                if r.status_code == 200:
                    break
            except httpx.TransportError as exc:
                attempts.append({"at_s": round(t0 - t_start, 1), "error": type(exc).__name__, "ms": round((time.perf_counter() - t0) * 1000)})
            if time.perf_counter() - t_start > budget_s:
                break
            await asyncio.sleep(gap_s)
        for _ in range(3):
            t0 = time.perf_counter()
            r = await http.get(base + "/health")
            warm.append(describe(r, (time.perf_counter() - t0) * 1000))
    first_ok = next((a for a in attempts if a.get("status") == 200), None)
    return {"kind": "cold_start_health_observation", "phase": "10.7", "backend": base, "started_at_utc": started.isoformat(timespec="seconds"),
            "attempts": attempts, "warm": warm,
            "first_200_after_s": round(first_ok["at_s"] + first_ok["ms"] / 1000, 1) if first_ok else None,
            "final_ok": bool(first_ok) and first_ok["scheme"] == "https" and first_ok["json"] == {"status": "ok"} and not first_ok["is_redirect"]
                        and all(w["status"] == 200 for w in warm),
            "requests": len(attempts) + len(warm), "users_created": 0, "orders_created": 0, "mcp_calls": 0, "gemini_calls": 0}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base", default=DEFAULT_BASE)
    p.add_argument("--out", required=True)
    p.add_argument("--budget", type=float, default=240.0, help="longest time (s) to keep retrying a cold start")
    p.add_argument("--gap", type=float, default=10.0, help="seconds between attempts while the instance wakes")
    p.add_argument("--idle-minutes-before", type=float, default=None, help="recorded only: minutes without requests from this verifier beforehand")
    a = p.parse_args()
    result = asyncio.run(run(a.base.rstrip("/"), a.budget, a.gap))
    result["idle_minutes_before_by_this_verifier"] = a.idle_minutes_before
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps({k: result[k] for k in ("attempts", "first_200_after_s", "final_ok")}, indent=1))
    return 0 if result["final_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
