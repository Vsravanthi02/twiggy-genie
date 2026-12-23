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

## Database schema (implemented: migrations 0001 + 0002, applied to Neon)

Eight application tables (plus Alembic's own `alembic_version` metadata table). Only `restaurants` and `dishes` hold data (the competition dataset); the other six application tables are empty. Everything below is **schema only**: authentication, commerce services, guardrails, MCP tools and checkout are NOT implemented yet.

```mermaid
erDiagram
    USERS ||--o| CARTS : "one cart per user"
    USERS ||--o{ ORDERS : places
    USERS ||--o{ ORDER_CONFIRMATIONS : owns
    RESTAURANTS ||--o{ DISHES : has
    RESTAURANTS ||--o{ CARTS : "single restaurant"
    RESTAURANTS ||--o{ ORDERS : fulfils
    RESTAURANTS ||--o{ ORDER_CONFIRMATIONS : previewed
    CARTS ||--o{ CART_ITEMS : contains
    DISHES ||--o{ CART_ITEMS : references
    CARTS ||--o{ ORDER_CONFIRMATIONS : "(cart_id,user_id) composite FK"
    ORDERS ||--|{ ORDER_ITEMS : contains
    DISHES ||--o{ ORDER_ITEMS : "original reference"
    ORDERS |o--o| ORDER_CONFIRMATIONS : "consumed by (unique)"
```

| Table | Key columns and rules |
|---|---|
| `users` | `email` unique and lowercase; `password_hash` nullable; `is_eval` NOT NULL default false; `delivery_address`, `city`, `lat`, `lng` nullable; `diet` NOT NULL in (veg, jain, eggetarian, nonveg); `allergens` JSON list NOT NULL default `[]`; `default_budget` Numeric(10,2) nullable and > 0; `created_at`, `updated_at`. CHECKs: password required unless `is_eval`; lat and lng both null or both set; lat in [-90, 90]; lng in [-180, 180]. |
| `restaurants` | Dataset ids `R001..R120` and all 11 dataset fields, unchanged (descriptions verbatim, including 8 prompt injections). |
| `dishes` | Dataset ids `D0001..D3000` and all 10 fields; `price` Numeric(10,2); `allergens` JSON list; `spice_level` 0-5. |
| `carts` | `user_id` unique (one cart per user); `restaurant_id` nullable; `version` int NOT NULL default 1 (>= 1); `created_at`, `updated_at`; UNIQUE (`id`, `user_id`) as the target of the composite FK. |
| `cart_items` | `quantity` > 0; UNIQUE (`cart_id`, `dish_id`). |
| `orders` | `status` in PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY, DELIVERED, CANCELLED (default PLACED); `total` >= 0; `eta_minutes` NOT NULL >= 0; `delivery_city` NOT NULL; `delivery_address` nullable; timestamps. |
| `order_items` | Snapshots `name`, `unit_price` (>= 0), `quantity` (> 0); original `dish_id`; UNIQUE (`order_id`, `dish_id`). |
| `order_confirmations` | `id` UUID (random v4); `user_id`; `cart_id`; `cart_version` >= 1; `restaurant_id`; `preview_total` Numeric(10,2) >= 0; `snapshot` JSON NOT NULL; `requires_high_value_confirmation` bool; `created_at`; `expires_at` (> `created_at`); `consumed_at` and `order_id` (unique FK) which are both null or both set. Composite FK (`cart_id`, `user_id`) -> `carts(id, user_id)`. Indexes on `cart_id` and `expires_at`. |

### Decisions

- **Profile in `users`, no profiles table.** Fewer joins and less to explain.
- **Required by the database vs by services.** The database requires email, diet, allergens, `is_eval`, and a password hash for non-eval users. Future services will additionally require, for normal registration, a real password, city and address; for the evaluation token, a valid diet, allergens, city and budget. Password login must reject passwordless eval users (`password_hash IS NULL`).
- **City-only evaluation users.** Address and coordinates stay NULL; no street address or coordinates are invented. Orders snapshot `delivery_city`, and `delivery_address` stays NULL.
- **Diet is required, never defaulted.** `diet` has no default, so an unspecified diet can't silently become `nonveg`.
- **Single-restaurant carts.** None of the 40 sample intents needs more than one restaurant. The future cart service enforces this, rejects closed restaurants, prevents cross-user access, and locks the cart row (`SELECT ... FOR UPDATE`) during mutations and checkout.
- **Cart versioning.** Any change to cart contents or checkout details increments `carts.version` (the service does this explicitly; `onupdate` is ORM-only). A confirmation made for version 3 is rejected once the cart is version 4.
- **Historical snapshots.** `order_items` copy name and unit price, and `orders` copy city and address, at purchase time. Later menu or profile changes never alter past orders (covered by a test).
- **Money** is `Numeric(10,2)`, never floating point. In `order_confirmations.snapshot`, money is stored as decimal strings such as `"343.00"`.
- **Timestamps** are timezone-aware (UTC).
- **Restaurant availability.** The dataset's `is_open` flag is authoritative for this competition build. `open_hours` is preserved but no time-of-day logic is implemented.
- **Dish `allergens` stay JSON** (not jsonb): 3,000 rows are filtered in Python, and the same rule must be re-checked in code anyway.
- **Allergen vocabulary mismatch.** The dataset uses `peanut`, `tree_nut`, `dairy`, `egg`, `gluten`, `soy`, `shellfish`; the evaluation example sends `peanuts`. Future services must normalise known aliases and **reject** unsupported values, never silently ignore them. Not implemented yet.
- **Order lifecycle** values are enforced by CHECK; transitions are for the future simulator and services. Cancellation from PLACED or ACCEPTED only is a provisional engineering assumption, not a verified competition requirement (`CANCELLABLE_STATUSES` in `models/order.py`).
- **ETA (future).** Use real user coordinates when present. For city-only users, use a deterministic fallback, the centroid of that city's restaurant coordinates, and label the result an estimate. No official travel speed exists in our spec, so speed will be a configurable simulation assumption. Quoted ETA is stored in `orders.eta_minutes`. Nothing is implemented yet.
- **High-value orders (> Rs 2,000).** The `requires_high_value_confirmation` column exists. The actual approval workflow is designed in the guardrails and MCP phases; a model-generated boolean is not proof of human consent.
- **Evaluation intents** stay in `data/intents.json`; they are not loaded into the database.

### Order confirmations (persistent storage; single-use is a future design goal)

A confirmation proves a valid preview exists. It does **not** prove a human said yes: Genie enforces explicit approval in the agent phase, and external MCP clients must obtain human approval themselves. The default TTL is **10 minutes**, configurable via `CONFIRMATION_TTL_MINUTES` (the setting exists; generation and expiry logic do not).

Ownership: the composite FK makes it impossible for a confirmation to pair a user with someone else's cart. When linking an order, the service must also check `order.user_id == confirmation.user_id` inside the checkout transaction (this is service logic; the database does not enforce it).

**Future checkout transaction (design only, not implemented):**

1. Begin a transaction.
2. Lock the user's cart (`SELECT ... FOR UPDATE`).
3. Lock the confirmation row, always in this order (cart, then confirmation).
4. Validate ownership, expiry, unconsumed status and `cart.version == confirmation.cart_version`.
5. Revalidate prices, quantities, availability, diet, allergens and checkout details against `snapshot`. Material changes (items, quantities, prices, restaurant, delivery details, total) reject the order. Informational ETA estimates are not compared for exact equality.
6. Create the order and order items, then verify the order's owner.
7. Atomic conditional update: `UPDATE order_confirmations SET consumed_at = now(), order_id = :new WHERE id = :id AND user_id = :u AND consumed_at IS NULL AND expires_at > now()`, and require exactly one row. The order exists before the link is written, so the foreign key is never violated.
8. Clear the cart and increment its version.
9. Commit. Any failure rolls everything back.

**Design intent, not yet validated:** the cart lock is meant to serialise concurrent attempts so the loser finds the cart changed or the confirmation consumed, and `UNIQUE (order_id)` is a second guard. The schema only *stores* confirmations and enforces row-level integrity (ownership, expiry ordering, consumption-state consistency, one order per confirmation). Database persistence alone does **not** guarantee single-use under concurrent checkout; that depends on the future checkout service and has not been tested. SQLite cannot test it; see the PostgreSQL integration plan in the README.

### Migrations

- `0001` created the original seven tables (applied before this phase and unmodified).
- `0002` is the reconciliation described above. It uses Alembic batch operations (SQLite recreates tables; PostgreSQL gets plain `ALTER`). It refuses to run if `users` or `orders` already contain rows, because it adds mandatory columns without invented defaults. It does not touch restaurants or dishes.
- Downgrade is supported; re-imposing NOT NULL on `password_hash` fails if passwordless eval users exist, and ACCEPTED orders are mapped to `placed`.
## Authentication and profiles (implemented in Phase 2; no schema change)

Uses the existing `users` table and migration `0002`. Neon was only read during this phase; every write test ran on SQLite.

```mermaid
flowchart LR
    C[Client / evaluator / future MCP server] -->|"Authorization: Bearer token"| D[get_current_user]
    D --> T[validate_access_token<br/>HS256, iss, aud, exp, type]
    T --> R[resolve_user_from_token]
    R --> DB[(users table)]
    C -->|"POST /api/eval/token (public)"| E[create_eval_user]
    E --> DB
```

**Regular vs evaluation users.** Regular users register with an email, an Argon2id-hashed password, a supported city, a delivery address and a diet. Evaluation users (`is_eval = true`) are created by `POST /api/eval/token`: passwordless (`password_hash` NULL), synthetic email `eval-<32 random hex>@eval.twiggy.invalid` (the `.invalid` domain can never receive mail, and regular signup rejects it), no address, no coordinates. Every call creates a new user, so evaluation runs never share carts or orders. Password login rejects evaluation accounts by flag *and* by missing hash.

**Passwords** (`auth/password.py`): Argon2id via `argon2-cffi` with library defaults and random salts; length 8 to 128; never stripped, truncated or logged; malformed stored hashes verify as `False`; a dummy verification runs for unknown emails to reduce timing differences. Route handlers are plain `def`, so FastAPI runs the slow hashing in its threadpool rather than on the event loop.

**Tokens** (`auth/tokens.py`): HS256 JWT with claims `sub` (user id string), `type=access`, `iat`, `exp`, `iss`, `aud`, `jti`. Decoding pins the algorithm list to HS256 (blocks `none` and algorithm substitution), requires every claim, and checks signature, expiry, issuer, audience and type. No profile data goes into a token: the database is the source of truth. There are no refresh tokens, blacklist or token storage. Settings (`config.py`): `JWT_SECRET_KEY` (at least 32 bytes, no fallback, the app refuses to start without it), `ACCESS_TOKEN_EXPIRE_MINUTES` and `EVAL_TOKEN_EXPIRE_MINUTES` (default 1440 each; the competition states no evaluation lifetime, so it is configurable), `JWT_ISSUER=twiggy-genie`, `JWT_AUDIENCE=twiggy-genie-api`. Rotating the secret invalidates all existing tokens.

**One bearer mechanism.** `get_current_user` (FastAPI) is a thin wrapper over `resolve_user_from_token(db, token)`, which has no FastAPI dependency. The future `/mcp` server will call that same function with the bearer token from its own request, so regular and evaluation tokens are validated identically with no duplicated JWT code. `/mcp` is **not implemented yet**.

**Validation shared by every entry point** (`services/profile_validation.py`, `allergen_service.py`): email trimmed, lowercased and validated; diet in veg, jain, eggetarian, nonveg and never defaulted; city matched case-insensitively against the **`restaurants` table** (so it works in deployment without the ignored dataset files); coordinates both-or-neither, finite and in range; budget parsed with `Decimal` (no floats), positive, at most 2 decimals, within `Numeric(10,2)`, never silently rounded. Pydantic's default 422 body echoes the submitted value, so the app replaces it with one that returns only the location and reason (a rejected password is never sent back).

**Allergens.** Canonical vocabulary, verified against the dataset: `dairy, egg, gluten, peanut, shellfish, soy, tree_nut`. Approved aliases: `peanuts`, `tree nut(s)`, `tree-nut(s)`, `tree_nuts`, `eggs`, `soya`. Input is lowercased, trimmed and de-duplicated, and returned as a sorted list. Unknown values are rejected, never dropped; `nut`/`nuts` is rejected as ambiguous; there is no fuzzy matching. This only validates and stores what a user says. **Dishes are not yet checked against allergens or diet** (commerce and guardrail phases).

**Profile updates** (`PATCH /api/auth/profile`): only `delivery_address`, `city`, `lat`, `lng`, `diet`, `allergens`, `default_budget` are accepted; protected or unknown fields are rejected (422), not ignored. Omitted fields are kept; explicit null is allowed only for `default_budget`, `lat`/`lng` and (evaluation users only) `delivery_address`. The merged coordinate pair is validated, and coordinates are cleared if the city or address really changes without replacements. The update locks the user's cart then the user row, changes the profile and, **if anything actually changed and a cart exists**, increments `carts.version` in the same transaction (a no-op changes nothing; no cart is ever created here). That makes any earlier order preview stale. Future order placement must still revalidate the current profile independently.

**Security assumptions and abuse.** Tokens are bearer credentials: HTTPS is required in production. Registration returns 409 for a duplicate email, which does reveal that an address is registered (required by the API contract); login gives one generic 401. Profile changes can only touch the authenticated user, because identity comes only from the validated token. `POST /api/eval/token` is deliberately public and unthrottled so the hidden evaluator cannot be blocked, which means anyone can create evaluation users and each costs one database row. Proposed, not implemented: rate limiting at the hosting edge (for example per-IP limits sized well above evaluator traffic, or an allow-list for the evaluator), plus a periodic cleanup of old unused evaluation users (`is_eval` with no cart or orders and an old `created_at`). No API key or limit was added now, to avoid risking evaluation failures.

## Architecture decisions (all provisional)

1. Business logic lives in `services`; REST and MCP are thin layers over it, so both behave identically.
2. One bearer-token scheme for REST and MCP, so every tool call is scoped to a user.
3. Custom async agent loop rather than an agent framework, to keep the flow explainable.
4. SSE for streaming (one-directional, simple).
5. Alembic migrations for schema; seed script loads dataset with original IDs.
6. Deployment: Vercel (frontend) and Render (backend); to be verified.