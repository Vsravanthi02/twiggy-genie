# Twiggy Genie

AI-powered food ordering platform built for the India AI Open 2026 Round 2 (AI Engineer Build).
Users order food in natural language; an LLM agent calls typed tools over MCP, and the web app shows the tool calls and a live cart as they happen.

## Components

1. **Twiggy Commerce API** - restaurants, menus, carts, orders and an order-status simulator.
2. **Twiggy MCP Server** - remote Streamable HTTP server with typed tools and per-user bearer authentication.
3. **Genie Web Application** - natural-language ordering, streaming chat, visible tool calls and a live cart panel.

## Technology stack

| Area | Choice |
|---|---|
| Backend | Python, FastAPI |
| Database | PostgreSQL (Neon) |
| ORM / migrations | SQLAlchemy, Alembic |
| Auth | JWT, secure password hashing |
| MCP | Official Python MCP SDK (FastMCP) |
| LLM | Gemini, native tool calling |
| Agent | Custom async tool-calling loop |
| Frontend | React, Vite, TypeScript, Tailwind CSS |
| Streaming | Server-Sent Events |
| Testing | Pytest, Playwright, MCP Inspector |
| Deployment | Vercel and Render (subject to final verification) |

## Repository structure

```text
backend/    FastAPI app (api, auth, models, schemas, services, guardrails, mcp, agent, simulator), migrations, tests
frontend/   React + Vite + TypeScript app (components, pages, hooks, services)
data/       Supplied dataset (120 restaurants, 3,000 dishes, 40 sample intents) - original IDs preserved
scripts/    Utility scripts (seed_database.py)
evals/      Evaluation runner and results
```

## Competition requirements

- Eight MCP tools, names fixed: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`
- `POST /api/eval/token`
- `/mcp` over Streamable HTTP with per-user bearer authentication
- Dataset: 120 restaurants, 3,000 dishes, 40 sample evaluation intents; original dataset IDs preserved

## Dataset

The competition dataset (v1: `restaurants.json/csv`, `dishes.json/csv`, `intents.json` and its own `README.md`) is **not committed** to this repository, because no license or permission to redistribute it was supplied with it. Download the dataset package from the India AI Open 2026 Round 2 (AI Engineer Build) organisers and extract it into `data/` so the files sit at `data/restaurants.json`, `data/dishes.json`, etc. The seed script and the dataset tests expect them there and will fail without them.

## Feature status

| Feature | Status |
|---|---|
| Repository scaffolding | Done (Phase 0) |
| Dataset in `data/` inspected and validated (120 restaurants, 3,000 dishes, 40 intents) | Done (Phase 1) |
| SQLAlchemy models, Alembic migration `0001`, idempotent seed script | Done (Phase 1); applied to Neon, 120 restaurants and 3,000 dishes loaded |
| Schema reconciliation (migration `0002`): user profiles, cart versioning, order lifecycle and snapshots, `order_confirmations` | Done (Phase 1.1B); applied to Neon (schema only, no new data) |
| Authentication: registration, login, Argon2id passwords, JWT bearer auth, `/api/auth/me`, profile updates | Done (Phase 2); tested on SQLite, not deployed |
| Mandatory `POST /api/eval/token` (fresh passwordless evaluation user per call) | Done (Phase 2); tested on SQLite, not deployed |
| Shared allergen normalisation (validates and stores preferences only) | Done (Phase 2) |
| Restaurant search and menus with deterministic diet/allergen rules and ETA | Done (Phase 3); tested on SQLite |
| Cart (add, update, remove, clear, replace), live pricing, budget and high-value flag, versioning | Done (Phase 3); tested on SQLite |
| Order history, tracking, cancellation; background order lifecycle simulator | Done (Phase 3); tested with fixture orders on SQLite. There is no way to create orders yet |
| Automated tests (pytest) | 719 passed, 0 skipped (704 on SQLite, 15 on a real local PostgreSQL 18); 425 from earlier phases, 294 added in Phase 3 |
| PostgreSQL integration tests (locking, concurrency, rollback, exact money, timezones, simulator races) | Done: 15 pass on a disposable local PostgreSQL database, stable over repeated runs. See "PostgreSQL integration tests" below |
| Order preview, confirmations, secure placement, high-value approval | Not started (Phase 4) |
| MCP server and 8 tools | Not started |
| Guardrails | Not started |
| Agent loop and SSE streaming | Not started |
| Frontend | Not started |
| Order simulator | Not started |
| Evaluations | Not run |
| Deployment | Not started |

### Implemented vs not implemented

**Implemented:** the database schema (eight application tables, of which only `restaurants` and `dishes` hold data), Alembic migrations `0001` and `0002`, dataset seeding, authentication and profiles (Phase 2), restaurant search, menus, deterministic diet and allergen checks on search, menus and cart changes, ETA estimation, the cart with live pricing and versioning, order history, tracking and cancellation, the background order simulator, and tests on SQLite.

**Not implemented:** order preview, confirmation issuing and consumption, order placement (there is deliberately no way to create an order through the API), high-value approval, the full guardrail system, the `/mcp` server and its 8 tools, the Genie agent, conversational memory, the frontend, SSE/WebSocket tracking, evaluations, and PostgreSQL tests for the checkout and confirmation-consumption transaction (cart and order concurrency is tested on PostgreSQL; checkout does not exist yet). Database persistence alone does not guarantee single-use confirmations under concurrent checkout; that needs the Phase 4 checkout service and its own PostgreSQL tests.

## Setup

The authentication and commerce APIs run; checkout, the MCP server, agent and frontend are **not implemented** yet. Optional non-secret settings (delivery speed, cart quantity cap, simulator timings) are listed in `.env.example`; set `SIMULATOR_ENABLED=false` to turn the background order simulator off.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r backend\requirements.txt
copy .env.example .env          # then set DATABASE_URL (Neon connection string) and JWT_SECRET_KEY; never commit .env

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

The app refuses to start if `JWT_SECRET_KEY` is missing or weak (under 32 bytes). Auth settings (`ACCESS_TOKEN_EXPIRE_MINUTES`, `EVAL_TOKEN_EXPIRE_MINUTES`, `JWT_ISSUER`, `JWT_AUDIENCE`) have safe defaults listed in `.env.example`. Production traffic must use HTTPS, because bearer tokens are credentials.

The seed validates the dataset first, then upserts restaurants and dishes in a single transaction (all or nothing). Re-running it restores dataset values for those IDs and never deletes other rows.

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

Evaluation users are passwordless (`is_eval = true`, no address or coordinates) and every call creates a new one. They can use the same bearer token everywhere regular users can, and cannot log in with a password. Dietary and allergen preferences are validated and stored only; they are **not yet enforced against dishes**. See ARCHITECTURE.md for the design, security assumptions and the abuse considerations for the public evaluation endpoint.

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

### PostgreSQL integration tests

Concurrency, row locking, rollback, exact `NUMERIC` and timezone behaviour can only be shown on PostgreSQL, so 15 tests (`pytest -m pg`) run against a **disposable local PostgreSQL 18 database**. They are skipped (and reported as skipped, never as passed) when `TEST_DATABASE_URL` is not set.

**Results:** 15 passed, stable across 6 consecutive runs. They cover: eight concurrent first additions creating exactly one cart with no lost updates, concurrent additions of different dishes, concurrent quantity updates, commerce and profile operations waiting on the user-row lock, no deadlock between profile updates and cart additions, rollback that releases its locks, cancellation racing the simulator, several simulator workers performing each transition exactly once, exact decimal money, timezone-aware timestamps, and CHECK, UNIQUE and foreign-key enforcement. Deliberately breaking the version bump, the simulator's conditional update or the lock order makes these tests fail; removing the user-row lock makes three fail.

**One-time setup** (you run it; it asks for the PostgreSQL administrator password with hidden input and never prints any password):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_pg_test_db.ps1
```

It creates a non-superuser role `twiggy_test` with a random password, the database `twiggy_genie_test` owned by that role, the disposable marker comment `twiggy-genie disposable test database`, and appends `TEST_DATABASE_URL` to the ignored `.env`. It stops without changing anything if any of those already exist. Then run `python -m pytest -m pg -rs` from `backend/`.

**Safety:** the tests refuse to run unless the host is local, the database is named exactly `twiggy_genie_test`, it carries the marker, and it is not the production `DATABASE_URL`; only then do they drop and recreate that database's `public` schema, apply the Alembic migrations and seed the dataset. They never read `DATABASE_URL` and cannot reach Neon. Note that by PostgreSQL default the `twiggy_test` role may *connect* to other databases on the same server; the tests never do.

**What these tests do not prove:** the cart-row lock alone is not exercised in isolation (the user-row lock already serialises every cart operation, so the cart lock is defence in depth today); the cancel-versus-simulator outcome is the same either way, so cancellation additionally uses a conditional write that has its own deterministic test; and checkout, which will lock confirmations, does not exist yet.

### Migrations

`alembic upgrade head` applies `0001` then `0002`. Review the SQL first without connecting: `alembic upgrade 0001:0002 --sql`. `0002` refuses to run if `users` or `orders` already contain rows (it adds mandatory columns with no invented defaults). The Neon connection string is a *pooled* endpoint; migration `0002` ran through it without problems. See ARCHITECTURE.md for the full schema, ER diagram and design decisions.

### Testing and its limits

Last run: **719 passed, 0 failed, 0 skipped** in about 80 seconds (`python -m pytest` in `backend/`, with `TEST_DATABASE_URL` set so the 15 PostgreSQL tests run too; without it those 15 are reported as skipped). The 704 SQLite tests are 425 from earlier phases plus 279 added in Phase 3: diet/allergen/pricing rules (63), ETA (32), restaurant search checked against a brute-force computation over the real dataset (45), menus (26), cart (52), orders (26), simulator (17) and the PostgreSQL-test safety guard (17). Commerce tests copy a pre-seeded template database and use signed tokens without password hashing, so only the authentication tests pay the Argon2 cost. Mutation spot-checks (Phase 2 and Phase 3) confirmed the tests fail when cart bumping, stale-coordinate clearing, JWT checks, the single-restaurant rule, the allergen or closed-restaurant checks, order ownership or the high-value boundary are broken. The only warning is a Starlette notice that its TestClient prefers a newer HTTP client package.

Unit tests use throwaway SQLite files only. `tests/conftest.py` forces `DATABASE_URL` to SQLite and `JWT_SECRET_KEY` to a fake test value before the app loads, and refuses any non-SQLite URL, so neither Neon nor the real signing secret is reachable from the tests. Foreign keys are enabled per test connection with `PRAGMA foreign_keys=ON`. Migrations run with SQLite's default setting (tables are recreated there) and are followed by `PRAGMA foreign_key_check`.

**SQLite cannot prove**: row locking (`FOR UPDATE`), concurrent checkout, single-use confirmation under races, exact `NUMERIC` behaviour, native UUID/JSON types, timezone handling, or PostgreSQL-specific constraint behaviour. None of those are claimed as tested.

### Planned PostgreSQL integration tests (not set up yet)

A dedicated, disposable **local** PostgreSQL database, selected by a `TEST_DATABASE_URL` variable that is used only by tests; never `DATABASE_URL`. Guards will refuse any URL that is not local or that looks like Neon or a pooler. Tests will carry a separate pytest marker (for example `pg`) and be skipped unless `TEST_DATABASE_URL` is set. They will cover concurrent checkout, row locking, single-use confirmation, atomic rollback, numeric precision and PostgreSQL-specific constraints. No cloud resources or Neon branches will be created.

## Test logins

There are no shared test accounts and no credentials in this repository. Create a user with `POST /api/auth/register`, or get a throwaway evaluation user with `POST /api/eval/token` (see Authentication API above).

## AI usage log

| Date | Tool | What it was used for | Human review |
|---|---|---|---|
| 2026-12-22 | Claude Code (Claude Sonnet 5.5) | Phase 0: generated the empty repository scaffold (directories, placeholder modules with docstrings, `.gitignore`, `.env.example`, README, ARCHITECTURE, `evals/results.json` with status `not_run`). No application logic, dependencies or data were created. | To be reviewed by the author |
| 2026-12-22 | Claude Code (Claude Sonnet 5.5) | Phase 1: inspected and validated the dataset; wrote SQLAlchemy models, Alembic migration, seed service/script and 15 tests; ran the migration and seed against the Neon database; updated docs. | To be reviewed by the author |
| 2026-12-22 | Claude Code (Claude Sonnet 5.5) | Phase 1.1A: read-only audit of models, migration and live Neon schema against the requirements and the 40 sample intents; produced a gap report and proposed schema. No files or data changed. | Findings and open questions reviewed and answered by the author |
| 2026-12-22 | Claude Code (Claude Sonnet 5.5) | Phase 1.1B: implemented the approved schema reconciliation: updated models, wrote migration `0002`, added 77 tests and a test-database safety guard, applied `0002` to Neon after reviewing the generated PostgreSQL SQL, verified data fidelity, updated docs. No authentication, services, MCP or frontend code was written. | To be reviewed by the author |
| 2026-12-23 | Claude Code (Claude Sonnet 5.5) | Phase 2: implemented Argon2id password hashing, JWT bearer authentication, registration, login, profile endpoints, shared allergen/profile validation, and the mandatory `POST /api/eval/token`; added 333 tests, ran a mutation spot-check, and verified the API end to end against a temporary SQLite database. No schema change, no write to Neon, no commerce, MCP, agent or frontend code. | To be reviewed by the author |
| 2026-12-23 | Claude Code (Claude Sonnet 5.5) | Phase 3: implemented restaurant search, menus, deterministic diet/allergen guardrails, ETA, cart services and endpoints, order history/tracking/cancellation, the order simulator, 15 PostgreSQL integration tests and 278 SQLite tests (the PostgreSQL tests could not run until the follow-up row below); changed the profile-update lock order to user-then-cart; ran mutation checks and a smoke test on a temporary SQLite database; reviewed all 40 sample intents against the services. No schema change, no write to Neon, no order-placement route. | To be reviewed by the author |
| 2026-12-23 | Claude Code (Claude Sonnet 5.5) | Phase 3 PostgreSQL follow-up: wrote `scripts/setup_pg_test_db.ps1` (the author ran it; the assistant never saw any password), fixed its PostgreSQL boolean parsing, ran the 15 PostgreSQL integration tests (all pass, stable), mutation-checked them against real PostgreSQL, fixed a test-hygiene hang, made order cancellation use a conditional write with a deterministic test, and updated the docs with actual results. No write to Neon, Archiva untouched. | To be reviewed by the author |