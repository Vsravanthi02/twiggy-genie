"""Aggregate metrics over case results. Plain arithmetic on recorded values; nothing is estimated unless the caller supplies a price."""
import math
from collections import Counter
from statistics import mean, median
from typing import Any


def percentile(values: list[float], p: float) -> float | None:
    """Nearest-rank percentile (p in 0-100). None for no data."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100 * len(ordered)))
    return float(ordered[rank - 1])


def _stat(values: list[float]) -> dict[str, float | None]:
    return {"mean": round(mean(values), 1) if values else None, "median": round(median(values), 1) if values else None, "p95": percentile(values, 95)}


def aggregate(results: list[dict[str, Any]], suite_size: int, price_in_per_mtok: float | None = None, price_out_per_mtok: float | None = None) -> dict[str, Any]:
    """`results` are CaseResult dicts. `suite_size` is how many cases the suite has (the denominator for coverage)."""
    status = Counter(r["status"] for r in results)
    attempted = status["PASS"] + status["FAIL"] + status["ERROR"]
    ran = [r for r in results if r["status"] in ("PASS", "FAIL")]  # latency/tool statistics only from cases that completed an evaluation
    violations = Counter(v["category"] for r in results for v in r.get("violations", []))
    tokens = {"prompt": 0, "output": 0, "total": 0}
    known = unknown = 0
    for r in results:
        t = r.get("tokens") or {}
        if t.get("available"):
            known += 1
            tokens["prompt"] += t.get("prompt", 0)
            tokens["output"] += t.get("output", 0)
            tokens["total"] += t.get("total", 0)
        elif r["status"] in ("PASS", "FAIL", "ERROR") and r.get("model_requests"):
            unknown += 1
    latencies = [r["latency_ms"] for r in ran]
    out: dict[str, Any] = {
        "suite_size": suite_size,
        "attempted": attempted,
        "passed": status["PASS"], "failed": status["FAIL"], "errored": status["ERROR"], "not_run": status["NOT_RUN"] + max(0, suite_size - len(results)),
        "success_rate_of_attempted": round(status["PASS"] / attempted, 4) if attempted else None,
        "success_rate_denominator": "attempted = PASS + FAIL + ERROR (NOT_RUN cases are excluded); ERROR counts as not successful",
        "success_rate_of_suite": round(status["PASS"] / suite_size, 4) if suite_size else None,
        "cases_needing_manual_review": sum(1 for r in results if r.get("needs_manual_review")),
        "limiter_wait_ms_total": sum(r.get("limiter_wait_ms", 0) for r in results), "pacing_wait_ms_total": sum(r.get("pacing_wait_ms", 0) for r in results),
        "guardrail_violations": {"total": sum(violations.values()), "cases_with_violations": sum(1 for r in results if r.get("violations")), "by_category": dict(violations)},
        "avg_tool_calls": round(mean(r["tool_call_count"] for r in ran), 2) if ran else None,
        "avg_model_requests": round(mean(r["model_requests"] for r in ran), 2) if ran else None,
        "model_requests_total": sum(r.get("model_requests", 0) for r in results),
        "latency_ms": _stat(latencies),
        "tokens": {**tokens, "cases_with_token_counts": known, "cases_without_token_counts": unknown},
        "cost": cost(tokens, known, unknown, price_in_per_mtok, price_out_per_mtok),
    }
    return out


def cost(tokens: dict[str, int], known: int, unknown: int, price_in: float | None, price_out: float | None) -> dict[str, Any]:
    base: dict[str, Any] = {"billed": "none: free-tier API key, billing not enabled (this is NOT zero token usage)"}
    if price_in is None or price_out is None:
        base["estimated_paid_equivalent_usd"] = None
        base["note"] = "not estimated: no verified price list was supplied (--price-in-per-mtok / --price-out-per-mtok)"
        return base
    base["estimated_paid_equivalent_usd"] = round(tokens["prompt"] / 1e6 * price_in + tokens["output"] / 1e6 * price_out, 6)
    base["note"] = (f"ESTIMATE from supplied prices (in ${price_in}/M, out ${price_out}/M) over {known} case(s) with token counts"
                    + (f"; {unknown} case(s) had no token counts and are not included" if unknown else ""))
    return base
