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
| Automated tests (425, pytest, throwaway SQLite only) | 425 passed (92 from Phases 1 to 1.1B, 333 added in Phase 2) |
| PostgreSQL integration tests (locking, concurrency, numeric precision) | Planned, not started |
| Commerce API (search, menus, carts, orders) | Not started |
| MCP server and 8 tools | Not started |
| Guardrails | Not started |
| Agent loop and SSE streaming | Not started |
| Frontend | Not started |
| Order simulator | Not started |
| Evaluations | Not run |
| Deployment | Not started |

### Implemented vs not implemented

**Implemented:** the database schema (eight application tables, of which only `restaurants` and `dishes` hold data), Alembic migrations `0001` and `0002`, dataset seeding, registration, password login, Argon2id hashing, JWT bearer authentication, profile retrieval and updates (with cart-version bumping), allergen normalisation of what *users say*, the evaluation-token endpoint, and tests on SQLite.

**Not implemented:** restaurant search and menus, cart endpoints and mutation services, order preview/placement/tracking/cancellation, confirmation generation and consumption, dish-level diet and allergen enforcement (preferences are only stored and validated), guardrails, high-value approval, the order simulator, the `/mcp` server and its 8 tools, the Genie agent, the frontend, PostgreSQL concurrency validation and evaluations. Database persistence alone does not guarantee single-use confirmations under concurrent checkout; that needs the future checkout service and PostgreSQL integration tests.

## Setup

The authentication API runs; the commerce API, MCP server, agent and frontend are **not implemented** yet.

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

### Migrations

`alembic upgrade head` applies `0001` then `0002`. Review the SQL first without connecting: `alembic upgrade 0001:0002 --sql`. `0002` refuses to run if `users` or `orders` already contain rows (it adds mandatory columns with no invented defaults). The Neon connection string is a *pooled* endpoint; migration `0002` ran through it without problems. See ARCHITECTURE.md for the full schema, ER diagram and design decisions.

### Testing and its limits

Last run: **425 passed** in about 70 seconds (`python -m pytest` in `backend/`): 92 from earlier phases (schema constraints, migrations, seeding, safety guards) plus 333 added in Phase 2 (45 allergen, 193 password/JWT/config/dependency/registration/login, 54 profile and cart-version, 41 evaluation-token tests; many are parametrised). A mutation spot-check confirmed the tests fail when cart bumping, stale-coordinate clearing, JWT audience checking, the algorithm allow-list or the eval-login block is removed. The only warning is a Starlette notice that its TestClient prefers a newer HTTP client package.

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