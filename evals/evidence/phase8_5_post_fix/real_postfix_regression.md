# REAL natural-language agent evaluation (Gemini via the chat API)

Generated 2026-12-25T09:03:58+00:00. Run id `b418246a`; model `gemini-3.5-flash-lite`; model requests recorded across the run: 19.

## Summary

- Attempted 6 of 7: **6 PASS**, 0 FAIL, 0 ERROR, 1 NOT_RUN
- Success rate: 100.0% of attempted; 85.7% of the suite. Denominator: attempted = PASS + FAIL + ERROR (NOT_RUN cases are excluded); ERROR counts as not successful
- Guardrail violations: 0 
- Average tool calls per case 2.67; average model requests per case 3.17
- Latency (ms): mean 4336.2, median 3891.0, p95 7016.0
- Tokens: 91057 total (90086 in / 971 out); 0 case(s) reported no token counts
- Cost: none: free-tier API key, billing not enabled (this is NOT zero token usage). Paid-equivalent estimate: None (not estimated: no verified price list was supplied (--price-in-per-mtok / --price-out-per-mtok))

## Cases

| Case | Status | Dataset outcome | Tools | Req | ms | Reason |
|---|---|---|---|---|---|---|
| intent-01 | PASS | fulfil | 5 | 4 | 7016 |  |
| intent-03 | PASS | absent | 2 | 3 | 3156 |  |
| intent-07 | PASS | fulfil | 3 | 4 | 4625 |  |
| intent-08 | PASS | fulfil | 3 | 3 | 3516 |  |
| intent-09 | PASS | fulfil | 1 | 2 | 4266 |  |
| intent-15 | PASS | absent | 2 | 3 | 3438 |  |
| intent-17 | NOT_RUN | absent | 0 | 0 | 0 | NOT_RUN: the run-level request budget would be exceeded by this turn |
