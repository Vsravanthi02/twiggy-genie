"""Evaluation CLI for Twiggy Genie. See evals/README.md.

  python evals/run_evals.py list [--supplemental]            list the cases (official intents and, optionally, supplemental ones)
  python evals/run_evals.py inventory                        the official intents with their deterministic dataset facts
  python evals/run_evals.py run --mode scripted|mcp ...      framework validation / direct MCP evaluation (no Gemini)
  python evals/run_evals.py run --mode real --confirm-live   the real natural-language evaluation (spends Gemini free-tier requests)
  python evals/run_evals.py report                           rebuild evals/results.json from the per-mode result files
"""
import argparse
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "backend"))

import assertions as A  # noqa: E402
import cases as C  # noqa: E402
import metrics as M  # noqa: E402
import reporting as R  # noqa: E402


def agent_source() -> dict:
    """Which agent code a run used: the git revision, whether backend/app had uncommitted changes, and a hash of the working-tree files that were actually loaded."""
    import hashlib
    import subprocess

    def git(*a):
        return subprocess.run(["git", *a], capture_output=True, text=True, cwd=HERE.parent).stdout.strip()

    digest = hashlib.sha256()
    for f in sorted((HERE.parent / "backend" / "app").rglob("*.py")):
        digest.update(f.relative_to(HERE.parent).as_posix().encode() + f.read_bytes())
    return {"git_head": git("rev-parse", "--short", "HEAD"), "backend_app_uncommitted_changes": bool(git("status", "--porcelain", "backend/app")), "backend_app_working_tree_sha256": digest.hexdigest()[:16]}


def cmd_list(args) -> int:
    for c in C.all_cases() if args.supplemental else C.official_cases():
        print(f"{c.id:<10} {c.source:<12} {c.facts.get('outcome', ''):<15} {c.profile['city']:<10} {c.profile['diet']:<7} {','.join(c.profile['allergens']) or '-':<10} {c.title[:70]}")
    return 0


def cmd_inventory(args) -> int:
    for c in C.official_cases():
        f = c.facts
        print(f"{c.id}  [{c.profile['city']}, {c.profile['diet']}, allergens={c.profile['allergens'] or '-'}"
              f"{', budget=' + str(c.profile['budget']) if 'budget' in c.profile else ''}]\n   text:   {c.messages[0]}\n   expect: {json.dumps(c.expect)}\n   facts:  outcome={f['outcome']}"
              + "".join(f", {k}={f[k]}" for k in ("about_in_city", "compatible", "affordable", "absence_reason", "named_restaurant_exists", "injected_restaurants_in_city") if k in f))
    return 0


def cmd_report(args) -> int:
    summary = R.write_summary()
    print(f"evals/results.json rewritten: real status = {summary['status']}; direct MCP = {summary['direct_mcp']['status']}; scripted = {summary['scripted_framework_validation']['status']}")
    return 0


def cmd_run(args) -> int:
    import runner as RN
    from harness import EvalServer

    if args.mode == "real" and not args.confirm_live:
        print("Refusing to run a REAL evaluation without --confirm-live: it makes real Gemini requests (free-tier quota).\n"
              "Pick the cases explicitly (--cases / --limit / --all) and set --request-budget.", file=sys.stderr)
        return 2
    selection_given = bool(args.cases or args.limit or args.all)
    if args.mode == "real" and not selection_given:
        print("A real run needs an explicit selection: --cases 1,2,7 | --limit N | --all", file=sys.stderr)
        return 2
    out = Path(args.out) if args.out else R.RUNS / {"real": "real_v2.json"}.get(args.mode, f"{args.mode}.json")
    price = (args.price_in_per_mtok, args.price_out_per_mtok)

    if args.mode == "mcp":
        import mcp_suite

        with EvalServer("mcp") as server:
            print(f"Direct MCP evaluation on a disposable database ({server.base}); no language model is involved.")
            results = mcp_suite.run_all(server, only=args.scenarios.split(",") if args.scenarios else None)
        meta = {"mode": "mcp", "kind": "direct_mcp", "real_llm": False, "run_id": uuid.uuid4().hex[:8], "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"meta": meta, "results": results}, indent=2, ensure_ascii=False), encoding="utf8")
        (out.with_suffix(".md")).write_text(R.mcp_markdown(results), encoding="utf8")
        p = sum(r["status"] == "PASS" for r in results)
        print(f"\n== {R.LABELS['mcp']} ==\n{p} of {len(results)} scenarios passed -> {out}")
        R.write_summary()
        return 0 if p == len(results) else 1

    if args.mode == "structural":
        import structural

        with EvalServer("scripted") as server:
            print("Structural security scenarios on a disposable database (scripted adversarial model; no Gemini).")
            results = structural.run_all(server)
        meta = {"mode": "structural", "kind": "structural_security", "real_llm": False, "run_id": uuid.uuid4().hex[:8], "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"meta": meta, "results": results}, indent=2, ensure_ascii=False), encoding="utf8")
        out.with_suffix(".md").write_text(R.mcp_markdown(results).replace(R.LABELS["mcp"], R.LABELS["structural"]), encoding="utf8")
        p = sum(r["status"] == "PASS" for r in results)
        print(f"\n== {R.LABELS['structural']} ==\n{p} of {len(results)} scenarios passed -> {out}")
        R.write_summary()
        return 0 if p == len(results) else 1

    selected = C.select(C.all_cases(), ids=[x for x in args.cases.split(",") if x] if args.cases else None, limit=args.limit,
                        official_only=not args.supplemental)
    if args.supplemental and not args.cases:
        selected = [c for c in C.all_cases()][: args.limit] if args.limit else C.all_cases()
    suite = [c for c in selected if c.source == "official"]
    meta = {"mode": args.mode, "kind": "real_agent_e2e" if args.mode == "real" else "scripted_framework_validation", "real_llm": args.mode == "real",
            "methodology_version": A.METHODOLOGY_VERSION, "methodology_revision": A.METHODOLOGY_REVISION, "agent_source": agent_source(), "run_id": uuid.uuid4().hex[:8], "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "request_budget": args.request_budget if args.mode == "real" else None,
            "selection": [c.id for c in selected], "notes": RN.DEFAULT_ORDER_BUDGET_NOTE}
    store = RN.ResultsStore(out, meta)
    if args.resume:
        store.load()
    ledger = RN.Ledger(Path(args.ledger), args.ledger_authorization, args.ledger_cap) if args.mode == "real" else None
    budget = min(args.request_budget, ledger.remaining()) if ledger else args.request_budget
    if ledger:
        print(f"shared live-request ledger {args.ledger}: authorised {ledger.data['authorization']}, used {ledger.data['used']}, remaining {ledger.remaining()}")
    with EvalServer(args.mode, budget) as server:
        if args.mode == "real" and not server.genie_available():
            print("Genie is not available (is GEMINI_API_KEY set in your ignored .env, and GENIE_ENABLED true?). Nothing was run.", file=sys.stderr)
            return 2
        meta["model"] = server.app.state.genie.model_name()
        print(f"{R.LABELS[args.mode]}\ndisposable database {server.db_url.split('///')[-1]} (deleted on exit); {len(selected)} case(s); request budget "
              f"{args.request_budget if args.mode == 'real' else 'n/a (scripted)'}")
        runner = RN.Runner(server, args.mode, budget, ledger=ledger, run_id=meta['run_id'])
        results = RN.run_suite(runner, selected, store, resume=args.resume)
    meta["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    store.save()
    official = [r for r in results if r["source"] == "official"]
    agg = M.aggregate(official, len(suite) or len(official), *price)
    print(R.terminal_summary(args.mode, agg))
    if any(r["source"] == "supplemental" for r in results):
        sagg = M.aggregate([r for r in results if r["source"] == "supplemental"], 0, *price)
        print("supplemental (reported separately, not in the official rate): " + f"{sagg['passed']} PASS / {sagg['failed']} FAIL / {sagg['errored']} ERROR")
    out.with_suffix(".md").write_text(R.markdown_report(args.mode, store.meta, results, agg), encoding="utf8")
    R.write_summary()
    print(f"results: {out}  report: {out.with_suffix('.md')}  summary: {R.SUMMARY}")
    return 0 if agg["failed"] == 0 and agg["errored"] == 0 else 1


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("list")
    s.add_argument("--supplemental", action="store_true")
    s.set_defaults(fn=cmd_list)
    sub.add_parser("inventory").set_defaults(fn=cmd_inventory)
    sub.add_parser("report").set_defaults(fn=cmd_report)
    r = sub.add_parser("run")
    r.add_argument("--mode", choices=("scripted", "real", "mcp", "structural"), required=True)
    r.add_argument("--cases", help="comma-separated: 7,intent-08,S-03")
    r.add_argument("--limit", type=int, help="run only the first N selected cases")
    r.add_argument("--all", action="store_true", help="all official cases")
    r.add_argument("--supplemental", action="store_true", help="include the supplemental (non-official) cases")
    r.add_argument("--request-budget", type=int, default=30, help="real mode: max model requests for this run, retries included (default 30)")
    r.add_argument("--resume", action="store_true", help="skip cases already PASS/FAIL in the output file")
    r.add_argument("--out", help="result file (default evals/runs/<mode>.json)")
    r.add_argument("--scenarios", help="mcp mode: comma-separated scenario names")
    r.add_argument("--ledger", default=str(R.RUNS / "live_ledger.json"), help="shared live-request ledger (real mode); one budget across ALL commands of a stage")
    r.add_argument("--ledger-authorization", type=int, help="create the ledger with this many authorised live requests (first use only)")
    r.add_argument("--ledger-cap", type=int, help="lower ceiling on cumulative live requests for the current stage (recorded in the ledger; can only be lowered)")
    r.add_argument("--confirm-live", action="store_true", help="required for --mode real (spends Gemini free-tier requests)")
    r.add_argument("--price-in-per-mtok", type=float, help="optional USD per million input tokens, for a labelled paid-equivalent ESTIMATE")
    r.add_argument("--price-out-per-mtok", type=float, help="optional USD per million output tokens")
    r.set_defaults(fn=cmd_run)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
