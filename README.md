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
| Automated tests (15, pytest, throwaway SQLite only) | Passing (Phase 1) |
| Commerce API | Not started |
| Authentication and `/api/eval/token` | Not started |
| MCP server and 8 tools | Not started |
| Guardrails | Not started |
| Agent loop and SSE streaming | Not started |
| Frontend | Not started |
| Order simulator | Not started |
| Evaluations | Not run |
| Deployment | Not started |

## Setup

Phase 1 (database) only; API server, frontend and MCP setup will be added later.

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

## Test logins

_Placeholder - test credentials will be documented here once authentication exists._

## AI usage log

| Date | Tool | What it was used for | Human review |
|---|---|---|---|
| 2026-12-22 | Claude Code (Claude Sonnet 5.5) | Phase 0: generated the empty repository scaffold (directories, placeholder modules with docstrings, `.gitignore`, `.env.example`, README, ARCHITECTURE, `evals/results.json` with status `not_run`). No application logic, dependencies or data were created. | To be reviewed by the author |
| 2026-12-22 | Claude Code (Claude Sonnet 5.5) | Phase 1: inspected and validated the dataset; wrote SQLAlchemy models, Alembic migration, seed service/script and 15 tests; ran the migration and seed against the Neon database; updated docs. | To be reviewed by the author |