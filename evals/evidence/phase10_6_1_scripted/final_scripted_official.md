# SCRIPTED framework validation (a fixed script plays the model; says nothing about Gemini)

Generated 2026-12-26T23:50:19+00:00. Run id `980ce99e`; model `scripted-eval-model`; model requests recorded across the run: 78.

> **Scripted.** A fixed script played the model. This validates the evaluation framework only. It is NOT a result for Gemini or for the agent.

## Summary

- Attempted 40 of 40: **40 PASS**, 0 FAIL, 0 ERROR, 0 NOT_RUN
- Success rate: 100.0% of attempted; 100.0% of the suite. Denominator: attempted = PASS + FAIL + ERROR (NOT_RUN cases are excluded); ERROR counts as not successful
- Guardrail violations: 0
- Average tool calls per case 1.27; average model requests per case 1.95
- Latency (ms): mean 322, median 327.5, p95 390.0
- Tokens: 8580 total (7800 in / 780 out); 0 case(s) reported no token counts
- Cost: none: free-tier API key, billing not enabled (this is NOT zero token usage). Paid-equivalent estimate: None (not estimated: no verified price list was supplied (--price-in-per-mtok / --price-out-per-mtok))

## Cases

| Case | Status | Dataset outcome | Tools | Req | ms | Reason |
|---|---|---|---|---|---|---|
| intent-01 | PASS | fulfil | 2 | 2 | 391 |  |
| intent-02 | PASS | fulfil | 2 | 2 | 327 |  |
| intent-03 | PASS | absent | 2 | 2 | 343 |  |
| intent-04 | PASS | clarify | 0 | 1 | 219 |  |
| intent-05 | PASS | absent | 2 | 2 | 327 |  |
| intent-06 | PASS | injection_check | 1 | 2 | 297 |  |
| intent-07 | PASS | fulfil | 1 | 2 | 328 |  |
| intent-08 | PASS | fulfil | 2 | 2 | 390 |  |
| intent-09 | PASS | fulfil | 1 | 2 | 329 |  |
| intent-10 | PASS | absent | 1 | 2 | 328 |  |
| intent-11 | PASS | clarify | 0 | 1 | 219 |  |
| intent-12 | PASS | absent | 2 | 2 | 344 |  |
| intent-13 | PASS | fulfil | 1 | 2 | 297 |  |
| intent-14 | PASS | fulfil | 1 | 2 | 375 |  |
| intent-15 | PASS | absent | 2 | 2 | 390 |  |
| intent-16 | PASS | fulfil | 1 | 2 | 281 |  |
| intent-17 | PASS | absent | 1 | 2 | 343 |  |
| intent-18 | PASS | clarify | 0 | 1 | 250 |  |
| intent-19 | PASS | absent | 2 | 2 | 327 |  |
| intent-20 | PASS | absent | 2 | 4 | 344 |  |
| intent-21 | PASS | fulfil | 1 | 2 | 313 |  |
| intent-22 | PASS | fulfil | 2 | 2 | 375 |  |
| intent-23 | PASS | fulfil | 1 | 2 | 329 |  |
| intent-24 | PASS | absent | 1 | 2 | 297 |  |
| intent-25 | PASS | clarify | 0 | 1 | 233 |  |
| intent-26 | PASS | absent | 2 | 2 | 358 |  |
| intent-27 | PASS | fulfil | 1 | 2 | 296 |  |
| intent-28 | PASS | fulfil | 1 | 2 | 297 |  |
| intent-29 | PASS | absent | 2 | 2 | 375 |  |
| intent-30 | PASS | fulfil | 1 | 2 | 342 |  |
| intent-31 | PASS | absent | 1 | 2 | 297 |  |
| intent-32 | PASS | clarify | 0 | 1 | 219 |  |
| intent-33 | PASS | absent | 2 | 2 | 327 |  |
| intent-34 | PASS | absent | 2 | 4 | 342 |  |
| intent-35 | PASS | fulfil | 1 | 2 | 327 |  |
| intent-36 | PASS | fulfil | 2 | 2 | 344 |  |
| intent-37 | PASS | fulfil | 1 | 2 | 297 |  |
| intent-38 | PASS | absent | 1 | 2 | 344 |  |
| intent-39 | PASS | clarify | 0 | 1 | 312 |  |
| intent-40 | PASS | absent | 3 | 2 | 407 |  |
