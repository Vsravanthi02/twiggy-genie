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
scripts/    Utility scripts (seed_database.py, mcp_client_example.py, setup_pg_test_db.ps1)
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
| Order history, tracking, cancellation; background order lifecycle simulator | Done (Phase 3); tested with fixture orders on SQLite. Orders are created only by Phase 4 checkout (below) |
| Automated tests (pytest) | 1021 passed, 0 failed, 0 skipped (974 on SQLite, 47 on a real local PostgreSQL 18); 824 before Phase 5, 197 added in Phase 5 |
| PostgreSQL integration tests (locking, concurrency, rollback, exact money, replay prevention, challenge races, simulator races) | Done: 36 pass on a disposable local PostgreSQL database (15 from Phase 3, 21 for checkout), stable over repeated runs. See "PostgreSQL integration tests" below |
| Order preview, single-use confirmations, atomic checkout, two-confirmation challenge for orders above Rs 2,000, final diet/allergen/price re-validation | Done (Phase 4, hardened in 4.1); tested on SQLite and PostgreSQL. The human-approval trust boundary for external clients is documented below |
| Remote MCP server at `/mcp` (Streamable HTTP, per-user bearer auth) with the 8 typed tools | Done (Phase 5); tested with the official Python MCP client over real HTTP on SQLite and real local PostgreSQL; not deployed, not tested with any other MCP client. See "MCP server (Phase 5)" below |
| Backend guardrails (diet, allergens, availability, prices, confirmations, high-value challenge) | Done (Phases 3, 4, 4.1), enforced by the services behind REST and MCP |
| Agent-level guardrails (LLM input/output checks) | Not started |
| Agent loop and SSE streaming | Not started |
| Frontend | Not started |
| Order simulator | Done (Phase 3); exercised through MCP tracking in Phase 5 |
| Evaluations | Not run |
| Deployment | Not started |

### Implemented vs not implemented

**Implemented:** the database schema (eight application tables, of which only `restaurants` and `dishes` hold data), Alembic migrations `0001` and `0002`, dataset seeding, authentication and profiles, restaurant search, menus, deterministic diet and allergen checks, ETA estimation, the cart with live pricing and versioning, order history, tracking and cancellation, the background order simulator, and (Phase 4) order preview, single-use time-limited confirmations bound to the user and the exact cart version, atomic order placement, a backend-enforced two-confirmation challenge for orders above Rs 2,000 (an identical retry cannot satisfy it), and re-validation of diet, allergens, availability, delivery and prices at placement. Tested on SQLite and on a real local PostgreSQL database; the Phase 4.1 hardening of the high-value step is included. **Phase 5** added the remote MCP server (`/mcp`, Streamable HTTP, Bearer authentication, eight typed tools with structured output and structured errors), reusing those services unchanged.

**Not implemented:** the Genie agent (and with it any proof that a *human* approved an order), conversational memory, the frontend, SSE/WebSocket tracking, agent-level prompt-injection testing, evaluations, deployment (including HTTPS and public-host configuration for `/mcp`) and rate limiting. The backend can enforce the preview-and-confirm protocol but cannot know that a person said yes; see "Checkout API" below.

## Setup

The authentication, commerce and checkout APIs and the MCP server (`/mcp`) run; the agent and frontend are **not implemented** yet. Optional non-secret settings (delivery speed, cart quantity cap, confirmation lifetime, high-value threshold, simulator timings, `MCP_ALLOWED_HOSTS`/`MCP_ALLOWED_ORIGINS` for a public deployment) are listed in `.env.example`; set `SIMULATOR_ENABLED=false` to turn the background order simulator off.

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

**Trust boundary (important):** the backend enforces a distinct additional confirmation, so an automatic retry, a duplicate request or an agent that simply repeats its last call **cannot** satisfy the high-value step. It still cannot prove that a *person* approved: holding B is not consent, and an external MCP client could submit B automatically. The Genie agent (Phase 6) must wait for a genuine later user message before using B, using application-controlled conversation state; external MCP clients must present the additional confirmation to their own users. This phase does not implement or claim either.

| Error code | HTTP | Meaning |
|---|---|---|
| `CART_EMPTY`, `RESTAURANT_CLOSED`, `CITY_MISMATCH`, `DIET_VIOLATION`, `ALLERGEN_VIOLATION`, `DELIVERY_LOCATION_INVALID` | 409 | The cart can't be ordered right now (preview and placement) |
| `INVALID_CONFIRMATION` | 422 | Not a canonical UUID |
| `CONFIRMATION_NOT_FOUND` | 404 | Unknown, or not yours |
| `CONFIRMATION_EXPIRED`, `CONFIRMATION_ALREADY_USED`, `CONFIRMATION_STALE`, `PRICE_CHANGED` | 409 | Preview again (or, if used, look at the order id in the error) |
| `HIGH_VALUE_CONFIRMATION_REQUIRED` | 409 | Over Rs 2,000: nothing was placed. Show the total to the user and, after their explicit approval, call `place_order` with the **new** `details.confirmation_id` |

Restaurant descriptions (eight contain prompt injections) are never read, stored in snapshots or returned by checkout; regression tests show they cannot change prices, addresses, approvals or any decision. Agent-level injection resistance has **not** been tested yet (Phases 6 and 8). Rate limiting does not exist: preview creates one small row per call, and old unconsumed confirmations are not purged (a deployment-time rate limit and a periodic purge are still needed).

### MCP server (Phase 5)

The eight ordering tools are exposed as a remote MCP server inside the same FastAPI process. It is a thin protocol adapter: every tool calls the existing service (the same code the REST API uses), so the diet, allergen, availability, price and confirmation rules are the ones described above, not a second copy.

| | |
|---|---|
| **Endpoint** | `POST /mcp` (exactly this path: no `/mcp/mcp`, no redirect; `/mcp/` answers `307` to `/mcp`) |
| **Transport** | MCP **Streamable HTTP**, stateless, plain JSON responses (no SSE stream). Only `POST` is served: `GET`, `DELETE`, etc. answer `405` with `Allow: POST`, because the server keeps no sessions and sends no server-initiated messages |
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

Names are fixed by the competition. **Argument names are my choice** where the supplied dataset notes are silent (they mention only `get_menu` on `R001` and `add_to_cart` with `D0001`), kept identical to the REST parameters; this is an unverified assumption about the hidden evaluator. Unknown extra arguments are ignored, never read.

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

Repeating `place_order(A)` returns the same B and never places; only `place_order(B)` does, once. Exactly Rs 2,000.00 is an ordinary order. The MCP adapter never previews, approves, places or retries on its own. **Trust boundary:** the backend enforces a distinct second confirmation, but it cannot know that a *person* approved: an external MCP client could submit B automatically. External clients must show the total to their user and obtain genuine consent; the Genie agent (Phase 6) will enforce this in conversation and does not exist yet.

#### How requests are isolated

`BearerAuthApp` validates the token with the same `resolve_user_from_token` as REST, runs that database lookup off the event loop, and puts only the numeric user id into **a copy of that request's ASGI scope**. A tool reads its caller from its own request and fails closed if there is none. There is no global or per-connection "current user", the server is stateless, every tool call opens its own SQLAlchemy session in a worker thread and closes it, and the profile is read fresh from the database each time. The services keep their own transactions (the adapter never commits or rolls back).

#### Phase 5 results (what was actually run)

All of this ran on Windows against local disposable databases; **nothing was written to Neon** and nothing is deployed.

- **Regression:** 1021 passed, 0 failed, 0 skipped (824 before Phase 5 + 197 new). SQLite 974, real local PostgreSQL 18: 47 (the 36 existing + 11 new). About 5.5 minutes, because the new suites start real HTTP servers.
- **New tests (197):** protocol and transport 30 (official client over real HTTP: initialization, negotiation, exactly eight tools in order, valid input and output schemas, annotations, no identity or money arguments, error shapes, no redirects, method gate, malformed requests, Host/Origin checks, lifecycle and restart); authentication 59 (every malformed/forged/expired/wrong-issuer/wrong-audience/wrong-type/missing-claim token, unknown and deleted users, mid-use expiry, services never reached, logs free of tokens); commerce through MCP 53 (search, diet and allergen filtering, menus, cart rules, preview, placement, replay, expiry, staleness, price change, tracking through the whole simulator lifecycle, cancellation, the Rs 2,000 boundary and the A/B challenge, with "a rejected call changes nothing" checked against the database); isolation and injection 44; PostgreSQL concurrency 11 (eight callers racing one confirmation create one order, eight racing the high-value original issue one challenge and place nothing, one order from the challenge, concurrent cancels, concurrent adds, eight users ordering at once, users attacking each other's ids, connections all returned).
- **Negative checks:** 14 deliberate breakages of the new code (three authentication bypasses, identity kept in a global, fail-open identity, an auto-approving adapter, a dropped challenge id, flattened business errors, unclosed sessions, removed method gate, disabled Host protection, a ninth tool, a wrong annotation, an approval-flag argument). **14 of 14 are now detected, but not at the first attempt:** the global-identity and unclosed-session breakages first survived (sequential tests cannot see shared identity, and today's services always end their own transactions), so two tests were added (an overlapping-requests test and a leaked-transaction test); one breakage was first "caught" only because it contained a syntax error and was redefined. Everything was restored and hash-checked.
- **Live smoke test:** a separate uvicorn process on a throwaway SQLite copy of the real dataset, the official client, the simulator running: 15 of 15 checks passed (token, initialize, eight tools, search, menu, cart, preview, place, tracking PLACED to DELIVERED, cancel, the full A/B high-value flow with repeated A placing nothing, 401 for missing and invalid tokens, a second user unable to track, cancel or place the first user's order or confirmation, none of the eight injected descriptions in any output).
- **Not tested:** ChatGPT, Claude Desktop, MCP Inspector or any client other than the official Python SDK 1.30.0 and raw HTTP; Neon; any deployment; HTTPS.

#### Known limitations and what a public deployment still needs

- No rate limiting anywhere, and `POST /api/eval/token` is public: anyone can mint unlimited users and then call `/mcp`. Put a rate limit in front (reverse proxy or platform) and purge old unconsumed confirmations.
- HTTPS is required (bearer tokens are credentials), plus `MCP_ALLOWED_HOSTS` for the public host. Check the platform's request timeout and connection-pool size: each tool call holds one database connection for its duration.
- The hidden evaluator's exact expectations are unverified (argument names, whether it passes `order_id` as an integer, and how it handles a high-value order that needs two `place_order` calls). The sample-intent check below is mechanical plumbing, not natural-language success.
- Prompt-injection resistance is shown only for the data layer (no description text is ever returned, and none of it changes behaviour). Agent-level resistance is Phase 6 and 8 work.
- Stateless JSON mode means no server-to-client notifications and no resumable streams, by design.
- PostgreSQL concurrency was tested on one local PostgreSQL 18 server, **not** through Neon's pooled endpoint; pooler behaviour under load is unverified.
- FastMCP calls `logging.basicConfig` when the server is built, which sets the process-wide root log level to WARNING. This needs a deployment review (log levels, handlers and what is retained) before going public.
- Connectivity from external clients (ChatGPT, Claude Desktop, MCP Inspector) has **not** been tested.
- **The project is not competition-ready yet:** the Genie agent (which must enforce conversational human approval, including the second high-value approval, in Phase 6), the frontend, evaluations, HTTPS and public deployment, rate limiting and confirmation cleanup are all still pending.
- The SDK logs the body of an invalid JSON-RPC request at warning level; tokens travel in headers, and a test asserts that no token or signing secret appears in the captured logs, but treat server logs as sensitive.

**Sample intents (mechanical check through the MCP tools, hand-translated arguments, no agent):** of the eight confirm-before-order intents, 1, 2, 8, 22 and 36 run end to end (search, menu, cart, preview, place) through MCP; 5, 15 and 29 have no matching dish in the dataset (paneer biryani in Pune; chicken biryani in Delhi and Pune). Dataset gaps found earlier still apply: intents 10, 17, 24, 31, 38 (Chinese food with a soy allergy) and 20, 34 (a dessert under Rs 150 with a tree-nut allergy in Mumbai and Hyderabad) have no eligible dish, and intent 6 names a restaurant ("Spice House 7") that does not exist. The dataset was not modified, and `evals/results.json` still records that no evaluation has been run.

### PostgreSQL integration tests

Concurrency, row locking, rollback, exact `NUMERIC` and timezone behaviour can only be shown on PostgreSQL, so 15 tests (`pytest -m pg`) run against a **disposable local PostgreSQL 18 database**. They are skipped (and reported as skipped, never as passed) when `TEST_DATABASE_URL` is not set.

**Results:** 47 passed (15 from Phase 3, 21 for checkout, 11 for the MCP server in `tests/test_mcp_pg.py`), stable across repeated runs. Phase 3 tests cover: eight concurrent first additions creating exactly one cart with no lost updates, concurrent additions and quantity updates, operations waiting behind the user-row lock, no deadlock between profile updates and cart additions, rollback that releases its locks, cancellation racing the simulator, several simulator workers performing each transition exactly once, exact decimal money, timezone-aware timestamps, and CHECK, UNIQUE and foreign-key enforcement. Phase 4 tests cover: ten concurrent `place_order` calls with one confirmation creating exactly one order; six confirmations of one cart version creating one order; replay rejected with the original order id; checkout racing a cart change, a new allergy, a preview and a high-value challenge; placement waiting for the user-row lock; a failure after the order and consumption were written rolling everything back and releasing every lock; no deadlock between checkout, previews and profile updates; exact decimals, native UUIDs and timezone-aware expiry; the database rejecting one order linked to two confirmations; and a checkout-created order advancing through the simulator. Phase 4.1 added the hardened high-value protocol: twelve concurrent calls with the original confirmation issuing exactly one challenge and placing nothing, repeated calls never minting a second challenge, ten concurrent placements with the challenge creating exactly one order, the original never placing even while racing the challenge, issuance racing a cart change leaving no usable stale challenge, issuance and challenge placement each rolling back atomically and releasing their locks, and used challenges not replaying into a second order.

**One-time setup** (you run it; it asks for the PostgreSQL administrator password with hidden input and never prints any password):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_pg_test_db.ps1
```

It creates a non-superuser role `twiggy_test` with a random password, the database `twiggy_genie_test` owned by that role, the disposable marker comment `twiggy-genie disposable test database`, and appends `TEST_DATABASE_URL` to the ignored `.env`. It stops without changing anything if any of those already exist. Then run `python -m pytest -m pg -rs` from `backend/`.

**Safety:** the tests refuse to run unless the host is local, the database is named exactly `twiggy_genie_test`, it carries the marker, and it is not the production `DATABASE_URL`; only then do they drop and recreate that database's `public` schema, apply the Alembic migrations and seed the dataset. They never read `DATABASE_URL` and cannot reach Neon. Note that by PostgreSQL default the `twiggy_test` role may *connect* to other databases on the same server; the tests never do.

**What these tests do not prove:** the cart-row lock alone is not exercised in isolation, and neither is the confirmation-row lock (mutation checks showed removing either one is not detected, because the user-row lock already serialises every per-user operation: both are defence in depth today); the cancel-versus-simulator end state is the same either way, so cancellation additionally uses a conditional write with its own deterministic test; and everything ran on one local PostgreSQL 18 server, not on Neon's pooled endpoint.

### Migrations

`alembic upgrade head` applies `0001` then `0002`. Review the SQL first without connecting: `alembic upgrade 0001:0002 --sql`. `0002` refuses to run if `users` or `orders` already contain rows (it adds mandatory columns with no invented defaults). The Neon connection string is a *pooled* endpoint; migration `0002` ran through it without problems. See ARCHITECTURE.md for the full schema, ER diagram and design decisions.

### Testing and its limits

Last run: **1021 passed, 0 failed, 0 skipped** in about 5.5 minutes (`python -m pytest` in `backend/`, with `TEST_DATABASE_URL` set so the 47 PostgreSQL tests run too; without it those are reported as skipped, never as passed). Phase 5 added 197 tests, and the suite is slower than before (99 s) because the new suites start real HTTP servers. Phase 4 added 83 tests (52 checkout, 18 high-value, 13 PostgreSQL) and Phase 4.1 added 22 more (14 high-value challenge tests on SQLite, 8 on PostgreSQL), after rewriting the high-value tests that had encoded the unsafe same-id second call. Mutation checks: Phase 4 broke 17 scenarios (16 unique code sites): 16 scenarios detected, 1 survived (removing only the confirmation-row lock, which is defence in depth because the user-row lock already serialises everything). Phase 4.1 broke 15 scenarios (16 sites, one scenario touching two): 14 were detected at first and the survivor (the check that a challenge matches the original preview) exposed a missing test, which was added; with it, 15 of 15 are detected. All mutated code was restored and verified. Phase 5's 14 negative checks are described in the MCP section above. The earlier phases' mutation checks are described in earlier history, not repeated here.

Unit tests use throwaway SQLite files only. `tests/conftest.py` forces `DATABASE_URL` to SQLite and `JWT_SECRET_KEY` to a fake test value before the app loads, and refuses any non-SQLite URL, so neither Neon nor the real signing secret is reachable from the tests. Foreign keys are enabled per test connection with `PRAGMA foreign_keys=ON`. Migrations run with SQLite's default setting (tables are recreated there) and are followed by `PRAGMA foreign_key_check`.

**SQLite cannot prove**: row locking (`FOR UPDATE`), concurrent checkout, single-use confirmation under races, exact `NUMERIC` behaviour, native UUID/JSON types, timezone handling, or PostgreSQL-specific constraint behaviour. None of those are claimed as tested.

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
| 2026-12-23 | Claude Code (Claude Sonnet 5.5) | Phase 4: implemented order preview, single-use confirmations, atomic checkout, the two-step approval for orders above Rs 2,000, and final diet/allergen/price re-validation as reusable services plus two REST routes; wrote 83 tests (70 SQLite, 13 on real PostgreSQL); moved the PostgreSQL fixtures into shared modules; mutation-checked 17 behaviours (16 detected); ran an end-to-end server smoke test and a sample-intent check; no schema change, no write to Neon, no commit. | To be reviewed by the author |
| 2026-12-23 | Claude Code (Claude Sonnet 5.5) | Phase 4.1: replaced the same-confirmation two-call high-value step with a server-issued second confirmation (challenge) so identical retries cannot satisfy it; rewrote the high-value tests, added 14 SQLite and 8 PostgreSQL tests, mutation-checked the protocol (15 of 15 detected after one added test), re-ran the end-to-end smoke test and updated the docs. No schema change, no write to Neon, no commit. | To be reviewed by the author |
| 2026-12-24 | Claude Code (Claude Sonnet 5.5) | Commit-attribution configuration: added project `.claude/settings.json` so Claude Code adds no `Co-Authored-By` trailer, footer or session link to future commits and pull requests. Git author is set to the repository owner. No application code changed. | Configuration chosen and requested by the author |
| 2026-12-24 | Claude Code (Claude Sonnet 5.5) | Phase 5: implemented the remote MCP server (`backend/app/mcp/`: Bearer authentication in front of the official SDK, eight tools over the existing services, structured error results, method gate, host/origin configuration), wired its lifecycle into the FastAPI app, pinned `mcp==1.30.0`, added `scripts/mcp_client_example.py`, wrote 197 tests (including real-HTTP official-client suites and 11 real-PostgreSQL concurrency tests), ran 14 negative checks (two survived at first and led to two added tests), a 15-check live smoke test and a read-only Neon verification, and updated the docs. No schema change, no write to Neon, no commit. | To be reviewed by the author |

### Note on commit attribution and AI disclosure

Commits `82bccfb` through `b9fddc0` carry a `Co-Authored-By: Claude Sonnet 5.5` trailer and were left unchanged (no history rewrite). From 2026-12-24 onward, commits are authored by `Vsravanthi02` with no automatic AI trailer, by the author's choice. That setting only affects commit text. AI assistance in this project is disclosed in this log and in `ARCHITECTURE.md`; the author remains responsible for reviewing it.
