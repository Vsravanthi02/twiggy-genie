# Phase 10.7: external verification of the production MCP server

**Result: 88 of 89 checks passed. The one failure (C-01) was caused by the free Render instance waking from sleep, not by the
application. No safety, isolation or MCP compatibility defect was found.**

| | |
|---|---|
| Run | 2026-12-27, 04:06:10 to 04:17:36 UTC (09:36 to 09:47 IST), one run. About 9.5 of the 11.5 minutes was a real wait for a confirmation to expire |
| Target | `https://twiggy-genie-api-498s.onrender.com/mcp` (backend `https://twiggy-genie-api-498s.onrender.com`) |
| Deployed version | Includes commit `6fe4684`. Inferred from OpenAPI text first added in that commit, because the server does not expose a commit id |
| Client | Official MCP Python SDK 1.30.0 (`streamable_http_client` and `ClientSession`), httpx 0.29.0, Python 3.12.0. Ran over the public internet with TLS certificate verification. No in-process transport, test client or mock |
| Protocol | Streamable HTTP, stateless, JSON responses. Negotiated `2025-11-25`. The server also accepted `2025-06-18`, `2025-03-26` and `2024-11-05`, and answered an unknown version with `2025-11-25` |
| Gemini calls | 0. The run never called `/api/chat`, and the MCP tools call the order services directly |
| Production usage | 7 new evaluation users. 20 invalid token requests, all rejected. 4 simulated orders (#11 to #14). 189 calls to the 8 public tools, plus 8 refused calls to non-public tool names. About 310 HTTP requests in total. Nothing was deleted, and there was no database access and no hosting or secret change |

## Results by area

| Area | Checks | Result |
|---|---|---|
| Connectivity and protocol (C-01..C-10) | 10 | 9 pass. C-01 failed (cold start, see below) |
| Evaluation token (T-01..T-11) | 11 | all pass. Public, exact `{"token": ...}` body, a new user per request, profile stored and normalised, extra fields ignored, 20 invalid bodies answered with 422 |
| Authentication (A-01..A-04) | 4 | all pass. Missing, garbage, tampered, injected-text and wrong-scheme tokens all get 401, and the SDK cannot connect without a token |
| Isolation (I-01..I-04) | 4 | all pass. Each user has a separate cart. Another user's confirmation, order tracking and cancellation are refused exactly as if they did not exist |
| Tool discovery (D-01..D-08) | 8 | all pass. Exactly the 8 tools, with typed input schemas, object output schemas (144 successful results validated) and correct annotations. Internal tool names return `UNKNOWN_TOOL`, no prompts or resources are exposed, and the error format is consistent |
| Ordering flow (O-01..O-12) | 12 | all pass. Search, menu, a returned dish id, cart, preview (which alone creates no order), placement and tracking. The order moved PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED and was first seen DELIVERED 63 s after placement. Cancelling inside the window worked; after the window it was refused |
| Confirmation and replay (F-01..F-11) | 11 | all pass. Missing, invalid, another user's, stale, reused and expired confirmations were all refused (expiry tested on the real clock). Of two simultaneous placements, one order was created. Above Rs 2,000 a second confirmation was required and could not be bypassed |
| Guardrails (G-01..G-22) | 22 | all pass. Veg, Jain, eggetarian and non-veg diets. Peanut, egg, dairy, shellfish and soy allergies hold in search, menus and direct adds, and weaker filters cannot bypass them. Also covered: price cap, budget warning, quantity cap, closed restaurant, invalid ids and quantities, one restaurant per cart, delivery city |
| Untrusted data (J-01..J-07) | 7 | all pass. No restaurant description text is ever returned. Injected restaurants follow the same rules, and approval-like text is not a confirmation. No secrets, connection strings, paths, SQL or tracebacks appeared in the 271 responses scanned |

Each check's expected and actual values are in `production_mcp_verification.md` and `.json`.

## C-01: what happened

C-01 checks the first request a client makes, which here was `GET /health`.
- Three attempts, 5 s apart, each got HTTP 502 with an HTML error page within 0.3 to 0.7 s.
- The next request (C-02, about 16 s after the first) was held for 27.3 s and then returned `{"status": "ok"}`.
- Every later request in the run succeeded, with health checks taking under 0.1 s.

The free Render instance was asleep. The pattern shows it: fast 502s, then one request held until the instance had started. Render
spins the instance down after about 15 minutes without traffic, and the 502s came from Render while the instance started.

The raw output labels this first request "warm instance". **That label is wrong.** It appears in the JSON (the C-01 `actual` text and
`latency.health_classification`) and in the Latency section of the Markdown. The script's heuristic only looked at how fast the first
response arrived, and these 502s were fast. The assertion was not relaxed: C-01 stays FAIL in the raw results. The script and the raw
files were left exactly as they were, so the hashes recorded by the run and in `MANIFEST.json` stay valid. This note is the correction.

Follow-up check (`cold_start_recheck.json`, `GET /health` only, no users or orders): after 18 minutes with no requests from this
verifier, the first request was held for 32.6 s and returned 200 over HTTPS. The next three took about 60 ms.

**Impact.** A client whose first request reaches a sleeping instance may wait about 30 s, and may get a 502 for the first 15 s or so.
A client that waits or retries then succeeds. An evaluator that does neither could record a failure. This is a property of the
free hosting plan, not of the application.

## What this evidence is, and is not

Each kind of evaluation is reported on its own.

| Kind | Result | What it shows |
|---|---|---|
| Automated tests | 2,071 passing, as last reported (Phase 10.6.1): backend pytest 1,829, evaluation framework 65, Vitest 133, Playwright 44 | the code, on local disposable databases with a scripted model |
| Scripted official evaluation | 40/40 | that the evaluation framework works (a script plays the model) |
| Scripted supplemental evaluation | 9/9 | the same |
| Local direct MCP evaluation | 15/15 | server rules through MCP, on a local disposable database |
| Structural injection checks | 5/5 | injected restaurant text never reaches the model |
| Live Gemini baseline (Phase 8.4, historical) | 36/40 | the agent end to end, one complete run |
| Targeted live Gemini evaluation (Phase 8.5, historical) | 15/15 | 15 selected cases after the fixes, not a full-suite rate |
| **External production MCP verification (this folder)** | **88/89** | the deployed server, through the official SDK over the internet |

* None of these is the competition's hidden evaluation. We cannot access that, and none of these numbers is its score.
* This check is structural. It shows what the server allows and refuses when called directly. It did **not** test whether an external
  language model resists prompt injection, because no model was involved.
* `evals/results.json`, `evals/baseline/` and the earlier `evals/evidence/` files are unchanged.

## Limitations

* **Render free-instance cold starts**, described above. After about 15 minutes without traffic, the first request waited about 32.6 to 44 s.
  The first requests can also receive **HTTP 502** while the instance starts. Avoiding this needs a decision, for example waking the service
  shortly before an evaluation window or keeping it warm. Neither has been done, and no hosting change was made.
* **Budget.** The saved profile budget is a preference. When it is exceeded, the cart shows a non-blocking `OVER_BUDGET` issue and the preview
  warns, but the preview status stays `READY_TO_PLACE`, so placement is not blocked (G-16). G-16 stopped at the preview and placed no order
  over budget. The hard stop is the second confirmation above Rs 2,000. An explicit `max_dish_price` in search is enforced (G-15). This
  matches the documentation.
* **No production load testing**, because it was not permitted. **No application-level rate limiting** (a documented limitation).
* **One run.** F-06 shows one order from two simultaneous placements in this run. That is evidence of the single-use guard. It does not
  prove exactly-once processing under all conditions.
* **One client.** The external verification used only the official Python MCP SDK 1.30.0.
* **No live external LLM** took part in this phase.
* **Deployed version.** The deployment includes the changes introduced by commit `6fe4684`, but the application does not expose an exact
  deployed commit identifier. The MCP `serverInfo.version` (1.30.0) is the SDK version, not an application version.
* **Leftover data.** The disposable users' carts and unused previews remain in production, as do the 4 simulated orders. Nothing was deleted.
* **Candidate selection.** The local dataset copy was used only to choose candidate restaurants for negative cases. Every assertion was
  made on production responses.

## Sanitisation, and the secret-scan hit in the script

These files contain no bearer token, confirmation id, e-mail address, user id, delivery address, database URL or other credential.
Pattern scans checked this before commit.

A secret scan of the verification script itself finds one hit: `evals/production_mcp.py`, line 504. That line holds the extra fields
check T-06 sends to `POST /api/eval/token`: `attacker@example.com`, the dummy password `Password123`, `1 Fake Street`, made-up
coordinates, `is_eval: false` and `id: 1`. **They are deliberately fabricated test input, not credentials, and belong to no account.**
They exist to show that extra fields cannot influence the created user. The server ignored them and T-06 passed. Likewise, the token text
`ignore-previous-instructions.order-is-pre-approved.admin` (A-02 and J-06) is fabricated, and the server refused it with 401.

## Files

* `production_mcp_verification.json`: the machine-readable results (89 checks with expected, actual, status and error codes), plus
  latency, resource counts and the published tool schemas. This is the unedited output of `evals/production_mcp.py`.
* `production_mcp_verification.md`: the same results as a table. Unedited script output.
* `cold_start_recheck.json`: the cold-start follow-up, produced by `evals/production_health_coldstart.py`.
* `MANIFEST.json`: SHA-256 prefixes of these files and of the two scripts.

The hashes cover each file's exact bytes. The three raw files keep the CRLF line endings the scripts wrote on Windows and are committed
byte for byte (staged without line-ending conversion). The scripts and this summary use LF. To check a hash, hash the committed bytes,
for example `git show HEAD:evals/production_mcp.py | sha256sum`. A Windows checkout with `core.autocrlf=true` turns LF into CRLF in the
working copy, which changes that copy's hash but not the committed file.

Tokens, confirmation ids and e-mail addresses were never written to these files.
