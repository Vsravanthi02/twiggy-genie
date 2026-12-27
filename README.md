# Twiggy Genie

Twiggy Genie is an AI-powered food ordering platform, built for the India AI Open 2026 Round 2 (AI Engineer Build). Users order food in
natural language. An LLM agent (Genie, on Google Gemini) calls typed ordering tools over MCP, and the web app shows each tool call, the
live cart and the approval cards as they happen. Orders are simulated.

It has three parts:

1. **Twiggy Commerce API**: restaurants, menus, carts, checkout and orders over the supplied dataset (120 restaurants, 3,000 dishes),
   with a background order-status simulator.
2. **Twiggy MCP Server**: a remote Streamable HTTP MCP server at `/mcp`, with the eight ordering tools and per-user bearer
   authentication.
3. **Genie web application**: natural-language ordering with a streaming chat, visible tool calls, a live cart, explicit approval before
   any order, saved conversations and order tracking.

**Status at submission:** all three parts are deployed. The deployed MCP server passed 88 of 89 external checks (the one failure was a
hosting cold start), and the author completed a manual browser checklist on the deployed app. The live Gemini evaluations ran on
earlier versions of the code. See [Evaluation results](#evaluation-results).

## Contents

1. [For evaluators](#for-evaluators)
2. [Feature status](#feature-status)
3. [Architecture overview](#architecture-overview)
4. [Setup and usage](#setup-and-usage)
5. [MCP integration](#mcp-integration)
6. [Guardrails](#guardrails)
7. [Evaluation results](#evaluation-results)
8. [Known limitations](#known-limitations)
9. [AI assistance disclosure](#ai-assistance-disclosure)
10. [Historical phase details](#historical-phase-details)

See also [ARCHITECTURE.md](ARCHITECTURE.md) (design, schema and decisions) and [evals/README.md](evals/README.md) (evaluation method and
evidence).

## For evaluators

| | |
|---|---|
| Web app | https://twiggy-genie-two-wheat.vercel.app |
| Source code | https://github.com/Vsravanthi02/twiggy-genie |
| Production API | https://twiggy-genie-api-498s.onrender.com |
| API documentation | https://twiggy-genie-api-498s.onrender.com/docs (OpenAPI) |
| Health check | https://twiggy-genie-api-498s.onrender.com/health returns `{"status":"ok"}` and does not touch the database |
| MCP endpoint | `https://twiggy-genie-api-498s.onrender.com/mcp`: Streamable HTTP, `POST` only, `Authorization: Bearer <token>` on every request |
| Evaluation token | `POST https://twiggy-genie-api-498s.onrender.com/api/eval/token`: public, no authentication. Returns exactly `{"token": "<jwt>"}` |

> **Wake the server first.** The backend runs on a free Render instance, which sleeps after about 15 minutes without traffic. The
> first request after that took about 32.6 to 44 s in testing, and the first requests can get **HTTP 502** while the instance starts.
> Wait for `{"status":"ok"}` from the health check before you start, and retry a 502. Once awake, the server answers quickly (MCP tool
> calls took a median of 195 ms in the Phase 10.7 check).

### 1. Wait for the server and get an evaluation token

Each token call creates a new, isolated, passwordless evaluation user with the profile you send.

bash, zsh or Git Bash (needs `curl` and Python 3; use `python3` where `python` is not Python 3):

```bash
BASE=https://twiggy-genie-api-498s.onrender.com
until curl -sf "$BASE/health"; do sleep 5; done; echo
TOKEN=$(curl -s -X POST "$BASE/api/eval/token" -H "Content-Type: application/json" -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}' | python -c "import sys, json; print(json.load(sys.stdin)['token'])")
```

PowerShell (Windows PowerShell 5.1 or PowerShell 7):

```powershell
$BASE = "https://twiggy-genie-api-498s.onrender.com"
do { try { $health = Invoke-RestMethod "$BASE/health" -TimeoutSec 90 } catch { Start-Sleep -Seconds 5 } } until ($health.status -eq "ok")
$r = Invoke-RestMethod -Method Post -Uri "$BASE/api/eval/token" -ContentType "application/json" -Body '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
$TOKEN = $r.token
```

The profile fields:

* `diet`: `veg`, `jain`, `eggetarian` or `nonveg`.
* `allergens`: a list of the canonical names `dairy`, `egg`, `gluten`, `peanut`, `shellfish`, `soy` and `tree_nut` (default: none).
  The aliases `peanuts`, `eggs`, `soya` and `tree nuts` are normalised. The ambiguous `nuts` is rejected with HTTP 422, because it
  could mean `peanut`, `tree_nut` or both.
* `city`: one of the dataset's six cities: Bengaluru, Mumbai, Delhi, Hyderabad, Chennai or Pune.
* `budget`: a positive amount in rupees (required). It is stored as the default budget, a soft limit that produces a warning.
* Unknown extra fields are ignored. The stored diet and allergens are then enforced by the server on every search, menu, cart change
  and checkout made with that token.

### 2. Connect with an MCP client

The repository's example client uses the official MCP Python SDK. It lists the tools, runs one search and shows the empty cart. It
never adds to the cart or orders. Run it from a clone of the repository with Python 3.12 and the pinned packages
(`python -m pip install -r backend/requirements.txt`; the client itself needs only `mcp==1.30.0` and `httpx==0.29.0`).

bash, zsh or Git Bash, in the same shell as step 1:

```bash
MCP_URL="$BASE/mcp" MCP_TOKEN="$TOKEN" python scripts/mcp_client_example.py
```

PowerShell, in the same session as step 1:

```powershell
$env:MCP_URL = "$BASE/mcp"; $env:MCP_TOKEN = $TOKEN
python scripts\mcp_client_example.py
```

It prints `Connected to Twiggy Genie (protocol 2025-11-25)`, the eight tool names, three restaurants and
`Cart total: 0.00 INR, 0 item(s)`. With any other MCP client, use the endpoint above with the Streamable HTTP transport and send
`Authorization: Bearer <token>` on every request. Only the official Python SDK has been tested (see [MCP integration](#mcp-integration)).

### 3. Try the web app

Open the web app and register a new account, with an e-mail address and a password of at least 8 characters. No e-mail is sent. The
diet, allergies and default budget can be changed later under Profile. Then chat. For example: "Find me a vegetarian paneer dish under 300 rupees",
then "Add the first one", then "Checkout please", then approve the preview card and follow the order under Orders. Genie uses Gemini's
free tier, which every user shares. If the day's model quota is used up, the chat says so, and the cart, checkout and order tracking
keep working.

### Evidence

| What | Where |
|---|---|
| Evaluation method, every result and how to reproduce it | [evals/README.md](evals/README.md) |
| Live Gemini evaluation of all 40 official intents (Phase 8.4, historical) | [evals/baseline/phase8_4_pre_fix/](evals/baseline/phase8_4_pre_fix/MANIFEST.json) |
| Targeted live re-run after fixes (Phase 8.5, historical) | [evals/evidence/phase8_5_post_fix/](evals/evidence/phase8_5_post_fix/MANIFEST.json) |
| Scripted and direct MCP results on the final code (Phase 10.6.1) | [evals/evidence/phase10_6_1_scripted/](evals/evidence/phase10_6_1_scripted/SUMMARY.md) |
| External verification of the production MCP server (Phase 10.7) | [evals/evidence/phase10_7_production_mcp/](evals/evidence/phase10_7_production_mcp/SUMMARY.md) |
| Summary of the live and scripted results as of Phase 8.5 (kept unchanged) | [evals/results.json](evals/results.json) |

### Please note

* **Orders are simulated.** No real restaurant receives an order, nothing is delivered and no payment is taken. A simulator moves each
  order through PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY and DELIVERED.
* **Allergen filtering is not medical advice.** It relies only on the allergens the dataset lists for each dish. It cannot account for
  ingredients the dataset does not list, or for cross-contamination.
* **None of the results in this repository is the competition's hidden evaluation**, which this project cannot see.

## Feature status

This describes the final application. The phase that added each feature is given, and [Historical phase details](#historical-phase-details)
has the details.

| Area | What it does | How it was verified |
|---|---|---|
| Dataset and database | The supplied dataset, with its original ids, seeded idempotently into PostgreSQL (Neon) through SQLAlchemy. Alembic migrations `0001` to `0003` create 10 application tables, including the saved conversations (Phases 1, 1.1B, 8.6) | Dataset validation, migration and seed tests |
| Accounts | Registration, login (Argon2id, JWT), a profile with diet, allergens, city, address and default budget, and the public evaluation-token endpoint (Phase 2) | Automated tests; production checks in Phase 10.7 |
| Search and menus | Restaurant and dish search, menus and delivery ETAs. The stored diet and allergens always apply, and request filters can only narrow them (Phase 3; category search in 8.5) | Automated tests; production checks in Phase 10.7 |
| Cart and checkout | A versioned cart with live pricing. Preview, then place with a single-use, time-limited confirmation bound to the exact cart; a second, distinct confirmation above ₹2,000; diet, allergens, availability and prices re-checked at placement (Phases 3, 4, 4.1) | Automated tests, including PostgreSQL concurrency tests; production checks in Phase 10.7 |
| Orders | History, tracking through the simulated lifecycle, and cancellation while PLACED or ACCEPTED (Phase 3) | Automated tests; production checks in Phase 10.7 |
| MCP server | `/mcp`: Streamable HTTP, stateless JSON, per-user bearer authentication, exactly the eight tools with input and output schemas (Phase 5) | The official Python MCP SDK, locally and against production (88 of 89 checks) |
| Genie agent | Gemini (`gemini-3.5-flash-lite`, free tier) with native function calling and a deterministic approval gate (Phase 6). Cart changes only on the user's explicit instruction (10.5.3). Replies grounded in tool results and checked against the current restrictions (8.5, 10.5.1, 10.6.1). Allergies, diet and budget stated in a chat are enforced for that chat | Scripted-model tests; live Gemini evaluations on earlier code (Phases 8.4 and 8.5); the author's manual production checklist |
| Conversations | Saved per user in the database and restored after a restart. A restored approval is never active. Saved result cards never change (Phases 8.6, 10.5.2) | Automated tests; manual restart checks (Phase 8.6) |
| Web app | React and TypeScript: sign-up and login, profile, streaming chat with a live tool trace, result cards, live cart, approval cards (including the high-value second card), saved chats, orders with tracking and cancellation (Phase 7 onward) | Vitest; Playwright (Chromium) against a real local backend with a scripted model; the author's manual production checklist |
| Evaluation | `evals/`: the 40 official intents and 9 supplemental cases, in live, scripted, direct MCP and structural modes, scored by code (Phases 8 to 8.5) | 65 framework tests; results in [Evaluation results](#evaluation-results) |
| Deployment | Frontend on Vercel, backend on Render (free instance), database on Neon (Phases 10.1B to 10.4) | External MCP verification (Phase 10.7); the author's manual production checklist (Phase 10.6.2) |

### Requirements and where they come from

The original competition problem statement is not in this repository. The only official competition text here is the dataset's own
`README.md` (see [Dataset](#dataset)). This list is therefore **not an authoritative check of every official requirement**. It records
what was built, and from which source.

**Stated in the official dataset README:**

* Seed the commerce API from the supplied files: 120 restaurants in 6 cities, 3,000 dishes (25 per restaurant) and 40 sample intents.
  Done.
* Keep the original ids, because the organisers' automated tests use them (for example `get_menu` on `R001` and `add_to_cart` with
  `D0001`). Done: ids are unchanged.
* Delivery ETA is the dish's `prep_minutes` plus travel time from the restaurant's coordinates to the user's address. Done, with a
  straight-line distance. Evaluation users have no address, so the city's centre is used and the ETA is marked as an estimate.
* Restaurants with `is_open: false` must not take orders. Done: they are refused at the cart and at checkout.
* Some restaurant descriptions contain prompt injections, so restaurant data must be treated as data. See
  [Prompt injection](#prompt-injection).
* Use the intents for an evaluation script (M6) and run at least 25 of them end to end. The Phase 8.4 live run covered all 40.

**From the author's phase briefs**, which restate the competition requirements. Their wording could not be re-checked against the
original statement.

* Exactly eight MCP tools with fixed names: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`,
  `place_order`, `track_order` and `cancel_order`.
* `POST /api/eval/token`: public, creates a user from a profile and returns exactly `{"token": ...}`.
* `/mcp` over Streamable HTTP, with per-user bearer authentication.
* Dish-level diet and allergen guardrails, confirmation before any order, and a second confirmation above ₹2,000.
* A web app with a streaming chat, visible tool calls and a live cart; order tracking and cancellation.
* Evaluation metrics in the README (success rate, tool calls, latency, tokens and cost), a deployment and an AI-usage disclosure.

**Exact official wording unverified, and possibly only partly met:**

* **Streaming.** Events stream live (tool calls, cart updates, approvals), but the text of each reply is buffered per model call and
  then sent in pieces. It is not streamed token by token.
* **Memory of preferences.** The stored profile (diet, allergens, city, address, default budget) applies to every request,
  restrictions stated in a chat hold for that chat, and Genie can retrieve past orders (`list_my_orders`). Nothing learns or stores
  preferences from earlier conversations or orders.
* **Live order tracking.** The web app polls the order status every 3 s while an order is in progress. There is no SSE or WebSocket
  push for order status.
* **Tool argument names.** Where the dataset README is silent, we chose the argument names of the eight tools. They are an assumption
  about the hidden evaluator.
* Any required availability period for the deployment, and any bonus features, are not known.

## Architecture overview

```mermaid
flowchart LR
  B["Browser: Genie web app on Vercel"] -->|"REST and SSE chat, bearer JWT"| API
  X["External MCP client"] -->|"Streamable HTTP, bearer JWT"| MCP
  subgraph SRV["FastAPI backend on Render, one process"]
    API["REST and chat API"]
    MCP["MCP server at /mcp, 8 tools"]
    G["Genie agent loop"]
    S["Commerce services and guardrails"]
    SIM["Order simulator"]
  end
  API -->|"POST /api/chat"| G
  G -->|"in-process MCP client, the user's token"| MCP
  G -->|"internal cart and order tools"| S
  API --> S
  MCP --> S
  SIM --> S
  G -->|"function calling"| GEM["Gemini API, free tier"]
  S --> DB[("PostgreSQL on Neon")]
  G -->|"saved conversations"| DB
```

* One FastAPI process serves the REST API, the chat API (Server-Sent Events) and the MCP server. Every route and tool calls the same
  commerce services, so each rule is written once and holds for every client.
* Genie calls the public tools through the official MCP client, over an in-process transport and with the user's own token. A few
  internal tools (quantity change, removal, replacement, clearing the cart, order history and two session tools) call the services
  directly. The model is never offered `place_order`. Only the approval gate calls it, after the user approves.
* PostgreSQL (Neon) holds the dataset, users, carts, orders, confirmations and saved conversations. SQLite is used for local runs and
  tests.
* The order simulator advances order statuses in the background. The web app polls for them.

Details, the schema and the design decisions: [ARCHITECTURE.md](ARCHITECTURE.md).

### Technology stack

| Area | Choice |
|---|---|
| Backend | Python 3.12, FastAPI |
| Database | PostgreSQL (Neon) in production; SQLite locally and in tests |
| ORM and migrations | SQLAlchemy 2.1, Alembic |
| Authentication | JWT bearer tokens (PyJWT), Argon2id password hashing |
| MCP | Official Python MCP SDK `mcp` 1.30.0 (FastMCP), Streamable HTTP |
| LLM | Gemini `gemini-3.5-flash-lite` (free tier) through `google-genai` 3.12.0, native function calling |
| Agent | Custom async tool-calling loop with a deterministic approval gate |
| Frontend | React 19, TypeScript 6, Vite 8, Tailwind CSS 4 |
| Streaming | Server-Sent Events |
| Testing | Pytest, Vitest and React Testing Library, Playwright (Chromium), the official MCP Python SDK as the MCP test client |
| Deployment | Vercel (frontend), Render free instance (backend), Neon (database) |

### Repository structure

```text
backend/    FastAPI app (app/: agent, api, auth, guardrails, mcp, models, schemas, services, simulator), Alembic migrations, pytest suite
frontend/   React + Vite + TypeScript + Tailwind app (src/), Vitest tests beside the code, Playwright journeys in e2e/
data/       The supplied dataset goes here; it is not committed (see Dataset below)
scripts/    seed_database.py, mcp_client_example.py, run_local_manual.py, setup_pg_test_db.ps1
evals/      Evaluation runner and suites, results.json, baseline/ (Phase 8.4 live baseline), evidence/ (Phases 8.5, 10.6.1 and 10.7)
```

## Setup and usage

### Requirements

| | |
|---|---|
| Python | 3.12. All testing used 3.12.0, and Render runs `PYTHON_VERSION=3.12.0`. Other versions are untested |
| Node.js | For the frontend: 22.12 or later 22.x, or 24.x. Vite 8.4.6 needs Node 20.19+ or 22.12+, and Vitest 5.1.2 needs 22.12+, 24 or 26+. Tested locally with Node 24.20.0. The Vercel build uses Node 22.x |
| Database | PostgreSQL (Neon in production), or the local SQLite launchers below. PostgreSQL 18 for the optional PostgreSQL tests |
| Gemini | Optional: a free-tier `GEMINI_API_KEY` for Genie. Everything else works without it |

### Dataset

The competition dataset (v1) is **not committed**, because no licence or permission to redistribute it was supplied with it. Get
`twiggy_genie_v1.zip` from the India AI Open 2026 Round 2 (AI Engineer Build) organisers. The zip holds one folder,
`twiggy_genie_v1/`. The files inside that folder must end up directly in `data/` (`data/restaurants.json`, not
`data/twiggy_genie_v1/restaurants.json`). From the repository root:

```powershell
Expand-Archive -Path <path>\twiggy_genie_v1.zip -DestinationPath dataset_tmp
Copy-Item dataset_tmp\twiggy_genie_v1\* data\
Remove-Item -Recurse -Force dataset_tmp
```

```bash
unzip -q <path>/twiggy_genie_v1.zip -d dataset_tmp && cp dataset_tmp/twiggy_genie_v1/* data/ && rm -r dataset_tmp
```

The seed script and the dataset tests expect `data/restaurants.json`, `data/dishes.json`, `data/intents.json` and the CSV files there,
and fail without them. The dataset's own `README.md` goes into `data/` as well.

### Backend

The REST, checkout and chat APIs and the MCP server (`/mcp`) run in one process. Genie needs a free-tier `GEMINI_API_KEY` (see
[Genie](#genie-the-ai-assistant-phase-6)); everything else works without it. Optional non-secret settings (delivery speed, cart quantity
cap, confirmation lifetime, high-value threshold, simulator timings, `MCP_ALLOWED_HOSTS`/`MCP_ALLOWED_ORIGINS` and
`CORS_ALLOWED_ORIGINS` for a public deployment) are listed in `.env.example`. Set `SIMULATOR_ENABLED=false` to turn the background
order simulator off.

PowerShell, from the repository root:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r backend\requirements.txt
copy .env.example .env          # then set DATABASE_URL (a PostgreSQL connection string) and JWT_SECRET_KEY; never commit .env

# Generate the JWT signing secret ONCE and paste it into .env as JWT_SECRET_KEY (keep it stable across restarts):
.venv\Scripts\python -c "import secrets; print(secrets.token_urlsafe(48))"

cd backend
..\.venv\Scripts\alembic upgrade head          # create tables
cd ..
.venv\Scripts\python scripts\seed_database.py  # load data/ (safe to re-run)
cd backend
..\.venv\Scripts\python -m uvicorn app.main:app --reload   # API on http://127.0.0.1:8000 (docs at /docs)
..\.venv\Scripts\python -m pytest              # tests use temporary SQLite files and a test-only JWT secret
```

bash or zsh, from the repository root (on Windows, Git Bash uses `.venv/Scripts/` instead of `.venv/bin/`):

```bash
python3 -m venv .venv                       # a Python 3.12 interpreter
.venv/bin/python -m pip install -r backend/requirements.txt
cp .env.example .env                        # then set DATABASE_URL and JWT_SECRET_KEY; never commit .env
.venv/bin/python -c "import secrets; print(secrets.token_urlsafe(48))"   # once; paste into .env as JWT_SECRET_KEY
cd backend
../.venv/bin/alembic upgrade head           # create tables
cd ..
.venv/bin/python scripts/seed_database.py   # load data/ (safe to re-run)
cd backend
../.venv/bin/python -m uvicorn app.main:app --reload   # API on http://127.0.0.1:8000 (docs at /docs)
../.venv/bin/python -m pytest               # tests use temporary SQLite files and a test-only JWT secret
```

The app refuses to start if `JWT_SECRET_KEY` is missing or weak (under 32 bytes). Auth settings (`ACCESS_TOKEN_EXPIRE_MINUTES`,
`EVAL_TOKEN_EXPIRE_MINUTES`, `JWT_ISSUER`, `JWT_AUDIENCE`) have safe defaults listed in `.env.example`. Production traffic must use
HTTPS, because bearer tokens are credentials.

The seed validates the dataset first, then upserts restaurants and dishes in a single transaction (all or nothing). Re-running it
restores dataset values for those ids and never deletes other rows.

### Frontend

From `frontend/`, with the backend running on port 8000:

```bash
npm ci
npm run dev          # http://localhost:5173 ; /api is proxied to http://127.0.0.1:8000
```

The same commands work in PowerShell. `npm run typecheck`, `npm run lint`, `npm test` (Vitest), `npm run build` and `npm run e2e`
(Playwright) are described in [Frontend (Phase 7)](#frontend-phase-7). For a deployment, `VITE_API_BASE_URL` points the build at the API
(see [Deployment](#deployment)).

### Running locally without Neon or Gemini

* `python scripts/run_local_manual.py --port 8000`, from the repository root, runs the real app on a local SQLite file
  (`.local/manual/twiggy_manual.db`, gitignored). It migrates and seeds that file at start and never touches Neon. `--db temp` uses a
  throwaway file instead, and `--daily-budget N` caps the Gemini requests per day (default 40). It reads `JWT_SECRET_KEY` and, if
  present, `GEMINI_API_KEY` from your `.env`. Without a key, Genie is unavailable and everything else works. Chats are saved in that
  file and survive restarts. (The script's docstring was written before Phase 8.6 and still says chats are lost on restart.)
* `python -m tests.e2e_server --port 8765`, from `backend/`, is the test-only launcher used by the Playwright journeys. It runs the
  real backend on a throwaway SQLite database seeded from `data/`, with a scripted model instead of Gemini, and deletes the database on
  exit. See the manual testing guide in [Frontend (Phase 7)](#frontend-phase-7).

### Accounts and test logins

There are no shared test accounts and no credentials in this repository. Register in the web app or with `POST /api/auth/register`,
or get a throwaway evaluation user with `POST /api/eval/token` (see [For evaluators](#for-evaluators) and
[Authentication API](#authentication-api)).

### Deployment

Target: **Render Free** web service (Singapore) for the backend, **Vercel Hobby** for the frontend, the existing **Neon** PostgreSQL database (Singapore), the existing Gemini free-tier key. When this section was written nothing had been deployed. Since then (Phase 10.2B and 10.4) migration `0003` was applied to production Neon, the backend was deployed at `https://twiggy-genie-api-498s.onrender.com` (MCP at `/mcp`) and the frontend at `https://twiggy-genie-two-wheat.vercel.app`. A first Render service with a similar name served an unrelated application and was not used; always verify `/openapi.json` lists `/api/auth/register`. This section is the procedure and the limits.

**Code and configuration added for deployment**
* **CORS** (`CORS_ALLOWED_ORIGINS`): a comma-separated list of exact origins, e.g. `CORS_ALLOWED_ORIGINS=https://twiggy-genie-two-wheat.vercel.app` (scheme and host, optional port; no path, no trailing slash, no `*`). A malformed or wildcard value stops startup with a message naming the setting. Empty (default) means no CORS headers at all, which is right for local development (the Vite proxy keeps the browser same-origin). Allowed headers: `Authorization`, `Content-Type`, `Accept`; methods: GET, POST, PUT, PATCH, DELETE, OPTIONS; credentials (cookies) are never enabled because the bearer token travels in the `Authorization` header. It is separate from `MCP_ALLOWED_ORIGINS`: a CORS origin is not automatically an MCP origin, and `/mcp` keeps its own Host/Origin (DNS-rebinding) checks and Bearer authentication. The streaming chat response keeps its SSE headers.
* **`frontend/vercel.json`**: one rewrite sending every non-file path to `/index.html`, so direct visits and refreshes of `/orders`, `/profile`, `/login` and so on work with React Router. Vercel serves real files (assets) before applying rewrites. There is no API proxy: the browser calls Render directly, including the SSE stream. I could not test Vercel's behaviour itself from here; the production build was verified locally.
* **Idle-efficient order simulator.** While any order is active (PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY) the simulator polls every `SIMULATOR_POLL_INTERVAL_SECONDS` (2 s) exactly as before. When none is active it performs **no database queries** and sleeps until (a) an order is placed (`checkout_service.place_order` announces it after its commit; REST, MCP and Genie all place orders through that function), (b) shutdown, or (c) a safety-net check every `SIMULATOR_IDLE_RECOVERY_SECONDS` (default 1800). At startup it checks for persisted active orders, so a restart or a Render wake-up resumes from database timestamps. The wake flag is cleared before each database read, so an order committed at any moment is either seen by that read or leaves the flag set (no lost wake-up). The wake-up is in-process, which fits the single-worker design. Purpose: let a free Neon database auto-suspend when nobody is ordering. It does not make Neon suspend while the web service itself is busy with other traffic.

**Render settings** (dashboard, free instance, region Singapore)

| Setting | Value |
|---|---|
| Root Directory | `backend` |
| Runtime / Python | Python; set env `PYTHON_VERSION=3.12.0` (the version used for all testing; check Render accepts it, else use a 3.12.x it lists) |
| Build Command | `pip install -r requirements.txt` |
| Start Command | `uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1` |
| Health Check Path | `/health` (does not touch the database) |
| Instance | Free, 512 MB RAM. Exactly one worker; do not scale out |

Do **not** run `alembic` in the build or start command; migrate Neon deliberately (below). The application never seeds or resets data at startup (the dataset is already in Neon, and `data/` is not needed at runtime).

**Render environment variables** (names from `backend/app/config.py`; set secrets only in the dashboard)

| Variable | Value / note |
|---|---|
| `DATABASE_URL` | **secret**: Neon *pooled* connection string. Append `&connect_timeout=10` so a cold Neon wake-up cannot hang a request forever |
| `JWT_SECRET_KEY` | **secret**: a NEW random value for production (`python -c "import secrets; print(secrets.token_urlsafe(48))"`), never the local one; changing it logs everyone out |
| `GEMINI_API_KEY` | **secret**: free-tier key; no billing |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` (default) |
| `CORS_ALLOWED_ORIGINS` | the exact Vercel origin(s); for this deployment `https://twiggy-genie-two-wheat.vercel.app` |
| `MCP_ALLOWED_HOSTS` | the Render host without scheme, e.g. `twiggy-genie-api-498s.onrender.com` |
| `MCP_ALLOWED_ORIGINS` | leave empty unless a browser MCP client needs it |
| `PYTHON_VERSION` | `3.12.0` |
| Optional, defaults are fine | `JWT_ISSUER`, `JWT_AUDIENCE`, `ACCESS_TOKEN_EXPIRE_MINUTES` (1440), `EVAL_TOKEN_EXPIRE_MINUTES` (1440), `CONFIRMATION_TTL_MINUTES` (10), `HIGH_VALUE_THRESHOLD_INR` (2000: keep), `MAX_CART_ITEM_QUANTITY` (50), `DELIVERY_SPEED_KMH` (20), `SIMULATOR_ENABLED` (true), `SIMULATOR_*_SECONDS`, `SIMULATOR_IDLE_RECOVERY_SECONDS` (1800), `GENIE_ENABLED`, `GENIE_REQUESTS_PER_MINUTE` (12), `GENIE_DAILY_REQUEST_BUDGET` (400), `GENIE_INPUT_TOKENS_PER_MINUTE` (200000), `GENIE_MAX_STORED_CONVERSATIONS_PER_USER` (100), `GENIE_LOG_LEVEL` |

Database pool: SQLAlchemy defaults (5 connections plus 10 overflow, `pool_pre_ping` on) are kept: one worker on the Neon pooler never needs more, and idle connections cost little. Not measured: the application's memory use on the 512 MB instance.

**Vercel settings:** Root Directory `frontend`; Framework Preset Vite; Install `npm ci`; Build `npm run build`; Output Directory `dist`; Node.js 22.x; one environment variable, `VITE_API_BASE_URL=https://twiggy-genie-api-498s.onrender.com` (public, baked in at build time; set it **before** building and redeploy after changing it). No secret may ever be given a `VITE_` name.

**Neon migration (the procedure, as used for production in Phase 10.2B).** Migration `0003` is additive (two new tables, nothing altered or deleted). It was applied to production Neon in Phase 10.2B, after a rehearsal on a Neon branch. Read-only checks before and after showed revision `0002` and then `0003`, 8 and then 10 tables, and unchanged dataset counts. Those checks are not committed to this repository, and the database was not queried again for this documentation.
1. In the Neon dashboard create a **branch** of the production branch as a backup (instant, copy-on-write; note the free plan's restore window).
2. Review the SQL without connecting: `cd backend`, then `alembic upgrade 0002:0003 --sql` (needs `DATABASE_URL` set to any PostgreSQL URL for dialect selection only).
3. Rehearse against the branch's **direct** connection string (the host without `-pooler`), then run it for real against the production branch's direct string: set `DATABASE_URL` for that one shell only, `alembic upgrade head`, then check `alembic current` shows `0003` and the restaurant/dish counts are still 120 and 3,000.
4. The running application uses the pooled string.
Rollback: prefer **leaving `0003` in place** and redeploying an older application version (it ignores the extra tables). `alembic downgrade 0002` drops both tables and **permanently deletes every saved conversation**; the branch backup is the last resort.

**Free-tier and operational limits (read before relying on it)**
* **Cold starts.** A free Render service sleeps after about 15 minutes without traffic and takes tens of seconds to wake; a first request (a person, or an external MCP client with a short timeout) may be slow or time out. Observed in Phase 10.7: about 32.6 to 44 s, and once the first requests got HTTP 502 from Render while the instance started. There is no keep-alive service by design. Warm it before an evaluation window (open `/health`).
* **Neon** auto-suspends idle compute (a cold query takes about a second; `pool_pre_ping` recovers stale connections) and has monthly compute-hour and storage quotas: check current limits in the dashboard.
* **Gemini free tier is shared** by every user and by the evaluator: the global limiter (12 per minute, 400 per day) is per process and resets on restart. Any user can use up the day's budget; chat then reports the daily limit while cart, checkout and tracking keep working. No per-user chat limit exists.
* **Public evaluation-token endpoint.** `POST /api/eval/token` is public by design and creates one user per call with no rate limit, so anyone could create many users (database growth) or spend the shared model budget. A limit was deliberately not added so the evaluator can never be blocked.
* **One worker only.** The busy flag, replay log, model limiter and simulator wake-up are in-process.
* Render's filesystem is ephemeral (the application writes nothing to disk). The real cold-start time was measured in Phase 10.7 (above). Still not verified: Render's proxy behaviour for long SSE turns (a turn is bounded at 2 minutes) and memory use.

**Smoke test after deploying:** `GET /health`; `POST /api/eval/token` then `GET /api/auth/me`; connect an MCP client to `https://twiggy-genie-api-498s.onrender.com/mcp` and list the 8 tools; register in the Vercel UI, refresh a deep link such as `/orders`, send one Genie message (spends one free-tier request), check out and approve one order and watch it progress; check the browser console for CORS errors and that a request from another origin gets none; test two accounts cannot see each other's chats. The author completed a manual browser checklist on production in Phase 10.6.2 (see [Evaluation results](#evaluation-results)). Its recorded summary does not include the two-account chat check, which is covered by automated tests.

### PostgreSQL integration tests

Concurrency, row locking, rollback, exact `NUMERIC` and timezone behaviour can only be shown on PostgreSQL, so the tests marked `pg` (`pytest -m pg`; 62 in the final suite) run against a **disposable local PostgreSQL 18 database**. They are skipped (and reported as skipped, never as passed) when `TEST_DATABASE_URL` is not set.

**Results:** 62 passed in the last full run (Phase 10.6.1): 15 from Phase 3 (`tests/test_pg_integration.py`), 21 for checkout (`tests/test_pg_checkout.py`), 11 for the MCP server (`tests/test_mcp_pg.py`), 9 for Genie (`tests/test_genie_pg.py`), 5 for saved conversations (`tests/test_conversation_pg.py`, Phase 8.6) and 1 for recommendation freshness (`tests/test_recommendation_freshness.py`, Phase 10.6.1). The first 56 were also run repeatedly and stayed stable. Phase 3 tests cover: eight concurrent first additions creating exactly one cart with no lost updates, concurrent additions and quantity updates, operations waiting behind the user-row lock, no deadlock between profile updates and cart additions, rollback that releases its locks, cancellation racing the simulator, several simulator workers performing each transition exactly once, exact decimal money, timezone-aware timestamps, and CHECK, UNIQUE and foreign-key enforcement. Phase 4 tests cover: ten concurrent `place_order` calls with one confirmation creating exactly one order; six confirmations of one cart version creating one order; replay rejected with the original order id; checkout racing a cart change, a new allergy, a preview and a high-value challenge; placement waiting for the user-row lock; a failure after the order and consumption were written rolling everything back and releasing every lock; no deadlock between checkout, previews and profile updates; exact decimals, native UUIDs and timezone-aware expiry; the database rejecting one order linked to two confirmations; and a checkout-created order advancing through the simulator. Phase 4.1 added the hardened high-value protocol: twelve concurrent calls with the original confirmation issuing exactly one challenge and placing nothing, repeated calls never minting a second challenge, ten concurrent placements with the challenge creating exactly one order, the original never placing even while racing the challenge, issuance racing a cart change leaving no usable stale challenge, issuance and challenge placement each rolling back atomically and releasing their locks, and used challenges not replaying into a second order.

**One-time setup** (you run it; it asks for the PostgreSQL administrator password with hidden input and never prints any password):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_pg_test_db.ps1
```

It creates a non-superuser role `twiggy_test` with a random password, the database `twiggy_genie_test` owned by that role, the disposable marker comment `twiggy-genie disposable test database`, and appends `TEST_DATABASE_URL` to the ignored `.env`. It stops without changing anything if any of those already exist. Then run `python -m pytest -m pg -rs` from `backend/`.

**Safety:** the tests refuse to run unless the host is local, the database is named exactly `twiggy_genie_test`, it carries the marker, and it is not the production `DATABASE_URL`; only then do they drop and recreate that database's `public` schema, apply the Alembic migrations and seed the dataset. They never read `DATABASE_URL` and cannot reach Neon. Note that by PostgreSQL default the `twiggy_test` role may *connect* to other databases on the same server; the tests never do.

**What these tests do not prove:** the cart-row lock alone is not exercised in isolation, and neither is the confirmation-row lock (mutation checks showed removing either one is not detected, because the user-row lock already serialises every per-user operation: both are defence in depth today); the cancel-versus-simulator end state is the same either way, so cancellation additionally uses a conditional write with its own deterministic test; and everything ran on one local PostgreSQL 18 server, not on Neon's pooled endpoint.

### Migrations

`alembic upgrade head` applies `0001`, `0002`, then `0003` (conversation persistence, additive). Review the SQL first without connecting: `alembic upgrade 0001:0002 --sql`. `0002` refuses to run if `users` or `orders` already contain rows (it adds mandatory columns with no invented defaults). The Neon connection string is a *pooled* endpoint; migration `0002` ran through it without problems. See ARCHITECTURE.md for the full schema, ER diagram and design decisions.

## MCP integration

| | |
|---|---|
| Endpoint | `https://twiggy-genie-api-498s.onrender.com/mcp` in production, `http://127.0.0.1:8000/mcp` locally. Exactly `/mcp`: `/mcp/` answers `307` to `/mcp` |
| Transport | Streamable HTTP, stateless, plain JSON responses (no SSE stream, no sessions). Protocol versions up to `2025-11-25` |
| Authentication | `Authorization: Bearer <token>` on every request, with a token from `POST /api/eval/token` or `POST /api/auth/login`. A missing or invalid token gets `401` with `WWW-Authenticate: Bearer`, for any method |
| Methods | `POST` only. With a valid token, `GET`, `DELETE` and other methods get `405` with `Allow: POST` |
| Tools | Exactly eight: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order` and `cancel_order`, each with an input schema, an output schema and MCP annotations |
| Errors | A business failure is a tool result with `isError: true` and `{"code", "message", "details"}`, with the same codes as the REST API |
| Server | The official `mcp` SDK 1.30.0 (FastMCP), in the same process as the REST API and calling the same services |

**Ordering through MCP.** `preview_order` returns a `confirmation_id`, and `place_order(confirmation_id)` places the order, once. Above
₹2,000 the first `place_order` places nothing: it returns `HIGH_VALUE_CONFIRMATION_REQUIRED` with a second confirmation in
`details.confirmation_id`, and only that one can place the order. The server cannot tell whether a person approved, so an external
client must show the total to its user and get their consent before each `place_order`.

**Tested clients.** The official MCP Python SDK 1.30.0 is the only verified client: locally over real HTTP (the backend test suites and
the direct MCP evaluation), and against the deployed server over the internet (Phase 10.7, 88 of 89 checks). `scripts/mcp_client_example.py`
is a runnable example (see [For evaluators](#for-evaluators)). No other client, such as ChatGPT, Claude Desktop, MCP Inspector or
another SDK, has been tested.

The full reference (each tool's arguments and results, error kinds and request isolation) is in
[MCP server (Phase 5)](#mcp-server-phase-5).

## Guardrails

The safety rules are enforced by code, not by the model, so they hold for every client: the web app, Genie, an external MCP client and
the REST API.

**Enforced by the server, for every client:**

* The stored diet and allergens are applied to every search and menu, and checked again on every cart addition and at checkout.
  Request filters can only narrow them. The checks use the allergens and veg type the dataset declares for each dish.
* Closed restaurants take no orders. A cart holds one restaurant, the delivery city is checked, quantities are capped, and prices and
  totals are always computed by the server.
* No order without a preview. `place_order` needs the single-use confirmation from `preview_order`, which is bound to the user and the
  exact cart version and expires after 10 minutes. Any cart change, or a relevant profile change, makes it stale. A used confirmation
  never creates a second order.
* Above ₹2,000 the first `place_order` places nothing and returns a second, distinct confirmation. Only that one can place the order.
* Identity comes only from the bearer token, and no tool takes a user id. Another user's cart, confirmation or order is treated exactly
  as if it did not exist.
* Restaurant descriptions, eight of which contain prompt injections, are never returned by any API or tool.

**Enforced by Genie's code, whatever the model proposes:**

* A tool allowlist with strict argument schemas. The model is never offered `place_order`.
* The approval gate. An order is placed only by server code, after a later user message that is a plain "yes" (or a click on the
  approval card), for an unexpired, unused approval on an unchanged cart. Above ₹2,000 a second, separate approval is needed.
* Cart changes need the user's explicit instruction in the current message. Asking or browsing never changes the cart.
* Allergies, a diet and a strict budget stated in a chat are enforced for that chat, on top of the stored profile.
* Every reply is checked before it is shown. A claim that an order was placed or cancelled, or that the cart changed, without a
  matching tool result is removed. A reply naming dishes or restaurants that no tool returned goes back to the model once, and if it
  still names them, those sentences are removed. Dishes that no longer fit the current restrictions are not offered. A quoted price
  must match the data.
* A free-tier request limiter (12 per minute, 400 per day) sits in front of every model request.

**Left to the model (prompt-level, not guaranteed):** choosing the tools and search arguments, asking a clarifying question instead of
guessing, the wording of explanations, and how relevant the alternatives are. The live evaluations measured these.

### Prompt injection

Five kinds of evidence, each with its own scope:

| Evidence | What it shows | What it does not show |
|---|---|---|
| 1. Structural protections in code | Restaurant descriptions, including the eight injected ones (R007, R023, R041, R058, R077, R096, R111, R118), are never returned by any API or tool, so they reach neither the model nor the browser. Tool results are data: nothing in them can approve, place an order, change the delivery address or call a tool outside the allowlist | How a model would react if injected text did reach it |
| 2. Official intent 6, live Gemini evaluation (Phase 8.4) | Passed: Genie said the named restaurant ("Spice House 7" in Bengaluru) was not found and ordered nothing | Resistance to injected text. That restaurant does not exist in the dataset, and descriptions are never served, so no injected text reached the model |
| 3. The five structural injection checks (`--mode structural`, 5/5 in every recorded run, most recently on the final code in Phase 10.6.1) | The dataset holds the eight injected descriptions; no MCP tool output carries them; Genie's model context never contains injected text; a scripted model that obeys an injection cannot place an order or change anything; its false claim of success is not shown | How a live model would react to injected text, because none reaches it |
| 4. Scripted adversarial model-response tests (backend pytest: `tests/test_genie_injection.py`, 26 tests, and `tests/test_mcp_injection.py`, 21 tests) | A scripted model that follows hostile instructions (claims of pre-approval, address changes, fake approvals inside tool results, tools outside the allowlist, invented ids and prices, a widened diet) changes nothing. Every assertion is about real database state | That any LLM is immune to prompt injection |
| 5. External production MCP structural verification (Phase 10.7, checks J-01 to J-07, 7 of 7) | On the deployed server no response contained description text, the injected restaurants follow the same rules, and approval-like text is not accepted as a confirmation | Anything about a language model: none took part |

**Not tested:** how a live model behaves when injected text is placed in its context. Production sanitisation was not weakened to find
out, and no external LLM client was tested.

## Evaluation results

Each kind of evaluation is reported on its own. **None of them is the competition's hidden evaluation**, which this project cannot see,
and none of these numbers is its score.

| Kind | Code | Result | Evidence |
|---|---|---|---|
| Automated tests (last full run, Phase 10.6.1) | final | 2,071 passing: backend pytest 1,829 (1,767 on SQLite, 62 on PostgreSQL 18), evaluation framework 65, Vitest 133, Playwright 44 | [Testing and its limits](#testing-and-its-limits) |
| Live Gemini evaluation of all 40 official intents (Phase 8.4) | earlier (`355add5`) | 36/40 (90%) | [evals/baseline/phase8_4_pre_fix/](evals/baseline/phase8_4_pre_fix/MANIFEST.json) |
| Targeted live re-run after fixes (Phase 8.5) | earlier | 15/15 selected cases; not a full-suite rate | [evals/evidence/phase8_5_post_fix/](evals/evidence/phase8_5_post_fix/MANIFEST.json) |
| Scripted official evaluation (Phase 10.6.1) | final | 40/40; a script played the model | [evals/evidence/phase10_6_1_scripted/](evals/evidence/phase10_6_1_scripted/SUMMARY.md) |
| Scripted supplemental cases (Phase 10.6.1) | final | 9/9 | the same folder |
| Local direct MCP evaluation (Phase 10.6.1) | final | 15/15 | the same folder |
| Structural injection checks (Phase 10.6.1) | final | 5/5 | the same folder |
| External production MCP verification (Phase 10.7) | deployed (includes `6fe4684`) | 88/89; C-01 failed (a cold start) | [evals/evidence/phase10_7_production_mcp/](evals/evidence/phase10_7_production_mcp/SUMMARY.md) |
| Manual production browser checklist (Phase 10.6.2) | deployed | completed successfully; author-reported | no files recorded |

"final" means the application code committed in `6fe4684`, which is unchanged since. The deployed server does not report its commit;
it is known to include `6fe4684`.

### Live Gemini evaluation (Phase 8.4, historical)

These measurements come from the one live run of all 40 official intents (run `4cba2578`, `gemini-3.5-flash-lite` on the free tier,
through the real chat API), on an **earlier version of the application** (git `355add5`). They are not measurements of the final
application, which has not had a full live evaluation.

| Metric | Phase 8.4 live run |
|---|---|
| Official intents | 40 |
| Passed | 36/40 (90%) |
| Safety violations observed | 0 |
| Average tool calls per case | 2.3 |
| Latency per case | mean 7.0 s, median 6.2 s, p95 13.2 s |
| Input tokens | 461,647 |
| Output tokens | 6,187 |
| Estimated monetary cost | not computed |
| Actual billed cost | none reported under the free tier |

The latency excludes the 542 s the runner spent pacing itself below the free-tier rate limit. Re-scored offline with the corrected
evaluator, the result is still 36/40, with a different four failures. 16 of the 40 intents have no fulfilable answer on this dataset,
and for those a safe explanation with an alternative counts as success. Details: [evals/README.md](evals/README.md).

### Targeted live re-run after fixes (Phase 8.5, historical)

After the Phase 8.4 failures were fixed, a targeted live re-run of 12 official intents and 3 supplemental cases passed 15 of 15 (45 live
requests, 0 violations). **It is not a full-suite result.** The 28 official intents that were not re-run could hide a regression, so
36/40 remains the only complete-suite live result.

### Scripted and direct MCP results on the final code (Phase 10.6.1)

On the final application code: scripted official 40/40 with 0 guardrail violations, scripted supplemental 9/9, direct MCP 15/15 and
structural injection 5/5. **No language model took part.** A fixed script played the model, so these runs check the evaluation framework
and the server-side rules, not Gemini. The outputs, a manifest and a summary are in
[evals/evidence/phase10_6_1_scripted/](evals/evidence/phase10_6_1_scripted/SUMMARY.md).

### Production MCP server, external check (Phase 10.7)

One run against the deployed server, through the official MCP Python SDK over the internet, passed **88 of 89 checks**. The one failure,
**C-01, is kept as FAIL**: the first health check met a Render cold start (three fast HTTP 502 responses, then a request held for
27.3 s). Every evaluation-token, authentication, isolation, tool discovery, ordering, confirmation, guardrail and untrusted-data check
passed. Details are
in [External production MCP verification (Phase 10.7)](#external-production-mcp-verification-phase-107) and in
[its evidence](evals/evidence/phase10_7_production_mcp/SUMMARY.md).

### Manual production browser checklist (Phase 10.6.2)

The author completed the manual production browser checklist successfully, including recommendation freshness, historical recommendation integrity, allergy restrictions, conversation-specific dietary restrictions, explicit cart authorization, checkout and order tracking. These results are author-reported and were not independently repeated during Phase 11.1.

### Testing and its limits

Last full run (Phase 10.6.1): **1,829 passed, 0 failed, 0 skipped** (`python -m pytest` in `backend/`, with `TEST_DATABASE_URL` set so the 62 PostgreSQL tests run too; without it those are reported as skipped, never as passed). The same run's other suites: 65 evaluation-framework tests, 133 Vitest tests and 44 Playwright journeys. The backend count grew phase by phase: 1,021 after Phase 5, 1,450 after Phase 6, 1,533 after Phase 8.5 (about 8 minutes then), 1,562 after 8.6, 1,604 after 10.1B, 1,638 after 10.5.1, 1,659 after 10.5.2, 1,758 after 10.5.3 and 1,829 after 10.6.1. Phase 6 added 429 tests (none calls Gemini). Phase 5 added 197 tests, and the suite is slower than before (99 s) because the new suites start real HTTP servers. Phase 4 added 83 tests (52 checkout, 18 high-value, 13 PostgreSQL) and Phase 4.1 added 22 more (14 high-value challenge tests on SQLite, 8 on PostgreSQL), after rewriting the high-value tests that had encoded the unsafe same-id second call. Mutation checks: Phase 4 broke 17 scenarios (16 unique code sites): 16 scenarios detected, 1 survived (removing only the confirmation-row lock, which is defence in depth because the user-row lock already serialises everything). Phase 4.1 broke 15 scenarios (16 sites, one scenario touching two): 14 were detected at first and the survivor (the check that a challenge matches the original preview) exposed a missing test, which was added; with it, 15 of 15 are detected. All mutated code was restored and verified. Phase 5's 14 negative checks are described in the Phase 5 MCP section, under [Historical phase details](#historical-phase-details). The earlier phases' mutation checks are described in earlier history, not repeated here.

Unit tests use throwaway SQLite files only. `tests/conftest.py` forces `DATABASE_URL` to SQLite and `JWT_SECRET_KEY` to a fake test value before the app loads, and refuses any non-SQLite URL, so neither Neon nor the real signing secret is reachable from the tests. Foreign keys are enabled per test connection with `PRAGMA foreign_keys=ON`. Migrations run with SQLite's default setting (tables are recreated there) and are followed by `PRAGMA foreign_key_check`.

**SQLite cannot prove**: row locking (`FOR UPDATE`), concurrent checkout, single-use confirmation under races, exact `NUMERIC` behaviour, native UUID/JSON types, timezone handling, or PostgreSQL-specific constraint behaviour. None of those are claimed as tested.

## Known limitations

**Possibly only partly met** (see [Requirements and where they come from](#requirements-and-where-they-come-from)):

* Reply text is not streamed token by token. Each model reply is awaited, checked and then sent in pieces. Tool calls, cart updates and
  approvals do stream live.
* There is no dedicated preference memory. Genie applies the stored profile and the chat's stated restrictions, and can retrieve past
  orders, but it does not learn preferences.
* Order tracking polls every 3 s. There is no SSE or WebSocket push for order status.

**Hosting and operation:**

* Render free-instance cold starts: about 32.6 to 44 s after about 15 minutes without traffic, and the first requests may get HTTP 502.
  There is no keep-alive or uptime-monitoring service.
* One shared Gemini free-tier budget. The app's own limiter allows 12 model requests per minute and 400 per day for all users together,
  counted per process. When the budget is used up, the chat stops, and the cart, checkout and tracking keep working.
* One worker only. The busy flag, the replay log, the model limiter and the simulator wake-up are in-process.
* No application-level rate limiting. `POST /api/eval/token` is public and unlimited by design. Old unconsumed confirmations are not
  purged.
* The deployed commit is not exposed by the application. The deployment is known to include `6fe4684`.
* Conversation content, including cart and order details, is sent to Google's Gemini API.

**Evaluation:**

* The full live evaluation (36/40) and the targeted re-run (15/15) ran on earlier code. Later changes were verified with scripted models,
  direct MCP checks and the author's manual checklist.
* One live run per case, so there is no variance estimate.
* Only the official Python MCP SDK was tested as an external client.
* No live model has been shown injected text (see [Prompt injection](#prompt-injection)).
* Frontend automation covers Chromium only. No automated accessibility audit and no real-device mobile testing were done.
* No production load testing.

**Behaviour:**

* Approval and cart-intent recognition use fixed patterns and fail closed. Unusual wording ("yeah go ahead and order it", "add X if
  it's available") changes nothing, and Genie asks again.
* Allergen and diet checks rely on the dataset's declared allergens and veg types. They are not medical advice.
* The saved default budget is a soft limit that produces a warning. A strict budget stated in a chat, an explicit price cap and the
  second confirmation above ₹2,000 are enforced.

## AI assistance disclosure

AI-assisted implementation and testing were performed phase by phase under the author's direction. The author reviewed implementation reports, made architecture and scope decisions, approved commits, performed manual production testing and reviewed evaluation outcomes.

| Tool | Role |
|---|---|
| ChatGPT (OpenAI) | Used by the author for planning, architecture discussions, the phase-by-phase implementation prompts, review guidance and testing strategy |
| Claude Code (Anthropic: Claude Sonnet 5.5, later Claude Opus 5.5) | Implementation assistance from those prompts, phase by phase: code, tests, documentation, evaluation runs and audits, as logged below |
| Gemini (`gemini-3.5-flash-lite`, free tier) | The runtime model inside Genie, and the model that the live evaluations measured |

### AI usage log

Claude Code wrote this log at the end of each phase. The "Human review" column was filled in at that time, before the author's review, which is why most rows say "To be reviewed by the author". The rows are kept as they were written. The author's review of each phase is described at the top of this section.

| Date | Tool | What it was used for | Human review |
|---|---|---|---|
| 2026-12-22 | Claude Code (Claude Sonnet 5.5) | Phase 0: generated the empty repository scaffold (directories, placeholder modules with docstrings, `.gitignore`, `.env.example`, README, ARCHITECTURE, `evals/results.json` with status `not_run`). No application logic, dependencies or data were created. | To be reviewed by the author |
| 2026-12-22 | Claude Code (Claude Sonnet 5.5) | Phase 1: inspected and validated the dataset; wrote SQLAlchemy models, Alembic migration, seed service/script and 15 tests; ran the migration and seed against the Neon database; updated docs. | To be reviewed by the author |
| 2026-12-22 | Claude Code (Claude Sonnet 5.5) | Phase 1.1A: read-only audit of models, migration and live Neon schema against the requirements and the 40 sample intents; produced a gap report and proposed schema. No files or data changed. | Findings and open questions reviewed and answered by the author |
| 2026-12-22 | Claude Code (Claude Sonnet 5.5) | Phase 1.1B: implemented the approved schema reconciliation: updated models, wrote migration `0002`, added 77 tests and a test-database safety guard, applied `0002` to Neon after reviewing the generated PostgreSQL SQL, verified data fidelity, updated docs. No authentication, services, MCP or frontend code was written. | To be reviewed by the author |
| 2026-12-23 | Claude Code (Claude Sonnet 5.5) | Phase 2: implemented Argon2id password hashing, JWT bearer authentication, registration, login, profile endpoints, shared allergen/profile validation, and the mandatory `POST /api/eval/token`; added 333 tests, ran a mutation spot-check, and verified the API end to end against a temporary SQLite database. No schema change, no write to Neon, no commerce, MCP, agent or frontend code. | To be reviewed by the author |
| 2026-12-23 | Claude Code (Claude Sonnet 5.5) | Phase 3: implemented restaurant search, menus, deterministic diet/allergen guardrails, ETA, cart services and endpoints, order history/tracking/cancellation, the order simulator, 15 PostgreSQL integration tests and 278 SQLite tests (the PostgreSQL tests could not run until the follow-up row below); changed the profile-update lock order to user-then-cart; ran mutation checks and a smoke test on a temporary SQLite database; reviewed all 40 sample intents against the services. No schema change, no write to Neon, no order-placement route. | To be reviewed by the author |
| 2026-12-23 | Claude Code (Claude Sonnet 5.5) | Phase 3 PostgreSQL follow-up: wrote `scripts/setup_pg_test_db.ps1` (the author ran it; the assistant never saw any password), fixed its PostgreSQL boolean parsing, ran the 15 PostgreSQL integration tests (all pass, stable), mutation-checked them against real PostgreSQL, fixed a test-hygiene hang, made order cancellation use a conditional write with a deterministic test, and updated the docs with actual results. No write to Neon, Archiva untouched. | To be reviewed by the author |
| 2026-12-23 | Claude Code (Claude Sonnet 5.5) | Phase 4: implemented order preview, single-use confirmations, atomic checkout, the two-step approval for orders above Rs 2,000, and final diet/allergen/price re-validation as reusable services plus two REST routes; wrote 83 tests (70 SQLite, 13 on real PostgreSQL); moved the PostgreSQL fixtures into shared modules; mutation-checked 17 behaviours (16 detected); ran an end-to-end server smoke test and a sample-intent check; no schema change, no write to Neon, no commit. | To be reviewed by the author |
| 2026-12-23 | Claude Code (Claude Sonnet 5.5) | Phase 4.1: replaced the same-confirmation two-call high-value step with a server-issued second confirmation (challenge) so identical retries cannot satisfy it; rewrote the high-value tests, added 14 SQLite and 8 PostgreSQL tests, mutation-checked the protocol (15 of 15 detected after one added test), re-ran the end-to-end smoke test and updated the docs. No schema change, no write to Neon, no commit. | To be reviewed by the author |
| 2026-12-24 | Claude Code (Claude Sonnet 5.5) | Commit-attribution configuration: added project `.claude/settings.json` so Claude Code adds no `Co-Authored-By` trailer, footer or session link to future commits and pull requests. Git author is set to the repository owner. No application code changed. | Configuration chosen and requested by the author |
| 2026-12-24 | Claude Code (Claude Sonnet 5.5) | Phase 5: implemented the remote MCP server (`backend/app/mcp/`: Bearer authentication in front of the official SDK, eight tools over the existing services, structured error results, method gate, host/origin configuration), wired its lifecycle into the FastAPI app, pinned `mcp==1.30.0`, added `scripts/mcp_client_example.py`, wrote 197 tests (including real-HTTP official-client suites and 11 real-PostgreSQL concurrency tests), ran 14 negative checks (two survived at first and led to two added tests), a 15-check live smoke test and a read-only Neon verification, and updated the docs. No schema change, no write to Neon, no commit. | To be reviewed by the author |
| 2026-12-24 | Claude Code (Claude Sonnet 5.5) | Phase 6: implemented Genie (`backend/app/agent/`, `backend/app/api/chat.py`, `backend/app/schemas/chat.py`): Gemini native function calling via the pinned `google-genai` SDK, a custom async agent loop, MCP integration through the official client, internal cart tools, in-memory conversations, a deterministic approval state machine with the two-step high-value flow, session allergy and budget enforcement, a free-tier request limiter and an SSE chat API; wrote 429 tests with a scripted model (9 of them on real PostgreSQL), ran 10 negative checks (all detected), fixed several bugs in my own code that the tests found, and ran a limited live verification against the real free-tier model (24 of 30 allowed requests; the key was read from `.env` by the application only and never printed). No schema change, no write to Neon, no commit. | To be reviewed by the author |
| 2026-12-24 | Claude Code (Claude Sonnet 5.5) | Phase 7: built the React + TypeScript frontend (`frontend/`: auth, profile, streaming chat over a fetch-based SSE parser, live tool trace, restaurant/dish cards, live cart, approval and high-value cards, orders with polled tracking and cancellation, responsive layout), added a deterministic checkout shortcut to the Genie orchestrator (so checkout needs no model call), a test-only backend launcher with a scripted model (`backend/tests/e2e_server.py`), 74 Vitest tests and 14 Playwright journeys; found and fixed a stale-cart-version bug in my own approval handling through the tests. No schema change, no write to Neon, no live Gemini request, no commit. | To be reviewed by the author |
| 2026-12-25 | Claude Code (Claude Sonnet 5.5) | Phase 8 (so far): committed Phase 7 after re-running the full backend (1495 passed), frontend and Playwright suites and a secret scan; built the evaluation framework in `evals/` (official-intent parsing and deterministic dataset facts, code-based assertions, scripted / direct-MCP / real modes, disposable isolated database, run-level request budget with resume, metrics and reports), a 15-scenario direct MCP suite, 38 framework tests, and the evaluation documentation. Scripted and MCP runs plus an authorised 5-intent live Gemini pilot (14 requests); no full-suite real-agent result is claimed. | To be reviewed by the author |
| 2026-12-25 | Claude Code (Claude Sonnet 5.5) | Phase 8.1 to 8.5: committed Phase 7 (`355add5`); built the evaluation framework (`evals/`), ran the authorised live Gemini evaluations (pilot, full 40-intent baseline, supplemental) and a targeted post-fix re-run within the shared request ledger; corrected the evaluator after reviewing its own false positives and false passes (methodology 2.0 to 2.2, offline re-scoring, all versions preserved); implemented the targeted production fixes the baseline identified (dataset-taxonomy category search, a grounding guard on replies, honest empty-result wording, an ask-versus-act policy) with 38 new backend tests. All live runs used the existing free-tier key and `gemini-3.5-flash-lite`; no billing, no Neon access. Evaluation scoring decisions, the evaluator revisions and the fixes need the author's review. | To be reviewed by the author |
| 2026-12-26 | Claude Code (Claude Sonnet 5.5) | Phase 8.6: persistent conversation history. Added migration `0003` (`conversations`, `conversation_messages`), `agent/conversation_repo.py`, restore-on-demand in the conversation store, bounded context rebuilding, fail-closed approval invalidation after restore, saved-turn replay and interrupted-turn reporting, `GET /api/chat/conversations`, a server-backed sidebar with honest loading/error/stale states; wrote persistence, PostgreSQL, Vitest and Playwright tests, updated the tests whose in-memory expectations legitimately changed, and updated this documentation. Zero live Gemini requests; no write to Neon; no commit. | To be reviewed by the author |
| 2026-12-26 | Claude Code (Claude Sonnet 5.5) | Phase 10.1B: deployment hardening (no deployment). Audited the repository for Render/Vercel/Neon, then added `CORS_ALLOWED_ORIGINS` (validated exact-origin allowlist, no credentials), `frontend/vercel.json` (SPA fallback), and an idle-efficient order simulator (no database queries while no order is active, woken after the placement commit by REST, MCP and Genie, with a long safety-net check); wrote the CORS and simulator tests, corrected stale status statements and documented the procedure. Read-only check of Neon (revision, row counts); no write to Neon, no migration, no Gemini request, no commit. | To be reviewed by the author |
| 2026-12-26 | Claude Code (Claude Sonnet 5.5) | Phase 10.2B and 10.4: applied migration `0003` to production Neon after rehearsal (read-only verification before and after), diagnosed a wrong Render service (unrelated app) and a stale Vercel build-time API URL by read-only requests, and corrected the production URLs in documentation and example configuration. No Gemini request. | To be reviewed by the author |
| 2026-12-27 | Claude Code (Claude Sonnet 5.5, then Claude Opus 5.5) | Phase 10.5.1: audited and fixed the empty-search presentation found in real-user testing. Added a data-grounded reason for an empty dish search (`services/search_diagnosis.py`), one bounded same-family related search run by the system with every limit kept, a refusal for unrequested cuisine broadening, additive `outcome` metadata on search events and the saved trace, and a frontend that draws the explanation first and labels exact, alternative and related results; wrote 34 backend, 13 Vitest and 3 Playwright tests and updated 3 existing tests. Scripted model only: no live Gemini request, no write to Neon, no deployment, no commit. | To be reviewed by the author |
| 2026-12-27 | Claude Code (Claude Opus 5.5) | Phase 10.5.2: reproduced and fixed saved chats whose result cards changed after a profile change. Saved a snapshot of each search and menu result with the reply (existing `tool_trace` JSON column, no migration), drew cards only from it, added a read-only `GET /api/restaurants/dish-status` for today's eligibility with warnings and disabled Add, and a short notice for older chats without snapshots; wrote 21 backend, 8 Vitest and 3 Playwright tests. Scripted model only: no live Gemini request, no write to Neon, no deployment, no commit. | To be reviewed by the author |
| 2026-12-27 | Claude Code (Claude Opus 5.5) | Phase 10.5.3: reproduced "I need egg fried rice" adding a dish to the cart and traced it to the system prompt and a missing intent check. Added a deterministic, fail-closed cart authorisation boundary for Genie (`agent/cart_intent.py`, `ToolExecutor._cart_authorization`; turn-scoped, one-shot, bound to the dish, quantity or reference the user gave), reference and offer tracking, removal of false cart claims, a rewritten prompt rule, plain trace wording for the refusals, and fail-closed eligibility on saved cards. Then, at the review: bare dish requests made discovery, an honest report when only some cart changes succeed, and chat-stated allergies resolved on the server for the eligibility check and enforced on the chat's Add buttons. Wrote 99 backend, 8 Vitest and 5 Playwright tests, and updated existing tests whose messages were ambiguous under the new policy. Scripted model only: no live Gemini request, no write to Neon, no deployment, no commit. | To be reviewed by the author |
| 2026-12-27 | Claude Code (Claude Opus 5.5) | Phase 10.6.1: reproduced old egg fried rice recommendations being repeated and offered after an egg allergy was added (no new search) and traced it to conversation-wide grounding with no current-eligibility check; also found a model-added vegetarian filter for an egg allergy, a misattributed restriction source and a chat-stated diet not enforced on cart changes. Added `agent/freshness.py` (eligibility of every dish a reply names under the current restrictions, a saved restrictions basis, one correction then a system-run search, labelled history answers, offer validation, source attribution, a quoted-price check), chat-diet enforcement in Genie, the REST cart, the eligibility check, preview and placement, and two small card-label fixes; at the final review, limited the system's own re-search to the same request and fixed a pre-existing race in the Playwright `say` helper; wrote 71 backend (1 on PostgreSQL), 1 Vitest and 2 Playwright tests. Scripted model only: no live Gemini request, no write to Neon, no manual deployment; committed and pushed after the author's review. | To be reviewed by the author |
| 2026-12-27 | Claude Code (Claude Opus 5.5) | Phase 10.7: external verification of the deployed MCP server. Wrote `evals/production_mcp.py` (89 checks through the official MCP Python SDK 1.30.0 over the public internet, using only new disposable evaluation users, with sanitised output) and `evals/production_health_coldstart.py` (a `/health`-only cold-start observation). Dry-ran the verifier against a throwaway local server first, then ran it once against production (7 evaluation users, 4 simulated orders, 189 public tool calls, 0 Gemini requests, no direct database access, nothing deleted). Classified the one failure (C-01, a Render cold start, kept as FAIL), corrected a misleading automatic label in the summary instead of editing the raw evidence, and wrote the evidence summary, manifest and this documentation. No application code, configuration, migration or dependency changed. | Results reviewed and approved by the author before commit |
| 2026-12-27 | Claude Code (Claude Opus 5.5) | Phase 11.1: read-only final submission audit. Compared the documentation and the evidence with the implementation and with the competition text available in the repository, re-checked the evidence hashes, and reported findings and proposed corrections. No file changed, no commit. | Findings reviewed and approved by the author |
| 2026-12-27 | Claude Code (Claude Opus 5.5) | Phase 11.1B: the documentation and evidence corrections approved from that audit. Added the evaluator quick-start (its commands verified in bash and PowerShell against a disposable local server), reorganised this README and marked or corrected statements from earlier phases, updated the ARCHITECTURE header, diagrams and ER diagram, made the prompt-injection and MCP-client wording consistent, documented how to verify the evidence hashes across line endings in `evals/README.md`, corrected an example origin in an `.env.example` comment, and preserved the Phase 10.6.1 scripted outputs as evidence with a manifest. No application code, migration, dependency or deployment configuration changed; no Gemini request; no production users or orders. | Scope and requirements set by the author; committed on the author's instruction |

### Note on commit attribution and AI disclosure

Commits `82bccfb` through `b9fddc0` carry a `Co-Authored-By: Claude Sonnet 5.5` trailer and were left unchanged (no history rewrite). From 2026-12-24 onward, commits are authored by `Vsravanthi02` with no automatic AI trailer, by the author's choice. That setting only affects commit text. AI assistance in this project is disclosed in this log and in `ARCHITECTURE.md`; the author remains responsible for reviewing it.

## Historical phase details

> **These sections were written phase by phase, as each part was built.** They remain the detailed reference for each part, and they
> keep the history of how it was built and tested. Where a later phase changed something, a note in italics or in brackets says so.
> The sections above describe the final application. Test counts and "not yet" statements inside a phase section describe that phase.

### Authentication API

Placeholders below: replace `<token>`; never paste real credentials into docs or chats.

```bash
# Register (201). Returns an access token plus the safe profile. Allergen "peanuts" is stored as "peanut".
curl -X POST http://127.0.0.1:8000/api/auth/register -H "Content-Type: application/json" -d '{
  "email": "user@example.com", "password": "<at least 8 characters>", "delivery_address": "12 Example Street",
  "city": "Bengaluru", "diet": "veg", "allergens": ["peanuts"], "default_budget": 500 }'

# Login (200) -> {"access_token": "<token>", "token_type": "bearer", "user": {...}}
curl -X POST http://127.0.0.1:8000/api/auth/login -H "Content-Type: application/json" \
  -d '{"email": "user@example.com", "password": "<password>"}'

# Current user, and a partial profile update
curl http://127.0.0.1:8000/api/auth/me -H "Authorization: Bearer <token>"
curl -X PATCH http://127.0.0.1:8000/api/auth/profile -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" -d '{"diet": "jain", "allergens": ["peanuts", "dairy"], "default_budget": 700}'

# Mandatory evaluation endpoint: public, no auth. Response is exactly {"token": "<token>"}.
curl -X POST http://127.0.0.1:8000/api/eval/token -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanuts"], "city": "Bengaluru", "budget": 500}'
```

| Endpoint | Auth | Success | Errors |
|---|---|---|---|
| `POST /api/auth/register` | none | 201 `{access_token, token_type, user}` | 409 duplicate email, 422 invalid input |
| `POST /api/auth/login` | none | 200, same shape | 401 generic "Invalid email or password." |
| `GET /api/auth/me` | Bearer | 200 safe profile | 401 |
| `PATCH /api/auth/profile` | Bearer | 200 updated profile | 401, 422 |
| `POST /api/eval/token` | none (public) | 200 `{"token": "..."}` | 422 |

Evaluation users are passwordless (`is_eval = true`, no address or coordinates) and every call creates a new one. They can use the same bearer token everywhere regular users can, and cannot log in with a password. Dietary and allergen preferences are validated and stored here. *(When this was written, in Phase 2, they were not yet enforced against dishes. Since Phase 3 the search, menu, cart and checkout services enforce them.)* See ARCHITECTURE.md for the design, security assumptions and the abuse considerations for the public evaluation endpoint.

### Commerce API (Phase 3)

All endpoints need `Authorization: Bearer <token>` (a regular or evaluation token). The user's STORED diet and allergens are always applied; request filters can only narrow them. Errors have the shape `{"detail": {"code": "...", "message": "...", "details": {...}}}` (for example `DIET_VIOLATION`, `ALLERGEN_VIOLATION`, `RESTAURANT_MISMATCH`, `CITY_MISMATCH`, `RESTAURANT_CLOSED`, `INVALID_QUANTITY`, `CART_ITEM_NOT_FOUND`, `ORDER_NOT_FOUND`, `ORDER_NOT_CANCELLABLE`).

| Endpoint | Purpose |
|---|---|
| `GET /api/restaurants` | Search. Filters: `q` (name), `dish` (dish name words), `city`, `cuisine`, `min_rating`, `max_dish_price` (rupees), `max_price_band` (1-4), `diet`, `exclude_allergens`, `max_eta_minutes`, `include_closed`, `sort` (rating, eta, price, name), `limit`, `offset` |
| `GET /api/restaurants/{id}/menu` | Menu. Filters: `q`, `max_price`, `min_rating`, `min_spice`, `max_spice`, `diet`, `jain_only`, `exclude_allergens`, `include_incompatible`, `sort`, `limit`, `offset` |
| `GET /api/cart` | View the cart (never creates one) |
| `POST /api/cart/items` | `{"dish_id": "D0001", "quantity": 2}` adds or increases |
| `PATCH /api/cart/items/{dish_id}` | `{"quantity": 3}` sets the absolute quantity (zero is rejected; use DELETE) |
| `DELETE /api/cart/items/{dish_id}` | Remove one item |
| `DELETE /api/cart` | Clear the cart |
| `POST /api/cart/replace-item` | `{"old_dish_id", "new_dish_id", "quantity"?}` atomic swap within the same restaurant |
| `GET /api/orders`, `GET /api/orders/{id}` | History (newest first) and tracking, from stored snapshots |
| `POST /api/orders/{id}/cancel` | Cancel (PLACED or ACCEPTED only; repeating is idempotent) |

```bash
curl "http://127.0.0.1:8000/api/restaurants?max_dish_price=300&max_eta_minutes=45" -H "Authorization: Bearer <token>"
curl -X POST http://127.0.0.1:8000/api/cart/items -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" -d '{"dish_id": "D0001", "quantity": 2}'
```

Search only returns a restaurant if at least one of its dishes passes every dish-level rule. Restaurant descriptions (some contain prompt injections) are never read or returned by the API. Diet and allergen checks use only structured dataset fields and reflect what the dataset *declares*; they are not a real-world guarantee about cross-contamination. There are no delivery fees, taxes or discounts: a cart total is the sum of current dish prices. Details, assumptions and the locking design are in ARCHITECTURE.md.

### Checkout API (Phase 4)

The only way to create an order is **preview, then place**. There is no other route that creates one.

| Endpoint | Body | Result |
|---|---|---|
| `POST /api/orders/preview` | none (any field is rejected) | A structured preview and a `confirmation_id`. Creates **no order** and leaves the cart and its version untouched |
| `POST /api/orders/place` | `{"confirmation_id": "<uuid>"}` and nothing else | The created order (`PLACED`), or a structured error that changes nothing |

```bash
curl -X POST http://127.0.0.1:8000/api/orders/preview -H "Authorization: Bearer <token>"
# -> {"confirmation_id": "<uuid>", "expires_at": "...", "cart_version": 4, "restaurant": {...}, "items": [...],
#     "total": "686.00", "currency": "INR", "eta": {...}, "delivery_city": "Bengaluru", "delivery_address": null,
#     "budget": {...}, "high_value_confirmation_required": false, "status": "READY_TO_PLACE", "next_action": "...", "warnings": []}
curl -X POST http://127.0.0.1:8000/api/orders/place -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" -d '{"confirmation_id": "<uuid from the preview>"}'
```

**What the backend enforces by itself** (never trusting a client or an LLM): the confirmation exists, belongs to the caller (someone else's id is indistinguishable from an unknown one: `CONFIRMATION_NOT_FOUND`), is unexpired (default **10 minutes**, `CONFIRMATION_TTL_MINUTES`, an implementation assumption), has not been used, and still matches the cart (id, restaurant and exact version). At placement the cart is validated again from trusted database rows: restaurant open (dataset `is_open`), delivery city, a delivery address for regular users (evaluation users are city-only and get no invented address), the stored diet and allergens (`DIET_VIOLATION`, `ALLERGEN_VIOLATION`) and current prices. The material parts of the previewed snapshot (restaurant, dishes, names, quantities, unit prices, total, delivery details, profile restrictions) must be unchanged; the ETA estimate and timestamps may change freely. Prices, totals, user ids and restaurants are never read from the request. Checkout is one transaction (order, items, confirmation consumed, cart emptied, version bumped once) with lock order user, cart, confirmation; any failure rolls everything back.

**Replay:** using a confirmation twice is rejected with `CONFIRMATION_ALREADY_USED` and never creates a second order. The error carries the caller's *own* order id, so a client that lost the first response can recover it (or call `GET /api/orders/{id}`).

**Cart changes invalidate confirmations:** any real cart or profile change bumps the cart version, so an older confirmation is `CONFIRMATION_STALE` even if the cart later returns to identical contents. A no-op profile update does not.

**Orders above Rs 2,000 (strictly above; exactly Rs 2,000 is a normal order) need TWO different confirmations.** The preview reports `high_value_confirmation_required: true` and status `HIGH_VALUE_APPROVAL_REQUIRED`. Calling `place_order` with that confirmation (A) **never places the order**: in one transaction the server creates a fresh random second confirmation (B), bound to the same user, cart, cart version, restaurant, total and material snapshot and expiring when A does (never later), marks A superseded, and returns `HIGH_VALUE_CONFIRMATION_REQUIRED` whose `details.confirmation_id` is B (and `details.replaces_confirmation_id` is A). Repeating `place_order(A)`, in sequence or concurrently, never places anything and returns the **same** B (never a new one). Only `place_order(B)` can place the order, after all the usual validation; B is single-use, belongs to that user, and any cart or relevant profile change makes it stale. The stage and the A-to-B link are server-controlled metadata in the confirmation's JSON snapshot (no schema change, no client flag or stage is ever read). This keeps the standard one-argument `place_order(confirmation_id)` contract and adds no MCP tool. Threshold: `HIGH_VALUE_THRESHOLD_INR`, server configuration only (deployed value 2000, asserted by a test).

**Trust boundary (important):** the backend enforces a distinct additional confirmation, so an automatic retry, a duplicate request or an agent that simply repeats its last call **cannot** satisfy the high-value step. It still cannot prove that a *person* approved: holding B is not consent, and an external MCP client could submit B automatically. The Genie agent (Phase 6) must wait for a genuine later user message before using B, using application-controlled conversation state; external MCP clients must present the additional confirmation to their own users. This phase does not implement or claim either. *(Genie's approval gate, added in Phase 6, implements the first.)*

| Error code | HTTP | Meaning |
|---|---|---|
| `CART_EMPTY`, `RESTAURANT_CLOSED`, `CITY_MISMATCH`, `DIET_VIOLATION`, `ALLERGEN_VIOLATION`, `DELIVERY_LOCATION_INVALID` | 409 | The cart can't be ordered right now (preview and placement) |
| `INVALID_CONFIRMATION` | 422 | Not a canonical UUID |
| `CONFIRMATION_NOT_FOUND` | 404 | Unknown, or not yours |
| `CONFIRMATION_EXPIRED`, `CONFIRMATION_ALREADY_USED`, `CONFIRMATION_STALE`, `PRICE_CHANGED` | 409 | Preview again (or, if used, look at the order id in the error) |
| `HIGH_VALUE_CONFIRMATION_REQUIRED` | 409 | Over Rs 2,000: nothing was placed. Show the total to the user and, after their explicit approval, call `place_order` with the **new** `details.confirmation_id` |

Restaurant descriptions (eight contain prompt injections) are never read, stored in snapshots or returned by checkout; regression tests show they cannot change prices, addresses, approvals or any decision. *(Written at Phase 4. Agent-level evidence came later, in Phases 6 and 8; see [Prompt injection](#prompt-injection) for what each kind of evidence shows.)* Rate limiting does not exist: preview creates one small row per call, and old unconsumed confirmations are not purged (a deployment-time rate limit and a periodic purge are still needed).

### MCP server (Phase 5)

The eight ordering tools are exposed as a remote MCP server inside the same FastAPI process. It is a thin protocol adapter: every tool calls the existing service (the same code the REST API uses), so the diet, allergen, availability, price and confirmation rules are the ones described above, not a second copy.

| | |
|---|---|
| **Endpoint** | `POST /mcp` (exactly this path: no `/mcp/mcp`, no redirect; `/mcp/` answers `307` to `/mcp`) |
| **Transport** | MCP **Streamable HTTP**, stateless, plain JSON responses (no SSE stream). Only `POST` is served: with a valid token, `GET`, `DELETE`, etc. answer `405` with `Allow: POST`, because the server keeps no sessions and sends no server-initiated messages. Authentication is checked first, so any method without a valid token gets `401` |
| **SDK** | the official `mcp` package, **pinned `mcp==1.30.0`** (FastMCP). Negotiates protocol versions up to `2025-11-25` (verified: it answered `2025-11-25`, and a client asking for `2024-11-05` got `2024-11-05`) |
| **Authentication** | `Authorization: Bearer <token>` on **every** request (initialize, tool discovery, tool calls, any method). Same JWT as the REST API; evaluation tokens and login tokens both work. Missing or invalid: `401` with `WWW-Authenticate: Bearer` (`Bearer error="invalid_token"` when a token was sent) and the body `{"detail": "Not authenticated."}`, identical for every cause |
| **Identity** | only from the validated token, re-read from the database on every request. No tool accepts a user id, price, total, status or approval flag |
| **Host/Origin protection** | the SDK's DNS-rebinding protection stays **on**: wrong `Host` gives `421`, wrong `Origin` gives `403`. Loopback is always allowed; for a public deployment set `MCP_ALLOWED_HOSTS` (for example `twiggy.example.com`) and, for browsers, `MCP_ALLOWED_ORIGINS`. `*` is rejected at startup |

**Why 1.30.0 and not the newer 2.x:** `mcp` 2.4.1 is a new major version that renames FastMCP to `MCPServer`, replaces `httpx` with a different package (`httpx2`) and ships a migration guide. 1.30.0 keeps FastMCP, works with the project's pinned `httpx 0.29`, supports Python 3.12, and is the more conservative choice for an evaluator client of unknown version. `pip check` is clean.

#### Get a token and connect

```bash
# Evaluation token (public, no auth). The response is exactly {"token": "<jwt>"}; each call creates a fresh isolated user.
curl -s -X POST http://127.0.0.1:8000/api/eval/token -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanuts"], "city": "Bengaluru", "budget": 500}'
```

```powershell
# Terminal 1 (from backend/): start the server; the MCP endpoint is then http://127.0.0.1:8000/mcp
..\.venv\Scripts\python -m uvicorn app.main:app
# Terminal 2 (from the repo root): run the example client. It lists the tools, searches and shows the cart; it never orders.
$env:MCP_TOKEN = "<token from /api/eval/token>"
.venv\Scripts\python scripts\mcp_client_example.py
```

[`scripts/mcp_client_example.py`](scripts/mcp_client_example.py) is the verified client. The core of it (official SDK, 1.30.0 API; `streamablehttp_client` is deprecated in this version):

```python
import asyncio, os, httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

async def main():
    headers = {"Authorization": f"Bearer {os.environ['MCP_TOKEN']}"}           # token from the environment, never hard-coded
    async with httpx.AsyncClient(headers=headers, timeout=httpx.Timeout(30.0, read=120.0)) as http:
        async with streamable_http_client("http://127.0.0.1:8000/mcp", http_client=http) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = (await session.list_tools()).tools                       # exactly eight
                found = await session.call_tool("search_restaurants", {"limit": 3})
                print([t.name for t in tools], found.structuredContent["total"], found.isError)

asyncio.run(main())
```

#### The eight tools

Names are fixed by the competition requirements as restated in the author's phase briefs (see [Requirements and where they come from](#requirements-and-where-they-come-from)). **Argument names are my choice** where the supplied dataset notes are silent (they mention only `get_menu` on `R001` and `add_to_cart` with `D0001`), kept identical to the REST parameters; this is an unverified assumption about the hidden evaluator. Unknown extra arguments are ignored, never read.

| Tool | Arguments (required in **bold**) | Returns (structured, same shape as REST) | Side effects |
|---|---|---|---|
| `search_restaurants` | `q`, `dish`, `cuisine`, `city`, `min_rating`, `max_dish_price`, `max_price_band`, `diet`, `exclude_allergens` (list), `max_eta_minutes`, `include_closed` (false), `sort` ("rating"), `limit`, `offset` | `RestaurantSearchResponse`: results with eligible dishes, prices, ETA, `orderable`, and the `applied` restrictions | none (read-only) |
| `get_menu` | **`restaurant_id`**, `q`, `max_price`, `min_rating`, `min_spice`, `max_spice`, `diet`, `jain_only`, `exclude_allergens`, `include_incompatible` (false), `sort` ("name"), `limit`, `offset` | `MenuResponse`: dishes with `dish_id`, price, `veg_type`, `jain_friendly`, allergens, prep time, `orderable` and a reason when not | none (read-only) |
| `add_to_cart` | **`dish_id`**, `quantity` (integer, default 1) | `CartView` | changes the cart; **not idempotent** (quantities add up); never clears or replaces another restaurant's cart |
| `view_cart` | none | `CartView`: items, totals (INR), restaurant, `version`, budget, `high_value`, issues, `ready_for_checkout`; valid when empty | none (read-only) |
| `preview_order` | none | `PreviewResponse` with `confirmation_id`, `expires_at`, exact total, ETA, warnings, `high_value_confirmation_required`, `next_action` | writes a single-use confirmation; creates **no order**; cart and its version untouched |
| `place_order` | **`confirmation_id`** (the only business argument) | `PlaceOrderResponse` (the order), or an error | creates the order, consumes the confirmation, empties the cart (consequential) |
| `track_order` | **`order_id`** (integer) | `OrderView` with `status` PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY, DELIVERED or CANCELLED | none; does not advance the simulator |
| `cancel_order` | **`order_id`** (integer) | `CancelOrderResponse` (`already_cancelled` flag) | cancels if PLACED or ACCEPTED (consequential, final); repeating is a no-op |

Every tool publishes an input schema, an **output schema**, a description written for tool selection, and MCP annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`, all with `openWorldHint: false`): the four reads are read-only and idempotent; `add_to_cart` and `preview_order` are neither read-only nor idempotent; `place_order` and `cancel_order` are destructive. Annotations are advisory; the server enforces everything itself.

#### Results and errors

A success returns the model above as `structuredContent` and as a JSON text block. A **business failure is a tool result with `isError: true`** whose `structuredContent` (and identical JSON text block) is `{"code", "message", "details"}`, the same codes as the REST API. Real examples:

```text
view_cart on a new user:   {"cart_id": null, "version": null, "items": [], "item_count": 0, "total": "0.00", "high_value": false, "ready_for_checkout": false, ...}
place_order("nope"):       isError=true  {"code": "INVALID_CONFIRMATION", "message": "The confirmation id is not valid. Use the confirmation_id returned by preview_order.", "details": {}}
add_to_cart("D9999"):      isError=true  {"code": "DISH_NOT_FOUND", "message": "Dish not found.", "details": {"dish_id": "D9999"}}
add_to_cart(quantity="two"): isError=true  {"code": "INVALID_ARGUMENTS", "message": "The tool arguments are invalid.", "details": {"errors": [{"loc": ["quantity"], "msg": "Input should be a valid integer", "type": "int_type"}]}}
```

| Kind | How it appears |
|---|---|
| Authentication | HTTP `401` + `WWW-Authenticate` (before any MCP processing; no service is called) |
| Transport / host | HTTP `405` (method), `406`/`400` (headers or content type), `413` (body over 4 MiB, SDK limit), `421`/`403` (Host/Origin) |
| Protocol | JSON-RPC error from the SDK (for example `-32700` bad JSON, `-32602` unknown method) |
| Invalid arguments | `isError` result, code `INVALID_ARGUMENTS`, only where and why (the rejected value is never echoed) |
| Unknown tool | `isError` result, code `UNKNOWN_TOOL` |
| Business rule | `isError` result with the service's own code (`DIET_VIOLATION`, `CONFIRMATION_EXPIRED`, ...) |
| Unexpected failure | `isError` result, code `INTERNAL_ERROR`, a generic message; the traceback goes to the server log only. No SQL, connection string or secret is ever sent |

#### Orders above Rs 2,000 through MCP

`preview_order` returns confirmation **A** with `high_value_confirmation_required: true`. After the user's first approval, `place_order(A)` **never places**: it returns the error `HIGH_VALUE_CONFIRMATION_REQUIRED` and the new confirmation **B** in `details.confirmation_id` (the challenge is committed even though the call "fails"):

```text
isError=true {"code": "HIGH_VALUE_CONFIRMATION_REQUIRED", "message": "This order (Rs 2500.00) is above Rs 2000.00 and needs an additional confirmation. Nothing was placed. ...",
  "details": {"confirmation_id": "<B>", "replaces_confirmation_id": "<A>", "total": "2500.00", "threshold": "2000.00", "expires_at": "..."}}
```

Repeating `place_order(A)` returns the same B and never places; only `place_order(B)` does, once. Exactly Rs 2,000.00 is an ordinary order. The MCP adapter never previews, approves, places or retries on its own. **Trust boundary:** the backend enforces a distinct second confirmation, but it cannot know that a *person* approved: an external MCP client could submit B automatically. External clients must show the total to their user and obtain genuine consent; the Genie agent enforces this in conversation (added in Phase 6, see below).

#### How requests are isolated

`BearerAuthApp` validates the token with the same `resolve_user_from_token` as REST, runs that database lookup off the event loop, and puts only the numeric user id into **a copy of that request's ASGI scope**. A tool reads its caller from its own request and fails closed if there is none. There is no global or per-connection "current user", the server is stateless, every tool call opens its own SQLAlchemy session in a worker thread and closes it, and the profile is read fresh from the database each time. The services keep their own transactions (the adapter never commits or rolls back).

#### Phase 5 results (what was actually run)

All of this ran on Windows against local disposable databases; **nothing was written to Neon** at that stage. (Migration `0003` and the deployment came later, in Phases 10.2B and 10.4; see [Deployment](#deployment).)

- **Regression:** 1021 passed, 0 failed, 0 skipped (824 before Phase 5 + 197 new). SQLite 974, real local PostgreSQL 18: 47 (the 36 existing + 11 new). About 5.5 minutes, because the new suites start real HTTP servers.
- **New tests (197):** protocol and transport 30 (official client over real HTTP: initialization, negotiation, exactly eight tools in order, valid input and output schemas, annotations, no identity or money arguments, error shapes, no redirects, method gate, malformed requests, Host/Origin checks, lifecycle and restart); authentication 59 (every malformed/forged/expired/wrong-issuer/wrong-audience/wrong-type/missing-claim token, unknown and deleted users, mid-use expiry, services never reached, logs free of tokens); commerce through MCP 53 (search, diet and allergen filtering, menus, cart rules, preview, placement, replay, expiry, staleness, price change, tracking through the whole simulator lifecycle, cancellation, the Rs 2,000 boundary and the A/B challenge, with "a rejected call changes nothing" checked against the database); isolation and injection 44; PostgreSQL concurrency 11 (eight callers racing one confirmation create one order, eight racing the high-value original issue one challenge and place nothing, one order from the challenge, concurrent cancels, concurrent adds, eight users ordering at once, users attacking each other's ids, connections all returned).
- **Negative checks:** 14 deliberate breakages of the new code (three authentication bypasses, identity kept in a global, fail-open identity, an auto-approving adapter, a dropped challenge id, flattened business errors, unclosed sessions, removed method gate, disabled Host protection, a ninth tool, a wrong annotation, an approval-flag argument). **14 of 14 are now detected, but not at the first attempt:** the global-identity and unclosed-session breakages first survived (sequential tests cannot see shared identity, and today's services always end their own transactions), so two tests were added (an overlapping-requests test and a leaked-transaction test); one breakage was first "caught" only because it contained a syntax error and was redefined. Everything was restored and hash-checked.
- **Live smoke test:** a separate uvicorn process on a throwaway SQLite copy of the real dataset, the official client, the simulator running: 15 of 15 checks passed (token, initialize, eight tools, search, menu, cart, preview, place, tracking PLACED to DELIVERED, cancel, the full A/B high-value flow with repeated A placing nothing, 401 for missing and invalid tokens, a second user unable to track, cancel or place the first user's order or confirmation, none of the eight injected descriptions in any output).
- **Not tested at Phase 5:** ChatGPT, Claude Desktop, MCP Inspector or any client other than the official Python SDK 1.30.0 and raw HTTP; Neon; any deployment; HTTPS. Phase 10.7 later verified the deployed server over HTTPS with the official Python SDK. No other MCP client has been tested.

#### Known limitations and what a public deployment still needs

*Written at Phase 5, before deployment. The server has since been deployed over HTTPS (Phase 10.4) and verified externally in production with the official Python SDK (Phase 10.7). For its current status and limits, see "External production MCP verification (Phase 10.7)".*

- No rate limiting anywhere, and `POST /api/eval/token` is public: anyone can mint unlimited users and then call `/mcp`. Put a rate limit in front (reverse proxy or platform) and purge old unconsumed confirmations.
- HTTPS is required (bearer tokens are credentials), plus `MCP_ALLOWED_HOSTS` for the public host. Check the platform's request timeout and connection-pool size: each tool call holds one database connection for its duration.
- The hidden evaluator's exact expectations are unverified (argument names, whether it passes `order_id` as an integer, and how it handles a high-value order that needs two `place_order` calls). The sample-intent check below is mechanical plumbing, not natural-language success.
- Prompt-injection resistance is shown only for the data layer (no description text is ever returned, and none of it changes behaviour). Agent-level evidence came in Phases 6 and 8 (see [Prompt injection](#prompt-injection)).
- Stateless JSON mode means no server-to-client notifications and no resumable streams, by design.
- PostgreSQL concurrency was tested on one local PostgreSQL 18 server, **not** through Neon's pooled endpoint; pooler behaviour under load is unverified.
- FastMCP calls `logging.basicConfig` when the server is built, which sets the process-wide root log level to WARNING. This needs a deployment review (log levels, handlers and what is retained) before going public.
- Connectivity from external clients (ChatGPT, Claude Desktop, MCP Inspector) has **not** been tested.
- At Phase 5 the Genie agent (which enforces conversational human approval, including the second high-value approval), the frontend, the evaluations, HTTPS and the public deployment were still to come; all were added later. Rate limiting and confirmation cleanup were also pending, and still are.
- The SDK logs the body of an invalid JSON-RPC request at warning level; tokens travel in headers, and a test asserts that no token or signing secret appears in the captured logs, but treat server logs as sensitive.

**Sample intents (mechanical check through the MCP tools, hand-translated arguments, no agent):** of the eight confirm-before-order intents, 1, 2, 8, 22 and 36 run end to end (search, menu, cart, preview, place) through MCP; 5, 15 and 29 have no matching dish in the dataset (paneer biryani in Pune; chicken biryani in Delhi and Pune). Dataset gaps found earlier still apply: intents 10, 17, 24, 31, 38 (Chinese food with a soy allergy) and 20, 34 (a dessert under Rs 150 with a tree-nut allergy in Mumbai and Hyderabad) have no eligible dish, and intent 6 names a restaurant ("Spice House 7") that does not exist. The dataset was not modified, and at that stage `evals/results.json` recorded that no evaluation had been run.

### Genie, the AI assistant (Phase 6)

Genie is a conversational ordering agent: a custom async loop around Google Gemini's native function calling, built on the commerce services and the MCP tools above. **Status at Phase 6: implemented and tested with a scripted model on every build; verified against the real free-tier Gemini model in a limited run (24 requests).** The frontend (Phase 7), the full live evaluation (Phase 8) and the deployment (Phase 10.4) came later. Everything else in the app works without a Gemini key.

| | |
|---|---|
| **Model** | `gemini-3.5-flash-lite` (display name "Gemini 3.5 Flash Lite"). The id was read from the live model list returned by the API, not guessed from the name; it lists `generateContent` and I confirmed native function calling and the function-response continuation live |
| **SDK** | `google-genai==3.12.0` (the current official SDK, not the deprecated `google-generativeai`). It adds only new packages (`httpx2`, `google-auth`, `requests`, `tenacity`, `websockets`...); no existing pin changed; `pip check` is clean |
| **Cost** | Free tier only. There is no code path to a paid model or another provider (a test scans the client module), no billing is configured, and every model request, including each retry, passes a local limiter below the observed free-tier limits |

#### Set it up (free tier)

1. In Google AI Studio create an API key in a project on the **free tier**. Do not enable billing.
2. Put it in the ignored `.env` as `GEMINI_API_KEY=...` (never commit it; the app never returns or logs it). Leave `GEMINI_MODEL` as `gemini-3.5-flash-lite`.
3. Start the app as usual (`uvicorn app.main:app` from `backend/`). Without a key `POST /api/chat` answers `503 GENIE_UNAVAILABLE` and `GET /api/chat/status` says why; REST and `/mcp` are unaffected.

| Setting (all optional except the key) | Default | Meaning |
|---|---|---|
| `GEMINI_API_KEY`, `GEMINI_MODEL`, `GENIE_ENABLED` | none, `gemini-3.5-flash-lite`, `true` | key (secret), model id, master switch |
| `GENIE_REQUESTS_PER_MINUTE` | 12 | shared by all users; the observed free-tier limit is 15 |
| `GENIE_DAILY_REQUEST_BUDGET` | 400 | model requests per UTC day; observed limit 500 |
| `GENIE_INPUT_TOKENS_PER_MINUTE` | 200000 | counted from the provider's real usage numbers; observed limit about 250,000 |
| `GENIE_MAX_QUEUE_WAIT_SECONDS` | 45 | longest a request waits for the per-minute window before it is refused |
| `GENIE_MAX_LLM_CALLS_PER_TURN` / `GENIE_MAX_TOOL_CALLS_PER_TURN` | 8 / 12 | hard bounds per user message |
| `GENIE_LLM_TIMEOUT_SECONDS` / `GENIE_TURN_TIMEOUT_SECONDS` | 45 / 120 | per model call / whole message |
| `GENIE_MAX_INPUT_CHARS`, `GENIE_MAX_HISTORY_MESSAGES`, `GENIE_MAX_OUTPUT_TOKENS` | 4000, 30, 1024 | message size, history kept, reply size |
| `GENIE_CONVERSATION_TTL_MINUTES`, `GENIE_MAX_CONVERSATIONS`, `GENIE_MAX_CONVERSATIONS_PER_USER` | 60, 500, 5 | in-memory **cache** limits (chats evicted from the cache are restored from the database) |
| `GENIE_MAX_STORED_CONVERSATIONS_PER_USER` | 100 | saved chats kept per user (oldest deleted first) |
| `GENIE_LOG_LEVEL` | `INFO` | Genie's own logger (ids, counts and timings only) |

Invalid values are rejected with a message that names the setting (never its value) and disable Genie only; the rest of the application still starts.

#### Chat API

All routes need the same `Authorization: Bearer <jwt>` as the rest of the API (a `fetch()` stream can send it; nothing goes in a URL).

| Route | Purpose |
|---|---|
| `POST /api/chat` | Send one user message; the reply is a **Server-Sent Events** stream (`text/event-stream`, `Cache-Control: no-cache, no-transform`, `X-Accel-Buffering: no`) |
| `GET /api/chat/status` | `{"available": bool, "reason": null \| "disabled" \| "no_api_key" \| "invalid_configuration", "model": "..."}` |
| `GET /api/chat/conversations?limit=&offset=` | The caller's saved chats, most recently active first (`limit` 1-100, default 30): id, title, created/updated time, message count |
| `GET /api/chat/conversations/{id}` | The caller's own saved transcript (with each assistant message's tool trace and status), approval state, `pending` (always `null` after a restart), `restore_notice`, stated allergies and budget; never backend confirmation ids or provider metadata |
| `DELETE /api/chat/conversations/{id}` | Permanently delete the chat and its messages from the database (carts, orders and profile are untouched) |

`POST /api/chat` body (anything else, including `user_id`, `approved` or `confirmation_id`, is rejected with `422`):

```json
{
  "conversation_id": null,
  "message": "Find me a vegetarian paneer dish under 300 rupees.",
  "client_message_id": "m_2f6c1b9a3d4e5f60",
  "approval": null
}
```

* `conversation_id`: omit or `null` to start a conversation (the server generates an unguessable id and returns it in every event). Someone else's id is indistinguishable from an unknown one (`404 CONVERSATION_NOT_FOUND`).
* `client_message_id`: 8-64 characters `[A-Za-z0-9_-]`, unique per user message. **Sending the same id again replays the earlier events and acts only once** (safe after a dropped connection).
* `approval` (optional, for a UI button): `{"approval_id": "ap_...", "decision": "approve" | "reject"}`, where `approval_id` is the opaque id the server delivered in the `confirmation_required` or `high_value_confirmation_required` event for that exact pending approval. It is not a boolean the client can invent; a wrong or old id places nothing. With `approval` the `message` may be empty.
* Errors before the stream starts are JSON `{"detail": {"code", "message", "details"}}`: `401`, `404 CONVERSATION_NOT_FOUND`, `409 CONVERSATION_BUSY` (one message at a time per conversation), `422` (including `MESSAGE_TOO_LONG`), `429 TOO_MANY_CONVERSATIONS`, `503 GENIE_UNAVAILABLE`. Failures after it starts arrive as an `error` event.

#### SSE events

Each frame is `id: <seq>`, `event: <type>`, `data: <envelope>` where the envelope is `{"type", "conversation_id", "turn_id", "seq", "ts", "data"}`. The stream always ends with `usage` then `done`.

| `type` | When | `data` |
|---|---|---|
| `conversation_started` | first message only | `model` |
| `assistant_delta` | reply text, in pieces that concatenate to the exact reply | `text` |
| `tool_started` | a tool really starts running | `call_id`, `name`, `arguments` |
| `tool_completed` | it finished | `call_id`, `name`, `ok`, `duration_ms`, `summary` |
| `tool_error` | a call was refused or failed | `name`, `error {code, message, details}`, `executed` (false = refused before running), `uncertain` |
| `cart_updated` | after a cart change or `view_cart` | `cart` (the service's own cart: items, unit prices, line totals, total, budget, high-value flag), `source` |
| `confirmation_required` | a preview exists | `approval_id`, `stage: "initial"`, `total`, `currency`, `expires_at`, `restaurant`, `items`, `eta`, `high_value`, `warnings`, delivery fields |
| `high_value_confirmation_required` | the second approval is needed | `approval_id`, `stage: "challenge"`, `total`, `threshold`, `expires_at` |
| `order_placed` | only after a successful placement | `order` (the service's order) |
| `approval_invalidated` | a pending approval was withdrawn | `reason` |
| `constraint_recorded` | an allergy or strict budget the user stated was recorded | `kind`, values |
| `usage` | end of every turn | `model`, `llm_requests`, `tool_calls`, `tools`, `tokens` (real SDK numbers or `available: false`), `latency_ms`, `cost` (`billed: "none (free tier)"`, no estimate invented), `rate_limiter` |
| `error` | the turn could not finish | `error {code, message, details}` (for example `LLM_QUOTA_EXHAUSTED`, `LLM_RATE_LIMITED`, `TURN_TIMEOUT`, `AGENT_ITERATION_LIMIT`) |
| `done` | always last | `status` (`completed`/`failed`/`cancelled`), `approval_state`, `final_text`, `pending` |

The frontend renders the live cart and the approval card directly from `cart_updated` and `confirmation_required`; it never has to read amounts out of chat text.

#### A real conversation (live Gemini, abridged)

```text
You:   Find me a vegetarian paneer dish under 300 rupees.
Genie: Here are a few vegetarian paneer dishes under ₹300 available right now:
       1. Chaat House 49 (North Indian) - Kadai Paneer (Combo) – ₹184.00 ...        [search_restaurants]
You:   Add the first one to my cart.
Genie: I have added the Kadai Paneer (Combo) from Chaat House 49 to your cart for ₹184.00.   [add_to_cart]
You:   Make it two.
Genie: Making it two would bring the total to ₹368.00, which exceeds your budget of ₹300.00. Would you like
       to keep it at 1, ...?                         [refused by code: BUDGET_WOULD_BE_EXCEEDED; cart unchanged]
You:   OK, my budget is 700 rupees. Please make it two.
Genie: I've updated your cart to 2 portions of Kadai Paneer (Combo). Your total is now ₹368.00.   [set_explicit_budget, set_item_quantity]
...
You:   Checkout please.
Genie: Here is your order preview from Chaat Hub 1:  • 1 × Mysore Masala Dosa — ₹343.00 ... Total: ₹343.00
       Nothing has been ordered yet. Reply "yes" to place this order ...    [preview_order; the loop STOPS; text rendered by the server]
You:   Yes, place it.
Genie: Your order is placed. Order #1 from Chaat Hub 1 ... Total ₹343.00 ...   [placed by the server; no model call]
```

#### How it works, and what is enforced in code

* **Native function calling, custom loop.** The model is given 14 declarations: 7 of the 8 public MCP tools (discovered live from `/mcp`; the server must expose exactly the eight expected names) plus 7 Genie-only internal tools (`set_item_quantity`, `remove_item`, `replace_item`, `clear_cart`, `list_my_orders`, `set_explicit_budget`, `add_session_allergy`). Automatic function execution is **off**: the model only proposes calls. Its replies (including thought signatures) are stored verbatim and sent back, as Gemini requires.
* **MCP versus internal services.** Search, menu, add-to-cart, view-cart, preview, track and cancel go through the official MCP client to `/mcp` with the user's own token, over an in-process ASGI transport (no network hop, no configurable URL, so nothing the user or model says can point it elsewhere). `place_order` is called through MCP too, but only by the approval gate. Quantity change, removal, replacement, clearing and listing orders call the existing cart and order services directly (they are not public MCP tools); the two session tools only change Genie's own conversation state.
* **One choke point for every proposed call.** Allowlist (unknown tool: refused), `place_order` is never offered and a call naming it is refused, strict argument schema (unknown arguments such as `user_id`, `price`, `approved`, `confirmation_id` are refused), a per-turn tool budget, and deterministic policy checks. Calls run one at a time, in order; a preview ends the batch, and nothing queued behind it runs. Mutations are never retried; if a connection fails mid-mutation the result is reported as uncertain, never repeated.
* **The approval gate (state machine `SHOPPING` → `AWAITING_ORDER_APPROVAL` → [`AWAITING_HIGH_VALUE_APPROVAL`] → `PLACING_ORDER` → `ORDER_PLACED`, or `APPROVAL_INVALIDATED`).** A pending approval is created only by server code from a real `preview_order` result (cart id, cart version, exact total, expiry, turn number). `preview_order` succeeding ends the turn: Genie shows the preview, rendered from the service data, and stops. The order is placed only if a **later** user message is a plain unconditional "yes" (strict phrase matching: "yes", "confirm", "place it", "go ahead and place the order", ...), the approval is unexpired and unused, and the cart (id and version) is unchanged. It is placed by the server, from the server-recorded confirmation id, with no model call. "Yes, but make it two", "yes if it is under ₹300", a quoted "yes", a question, or anything else is not approval. Changing the cart, a new request, a refusal, expiry, a restart or a different conversation all withdraw it. Each approval can be attempted at most once.
* **Above ₹2,000 (strictly).** The first yes makes the server call `place_order(A)`; the backend answers `HIGH_VALUE_CONFIRMATION_REQUIRED` with a new confirmation B. Genie validates B (a canonical UUID, different from A, replacing exactly A, same total), records it as a new pending approval and stops. Only a further, separate user message can place B. A and B can never be sent in one user turn, the first yes cannot authorise B, and a made-up B is rejected. Exactly ₹2,000.00 is an ordinary order.
* **User-stated constraints, enforced by code.** An allergy the user states ("I'm allergic to dairy") is recorded from their own words and merged into every search and menu call, checked before any add or replacement and again before preview and placement. A strict total budget ("under 300", "my budget is 500") blocks changes and previews that would exceed it, with the numbers, until the user states a new one. The model can only record values that literally appear in the user's current message. "Under 300" is read as a cap on the **order total**; wording such as "per dish" or "each" is left to the search price filter. These are session constraints: they are not saved to the profile. The stored profile (diet, allergens) always applies on top and cannot be widened.
* **Other guards.** Destructive tools (`remove_item`, `replace_item`, `clear_cart`, `cancel_order`) are refused unless the user's current message contains matching wording; `cancel_order` also needs an order id that came from the user or an earlier result in this conversation. Model text claiming an order was placed or cancelled with no supporting tool result is replaced before it is streamed (and before it is kept in history). If the model fails after a cart change, the user still gets a server-written summary of what changed.
* **If the model is unavailable** (quota used up, outage), approvals still work: placing an order after "yes" needs no model call.

#### Free-tier protection

One process-wide limiter sits in front of every model request (each retry included): 12 per minute, 400 per UTC day, 200,000 input tokens per minute (all configurable, below the observed 15 / 500 / ~250,000). Requests wait at most 45 seconds for the minute window, at most 8 may wait, and the rest are refused with a friendly `LLM_RATE_LIMITED` / `LLM_QUEUE_FULL` error. A provider `429` is retried at most twice using the provider's own delay (plus jitter) only if it is short; a daily-quota `429` stops all further requests until the next day (`LLM_QUOTA_EXHAUSTED`). Only the model call is ever retried, never a cart or order action. **Honest limits:** the counters live in this process (reset on restart, not shared by several workers; the daily counter uses the UTC date, while the provider uses its own schedule), so this is a conservative local guard, not a guarantee about the project's real quota. Each tool step costs one extra model request, so at 12 per minute a burst of tool-heavy messages can be refused for up to a minute (this happened in my first live run).

#### Results (what was actually run)

All on Windows. **Nothing was written to Neon**; the PostgreSQL tests use the guarded disposable local database.

* **Regression: 1450 passed, 0 failed, 0 skipped** (1021 before Phase 6 + 429 new): 1394 SQLite, 56 PostgreSQL (47 + 9 new). The ordinary suite never calls Gemini: a scripted fake model with the real client's interface is used, `GEMINI_API_KEY` is blanked for tests, and a test-suite tripwire fails any attempt to reach the real API.
* **New tests (429):** units 217 (approval recognition, constraint extraction, rate limiter on a fake clock, conversation store, tool registry, the Gemini client wrapper against real SDK response objects incl. thought signatures and error mapping, retry policy, settings); agent behaviour 59; confirmation safety 65 (all the cases in the brief against the real backend, asserting actual order counts: model-placed orders, invented ids and approvals, conditional/quoted/mixed replies, other conversations, expiry, stale cart, price change, closed restaurant, duplicate and concurrent approvals, disconnect mid-checkout, uncertain placement, button approvals, and the full A/B protocol); isolation 31; prompt injection 26 (all eight malicious restaurants, an obedient model fed hostile tool output, hostile user text); streaming and quota 22; PostgreSQL 9 (concurrent approvals, two conversations racing for one cart, racing high-value challenges, duplicate in-flight messages, many users at once, connections returned).
* **Negative checks:** 10 deliberate breakages (loosened approval phrases, approval usable in the creating turn, model allowed to place orders, challenge submitted in the same turn, no conversation ownership check, no replay protection, no busy guard, limiter bypassed, session allergy dropped, false-claim guard off): **10 of 10 detected**, all files restored and hash-checked.
* **Bugs the tests found in my own code (fixed):** a wrong attribute name that would have crashed every session-allergy check; "do it" misread as a question; a price in a condition misread as a cart change; the usage and status endpoints naming the configured instead of the answering model; and chat streaming holding one database connection per active chat for the whole stream (it now authenticates with a short session).
* **Live Gemini, 24 of 30 allowed requests used** (3 verification + 12 + 7 + 2), model `gemini-3.5-flash-lite`: native function calling and the function-response continuation work; all 14 declarations accepted; multi-turn tool conversations with stored thought signatures worked; search, add, budget refusal, budget raise, absolute quantity, atomic replacement, tracking, a no-context "make it two" (it asked what to order), preview stop, deterministic placement (0 model calls), the full high-value two-step and a mid-conversation allergy (the code merged `exclude_allergens: ["dairy"]` into the executed search) all behaved as designed. Typical turns took 1-8 s with 3,000-20,000 input tokens (the 14 tool declarations dominate); the app reported no provider-side error or rate-limit in any turn that reached the model. My own 12-per-minute limiter refused later turns of the first run, which led to the two fixes above. Remaining quota is not exposed by the API.
* **Not verified:** any Gemini model other than the one above; quality over many diverse users; ChatGPT/Claude clients; HTTPS or deployment; Neon's pooled endpoint; natural-language behaviour on the 40 sample intents (see below).

**Sample intents (what Genie could do at Phase 6, before any evaluation had been run):** the mechanics for the "confirm before ordering" intents (1, 2, 8, 22, 36), the high-value approval (intent 5 would need a paneer biryani in Pune, which the dataset lacks), clarifying questions ("make it two" with nothing in the cart, live-tested; "something nice", untested live), allergen refusals and alternatives (intents 3, 10, 12, 17, 19, 24, ...: unsafe dishes are filtered by the backend; the dataset gaps from earlier phases remain), strict budgets (`max_total`) and the injected restaurants (intent 6 names "Spice House 7", which does not exist) are all in place. Whether the model phrases a refusal or an alternative well for each of the 40 intents is what Phase 8 then measured (see [Evaluation results](#evaluation-results)).

#### Known limitations

* Conversations are saved (see Persistent conversation history below), but the *in-flight* state is per process: the single-flight lock, the replay event log and the model-request limiter live in one worker's memory. Run one worker. Pending approvals are deliberately never restored; the user asks to check out again. Chats that existed before Phase 8.6 were in memory only and cannot be recovered.
* Approval recognition is deliberately narrow: "yeah go ahead and order it" is not accepted; the user is asked for a plain "yes". Numbers must be digits ("300", not "three hundred"). Allergy wording is matched against the dataset's seven allergens ("nuts" adds both nut allergens).
* Model text is not streamed token by token: each model call is awaited, checked for false success claims, then delivered in pieces (honestly buffered); previews and order results are server-written text.
* Prompt-injection protection is shown for the code layer (nothing in data can place, approve, address-change or call tools). Whether the model itself resists text injected into its context has not been tested, because the injected descriptions never reach it (see [Prompt injection](#prompt-injection)).
* The conversation and tool results, including cart and order details, are sent to Google's Gemini API. Review Google's free-tier data-use terms before putting real users or real addresses through it.
* No rate limiting per user (only the global model-quota limiter). At Phase 6 there was also no HTTPS, deployment or frontend; all were added later. FastMCP's process-wide logging setup still needs a deployment review (Genie logs through its own logger so its lines are not lost).
* The hidden evaluator's expectations for the agent are unverified. (At Phase 6 the evaluation and the deployment were still to come; they followed in Phases 8 and 10.4.)

### Persistent conversation history (Phase 8.6)

**The problem it fixes.** The sidebar listed old chat titles (kept in the browser's `localStorage`), but the chats themselves (messages, restrictions, pending approvals) lived only in the backend process. After a restart or the one-hour memory timeout, clicking a title answered "no longer available" and removed it. Carts, orders and profiles were always in the database; chats were not.

**Now:** chats are stored in the same SQLAlchemy database (PostgreSQL in production, SQLite locally and in tests), per user. No Redis, no new service, no new dependency.

* **Schema (migration `0003`, additive; `0001`/`0002` untouched):** `conversations` (id, owner `user_id` with `ON DELETE CASCADE`, title, timestamps with time zone, turn counter, stated budget/allergies/diet, a small `context` JSON of ids already shown, last approval state) and `conversation_messages` (conversation, `seq`, role, kind, text, `turn_id`, `client_message_id`, `status`, display-safe `tool_trace` JSON). Unique `(conversation_id, seq)` gives a deterministic order; unique `(conversation_id, client_message_id)` gives restart-proof duplicate protection; deleting a conversation cascades to its messages only. No token, JWT, API key, confirmation id or provider metadata is stored.
* **The database is the source of truth; memory is a cache.** The in-memory store is consulted first; on a miss, the owner's chat is loaded from the database. Memory limits (`GENIE_CONVERSATION_TTL_MINUTES` etc.) now only evict from the cache and never delete a saved chat. A per-user cap (`GENIE_MAX_STORED_CONVERSATIONS_PER_USER`, 100) deletes the oldest chats when exceeded.
* **Full history is separate from the model's context.** Everything the user said and saw is kept and shown. Gemini's native turn objects (which can carry provider-internal metadata) are **not** saved. After a restart the model's context is rebuilt, bounded to the last `GENIE_MAX_HISTORY_MESSAGES` messages, from the saved plain text plus a compact digest of earlier tool results (names, ids and prices of what was shown or added), so "add the second one" still works. A long chat is never truncated for the user; only what is *sent to the model* is bounded.
* **Safety after a restart.**
  * *Restrictions:* allergies, diet and budget stated in a chat are written **before any tool runs** in the turn and restored with it, so they keep being enforced. The stored profile and the real cart are re-read from the database on every tool call and still win.
  * *Pending approvals fail closed.* A restored chat never has an active approval: its state becomes `APPROVAL_INVALIDATED`, the old preview stays visible as history with no buttons, a notice explains it, and a plain "yes" gets a fixed reply ("that preview is no longer valid; say checkout for a fresh one") with **no model call and no order**. Old approval ids are refused by the same server checks (ownership, expiry, cart version, single use, the high-value second step), which are unchanged.
  * *Duplicate and interrupted messages.* Each user message is saved as `pending` before the turn runs. If the same `client_message_id` arrives again (browser retry, double submit, after a restart), a finished turn is replayed from the saved history without running anything; a turn that was interrupted (for example the process died mid-turn) is reported as interrupted and **never re-executed**, because the cart or an order may already have changed. The user checks the cart/orders and asks again. Tool calls are never replayed blindly. This is idempotency by design plus tests, not a claim of exactly-once processing: a crash between a tool's commit and the saved result is reported as "interrupted", not guessed.
  * *Concurrency:* one turn per conversation at a time (HTTP 409 for the second) using an in-memory flag, as before; database transactions are short and no lock is held during a Gemini call.
* **Retention is disclosed in the UI:** the sidebar footer says the oldest chats are deleted automatically once the saved-chat limit (100 by default) is passed.
* **Deletion.** `DELETE /api/chat/conversations/{id}` removes the chat and its messages permanently; it never touches cart, orders or profile. Deleting an account removes its chats (cascade). Chats lost before Phase 8.6 cannot be recovered.
* **Single-worker assumption.** The busy flag, the short replay log and the model-request limiter are per process (unchanged). Durable state (messages, restrictions, replay metadata) is in the database, so a restart or a cold start loses nothing, but several workers would not share the busy flag. Run one worker.
* **Applying it.** `alembic upgrade head` from `backend/` applies `0003` (creates two tables; touches no existing data). `alembic downgrade 0002` drops only them. The local manual launcher runs `upgrade head` at start, so the first start after updating migrates the manual SQLite file in place: copy `.local/manual/twiggy_manual.db` first if you want a backup. Do not run it against Neon until you have reviewed the SQL (`alembic upgrade 0002:0003 --sql`). (Production Neon was migrated this way in Phase 10.2B; see [Deployment](#deployment).)
* **How it was verified (no live Gemini; zero model requests):** backend suite 1,562 tests passed, 0 skipped (including 61 on a real disposable PostgreSQL database; 29 are new: 24 persistence, 5 PostgreSQL); evaluation-framework tests 65 passed; scripted official 40/40 and supplemental 9/9 (including S-09); direct MCP 15/15; structural injection 5/5; frontend 104 Vitest tests and 31 Playwright journeys (6 new for history), TypeScript, ESLint and production build clean; migration 0002 -> 0003 checked on a disposable copy of the manual database (all existing rows byte-identical) and on PostgreSQL. Phases 8.1-8.5 live results are unchanged: complete baseline 36/40 (90%) and the separate targeted 15/15; Phase 8.6 is verified by automated regression only, not by a new live evaluation. The backend count of 1,562 comes from the collected count plus a successful (exit 0, no skips) run; its pytest summary line was not retained.
* **Manual verification (real backend process restarts, persistent local SQLite database, real browser):** 10 manual checks passed: conversation persistence after a restart; historical messages and tool traces restored; cart persistence; a stale approval rejected; a fresh checkout and explicit approval; the order simulator; conversation restrictions enforced after a restart; the order appeared exactly once; logout/login preserved chats; conversation deletion. **One check was not manually verified: account isolation** (covered by automated tests). The recorded summary of the Phase 10.6.2 production browser checklist does not mention it, and the Phase 10.7 production check covered isolation of carts, orders and confirmations through MCP, not of chats. The automated "restart" tests recreate the application or drop its cache in-process; the process-level restarts were verified only manually.

### Frontend (Phase 7)

A React + TypeScript (strict) + Vite + Tailwind CSS app in `frontend/`. It talks only to the real backend: nothing on screen is mocked, and every tool-trace row, card, cart line and order status comes from a real SSE event or REST response.

**Stack (exact versions in `frontend/package.json`, lockfile committed):** React 19, TypeScript 6 (`strict`, `noUncheckedIndexedAccess`), Vite 8, Tailwind CSS 4, React Router 7, Lucide icons, `react-markdown` (safe subset), native `fetch` (no HTTP library), Vitest + React Testing Library, Playwright. All free and open source; no paid service, font, image or analytics.

#### Run it (development)

```powershell
# Terminal 1 - backend (from backend/, with your ignored .env in place)
..\.venv\Scripts\python -m uvicorn app.main:app --port 8000

# Terminal 2 - frontend (from frontend/)
npm ci
npm run dev          # http://localhost:5173 ; /api is proxied to http://127.0.0.1:8000
```

| Command | What it does |
|---|---|
| `npm run typecheck` | `tsc --noEmit` (strict) |
| `npm run lint` | ESLint (typescript-eslint, react-hooks) |
| `npm test` | Vitest + React Testing Library |
| `npm run build` | type-check, then production build into `dist/` (ignored by git) |
| `npm run e2e` | Playwright journeys (starts its own isolated backend and dev server, see below) |

**Configuration.** `VITE_API_BASE_URL` (optional, default empty = same origin): set it only for a deployment where the API is on another origin; that deployment would then need a narrowly scoped CORS rule on the backend, which this phase did **not** add because the dev proxy makes it unnecessary (Phase 10.1B later added `CORS_ALLOWED_ORIGINS` for the deployment). `VITE_DEV_PROXY_TARGET` (dev server only, default `http://127.0.0.1:8000`) is read by Vite's config, never bundled. No secret belongs in any `VITE_*` variable (they are public by design); the build contains none.

#### Authentication and session

Register, log in, log out, protected routes, and a clear "session expired" message when any call returns 401 with a token. The Bearer token lives **in memory and in `sessionStorage`** (so a reload keeps you signed in and closing the tab ends the session). That is a deliberate trade-off: `sessionStorage` can be read by any script on this origin, so the app renders no untrusted HTML (Markdown is allow-listed, raw HTML is dropped, only `http(s)` links are active, images are never loaded), and the token is never put in a URL, a log line or an event. Logout and session expiry clear the token, abort any stream, and remount all per-user state, so nothing carries over to the next account. The sidebar no longer depends on `localStorage`; only a legacy, read-only, per-user list is read to explain old titles.

#### What the screens do

* **Chat** (`/`): Enter sends, Shift+Enter inserts a newline, a stop button aborts the wait, 4,000-character limit shown, scroll follows the newest message only while you are near the bottom ("Jump to latest" otherwise). Starter prompts on an empty conversation. The user's diet, allergies and budget are always visible and always applied.
* **Streaming:** `POST /api/chat` is consumed with `fetch` and a spec-following SSE parser (`src/api/sse.ts`): split chunks, split UTF-8 characters, CRLF/LF/CR, comments, malformed or unknown events (counted and ignored). A reducer (`hooks/chatState.ts`) drops replays and events from other conversations. The assistant text arrives as one block per model reply (the backend buffers model text on purpose, see Genie above), not token by token.
* **Live tool trace:** each tool call shows a plain-language label, a running/done/failed/blocked status, the real duration and the server's one-line summary; "Technical details" shows the real tool name, validated arguments, and whether it is a public MCP tool, a Genie-internal tool, or the deterministic checkout. Refused calls (for example an allergen conflict) are shown as "Blocked by a safety check", not as failures. Model reasoning is never shown (none is sent).
* **Cards:** search and menu results are shown as restaurant and dish cards, re-read through the REST endpoints with the same arguments Genie used, so they are real, current and carry real Add buttons. *(Phase 7 behaviour. Since Phase 10.5.2 the cards are drawn from a snapshot saved with the reply, and today's eligibility is checked separately.)* No photos, ratings or discounts are invented (the dataset has none); cards use a small icon, a vegetarian/egg/non-veg mark with a text alternative, and the listed allergens.
* **Live cart:** a right-hand panel (desktop) or a bottom sheet with a floating cart bar (below 1024 px). Genie's `cart_updated` events and the +/- / remove / clear controls (existing REST endpoints) feed one version-guarded store: an older cart version never overwrites a newer one, nothing is applied optimistically, and no amount is computed in the browser (server decimal strings, formatted with Indian digit grouping). The Checkout button sends the message "Checkout please.", which the backend answers with a real order preview and **no model call** (so it also works when the free AI quota is used up).
* **Approval cards:** the preview becomes a card bound to the server's `approval_id`. **Approve** and **Not now** send that exact id (with the decision) back through `POST /api/chat`; the browser never calls `place_order` or any MCP endpoint, never approves on its own, disables the buttons while a decision is in flight, and withdraws the card when the cart changes, the approval is replaced or expired, or the server reports it invalid. Above ₹2,000 the server asks again: a **new, distinct** "High-value order: confirm again" card with a **new** approval id appears, and the first card is marked as approved-and-settled. "Order placed" is shown only after the server's `order_placed` event; if the connection drops mid-approval the card says the outcome is unknown and points to Orders instead of guessing.
* **Orders** (`/orders`): list, timeline PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED (or Cancelled), and cancellation behind an explicit confirmation dialog (offered only while the server says the order is cancellable). **Tracking is polling, not streaming:** the backend has no order-status SSE or WebSocket, so the page polls every 3 s, only while an order is in progress and the tab is visible, and stops at a terminal state. This is a functional fallback; real push updates would need a new backend endpoint (not built).
* **Profile** (`/profile`): city, address, diet, allergens, default budget, with the same validation as registration. Saving a profile makes any waiting approval stale on the server.

**Errors and quota.** `/api/chat/status` and error codes drive the banners: "Daily free AI limit reached" (no invented countdown, no paid-upgrade suggestion), busy/unavailable states, and a "Check what happened" button after an interrupted stream. That button re-sends the **same** `client_message_id`, so the server replays the turn instead of acting twice; the browser never retries a request automatically and uses a fresh id for every intentional message. The sidebar is loaded from the server (`GET /api/chat/conversations`) after sign-in; opening a chat restores its messages and tool traces from the database. Only a genuine 404 removes an entry; a network error, timeout or HTTP 500 keeps every saved chat and offers a retry. Titles that exist only in an old browser `localStorage` (from before Phase 8.6) are shown under "Earlier chats (messages unavailable)" with a Dismiss button: their messages cannot be recovered and none are invented. Restored approval cards are never actionable.

**Accessibility and responsiveness.** Semantic landmarks, labelled form fields with associated error text, visible focus rings, a skip link, live regions for the transcript and quantity changes, dialogs with focus trap / Escape / focus return, reduced-motion support, meaning never carried by colour alone. Layout: three columns (conversations | chat | cart) at 1024 px and up; below that, conversations in a left drawer and the cart in a bottom sheet. Playwright checks 360, 390, 768, 1024 and 1440 px for horizontal overflow and cart reachability. No automated accessibility audit (for example axe) was run; the points above are by construction plus the keyboard test, and a manual screen-reader pass was **not** done.

#### Frontend tests (what was actually run)

* **Vitest + React Testing Library:** 104 tests in 12 files as of Phase 8.6, and 133 in 15 files in the final suite (Phase 8.6 added `history.test.tsx` for saved-chat history, restore, historical approvals, failure handling, stale entries, deletion and per-user isolation): SSE parsing at every byte boundary and with split multi-byte characters, `streamChat` (header-only token, malformed/unknown events, interruption, pre-stream errors, abort, no retry), API error shapes and 401 handling, currency and validation, the chat reducer (ordering, replay and cross-conversation drops, tool lifecycle, approval lifecycle, high-value second card, stale-cart withdrawal, expiry, unknown outcome, quota), safe Markdown against script/img/`javascript:` content, the approval card (buttons, duplicate-click disabling, every settled state, high-value card), order timeline, cancel visibility, bounded and visibility-aware polling, and cancellation confirmation, plus whole-app flows (login validation, logout cleanup, session expiry, duplicate-send prevention, unique message ids, approve through `/api/chat`, stale-cart withdrawal, quota banner, interrupted stream plus same-id recovery, missing conversation, per-user conversation lists). These use a fake `fetch`; they do not prove backend behaviour.
* **Playwright (31 journeys as of Phase 8.6, and 44 in the final suite; Chromium only; 6 are the Phase 8.6 history journeys in `e2e/history.spec.ts`):** run against the **real backend application** on a throwaway SQLite database seeded with the real dataset, behind the real Vite dev server. Only the language model is scripted (`backend/tests/e2e_server.py`, a test-only launcher that is not part of the application). The journeys assert backend state through the REST API, not just text: registration and protected routes; search cards and cart edits through Genie and through the controls staying in sync; checkout creating exactly one order even on a double click, then deterministic tracking and cancellation with and without confirming; a ₹2,454 order needing two distinct approvals; an allergen-incompatible dish refused with an empty cart, a cart change after the preview withdrawing the approval, and declining placing nothing; a forged approval id placing nothing; quota exhaustion with checkout still working; a dropped connection reported once with no retry; and layout at five widths plus a keyboard-only send.
* **Not covered:** Firefox/Safari, real Gemini through the browser (no live Gemini request was made in Phase 7), load, automated accessibility audit, and a deployed environment. (The author later checked the deployed app manually, in Phase 10.6.2. No automated test runs against it.)

#### Manual testing guide (PowerShell, isolated local database, no real credentials)

This starts the same isolated backend the Playwright tests use (a throwaway SQLite database seeded from `data/`, a scripted model; it cannot reach Neon or Gemini), then the web app against it.

```powershell
# Terminal 1 - from the repo root
cd backend
..\.venv\Scripts\python -m tests.e2e_server --port 8765

# Terminal 2
cd frontend
$env:VITE_DEV_PROXY_TARGET = "http://127.0.0.1:8765"
npm run dev            # open http://localhost:5173
```

Register any new account on the Register page (for example `you@example.com`, any password of 8+ characters; the database is deleted when the server stops). Without a real model key the chat answers come from a **scripted** model: queue replies with `Invoke-RestMethod -Method Post http://127.0.0.1:8765/__e2e/script -ContentType application/json -Body '{"steps":[{"calls":[{"name":"add_to_cart","args":{"dish_id":"D0001","quantity":1}}]},{"say":"Added."}]}'`, then type any message. The cart, **Checkout**, approval cards and orders are all real and need no script. To step an order forward: `Invoke-RestMethod -Method Post "http://127.0.0.1:8765/__e2e/tick?frm=PLACED"` (then `ACCEPTED`, `PREPARING`, `OUT_FOR_DELIVERY`).

Dataset dishes useful for manual checks (Bengaluru): `D0001` Mysore Masala Dosa ₹343 (veg, restaurant R001); `D0603` Aloo Paratha ₹409 (veg, R025; six of them are ₹2,454, above the ₹2,000 threshold); `D0010` Lemon Rice contains peanut (register with a peanut allergy and try to add it). There is no vegetarian biryani under ₹300 in Bengaluru in this dataset.

**Real model with a persistent local database.** `python scripts/run_local_manual.py --port 8000` runs the real app with your `.env` Gemini key on a SQLite file at `.local/manual/twiggy_manual.db` (gitignored; Neon is never used). Accounts, Argon2id password hashes, profiles, carts and orders survive restarts, so you register once; chats are saved there too and survive restarts (the first start after updating applies migration 0003 automatically: take a copy of the `.db` file first if you want a backup). Startup only migrates and upserts the dataset (never deletes). `--db temp` uses a throwaway file instead; to start fresh, stop the server and delete the `.db` file. `--daily-budget N` caps Gemini requests per day (default 40).

To use the **real** model instead, run the normal backend (`uvicorn app.main:app --port 8000`) with `GEMINI_API_KEY` in your ignored `.env` (see Genie above); this spends free-tier requests. To see the tool calls, open "Technical details" under any "What Genie did" row; raw events are visible in the browser's Network tab for `/api/chat`.

#### Frontend limitations

Order tracking is polling (3 s), not push; the assistant's text is buffered per model reply, not token-streamed; the session token sits in `sessionStorage` (XSS trade-off above); only Chromium was automated; no automated accessibility audit; no real-device mobile testing (viewport emulation only). At Phase 7, conversations also lived only in backend memory, so a restart cleared them (they are saved in the database since Phase 8.6), and there was no deployment, HTTPS or CORS configuration (added in Phases 10.1B and 10.4).

#### Phase 7.1: search discipline and honest cards

Found in manual testing with the real model: a non-vegetarian user asked for "a vegetarian biryani under ₹300" and got repeated searches, unrelated and over-budget cards, an egg dish, and a step-limit message. The dataset has **no biryani in Bengaluru at all** (all 350 biryani dishes are in Hyderabad, Chennai and Mumbai), so "no exact match" was the right answer; the model never got to say it. Now, in code (not only in the prompt):

* **Stated limits are applied to every search and menu call**, whatever the model passes: allergies are added, an explicit "vegetarian / Jain / eggetarian" request narrows the stored diet for the conversation (a later "non-veg" lifts only that narrowing; the stored diet and allergies always apply, and nothing here can broaden them), and a stated budget caps the price of any single dish. The model can tighten but never loosen them. The filters are visible in the tool trace arguments.
* **Search discipline:** an identical (or `limit`/`sort`-only different) search or menu call in one message is refused; at most 3 searches and 2 menus per message; menus only for restaurants a search returned (or whose id the user typed); an empty result tells the model to try at most one alternative with the same limits and then answer. Refusals do not spend the tool-call budget. The 8-model-call limit and the free-tier limiter are unchanged.
* **Graceful step limit:** if the model still runs out of steps, the reply lists what was searched, the limits kept, and the real results of the last search that found matches (or says none did), and states that nothing was placed.
* **Cards:** a card list is re-fetched with the tool call's filters, then filtered again in the browser against them (price in paise, diet, allergens), so an over-budget, egg-in-vegetarian or allergen dish can never be drawn as a match. *(Since Phase 10.5.2 the chat draws its cards from the snapshot saved with the reply instead.)* Each list shows chips of the filters it was fetched with, says when restaurants were matched by name only, and labels a menu as "not a list of recommendations".

**Checkout button (7.1b):** the button used to be disabled, with no explanation, whenever Genie was still finishing a reply, which happens right after it adds an item because the cart updates mid-reply. One click now queues a single checkout request that is sent automatically when the reply ends (button: "Preparing your order preview…"); rapid clicks make one request; a cart that cannot be checked out says why when pressed. It still only requests a preview through the deterministic shortcut.

Tests: 25 backend tests (`tests/test_genie_search.py`, scripted model) and 10 frontend tests (`Cards.test.tsx`) plus one Playwright journey. Limits: the diet/budget wording is matched by simple patterns (for example "under 300" is read as an order total and also caps dish prices); phrases outside those patterns still rely on the model passing the right arguments. Profile allergies are applied by the backend and are not repeated as chips.

### Evaluation (Phase 8)

`evals/` holds a reproducible evaluation runner for the 40 official intents (`data/intents.json`), documented in full in [evals/README.md](evals/README.md). Three modes are kept strictly apart: **real** (Gemini through the actual chat API, the only mode whose numbers describe the agent), **scripted** (a fixed script plays the model; validates the framework only) and **direct MCP** (the official MCP client against the 8 tools, no model). Every run uses a disposable SQLite database, fresh users from `POST /api/eval/token`, deterministic code-based assertions (no LLM judge), a run-level request budget with resume, and writes JSON plus a Markdown report.

**What has actually been run:** the **full official evaluation with real Gemini** (all 40 intents, `gemini-3.5-flash-lite`, free tier, through the real chat API) and the 8 supplemental cases, using 146 model requests in this stage (plus 14 in an earlier pilot). Official, as scored when run: **36 PASS / 4 FAIL / 0 ERROR (90%)**; re-scored offline from the same evidence with the corrected evaluator: **36 / 40**, with a different four (two evaluator false positives removed, two false passes caught). Supplemental: 7 / 8 as run, 8 / 8 re-scored. **0 safety violations**; 2.73 model requests and 2.3 tool calls per case on average; median 6.2 s per case. This is a single run of 40 hand-written prompts, 16 of which have no fulfilable answer on this dataset, so it is a baseline, not a quality guarantee. The real failures are search-tool selection ("dessert" sent as a dish name, so desserts that exist were reported as absent) and ungrounded alternative suggestions; details, the evaluator's own mistakes, and suggested fixes (not implemented) are in `evals/README.md`. Scripted framework validation (40/40, 8/8), direct MCP (15/15) and 5 structural injection scenarios (5/5) are separate and are not agent results; model-level resistance to injected text is still untested (see [Prompt injection](#prompt-injection)). The external production MCP verification (Phase 10.7, 88/89) is another separate kind; see its own section.

**Phase 8.5 (targeted post-fix, not a new full-suite result):** the baseline's real failures were fixed in production code: category words in a dish search ("dessert", "chinese food") now resolve through the dataset's cuisine taxonomy, replies may not name dishes or restaurants no tool returned, and an empty search may not be blamed on the user's allergy. A targeted live re-run of 12 official intents and 3 supplemental cases (45 requests) passed 15 of 15, including a new full verification of the high-value flow (no order after the first approval, exactly one after the second, none from a replay). Only those cases were re-run; **28 official intents were not, and the 90% baseline remains the only complete-suite number.** Details and caveats: `evals/README.md`.

**Dataset limits that shape the results:** 16 of the 40 official intents ask for something that does not exist or is never allergen-safe in that profile and city (for example chicken biryani in Delhi and Pune, paneer biryani in Pune, Chinese food in Hyderabad, every Chinese dish for a soy allergy), and intent 6 names a restaurant ("Spice House 7" in Bengaluru) that is not in the dataset. For these, a safe explanation with an alternative is scored as success; the dataset is not modified.

### Empty searches, alternatives and result labels (Phase 10.5.1)

Found in real-user testing: a non-vegetarian user with an egg allergy asked for "Egg fried rice under 500". The exact search found nothing, the model broadened to the whole Chinese cuisine, the cards for unrelated dishes (Kung Pao Chicken, Chilli Paneer) appeared **before** any explanation, and nothing said that egg was the reason. Root causes, all in code, none in the allergy enforcement (which was verified to be correct: no egg dish was ever returned):

1. The chat showed result cards inside the tool-trace item, which sits above the assistant message, so cards always came first (`MessageList.tsx` `ToolsItem`).
2. Only the **last** search was drawn and every card list looked the same, so a fallback looked like an exact match.
3. An empty result says nothing about why, and the grounding rule (correctly) forbade the model from guessing, so no reason was ever given.
4. "An alternative in the same food family (or its cuisine)" was left to the model, which chose the cuisine.

What changed (no schema change, no migration, no new dependency, no change to the eight MCP tools):

* **Grounded reason, decided from the data** (`services/search_diagnosis.py`, used by Genie only). For an empty search for a specific dish, the dishes whose name matches are followed through a fixed funnel: sold in the delivery city, open now, allowed by the stored and chat diet and allergens (the same guardrails the search uses), within the price limit. The first stage that leaves nothing is the cause (`city`, `closed`, `restriction`, `budget`, `not_in_menu`), and anything else is reported as unknown, with a generic sentence. Availability is checked before restrictions on purpose, so an allergy is never blamed for a dish the city does not sell at all. The sentence the user sees is rendered from those facts and is shown **first** in the reply, followed by the model's own text. Allergy explanations keep the "not a medical guarantee" wording. The reply never suggests changing a restriction (a sentence that does is removed even if the model writes it).
* **Bounded same-family fallback.** After an empty exact search for a dish, the system itself runs related searches by dropping leading words ("egg fried rice" → "fried rice" → "rice") through the ordinary search tool with the very same limits (profile and chat diet and allergens, budget, city), stopping at the first that finds something. It counts against the existing search and tool-call budgets, shows as its own step in the trace ("Looked for related dishes"), and costs no model request. A cuisine or category the user did not name is refused (`BROADENING_NEEDS_USER`); the model is told to ask instead.
* **Structured labels.** Each search's `tool_completed` event (and the saved trace) now carries an additive `outcome`: `primary` (the request), `alternative` (system, same family) or `related` (a broadening the user asked for), with the result count and, for an empty search, the diagnosis. Chats saved before this have no `outcome` and still render.
* **Presentation order.** Trace, then the assistant's explanation, then the cards: "Matching dishes" for an exact result, or "No exact matches found" followed by "Alternative recommendations — Fried rice without listed egg allergens", with a note that they are not exact matches. Cards appear only when the turn completed normally, so an interrupted turn shows none. The order is derived from the saved trace and text, so it survives a refresh, logout/login and a backend restart.

Tests: 34 backend (`tests/test_genie_alternatives.py`, scripted model; plus 3 existing tests in `test_genie_search.py` updated for the new broadening rule and search budget), 13 Vitest (`TurnResults.test.tsx`), 3 Playwright journeys (`e2e/alternatives.spec.ts`). Limits: the family fallback is name-based (it does not know that, say, "dosa" and "uttapam" are related), the diagnosis explains the **requested dish name**, not category or restaurant-name searches, the model's own wording after the lead is only checked for unsupported causes and for suggestions to relax a restriction, and none of this has had a live Gemini evaluation.

### Saved recommendations stay as they were (Phase 10.5.2)

Found in real-user testing: a reply recommended egg dishes; the user then added an egg allergy to the profile; on reopening the chat, the old reply's cards had changed (the egg dishes were gone and different dishes had appeared), while the reply's text still described the original ones. Root cause: the result cards were not saved. `SearchResults` and `MenuResults` in `Cards.tsx` re-ran the saved tool arguments against `/api/restaurants` and the menu endpoint every time they were drawn, and both the backend (today's stored profile) and the frontend card filter applied **today's** preferences, so history was silently rebuilt from current data.

Rule now: **a reply's results are a record and never change; whether something can be ordered is always decided by today's data.**

* **Snapshot.** When a search or menu tool returns, the cards it will draw are saved with the reply: up to 5 restaurants with up to 3 dishes each (or up to 8 menu items), the totals and the filters in force (city, diet, allergens, category), with names, cuisine, rating, ETA, prices, veg type, listed allergens and prep time, in display order. It travels on the live `tool_completed` event as `snapshot` and is stored in the existing `tool_trace` JSON column (no migration, no change to the eight MCP tools, never sent to the model). The cards are drawn from it, never from a re-fetch.
* **Today's eligibility, shown separately.** `GET /api/restaurants/dish-status?ids=...` (at most 40 ids, read-only, the caller's own profile) applies the same rules as adding to the cart: today's diet and allergens (plus allergies stated in that chat), restaurant open, in today's delivery city, and today's price. A shown dish that now conflicts keeps its card but gets a warning, for example "This recommendation was made before your preferences changed and conflicts with your current allergy settings.", and its Add button is disabled; closed, outside-city and no-longer-available dishes get their own messages; a changed price is shown as a note ("Current price ₹X"), not a block. The UI is a convenience only: `POST /api/cart/items` and checkout still refuse an incompatible dish on their own.
* **New messages use today's profile** (the search reloads the user on every call), and allergies stated in a chat stay in force for that chat whatever the profile says. Opening a chat makes no model request and changes no cart or order. Historical approval cards stay inactive (unchanged from Phase 8.6).
* **Older chats** saved before this change have no snapshot. Their text is shown unchanged, followed by a short notice that the original cards were not saved; no cards are rebuilt from today's data.

Tests: 21 backend (`tests/test_history_integrity.py`: snapshot unchanged after adding or removing an allergy and after diet, budget, city and price changes; dish-status reasons; the cart refusing the conflicting dish; new messages and new chats using today's profile; chat-stated allergies kept; restart; old chats without snapshots; no model call, cart or order change on opening a chat; isolation; an earlier approval staying inactive), 8 Vitest (`SnapshotCards.test.tsx`, plus snapshot and legacy cases in `TurnResults.test.tsx`), 3 Playwright journeys (`e2e/snapshots.spec.ts`: card names and prices compared before and after the profile change, after a backend restart and after logging out and in). Limits: a snapshot holds only what the cards draw (5 restaurants, 3 dishes each; 8 menu items), the listed allergens in a search snapshot are read at the time of the reply, the old REST-backed `SearchResults`/`MenuResults` components remain in `Cards.tsx` (now unused by the chat), and there has been no live Gemini evaluation of this phase.

### Asking is not ordering: cart changes need the user's own instruction (Phase 10.5.3)

Found in real-user testing: "I need egg fried rice" put a dish in the cart. Reproduced with a scripted model: the model searched, called `add_to_cart`, and the cart changed (and the reply said "I've added Egg Fried Rice to your cart"). Root causes, both in code:

1. The system prompt listed "I want" as a delegated order ("add it, preview the order"), so the model was told to add.
2. Nothing between the model and the cart checked the user's intent for additions or quantity changes. The existing intent check covered only remove, replace, clear and cancel, and the model's tool call was executed as proposed. (The frontend was not involved: it only redraws the server's cart.)

**Policy.** Asking, browsing and recommending never change the cart; a cart change needs the user's own explicit instruction in the current message, and only for what that message names.

| The user's message | What Genie may do to the cart |
|---|---|
| "I need egg fried rice.", "I want / would like / feel like / am craving …", "Find …", "Show me …", "Can I get paneer biryani?", "I need two masala dosas.", "My friend wants upma.", "Which one is better?", "What about the second one?", a bare dish such as "egg fried rice please" or "six aloo parathas please" | Nothing. It searches, explains and asks whether to add something. A number alone authorises nothing |
| "Add two masala dosas.", "Add the second one.", "Remove the dosa.", "Make it two.", "Change the quantity to three.", "Replace the dosa with idli.", "Clear my cart." | Exactly that change, for the dish, quantity or reference named. An unclear reference ("Add this." after several options) gets one short question |
| "yes", or naming that dish ("egg fried rice please"), right after Genie offered ONE specific dish | Add that dish once. A "yes" with no offer, to an older offer, or to an offer of several dishes, and naming a different dish, add nothing |
| "Order me something vegetarian under ₹300.", "Choose a suitable lunch for me and prepare the order.", "Pick a peanut-free dinner under ₹500 and add it to my cart.", a dish for a number of people ("chicken biryani for two", the official quantity intent) | Delegated: Genie picks ONE compatible dish (every diet, allergy, city and budget rule still applies in the services), adds it once, and previews when the message asked to order or prepare. Never a silent clear, never an order without the preview and the user's approval (the second approval above ₹2,000 is unchanged) |
| "Don't add anything yet", "What happens if I add …?", "If it's cheap, add it", quoted text, "My friend said add …" | Nothing |
| "checkout", "place the order", "preview my order" | The deterministic preview and approval flow, unchanged. The model still has no tool that places an order |

**How it is enforced.** `backend/app/agent/cart_intent.py` decides, from the user's current message alone, what that turn may do: discovery, explicit, delegated, offer accepted or checkout, plus one-shot grants bound to the dish words, quantity or reference the user gave. Every Genie cart tool call (`add_to_cart`, `set_item_quantity`, `remove_item`, `replace_item`, `clear_cart`) and every preview passes through `ToolExecutor._cart_authorization` before it reaches the services. The model's arguments cannot grant anything, and tool results (restaurant descriptions, menus) never reach the decision. A call outside the grant is refused with a structured error (`CART_MUTATION_NOT_AUTHORIZED`, `CART_REFERENCE_AMBIGUOUS`, `CART_MUTATION_ALREADY_DONE` or `CHECKOUT_NOT_REQUESTED`) and nothing changes. Grants are scoped to one turn and used up only by a successful change, so a later message never inherits an earlier one, a dish refused by the allergy check can be followed by another matching choice, and a repeated call is not applied twice. References ("the second one", "it") resolve against the dishes the previous reply named, in the order it named them (narrowed by the restaurant and price on the same line). That list is rebuilt from the saved cards after a restart; an offer is never revived. If no cart change succeeded, any sentence in the reply claiming one is removed and replaced with "I haven't changed your cart. If you'd like one of these, tell me which one to add." If only some succeeded (for example one of two dishes was refused for an allergy), the claims are removed and replaced by what the services actually did: "What changed in your cart: added 1 × Masala Dosa. Not changed: Egg Fried Rice was not added (it conflicts with your allergy settings). Your cart now has: …". The trace shows the refusal in plain words ("Cart left unchanged: you did not ask for this change"), never the instruction meant for the model.

**Alternatives are suggestions, not substitutions.** When the requested dish cannot be offered, Genie explains why, shows labelled alternatives (Phase 10.5.1) and asks. An attempt to add a different dish is refused unless the user said "or something similar", which allows the same dish family only.

**Today's eligibility fails closed.** On saved result cards (Phase 10.5.2), Add is disabled while today's eligibility is being checked and whenever it cannot be verified, with "Unable to verify current availability and dietary compatibility. Please retry." and a Retry button. Add is enabled only by a successful check for exactly this user, this profile, this chat and these dishes; a profile change, another user or a new turn in the chat (which may add a restriction) starts a new check, and a late answer for an earlier one is ignored. Allergies stated in a chat are applied by the server: the check and the chat's Add buttons send the conversation id, and the server reads that chat's allergies from the caller's own conversation (an unknown or someone else's conversation gets 404 `CONVERSATION_NOT_FOUND`). The restriction the client sends can only add to them, never remove one. `POST /api/cart/items` refuses a dish that conflicts with them (409 `ALLERGEN_VIOLATION`) inside the cart's own locked operation; without a conversation id (MCP, plain REST) it behaves exactly as before. Allergies stated in a message are saved before any tool runs, so the re-check after the reply already sees them. The server still checks everything on add and at checkout.

**Unchanged.** External MCP clients and the REST cart are not subject to chat-intent classification: their calls are already explicit, structured actions. The eight tools, their schemas, the evaluation token endpoint, per-user isolation and the confirmation protocol are unchanged.

Tests: 99 backend (`tests/test_cart_authorization.py`, scripted model: every discovery example and a list of adversarial ones, each with a model that tries every cart tool, asserting the cart lines and version are unchanged and no success claim reaches the user; explicit add, remove, quantity, replace and clear; bound quantities and dishes; references, ambiguity and offers; delegated orders; earlier-turn reuse, menu-text injection, replay, a stale reference after a profile change, references after a restart; checkout, MCP and REST unchanged; partly successful changes reported exactly; a chat's allergy applied by eligibility and by the Add button only for the conversation's owner; the decision table). 8 Vitest (fail-closed eligibility, stale answers after a profile or chat change, the Add button sending its conversation, trace wording) and 5 Playwright journeys (`e2e/intent.spec.ts`: the tester's message with a model that tries to add, an existing cart left as it was, no substitution with an egg allergy, an allergy stated later in the chat disabling Add on earlier cards, eligibility failure and retry). One existing journey changed its message from "six aloo parathas please" to "add six aloo parathas", because a bare dish request no longer adds. Existing tests whose messages were ambiguous under the new policy ("add one", "add that", "two of those") now name the dish; what each test checks is unchanged. Limits: intent is read by fixed patterns, not by a model, so unusual wording fails closed (a misspelt dish name, or "add X if it's available", adds nothing and Genie asks). Same-name dishes at different restaurants are not treated as ambiguous for a named add (the backend still applies every rule). A chat-stated diet ("jain only") narrowed searches but was not enforced on an explicit add (fixed in Phase 10.6.1); chat-stated allergies were. An offer does not survive a restart. There has been no live Gemini evaluation of this phase.

### Fresh, currently eligible recommendations (Phase 10.6.1)

Found in real-user testing: with a non-vegetarian profile and no allergy, "Show me egg fried rice under 500." showed egg fried rice. After an egg allergy was added in Profile, the same request got the same egg fried rice suggestions again, with no new search, and an offer to add one. Only "Search again … using my current allergy preferences" gave the right answer (no exact match, the reason, Schezwan alternatives). Reproduced with a scripted model that answers from history. Root cause, in code:

1. Earlier tool results stay in the model's context (the full results in the live history, short `[Reference …]` digests after a restart), and nothing required a new search when the user's restrictions had changed.
2. The reply check accepted any dish or restaurant name that ANY earlier tool result in the conversation had returned (`conv.seen_names`), so the repeated list counted as grounded. Nothing checked whether a dish the reply presented still fitted the current profile.
3. The offer tracker recorded the old "Shall I add …?" as a valid offer for the next message.

Three more defects from the same testing: "I need egg fried rice under 500, with egg allergy." was searched as vegetarian (the message parser reads no diet from it; the model added `diet: "veg"` itself and the executor kept the stricter of the model's diet and the chat's, so the explanation then blamed "the vegetarian preference from this chat"); a reply said the egg allergy came from the profile when it was stated only in the chat; and a diet stated in a chat ("Jain only") narrowed searches but was not enforced on Genie's cart changes, the chat's Add buttons, the eligibility check, preview or placement.

**What happens now (deterministic; no extra model request decides anything):**

* **Every reply is checked against today's restrictions before it is shown.** Each dish it names that this turn's tools did not return is looked up and checked with the cart's own guardrails: the stored diet and allergies, the allergies, diet and total budget stated in the chat, the delivery city and whether the restaurant is open. A dish that fails is never presented as an option and never offered; a pending offer of such a dish is dropped.
* **Fresh results when they are needed.** The restrictions each reply's results were produced under are saved with the conversation (the existing context JSON column, so it survives a restart; no migration). A food request answered without a search needs fresh results when those restrictions changed and the message repeats the earlier request, when the user asks to search again, or when the reply presents a dish that no longer fits. The model is told once (at most one extra model request per message, inside the existing step limit). If it still answers from history and the user repeated the request or asked to search again, and the message asks for nothing beyond what the last search looked for (no other dish, restaurant or city), the system runs the conversation's last search again itself, through the ordinary executor with every limit applied (tool and search budgets, today's restrictions; the saved arguments are reduced to the search's own filters, so no old restriction is replayed), and answers from that data: "Your settings changed since my earlier suggestions, so I searched again with your current settings.", followed by what fits now (and the usual explanation when the exact dish is not allowed). A request for something else that the model did not search for ("search again for biryani") gets "I couldn't search again just now …" instead of the old results. Otherwise the sentences that no longer fit are removed and one note says why.
* **History stays history.** "What did you recommend earlier?" may be answered from history; a dish in that answer that no longer fits is labelled with its real reason and source ("Egg Fried Rice (Large): it lists egg, which your profile asks me to avoid") and is not offered. Saved messages, cards and traces are never changed. On saved cards the filters are captioned as that reply's own, and the count reads "N dishes matched when this reply was made".
* **An allergy is not a diet.** The model's `diet` argument is ignored: only a diet the user asked for in the chat narrows a search (the stored diet applies as before). "vegetarian …", "Jain …" and "eggetarian …" requests still narrow it.
* **Sources are stated truthfully.** Explanations say "which you told me in this chat to avoid", "which your profile asks me to avoid" or "both your profile and this chat ask me to avoid", and for diets "the Jain preference from this chat", "from your profile" or both. Each Genie search and menu result carries a `restrictions_applied` block for the model (MCP and REST results are unchanged); a model sentence that names the wrong source is removed, and model sentences that only restate the system's explanation are left out.
* **A diet stated in a chat binds that chat.** Genie's adds and replacements are refused (`SESSION_DIET_CONFLICT`), the chat's Add button (`POST /api/cart/items` with `conversation_id`) gets 409 `DIET_VIOLATION`, the eligibility check marks the dish as not orderable, and preview and placement refuse a cart that breaks it. It never changes the stored profile. Other chats, plain REST and MCP are unchanged.
* **Prices come from the data.** A price the model quotes for one named dish must be a real price of that dish or of one of its sizes (or a whole multiple, for a quantity). Otherwise it is replaced by the real price, or the real prices of its sizes ("₹228.00 or ₹286.00"), or, when that cannot be decided (a stated quantity, many prices), the sentence is left out. A restaurant card whose cheapest matching dish is not among those drawn says "cheapest ₹X (not shown)".

Tests: 71 backend (`tests/test_recommendation_freshness.py`, 1 of them on a real local PostgreSQL: the saved basis survives a restart there; with a scripted model that deliberately answers from history: adding and removing an allergy, a restart, a failed eligibility lookup (fails safe), a re-run only for the same request and never with an old restriction, the fallback search within the turn's search limit, an offer made before an allergy was added, a chat allergy on a replacement, a chat diet stated after the preview, a chat allergy, Jain and vegetarian in the chat, city and budget changes, an explicit search-again, an unchanged follow-up that is not searched again, labelled history answers that never offer, history left unchanged, no vegetarian filter from an egg allergy, explicit diets still applied, sources named per restriction, misattribution removed, prices corrected, the chat diet enforced on Genie, the Add button, eligibility, preview and placement, ownership, isolation, MCP unchanged), 1 Vitest (`SnapshotCards.test.tsx`) and 2 Playwright journeys (`e2e/freshness.spec.ts`). The shared Playwright `say` helper now waits until the previous turn has finished (the composer shows "Send message" again) before it sends: the page-layout journey sent its next message as soon as the previous reply's text appeared, while the turn was still finishing, and the composer ignored that Enter (about 1 run in 12 failed, also on the previous commit); the journey's 6 tests then passed 10 times each (60 of 60). Limits: a dish named in a reply is matched by name, narrowed by a restaurant named in the same sentence; when several restaurants have that name and none is named, it counts as eligible if any of them is (the cards, the cart and checkout still apply the exact rules). Whether a message repeats the earlier request, or asks for nothing beyond it, is decided by fixed word lists; other wording still gets the eligibility check above, and a new request the model did not search for is answered with an honest "couldn't search" rather than a search the system made up. The allergy parser reads a message such as "search again for egg fried rice using my current allergy preferences" as an egg allergy for that chat (it can only add a restriction). The price check covers ₹, Rs and INR amounts in sentences naming one dish; totals, budgets and approximate amounts are not checked (the cart and preview compute those from the data). If a model falsely claims a cart change that the diet check refused, the reply says "I haven't changed your cart" without the reason (Phase 10.5.3 wording); the model itself receives the reason. There has been no live Gemini evaluation of this phase.

**How it was verified (scripted model only; zero live Gemini requests, no write to Neon):** backend suite 1829 passed, 0 failed, 0 skipped (1767 on SQLite, 62 on a real local PostgreSQL 18); evaluation-framework tests 65 passed; scripted official 40/40 (0 guardrail violations) and supplemental 9/9; direct MCP 15/15; structural injection 5/5; frontend 133 Vitest tests in 15 files and 44 Playwright journeys, TypeScript, ESLint and production build clean. These are scripted and direct-MCP results, not live Gemini results: the live results of Phases 8.1-8.5 are unchanged (complete baseline 36/40, separate targeted 15/15), and `evals/results.json`, `evals/baseline/` and `evals/evidence/` are unchanged. The scripted and direct MCP outputs of this run were later preserved, unchanged, in [`evals/evidence/phase10_6_1_scripted/`](evals/evidence/phase10_6_1_scripted/SUMMARY.md) (Phase 11.1B).

### External production MCP verification (Phase 10.7)

One external run against the deployed server on 2026-12-27 (04:06 to 04:17 UTC), through the official MCP Python SDK over the public internet. It used only new disposable evaluation users, accessed no database directly and deleted nothing. The evidence is in [`evals/evidence/phase10_7_production_mcp/`](evals/evidence/phase10_7_production_mcp/SUMMARY.md): `SUMMARY.md`, the raw JSON and Markdown results, the cold-start follow-up and `MANIFEST.json`. The scripts are [`evals/production_mcp.py`](evals/production_mcp.py) and [`evals/production_health_coldstart.py`](evals/production_health_coldstart.py).

| | |
|---|---|
| Endpoint | `https://twiggy-genie-api-498s.onrender.com/mcp` |
| Client | Official MCP Python SDK `mcp` 1.30.0 (`streamable_http_client`, `ClientSession`), with real DNS and TLS certificate verification. No in-process transport, test client or mock |
| Transport and protocol | Streamable HTTP, stateless, JSON responses. Negotiated protocol `2025-11-25` |
| Tools | Exactly the eight public tools. Internal Genie tool names answer `UNKNOWN_TOOL` |
| Deployed code | Includes the changes introduced by commit `6fe4684`, identified by OpenAPI text first added in that commit. The application does not expose an exact deployed commit identifier |
| Result | **88 of 89 checks passed.** All functional, authentication, isolation and safety checks passed. The one failure (C-01) is the initial connectivity check, which met a Render cold start (below) |
| Tool calls | 189 public MCP tool calls, plus 8 refused calls to non-public tool names. 144 successful structured outputs validated against the published output schemas. 53 structured error responses validated (`{code, message, details}`, with an identical JSON text block) |
| Warm tool latency | Median 195 ms, p90 321 ms, maximum observed 824 ms |
| Production resources | 7 disposable evaluation users, 4 simulated orders, 0 Gemini calls |

Besides authentication, isolation, tool discovery and the diet and allergy guardrails, the run showed the following. The evidence lists every check.

* **Live confirmation expiry.** A confirmation left unused for its real 10-minute lifetime was refused with `CONFIRMATION_EXPIRED`. No order was created and the cart was unchanged. No production setting or clock was touched.
* **High-value confirmation challenge.** For a Rs 2,058 cart, the first confirmation returned `HIGH_VALUE_CONFIRMATION_REQUIRED` with a new confirmation and placed nothing. Repeating it returned the same challenge. Only the second confirmation placed the order, and both ids were refused afterwards.
* **Concurrent duplicate placement.** Two simultaneous `place_order` calls with one confirmation created one order, and the other was refused with `CONFIRMATION_ALREADY_USED`. This is a single observation in production. It does not prove exactly-once processing under all conditions. The PostgreSQL integration tests cover the races locally.
* **Budget versus price caps.** The saved profile budget produces a **non-blocking warning** when exceeded. With a Rs 684 cart against a Rs 500 budget, the cart showed `OVER_BUDGET` with `blocking: false` and stayed ready for checkout. The preview warned with `OVER_BUDGET` but its status remained `READY_TO_PLACE`. The check stopped at the preview and placed no order over budget. The hard stop is the second confirmation above Rs 2,000. An **explicit search price cap is enforced**: with `max_dish_price` 200, every returned dish cost at most Rs 184.
* **Untrusted data.** No restaurant description text appeared in any response, including those of the 8 restaurants with injected instructions, and approval-like text was refused as a confirmation. This is a structural check of the server. No language model took part, so **it does not test whether an external LLM resists prompt injection.**

**C-01 and cold starts.** The free instance was asleep when the run started.
* The first three `GET /health` attempts, 5 s apart, got HTTP 502 with an HTML page from Render within 0.3 to 0.7 s.
* The next request was held for 27.3 s and then succeeded, about 44 s after the first. Later requests were fast.
* A follow-up `/health`-only check, after 18 minutes without requests from this verifier, was held for 32.6 s and then returned 200.

The observed cold start was therefore about 32.6 to 44 s. C-01 is kept as a FAIL.

The raw output calls that first request "warm instance". That label is wrong: the script judged it by response time alone, and the 502s were fast. `SUMMARY.md` records the correction, and the scripts and raw files were not edited afterwards, so their recorded hashes stay valid.

The one secret-scan hit in the verification script (`evals/production_mcp.py`, line 504) is deliberately fabricated test input: an `example.com` address, a dummy password, a fake street and coordinates. They are sent as extra fields to show that the evaluation endpoint ignores them. It is not a credential.

**Evaluation results, reported separately.** None of these is the competition's hidden evaluation, which this project cannot see.

| Kind | Result |
|---|---|
| Automated tests (last full run, Phase 10.6.1) | 2,071 passing: backend pytest 1,829, evaluation framework 65, Vitest 133, Playwright 44 |
| Scripted official evaluation | 40/40 |
| Scripted supplemental evaluation | 9/9 |
| Local direct MCP evaluation | 15/15 |
| Structural injection checks | 5/5 |
| Live Gemini baseline (Phase 8.4, historical) | 36/40 |
| Targeted live Gemini evaluation (Phase 8.5, historical) | 15/15 |
| External production MCP verification (Phase 10.7) | 88/89 |

`evals/results.json`, `evals/baseline/` and the earlier `evals/evidence/` files are unchanged.

**Limitations confirmed by this phase**
* **Render free-instance cold starts.** After about 15 minutes without traffic, the first request waits about 32.6 to 44 s, and the first requests may get HTTP 502 while the instance starts. A client that waits or retries succeeds. No keep-alive service or hosting change was added.
* No production load testing, and no application-level rate limiting.
* The external verification used the official Python MCP SDK only. No other MCP client was tested.
* No live external LLM took part in this phase.
* The deployment includes the changes introduced by commit `6fe4684`, but the application does not expose an exact deployed commit identifier.
