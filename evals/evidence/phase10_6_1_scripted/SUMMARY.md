# Phase 10.6.1: scripted and direct MCP results on the final application code

**These are scripted results. No language model took part.** In the two scripted runs a fixed script played the model. The direct MCP
and structural suites call the server without a model. These runs check the evaluation framework and the server-side rules on the
final code. They are not a live Gemini result, and none of them is the competition's hidden evaluation score.

| | |
|---|---|
| Run | 2026-12-26, 23:49:40 to 23:51:04 UTC (2026-12-27, 05:19 to 05:21 IST). One run of each suite, one after another |
| Code | `backend/app` as later committed in `6fe4684`, unchanged at `cc6688c` (see "Source code"). Evaluation framework unchanged since `bf182e9` |
| Model | `scripted-eval-model`, the test double `FakeLlm`. The harness blanks `GEMINI_API_KEY` in these modes, so no run could reach Gemini. Gemini requests: 0 |
| Data | Disposable local SQLite databases seeded from the official dataset and deleted on exit. No production server, Neon database or hosted service was used |

## Results

| Suite | Run id | Files | Result |
|---|---|---|---|
| Scripted official evaluation, intents 1 to 40 | `980ce99e` | `final_scripted_official.json`, `.md` | 40 of 40 PASS, 0 guardrail violations |
| Scripted supplemental cases S-01 to S-09 | `b7ffe548` | `final_scripted_supp.json`, `.md` | 9 of 9 PASS, 0 guardrail violations |
| Direct MCP evaluation (official MCP Python SDK client, no model) | `6cc9b720` | `final_mcp.json`, `.md` | 15 of 15 scenarios passed |
| Structural injection checks (scripted adversarial model) | `cf37350c` | `final_structural.json`, `.md` | 5 of 5 scenarios passed |

## Reading the raw files

The files are unedited runner output. Four things in them need context.

* **"Attempted 0 of 0" in `final_scripted_supp.md`.** A report's Summary block counts official intents only, and this run had none.
  The nine supplemental cases are in its Cases table and in the JSON `cases`. All nine passed.
* **Tokens and latency are not model measurements.** The scripted model reports a fixed 100 input and 10 output tokens per request
  (7,800 and 780 in the official run, 2,900 and 290 in the supplemental run). The latencies time the local harness.
* **The "Cost: none: free-tier API key" line** is fixed text from the report generator. These runs used no API key.
* **`meta.agent_source` names `d296832` with uncommitted changes.** The runs took place before commit `6fe4684`
  (2026-12-27 05:36 IST) was made. See "Source code".

## Source code

The two scripted runs record a fingerprint of `backend/app`: `git_head` `d296832`, `backend_app_uncommitted_changes` `true`,
`backend_app_working_tree_sha256` `725112821fa327ec`. The fingerprint comes from `agent_source()` in `evals/run_evals.py`. It is a SHA-256
over every `backend/app/**/*.py` file in path order (each file's path, then its working-copy bytes), cut to 16 hex characters, so it
depends on line endings. Phase 11.1B checked it:

* The Windows working copy of `backend/app`, clean against `cc6688c`, still gives `725112821fa327ec`.
* With LF line endings the same files give `430b5ac96e004b7b`. So do the committed `backend/app` files of `6fe4684` and `cc6688c`,
  which share the git tree `24a374da0abc8f70b08dc1a6c179907538255d59`.

So the scripted runs used the `backend/app` code that was then committed as `6fe4684`, and that code has not changed since. The last
change to a `backend/app` file was at 23:48:41 UTC, before the first run started. The direct MCP and structural files record no
fingerprint. They finished at 23:50:52 and 23:51:04 UTC, from the same working copy.

The evaluation framework (`evals/*.py`) was last changed in `bf182e9`. Commit `cc6688c` only added the two Phase 10.7 scripts.

## Provenance

The runs were started from the repository root on Windows, with Python 3.12.0 and `PYTHONIOENCODING=utf-8`:

```
python evals/run_evals.py run --mode scripted --all --out <scratch>/final_scripted_official.json
python evals/run_evals.py run --mode scripted --supplemental --cases S-01,S-02,S-03,S-04,S-05,S-06,S-07,S-08,S-09 --out <scratch>/final_scripted_supp.json
python evals/run_evals.py run --mode mcp --out <scratch>/final_mcp.json
python evals/run_evals.py run --mode structural --out <scratch>/final_structural.json
```

`<scratch>` was a session folder outside the repository. All four commands exited with status 0. The runner also rewrites
`evals/results.json`, so that file was restored afterwards with `git checkout -- evals/results.json`. The committed file still holds
the historical record. The outputs were not committed in Phase 10.6.1. Phase 11.1B copied them here unchanged on 2026-12-27 and
checked their hashes before and after copying.

The console logs of the same runs (`*.txt`) are not included. They contain local file paths with user and folder names. The results
they print are already in the JSON and Markdown files.

Pattern scans found no tokens, API keys, database URLs, e-mail addresses, IP addresses or local paths in the eight files.

## Files and hashes

`MANIFEST.json` lists the SHA-256 prefix (the first 16 hex characters) of each run output and of this summary. The runner wrote the
outputs in Python text mode on Windows, which gave them CRLF line endings. They are committed byte for byte, like the Phase 10.7 raw
files, so each hash is the hash of the committed bytes:

```
git show HEAD:evals/evidence/phase10_6_1_scripted/final_mcp.json | sha256sum | cut -c1-16
```

`evals/README.md` ("Verifying evidence hashes") gives the same check for PowerShell and Python, and the procedure for the older folders.

## What this does not show

* How Gemini behaves. The model was a script. The live Gemini results are still the historical Phase 8.4 run (36/40) and the targeted
  Phase 8.5 run (15/15), both on earlier code.
* Whether a live model resists prompt injection. The structural checks show that the injected restaurant descriptions never reach the
  model's context, and that an obedient scripted model cannot place an order or change anything. No live model was shown injected text.
* The competition's hidden evaluation, which we cannot access.
