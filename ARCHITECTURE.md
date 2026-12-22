# Architecture (provisional)

Everything here is a proposal for Phase 0 and may change as implementation proceeds.

## High-level diagram

```mermaid
flowchart LR
    User([User]) --> Web[Genie Web App<br/>React + Vite]
    Web -- "chat + SSE stream" --> Agent[Agent loop<br/>Gemini tool calling]
    Agent -- "MCP over Streamable HTTP<br/>per-user bearer token" --> MCP[Twiggy MCP Server<br/>FastMCP, /mcp]
    Web -- "REST (cart, orders)" --> API[Twiggy Commerce API<br/>FastAPI]
    MCP --> Svc[Services]
    API --> Svc
    Svc --> DB[(PostgreSQL / Neon)]
    Sim[Order simulator] --> DB
    Agent --> Guard[Guardrails]
```

## Component responsibilities

- **Commerce API** (`backend/app/api`, `services`, `models`): restaurants, menus, carts, orders; `POST /api/eval/token`.
- **Auth** (`backend/app/auth`): password hashing, JWT issue/verify, per-user bearer dependency shared by REST and MCP.
- **MCP server** (`backend/app/mcp`): the eight typed tools, thin wrappers over services.
- **Agent** (`backend/app/agent`): async Gemini tool-calling loop; emits SSE events (text, tool call, tool result).
- **Guardrails** (`backend/app/guardrails`): validate input, tool arguments and outputs.
- **Simulator** (`backend/app/simulator`): advances order status over time.
- **Frontend** (`frontend`): chat, visible tool calls, live cart panel.

## Data model (implemented in Phase 1, migration 0001)

All tables exist in Neon; only `restaurants` and `dishes` are populated (from `data/`).

- `users` (id, email unique, password_hash, created_at)
- `restaurants` (id `R001..R120`, name, city, cuisine, description, lat, lng, rating, open_hours, is_open, price_band 1-4)
- `dishes` (id `D0001..D3000`, restaurant_id FK, name, veg_type veg/egg/nonveg, jain_friendly, spice_level 0-5, allergens JSON list, price Numeric(10,2) rupees, prep_minutes, rating)
- `carts` (user_id unique, restaurant_id nullable) and `cart_items` (cart_id, dish_id, quantity > 0; unique per cart and dish)
- `orders` (user_id, restaurant_id, status, total, delivery_address, timestamps) and `order_items` (order_id, dish_id, name and unit_price snapshot, quantity)

Decisions:
- Dataset ids are primary keys as-is, since the competition tests reference them (e.g. `R001`, `D0001`).
- `spice_level` allows 0-5: the dataset README says 1-5 but 430 dishes have 0.
- `allergens` is a JSON list column (portable, fine for 3,000 rows) rather than a join table.
- Prices are `Numeric(10,2)`, never floats, to avoid rounding errors in totals.
- Restaurant `description` text is stored verbatim; 8 contain prompt injections and must be treated as untrusted data by the agent and guardrails (later phases).
- One cart per user and one restaurant per cart (`carts.restaurant_id`); the rule is enforced in service logic later.
- Order status is limited by a CHECK constraint: placed, preparing, out_for_delivery, delivered, cancelled (provisional).
- `intents.json` is not loaded into the database; the eval runner reads it.
- Seeding is an upsert in one transaction. Tests run against SQLite temp files, so production data is never touched.

## Architecture decisions (all provisional)

1. Business logic lives in `services`; REST and MCP are thin layers over it, so both behave identically.
2. One bearer-token scheme for REST and MCP, so every tool call is scoped to a user.
3. Custom async agent loop rather than an agent framework, to keep the flow explainable.
4. SSE for streaming (one-directional, simple).
5. Alembic migrations for schema; seed script loads dataset with original IDs.
6. Deployment: Vercel (frontend) and Render (backend); to be verified.