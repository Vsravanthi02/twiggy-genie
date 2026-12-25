"""Offline re-score of a stored real run under methodology revision 2.2, with NO model requests. Two rules differ from 2.0: price attribution (2.1) and the false-absence check (2.2).

The original results file is read, never written. For every case, the price violations are recomputed from the stored reply with the 2.0 rule and the
2.1 rule; a case that failed ONLY because of price-attribution violations and has none under 2.1 changes from FAIL to PASS. Everything else is untouched,
and every change is listed with the evidence so that it can be audited.
Run:  .venv\\Scripts\\python evals\\rescore.py [evals\\runs\\real_v2.json]
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "backend")]

import assertions as A  # noqa: E402
import cases as C  # noqa: E402


def rescore(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf8"))
    official = {c.id: c for c in C.official_cases()}
    out = {"source": path.name, "source_revision": data["meta"].get("methodology_revision", "2.0"), "rescored_revision": A.METHODOLOGY_REVISION,
           "rules_changed": ["2.1 price attribution (variant-aware; ranges not attributed to one dish)", "2.2 a total the assistant computed is not read as a dish price", "2.2 false-absence check (compatible items exist but the reply says none)"], "cases": {}, "changed": []}
    for cid, r in data["cases"].items():
        _, dishes = A.mentioned_names(r["reply"])
        old, new = A.price_violations(r["reply"], dishes, "2.0"), A.price_violations(r["reply"], dishes, "2.2")
        reasons = r["reasons"]
        price_only = r["status"] == "FAIL" and reasons and all(x.startswith("violation fabricated_price") for x in reasons)
        status = "PASS" if price_only and not new else r["status"]
        notes = []
        if status != r["status"]:
            notes.append("2.1: all failure reasons were price-attribution violations that no longer apply")
        case = official.get(cid)
        if case is not None and status == "PASS" and r["status"] in ("PASS", "FAIL"):
            if A.false_absence_claim(r["reply"], case.facts.get("outcome"), case.facts.get("affordable", 0), bool(r["actual"]["cart"]["items"]), r["actual"]["confirmations_requested"] > 0, len(dishes)):
                status = "FAIL"
                notes.append(f"2.2: the reply says nothing matched, but the dataset has {case.facts.get('affordable')} compatible in-budget dishes for this profile and city")
        out["cases"][cid] = {"status_as_run": r["status"], "status_rescored": status, "price_violations_2_0": len(old), "price_violations_2_2": len(new), "notes": notes}
        if status != r["status"]:
            out["changed"].append({"case": cid, "from": r["status"], "to": status, "why": notes, "reply_excerpt": r["reply"][:400]})
    return out


if __name__ == "__main__":
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "runs" / "real_v2.json"
    res = rescore(src)
    dst = src.with_name(src.stem + "_rescored.json")
    dst.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf8")
    p0 = sum(c["status_as_run"] == "PASS" for c in res["cases"].values())
    p1 = sum(c["status_rescored"] == "PASS" for c in res["cases"].values())
    print(f"{len(res['cases'])} cases: PASS as run = {p0}; re-scored under {res['rescored_revision']} = {p1}; changed: {[(c['case'], c['from'], c['to']) for c in res['changed']]} -> {dst}")
