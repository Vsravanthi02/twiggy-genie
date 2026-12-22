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
| Automated tests (92, pytest, throwaway SQLite only) | 92 passed (15 from Phase 1, 77 added in Phase 1.1B) |
| PostgreSQL integration tests (locking, concurrency, numeric precision) | Planned, not started |
| Commerce API | Not started |
| Authentication and `/api/eval/token` | Not started |
| MCP server and 8 tools | Not started |
| Guardrails | Not started |
| Agent loop and SSE streaming | Not started |
| Frontend | Not started |
| Order simulator | Not started |
| Evaluations | Not run |
| Deployment | Not started |

### Implemented vs not implemented

**Implemented:** database schema (eight application tables, of which only `restaurants` and `dishes` hold data), user-profile columns, cart `version` column, order-confirmation storage, database constraints, Alembic migrations `0001` and `0002`, dataset seeding, and schema and migration tests on SQLite.

**Not implemented:** authentication, the evaluation-token endpoint, cart mutation services, confirmation generation and consumption, guardrails, order placement, PostgreSQL concurrency validation, MCP tools, the Genie agent, the frontend, the order simulator and evaluations. Database persistence alone does not guarantee single-use confirmations under concurrent checkout; that needs the future checkout service and PostgreSQL integration tests.

## Setup

Database layer only; API server, frontend and MCP setup will be added later. Authentication, commerce services, guardrails, MCP tools and checkout are **not implemented** yet; only the database schema for them exists.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r backend\requirements.txt
copy .env.example .env          # then set DATABASE_URL (Neon connection string); never commit .env

cd backend
..\.venv\Scripts\alembic upgrade head          # create tables
cd ..
.venv\Scripts\python scripts\seed_database.py  # load data/ (safe to re-run)
cd backend
..\.venv\Scripts\python -m pytest              # tests use temporary SQLite files, never your real DATABASE_URL
```

The seed validates the dataset first, then upserts restaurants and dishes in a single transaction (all or nothing). Re-running it restores dataset values for those IDs and never deletes other rows.

### Migrations

`alembic upgrade head` applies `0001` then `0002`. Review the SQL first without connecting: `alembic upgrade 0001:0002 --sql`. `0002` refuses to run if `users` or `orders` already contain rows (it adds mandatory columns with no invented defaults). The Neon connection string is a *pooled* endpoint; migration `0002` ran through it without problems. See ARCHITECTURE.md for the full schema, ER diagram and design decisions.

### Testing and its limits

Last run: **92 passed** (`python -m pytest` in `backend/`): 15 from Phase 1 plus 77 added in Phase 1.1B (diets, passwords and eval users, coordinates, budget, cart version, quantities, duplicates, order statuses, totals, snapshots, confirmations, foreign keys, migrations 0001 to 0002 with data preserved, fresh migration, downgrade, model/migration drift, and test-database safety guards).

Unit tests use throwaway SQLite files only. `tests/conftest.py` forces `DATABASE_URL` to SQLite before the app loads and refuses any non-SQLite URL, so Neon is unreachable from the tests. Foreign keys are enabled per test connection with `PRAGMA foreign_keys=ON`. Migrations run with SQLite's default setting (tables are recreated there) and are followed by `PRAGMA foreign_key_check`.

**SQLite cannot prove**: row locking (`FOR UPDATE`), concurrent checkout, single-use confirmation under races, exact `NUMERIC` behaviour, native UUID/JSON types, timezone handling, or PostgreSQL-specific constraint behaviour. None of those are claimed as tested.

### Planned PostgreSQL integration tests (not set up yet)

A dedicated, disposable **local** PostgreSQL database, selected by a `TEST_DATABASE_URL` variable that is used only by tests; never `DATABASE_URL`. Guards will refuse any URL that is not local or that looks like Neon or a pooler. Tests will carry a separate pytest marker (for example `pg`) and be skipped unless `TEST_DATABASE_URL` is set. They will cover concurrent checkout, row locking, single-use confirmation, atomic rollback, numeric precision and PostgreSQL-specific constraints. No cloud resources or Neon branches will be created.

## Test logins

_Placeholder - test credentials will be documented here once authentication exists._

## AI usage log

| Date | Tool | What it was used for | Human review |
|---|---|---|---|
| 2026-12-22 | Claude Code (Claude Sonnet 5.5) | Phase 0: generated the empty repository scaffold (directories, placeholder modules with docstrings, `.gitignore`, `.env.example`, README, ARCHITECTURE, `evals/results.json` with status `not_run`). No application logic, dependencies or data were created. | To be reviewed by the author |
| 2026-12-22 | Claude Code (Claude Sonnet 5.5) | Phase 1: inspected and validated the dataset; wrote SQLAlchemy models, Alembic migration, seed service/script and 15 tests; ran the migration and seed against the Neon database; updated docs. | To be reviewed by the author |
| 2026-12-22 | Claude Code (Claude Sonnet 5.5) | Phase 1.1A: read-only audit of models, migration and live Neon schema against the requirements and the 40 sample intents; produced a gap report and proposed schema. No files or data changed. | Findings and open questions reviewed and answered by the author |
| 2026-12-22 | Claude Code (Claude Sonnet 5.5) | Phase 1.1B: implemented the approved schema reconciliation: updated models, wrote migration `0002`, added 77 tests and a test-database safety guard, applied `0002` to Neon after reviewing the generated PostgreSQL SQL, verified data fidelity, updated docs. No authentication, services, MCP or frontend code was written. | To be reviewed by the author |