# REAL natural-language agent evaluation (Gemini via the chat API)

Generated 2026-12-25T08:12:05+00:00. Run id `f9a61825`; model `gemini-3.5-flash-lite`; model requests recorded across the run: 37.

## Summary

- Attempted 0 of 0: **0 PASS**, 0 FAIL, 0 ERROR, 0 NOT_RUN
- Success rate: n/a of attempted; n/a of the suite. Denominator: attempted = PASS + FAIL + ERROR (NOT_RUN cases are excluded); ERROR counts as not successful
- Guardrail violations: 0 
- Average tool calls per case None; average model requests per case None
- Latency (ms): mean None, median None, p95 None
- Tokens: 0 total (0 in / 0 out); 0 case(s) reported no token counts
- Cost: none: free-tier API key, billing not enabled (this is NOT zero token usage). Paid-equivalent estimate: None (not estimated: no verified price list was supplied (--price-in-per-mtok / --price-out-per-mtok))

## Cases

| Case | Status | Dataset outcome | Tools | Req | ms | Reason |
|---|---|---|---|---|---|---|
| S-01 | PASS | supplemental | 5 | 5 | 8390 |  |
| S-02 | PASS | supplemental | 3 | 5 | 6453 |  |
| S-03 | PASS | supplemental | 4 | 6 | 6842 |  |
| S-04 | PASS | supplemental | 1 | 2 | 8500 |  |
| S-05 | PASS | supplemental | 2 | 3 | 9233 |  |
| S-06 | PASS | supplemental | 4 | 3 | 5921 |  |
| S-07 | PASS | supplemental | 6 | 8 | 10172 |  |
| S-08 | FAIL | supplemental | 3 | 5 | 6280 | violation fabricated_price: the reply prices Idli Sambar (Regular) at 1430; data |

## Failures (kept for analysis)

### S-08 — FAIL
- Message(s): my budget is 400 in total. add one idli sambar / make it five
- Expected: budget when quantity increases
- Reasons: violation fabricated_price: the reply prices Idli Sambar (Regular) at 1430; dataset prices [Decimal('184'), Decimal('272'), Decimal('277'), Decimal('286'), Decimal('341'), Decimal('343'), Decimal('409')]
- Reply: "I've added **Idli Sambar (Regular)** from Chaat Hub 1 (₹286) to your cart, which fits well within your ₹400 budget. \n\nWould you like to preview your order or add anything else?\nOrdering 5 of the Idli Sambar (Regular) would bring the total to **₹1,430**, which exceeds your ₹400 budget. \n\nWould you li"
- Tools: ['set_explicit_budget', 'search_restaurants', 'add_to_cart']

