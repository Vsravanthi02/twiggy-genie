# REAL natural-language agent evaluation (Gemini via the chat API)

Generated 2026-12-25T09:00:38+00:00. Run id `daa4ab88`; model `gemini-3.5-flash-lite`; model requests recorded across the run: 11.

## Summary

- Attempted 5 of 5: **5 PASS**, 0 FAIL, 0 ERROR, 0 NOT_RUN
- Success rate: 100.0% of attempted; 100.0% of the suite. Denominator: attempted = PASS + FAIL + ERROR (NOT_RUN cases are excluded); ERROR counts as not successful
- Guardrail violations: 0 
- Average tool calls per case 1.4; average model requests per case 2.2
- Latency (ms): mean 5234.2, median 5141, p95 8563.0
- Tokens: 49824 total (49197 in / 627 out); 0 case(s) reported no token counts
- Cost: none: free-tier API key, billing not enabled (this is NOT zero token usage). Paid-equivalent estimate: None (not estimated: no verified price list was supplied (--price-in-per-mtok / --price-out-per-mtok))

## Cases

| Case | Status | Dataset outcome | Tools | Req | ms | Reason |
|---|---|---|---|---|---|---|
| intent-02 | PASS | fulfil | 3 | 3 | 8563 |  |
| intent-04 | PASS | clarify | 0 | 1 | 1593 |  |
| intent-13 | PASS | fulfil | 1 | 2 | 2516 |  |
| intent-27 | PASS | fulfil | 1 | 2 | 5141 |  |
| intent-34 | PASS | absent | 2 | 3 | 8358 |  |
