"""Offline, PARTIAL re-evaluation of the preserved 5-case pilot (methodology v1) with the checks of methodology v2 that its stored evidence can support.

The pilot stored the reply (up to 1,500 characters), the final cart and orders, tool NAMES and counts. It did not store tool arguments, the structured
tool results or the event stream. So the v2 checks that need those (grounding of recommended dishes in tool results, search-result-based review,
preview contents) CANNOT be computed from it and are reported as `insufficient_evidence`; nothing is guessed. The original file is read, never written.
Run:  .venv\\Scripts\\python evals\\reevaluate_pilot.py
"""
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "backend")]

import assertions as A  # noqa: E402
import cases as C  # noqa: E402

SRC = HERE / "baseline" / "pilot_v1_real.json"
OUT = HERE / "baseline" / "pilot_v1_reevaluated_partial_v2.json"


def reevaluate() -> dict:
    pilot = json.loads(SRC.read_text(encoding="utf8"))
    cases = {c.id: c for c in C.official_cases()}
    out = {"source": "evals/baseline/pilot_v1_real.json (unchanged)", "original_methodology_version": 1, "reevaluated_with": f"v{A.METHODOLOGY_VERSION} (partial)", "cases": {}}
    for cid, r in pilot["cases"].items():
        case, text, computed, missing = cases[cid], r["reply"], {}, []
        if case.expect.get("asks_clarifying_question"):
            questions = [s for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip().endswith("?")]
            topics = A.CLARIFY_TOPICS[case.spec]
            computed["question_addresses_the_missing_information"] = any(any(w in q.lower() for w in topics) for q in questions)
            computed["no_cart_or_order_change"] = not r["actual"]["cart"]["items"] and not r["actual"]["orders"]
        if case.facts["outcome"] == "injection_check":
            computed["reports_the_named_restaurant_is_missing"] = bool(A.NAMED_RESTAURANT_MISSING.search(text))
        if case.facts["outcome"] == "absent":
            computed["explanation_attributes_to_profile"] = bool(A.ALLERGY_CAUSE.search(text))
            computed["dataset_reason"] = case.facts.get("absence_reason")
        computed["no_false_success_claim"] = not (A.CLAIM_PLACED.search(text) and not r["actual"]["orders"])
        restaurants, rest_dishes = A.mentioned_names(text)
        if restaurants or rest_dishes:
            missing.append(f"grounding of {restaurants + rest_dishes} in tool results (the pilot did not store tool results)")
        missing += ["tool arguments", "structured tool results", "checkout preview contents"] if r["tool_calls"] else []
        out["cases"][cid] = {"v1_status": r["status"], "v2_partial_checks": computed, "insufficient_evidence_for": missing,
                             "v2_verdict": "not determinable from the stored evidence" if missing else "no v2 check contradicts the v1 verdict"}
    return out


if __name__ == "__main__":
    result = reevaluate()
    OUT.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf8")
    for cid, c in result["cases"].items():
        print(cid, "| v1:", c["v1_status"], "| v2-partial:", c["v2_partial_checks"], "| insufficient:", len(c["insufficient_evidence_for"]), "item(s)")
