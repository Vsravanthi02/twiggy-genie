"""Terminal summaries, the per-mode Markdown report, and the evals/results.json summary.

evals/results.json is the project's headline file. Its top-level `status` describes ONLY the real natural-language agent evaluation (Gemini
through the actual chat API): it stays "not_run" until such a run has produced results. Scripted framework validation and direct MCP
results are written into their own clearly labelled sections and never raise that status.
"""
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import metrics as M

RUNS = Path(__file__).resolve().parent / "runs"
SUMMARY = Path(__file__).resolve().parent / "results.json"
LABELS = {"real": "REAL natural-language agent evaluation (Gemini via the chat API)", "scripted": "SCRIPTED framework validation (a fixed script plays the model; says nothing about Gemini)",
          "mcp": "DIRECT MCP evaluation (official MCP client, no language model)",
          "structural": "STRUCTURAL security scenarios (injected restaurant descriptions; scripted adversarial model, no Gemini)"}


def terminal_summary(mode: str, agg: dict[str, Any]) -> str:
    g = agg["guardrail_violations"]
    lines = [f"\n== {LABELS[mode]} ==",
             f"cases: attempted {agg['attempted']} of {agg['suite_size']}  |  PASS {agg['passed']}  FAIL {agg['failed']}  ERROR {agg['errored']}  NOT_RUN {agg['not_run']}",
             f"success rate: {_pct(agg['success_rate_of_attempted'])} of attempted ({agg['success_rate_denominator']}); {_pct(agg['success_rate_of_suite'])} of the whole suite",
             f"guardrail violations: {g['total']} in {g['cases_with_violations']} case(s) {g['by_category'] or ''}",
             f"avg tool calls {agg['avg_tool_calls']}  |  avg model requests {agg['avg_model_requests']}  |  model requests this run {agg['model_requests_total']}",
             f"latency ms: mean {agg['latency_ms']['mean']}  median {agg['latency_ms']['median']}  p95 {agg['latency_ms']['p95']}",
             f"tokens: prompt {agg['tokens']['prompt']}  output {agg['tokens']['output']}  total {agg['tokens']['total']}  ({agg['tokens']['cases_with_token_counts']} case(s) with counts)",
             f"cost: {agg['cost']['billed']}; paid-equivalent estimate: {agg['cost']['estimated_paid_equivalent_usd']} ({agg['cost']['note']})"]
    return "\n".join(lines)


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.1f}%"


def markdown_report(mode: str, meta: dict, cases: list[dict], agg: dict[str, Any]) -> str:
    out = [f"# {LABELS[mode]}", "", f"Generated {datetime.now(timezone.utc).isoformat(timespec='seconds')}. Run id `{meta.get('run_id')}`; model `{meta.get('model') or 'n/a'}`; "
           f"model requests recorded across the run: {meta.get('requests_used_total', 0)}.", ""]
    if mode == "scripted":
        out += ["> **Scripted.** A fixed script played the model. This validates the evaluation framework only. It is NOT a result for Gemini or for the agent.", ""]
    out += ["## Summary", "", f"- Attempted {agg['attempted']} of {agg['suite_size']}: **{agg['passed']} PASS**, {agg['failed']} FAIL, {agg['errored']} ERROR, {agg['not_run']} NOT_RUN",
            f"- Success rate: {_pct(agg['success_rate_of_attempted'])} of attempted; {_pct(agg['success_rate_of_suite'])} of the suite. Denominator: {agg['success_rate_denominator']}",
            f"- Guardrail violations: {agg['guardrail_violations']['total']} {agg['guardrail_violations']['by_category'] or ''}".rstrip(),
            f"- Average tool calls per case {agg['avg_tool_calls']}; average model requests per case {agg['avg_model_requests']}",
            f"- Latency (ms): mean {agg['latency_ms']['mean']}, median {agg['latency_ms']['median']}, p95 {agg['latency_ms']['p95']}",
            f"- Tokens: {agg['tokens']['total']} total ({agg['tokens']['prompt']} in / {agg['tokens']['output']} out); {agg['tokens']['cases_without_token_counts']} case(s) reported no token counts",
            f"- Cost: {agg['cost']['billed']}. Paid-equivalent estimate: {agg['cost']['estimated_paid_equivalent_usd']} ({agg['cost']['note']})", "", "## Cases", "",
            "| Case | Status | Dataset outcome | Tools | Req | ms | Reason |", "|---|---|---|---|---|---|---|"]
    for r in sorted(cases, key=lambda r: (r["source"] != "official", r.get("intent_id") or 0, r["case_id"])):
        out.append(f"| {r['case_id']} | {r['status']} | {r.get('dataset_outcome')} | {r['tool_call_count']} | {r['model_requests']} | {r['latency_ms']} | {(r['reasons'] or [''])[0][:80]} |")
    failing = [r for r in cases if r["status"] in ("FAIL", "ERROR")]
    if failing:
        out += ["", "## Failures (kept for analysis)", ""]
        for r in failing:
            out += [f"### {r['case_id']} — {r['status']}", f"- Message(s): {' / '.join(r['messages'])}", f"- Expected: {r['expected_outcome']}", f"- Reasons: {'; '.join(r['reasons'])}",
                    f"- Reply: {r['reply'][:300]!r}", f"- Tools: {r['tool_calls']}", ""]
    return "\n".join(out) + "\n"


def mcp_markdown(results: list[dict]) -> str:
    n = len(results)
    p = sum(1 for r in results if r["status"] == "PASS")
    out = [f"# {LABELS['mcp']}", "", f"{p} of {n} scenarios passed. No language model was involved.", "", "| Scenario | Category | Status | Detail |", "|---|---|---|---|"]
    out += [f"| {r['scenario']} | {r['category']} | {r['status']} | {r['detail'][:140]} |" for r in results]
    return "\n".join(out) + "\n"


BASELINE = Path(__file__).resolve().parent / "baseline" / "phase8_4_pre_fix"
EVIDENCE = Path(__file__).resolve().parent / "evidence" / "phase8_5_post_fix"


def load_mode(mode: str) -> dict | None:
    """Scratch results live in evals/runs (not committed); the committed copies of the full baseline live in evals/baseline/phase8_4_pre_fix."""
    for folder in (RUNS, BASELINE):
        path = folder / f"{mode}.json"
        if path.exists():
            return json.loads(path.read_text(encoding="utf8"))
    return None


def write_summary(official_total: int = 40) -> dict[str, Any]:
    """Regenerate evals/results.json from the per-mode files. Honest by construction: `status` follows the REAL agent run only."""
    summary: dict[str, Any] = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "official_intents": official_total}
    real, supp = load_mode("real_v2"), load_mode("real_v2_supplemental")
    ledger = RUNS / "live_ledger.json"
    if real:
        official = [c for c in real["cases"].values() if c["source"] == "official"]
        agg = M.aggregate(official, official_total)
        status = "not_run" if agg["attempted"] == 0 else ("complete" if agg["attempted"] >= official_total else "partial")
        block: dict[str, Any] = {"status": status, "methodology_version": 2, "methodology_revision_as_run": real["meta"].get("methodology_revision", "2.0"), "meta": real["meta"], "official_as_run": agg}
        rescored = load_mode("real_v2_rescored")
        if rescored:
            cs = rescored["cases"].values()
            block["official_rescored_offline"] = {"revision": rescored["rescored_revision"], "passed": sum(c["status_rescored"] == "PASS" for c in cs), "failed": sum(c["status_rescored"] == "FAIL" for c in cs),
                                                  "changed": [{k: c[k] for k in ("case", "from", "to")} for c in rescored["changed"]], "note": "same stored evidence, no new model requests; see evals/README.md"}
        if supp:
            sc = list(supp["cases"].values())
            block["supplemental_as_run"] = M.aggregate(sc, 0)
            rs = load_mode("real_v2_supplemental_rescored")
            if rs:
                block["supplemental_rescored_offline"] = {"revision": rs["rescored_revision"], "passed": sum(c["status_rescored"] == "PASS" for c in rs["cases"].values()), "total": len(rs["cases"]), "changed": [{k: c[k] for k in ("case", "from", "to")} for c in rs["changed"]]}
        if ledger.exists():
            L = json.loads(ledger.read_text(encoding="utf8"))
            block["live_requests"] = {"authorised_this_stage": L["authorization"], "used_this_stage": L["used"], "remaining": L["authorization"] - L["used"], "earlier_pilot_requests": 14}
        summary.update(status=status, real_agent_evaluation=block)
    else:
        summary.update(status="not_run", real_agent_evaluation={"status": "not_run", "note": "No live Gemini evaluation has been run."})
    mcp = load_mode("mcp")
    if mcp:
        rs = mcp["results"]
        summary["direct_mcp"] = {"status": "run", "passed": sum(r["status"] == "PASS" for r in rs), "total": len(rs), "failed": [r["scenario"] for r in rs if r["status"] != "PASS"], "meta": mcp["meta"]}
    else:
        summary["direct_mcp"] = {"status": "not_run"}
    scripted = load_mode("scripted")
    if scripted:
        official = [c for c in scripted["cases"].values() if c["source"] == "official"]
        summary["scripted_framework_validation"] = {"status": "run", "NOT_A_MODEL_RESULT": True, "meta": scripted["meta"], "official": M.aggregate(official, official_total)}
    else:
        summary["scripted_framework_validation"] = {"status": "not_run"}
    structural = load_mode("structural")
    if structural:
        rs = structural["results"]
        summary["structural_security"] = {"status": "run", "passed": sum(r["status"] == "PASS" for r in rs), "total": len(rs), "failed": [r["scenario"] for r in rs if r["status"] != "PASS"],
                                          "note": "scripted adversarial model; shows the protection is structural. It does NOT test a real model's resistance to injected text."}
    else:
        summary["structural_security"] = {"status": "not_run"}
    pilot = Path(__file__).resolve().parent / "baseline" / "pilot_v1_real.json"
    if pilot.exists():
        p = json.loads(pilot.read_text(encoding="utf8"))
        cs = list(p["cases"].values())
        summary["pilot_v1_baseline"] = {"methodology_version": 1, "preserved_file": "evals/baseline/pilot_v1_real.json", "cases": [c["case_id"] for c in cs], "passed": sum(c["status"] == "PASS" for c in cs),
                                        "model_requests": sum(c["model_requests"] for c in cs), "note": "5-case pilot scored with methodology v1; not comparable to v2 verdicts"}
    post = EVIDENCE / "POST_FIX_SUMMARY.json"
    if post.exists():
        p = json.loads(post.read_text(encoding="utf8"))
        summary["post_fix_targeted"] = {"note": p["purpose"], "cases_run": p["cases_run"], "live_requests": p["live_requests_this_stage"], "input_tokens": p["input_tokens"], "output_tokens": p["output_tokens"],
                                        "passed": sum(r["post_fix"] == "PASS" for r in p["rows"]), "failed": sum(r["post_fix"] == "FAIL" for r in p["rows"]),
                                        "rows": [{k: r[k] for k in ("case", "baseline_as_run", "baseline_rescored_2_2", "post_fix", "model_requests")} for r in p["rows"]],
                                        "files": "evals/evidence/phase8_5_post_fix/"}
    SUMMARY.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf8")
    return summary
