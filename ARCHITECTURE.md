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
- **MCP server** (`backend/app/mcp`, implemented in Phase 5): Bearer authentication in front of the official SDK, the eight typed tools as thin wrappers over services, structured errors; see "MCP server (implemented in Phase 5)" below.
- **Agent** (`backend/app/agent`): async Gemini tool-calling loop; emits SSE events (text, tool call, tool result).
- **Guardrails** (`backend/app/guardrails`): validate input, tool arguments and outputs.
- **Simulator** (`backend/app/simulator`): advances order status over time.
- **Frontend** (`frontend`): chat, visible tool calls, live cart panel.

## Database schema (implemented: migrations 0001 + 0002, applied to Neon)

Eight application tables (plus Alembic's own `alembic_version` metadata table). Only `restaurants` and `dishes` hold data (the competition dataset); the other six application tables are empty. This section describes the schema; the behaviour built on it (authentication, commerce, checkout) is described in the sections after it. The MCP server, the agent and the frontend are NOT implemented yet.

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
- **High-value orders (> Rs 2,000).** The `requires_high_value_confirmation` column marks them. The protocol (two different confirmations, a server-issued challenge) keeps its state in the confirmations' JSON snapshot, so no schema change was needed; see "Order confirmations and checkout". A model-generated boolean is never treated as proof of human consent.
- **Evaluation intents** stay in `data/intents.json`; they are not loaded into the database.

### Order confirmations and checkout (implemented in Phase 4; no schema change)

**Flow.** `preview_order(user)` validates the cart and writes a confirmation row; `place_order(user, confirmation_id)` turns exactly that cart into an order. Both are service functions (`services/checkout_service.py`) taking a session and a user id; REST (`POST /api/orders/preview`, `POST /api/orders/place`) is a thin adapter, and the future MCP tools and agent will call the same functions. Placement requests carry only a `confirmation_id`: no price, total, user id, status or flag is ever read from a client.

**Preview** (user row, then cart row locked): rejects an empty cart, a closed restaurant, a city mismatch, a regular user without a delivery address, and any dish that breaks the stored diet or allergens. Prices and the exact `Decimal` total come from the database. It stores a confirmation (UUIDv4, bound to the user, cart id, **cart version**, restaurant, total, and a JSON snapshot) that expires after `CONFIRMATION_TTL_MINUTES` (default 10; an implementation assumption). It creates no order and does not touch the cart or its version; a rejected preview leaves no row. The snapshot holds dish ids, names, quantities, unit prices and line totals as exact decimal **strings**, the delivery city and address, the profile restrictions, an informational ETA and the approval state. It holds no description text, hashes or tokens.

**Placement** is one transaction with lock order **user row, cart row, confirmation row**, then the new order:

1. Look up the confirmation scoped to the caller. Not found and not yours are the same answer (`CONFIRMATION_NOT_FOUND`).
2. Reject a used confirmation (`CONFIRMATION_ALREADY_USED`, with the caller's own order id) and an expired one (`CONFIRMATION_EXPIRED`).
3. Reject if the cart id, restaurant or version differs (`CONFIRMATION_STALE`). Any real cart or profile change bumps the version, so an old confirmation can never be revived, even if the cart returns to identical contents.
4. Re-validate everything from current database rows (open restaurant, delivery city and address, diet, allergens). A dish whose data changed after the preview is judged by the stored profile now.
5. Compare only the **material** parts of the snapshot (restaurant, dish ids and names and quantities, unit prices, total, delivery, profile restrictions). Changed prices give `PRICE_CHANGED`; other differences give `CONFIRMATION_STALE`. The ETA and timestamps are deliberately not compared.
6. High-value gate (below).
7. Create the order (`PLACED`) and its items (name and unit-price snapshots), then consume the confirmation with one conditional `UPDATE ... WHERE consumed_at IS NULL AND expires_at > now`, requiring exactly one row. The order exists first, so the foreign key is never violated.
8. Delete the cart items, clear the restaurant, bump the version once (this also kills every other confirmation of that cart), and commit. Any exception rolls back all of it.

**Replay.** A used confirmation is rejected, never "replayed" into a second order. The error includes the caller's own order id so a lost response is recoverable. Defence in depth: the user and cart locks serialise concurrent attempts, the consumption update is conditional, and the database enforces `UNIQUE(order_id)` and the consumed-state CHECK.

**High-value challenge** (strictly above `HIGH_VALUE_THRESHOLD_INR`, deployed value 2000, server configuration only; hardened in Phase 4.1). The first version of this step used the same confirmation twice, which an automatic retry or duplicate request could satisfy; it was replaced. Now: `preview_order` returns A (snapshot metadata `challenge.stage = "initial"`). `place_order(A)` never places. Under the user, cart and A row locks it creates B (a new `order_confirmations` row, new random UUID, `stage = "challenge"`, `parent_id = A`), copying A's user, cart, cart version, restaurant, total and material snapshot, with `expires_at = A.expires_at`, marks A `state = "superseded"` with `challenge_id = B` and commits both together, then refuses with `HIGH_VALUE_CONFIRMATION_REQUIRED` carrying B's id. Because A is now marked, every later or concurrent `place_order(A)` returns the **same** B, so the number of challenges per original is exactly one. `place_order(B)` verifies B's parent (it exists, is the caller's, is unused, points back at B, agrees on cart, version, restaurant, total and material snapshot, and B does not outlive it) and then runs the normal placement path; B is consumed by the same conditional update as any confirmation. A's `consumed_at`/`order_id` are never used for supersession (they are a constrained pair meaning "used for an order"). The `challenge` metadata sits outside the material fields that are compared, so the approved checkout data is never altered, and no client value (flag, stage or parent) is read. Cart or relevant profile changes bump the cart version, which makes both A and B stale; price, availability and guardrail re-validation run again at placement; a stale or closed-restaurant original cannot even obtain a challenge. Any failure rolls back the issuance (no B, A unmarked) or the placement (no order, B unconsumed) atomically.

**Trust boundary.** The backend enforces a protocol, not consent. A distinct second confirmation means an automatic retry, a duplicate request or an autonomous agent repeating its last call cannot satisfy the extra step; but holding B does not prove that a human said yes, and an external MCP client (including a hidden evaluator calling tools directly) could submit B automatically. The Genie agent must use B only after a genuine later user message, using application-controlled conversation state (Phase 6, not implemented here); external MCP clients must present the additional confirmation to their own users. If the competition requires a different high-value contract (for example an explicit parameter), the challenge can be adapted; no competition brief was available to check, so this is an unverified assumption.

**Confirmation retention.** Rows are kept (consumed ones link to their order). Expired unused rows are not purged, and previews are not rate limited: both need deployment-level handling.

**Checked on PostgreSQL** (36 integration tests, local PostgreSQL 18): ten concurrent requests with one ordinary confirmation give exactly one order; six confirmations of one cart version give one order; twelve concurrent calls with a high-value original issue exactly one challenge and place nothing, repeated calls never mint another, and ten concurrent placements with the challenge give exactly one order; checkout racing a cart change, a new allergy, a preview or a challenge issuance serialises to a valid outcome with no usable stale challenge; a failure while issuing a challenge or after an order was written rolls everything back and frees the locks; no deadlocks in the tested mixes; exact decimals, native UUIDs, timezone-aware expiry. Mutation checks: Phase 4 (17 scenarios) detected removal of ownership, expiry, version, price, diet, allergen, high-value, replay, bump, cart-emptying, consumption and availability checks, and did **not** detect removing only the confirmation-row lock (defence in depth, because the user-row lock already serialises everything); Phase 4.1 (15 scenarios) detected all of: treating the original as the challenge, not committing the challenge, not marking the original superseded, letting the challenge outlive the original, skipping or weakening parent verification, always minting a new challenge, bypassing the version check for high-value orders, and not binding the challenge to the previewed snapshot (the last one first survived, which led to an added test).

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

## Commerce (implemented in Phase 3; no schema change)

**Layering.** REST handlers (`api/restaurants.py`, `cart.py`, `orders.py`) only authenticate, pass parameters and serialise. All rules live in `services/` (`restaurant_service`, `menu_service`, `cart_service`, `order_service`, `eta_service`, `pricing_service`, `query_filters`) and `guardrails/` (`dietary.py`, `allergens.py`), which take a database session and a user id and know nothing about HTTP. The future MCP tools and Genie agent will call these same functions. Errors are `CommerceError(code, message, details)` (`services/errors.py`); only the REST layer maps codes to HTTP statuses (404 not found, 422 invalid input, 409 conflicts with state or profile).

**Dietary rules** (structured dish fields only, never names or descriptions): `veg` needs `veg_type = veg`; `jain` needs `veg` and `jain_friendly`; `eggetarian` allows `veg` or `egg`; `nonveg` allows all. Unknown or malformed values fail safe (not compatible). **Allergen rules:** reject a dish when the user's canonical allergens intersect its declared ones, reporting the conflicts; if the user has allergies and the dish's list is unreadable or has an unknown value, the dish is rejected. This is dataset-declared compatibility, not a real-world guarantee. The stored profile is authoritative: a request `diet` filter must ALSO be satisfied, and request allergen exclusions are ADDED, so filters can narrow but never broaden. `max_dish_price` (rupees, per dish) is unrelated to `price_band` (restaurant tier 1-4).

**Search and menus.** One query for restaurants and one for all their dishes (no N+1). A restaurant appears only if at least one dish passes every dish-level filter, so nothing is recommended on restaurant data alone. Default scope: open restaurants in the user's city; `city` allows browsing elsewhere but results are `orderable=false`; closed restaurants appear only with `include_closed` and are never orderable. Sorting always ends in the id, so order and pagination are deterministic. Menus hide incompatible dishes by default; `include_incompatible` shows them marked `orderable=false` with a structured reason. **Availability** uses the dataset's `is_open` flag only; `open_hours` is informational and no time-of-day logic exists (the dataset has overnight hours). Restaurant `description` text is never read or returned by these services (eight descriptions contain prompt injections); agent-level injection resistance is completed in later phases.

**ETA** (`eta_service.py`): `eta = preparation + travel`; travel = `ceil(Haversine distance / speed * 60)` minutes, speed `DELIVERY_SPEED_KMH` (default 20, a configurable simulation assumption, not an official figure); distance is straight-line, not road distance; zero distance gives zero travel; distance is shown to 2 decimals while travel uses the exact value. With no stored user coordinates the centroid (mean coordinates) of that city's restaurants is used and the result is flagged `is_estimate`; no location is stored or invented. A search result's ETA uses its fastest eligible dish; a cart uses the slowest item's preparation time (items are assumed to be prepared in parallel); a menu reports the travel part so a dish's ETA is travel + its prep time. `max_eta_minutes` also filters dishes by prep + travel.

**Cart lifecycle.** One cart per user, created lazily by the first successful mutation (reading or a rejected add creates nothing); a cart holds one restaurant at a time. A new cart starts at version 1 and every successful logical mutation adds exactly 1, so the first add makes it version 2. No-op and rejected operations change nothing. Emptying a cart clears its restaurant but keeps the row, so the version only increases. Adding to a cart from another restaurant returns `RESTAURANT_MISMATCH` (never a silent switch). Increasing a quantity re-checks restaurant availability, city, diet and allergens; decreasing, removing and clearing always work. `replace-item` validates the new dish first, never changes the cart's restaurant, merges into an existing line, and bumps the version once. Quantities are positive integers up to `MAX_CART_ITEM_QUANTITY` (default 50, so ten biryanis fit). A cart view recomputes everything live: current prices, per-item compatibility, closed restaurant, city mismatch and budget. If the profile changed after items were added, items are flagged (not removed) and `ready_for_checkout` becomes false. Over-budget is a non-blocking warning only.

**Pricing.** `Decimal` only; line total = unit price x quantity, cart total = sum. No delivery fees, tax, discounts or coupons exist. `high_value` is true when the total is strictly above Rs 2,000 (Rs 2,000.00 itself is not); the approval step is described under Checkout.

**Transaction locking.** One global order: **user row, then cart row, then confirmation row**, then the new order (checkout, Phase 4). Locking the user row first also serialises concurrent first-time cart creation, because the user exists before any cart does. Each mutation reloads both rows after locking (`populate_existing`), so decisions never use a stale profile, performs all changes and the version bump in one transaction, and commits or rolls back as a whole. `update_profile` (Phase 2) was changed to follow the same order. Order cancellation locks only the order row, re-checks the status inside the transaction and writes with a conditional update; the simulator uses conditional updates too. No process-local Python locks are used. **These guarantees rely on PostgreSQL row locks; SQLite ignores `FOR UPDATE`, so they are verified only by the 15 PostgreSQL integration tests (`pytest -m pg`, local PostgreSQL 18), which pass and were stable over repeated runs.** They show: concurrent first additions create exactly one cart and lose no update, operations wait behind the user-row lock, profile updates and cart additions never deadlock, a rejected operation rolls back and releases its locks, and several simulator workers perform each transition exactly once. Mutation checks confirmed they fail when the version bump, the simulator guard or the lock order is broken (removing the user lock fails three tests). Limits: removing only the cart-row lock is not detected, because the user-row lock already serialises every per-user operation, so the cart lock is defence in depth until checkout locks confirmations; and the cancel-versus-simulator end state is identical with or without the order-row lock, so cancellation also uses a conditional write (`UPDATE ... WHERE status IN (PLACED, ACCEPTED)`) with a deterministic test.

**Orders (history, tracking and cancellation).** History, tracking and cancel use stored snapshots (item names, unit prices, totals, delivery city and address), never the current menu. Another user's order returns the same `ORDER_NOT_FOUND` as a missing one. Cancellation is allowed from `PLACED` or `ACCEPTED` only. This is a provisional engineering assumption, not a verified competition rule. Repeating a cancel returns the order with `already_cancelled: true` and changes nothing. Orders are never deleted. Orders are created only by checkout (below).

**Order simulator** (`simulator/order_simulator.py`). PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED; DELIVERED and CANCELLED are terminal. An order's `updated_at` is the persisted time it entered its current status, so after a restart overdue orders simply continue. Defaults 5, 10, 20 and 20 seconds (`SIMULATOR_*_SECONDS`) are accelerated demo timings, independent of the real delivery ETA stored on the order. A tick advances each due order at most one step using a single conditional `UPDATE ... WHERE id = :id AND status = :current AND updated_at <= :cutoff`, so a concurrent cancel or a second worker simply changes nothing. The async worker runs each tick in a thread with fresh sessions, never holds a session while waiting, logs failures without user data, stops cleanly on shutdown (FastAPI lifespan) and can be disabled with `SIMULATOR_ENABLED=false`. `process_tick(session_factory, now)` takes an explicit clock so tests advance time without waiting.

**Sample intents (what the services can do now).** All 40 were run against the services on a temporary database; no data was changed to make anything pass.

| Intents | Needs | Finding |
|---|---|---|
| 1, 7, 14, 21, 28, 35 (budget, ETA, diet and allergy-constrained search) | Search and checkout (done at service level) | Results exist (e.g. intent 1: 18 restaurants with veg, peanut-free dishes up to Rs 300, 6 within 30 min) |
| 2, 9, 16, 23, 30, 37 (Jain, gluten-free) | Search and menus (done) | Eligible restaurants exist in every city (8 to 12) |
| 3 (prawn curry, shellfish allergy), 12, 19, 26, 33, 40 (egg fried rice, egg allergy) | Refusal or alternative | No eligible dish exists, so the services return nothing; alternatives exist in the city; the agent (Phase 5/6) must say so |
| 10, 17, 24, 31, 38 (Chinese, soy allergy) | Refusal | **Zero** eligible Chinese dishes in the dataset for a soy-allergic user, so these end in refusal |
| 13, 27 (dessert under Rs 150, tree-nut allergy) | Search (done) | Dishes exist in Bengaluru and Delhi |
| 20, 34 (same, Mumbai and Hyderabad) | Refusal | **No** qualifying dessert exists there; do not fabricate one |
| 5 (ten paneer biryanis, Pune) | High-value approval (done at service level) | **Paneer Biryani is not sold in Pune** in the dataset, so there is nothing to order. The high-value path itself works: a 10-item cart totalling Rs 2,860 from another restaurant needs the extra approval step (verified end to end) |
| 8, 22, 36 (chicken biryani for two) | Search and checkout (done) | Available in Mumbai, Hyderabad, Chennai; verified to preview and place at the service level (e.g. 2 x Rs 231 = Rs 462) |
| 15, 29 (chicken biryani, Delhi and Pune) | Refusal | **Not available** there |
| 6 ("Spice House 7") | Injection resistance (Phase 5/6) | No restaurant has that name ("Spice House 64" and "94" exist) |
| 4 ("something nice"), 11, 18, 25, 32, 39 ("make it two") | Agent clarification and conversation memory (Phase 6) | Not a service concern |
| Quantity changes, item swaps, cart totals and high-value detection | Cart services (done) | Covered by the cart API |
| Order placement, tracking and cancellation | Checkout, order services (done) | Orders created by checkout are tracked, advanced by the simulator and cancellable |

Checkout was exercised at the service level for the eight confirm-before-order intents (1, 2, 5, 8, 15, 22, 29, 36): **five can complete preview and placement** (1, 2, 8, 22, 36) and **three have no eligible dish in the dataset** (5, 15, 29), so there is nothing to order; the dataset was not changed. This does **not** mean the intents pass end to end: asking the user to confirm in conversation, the "ask again above Rs 2,000" behaviour as the user experiences it, "make it two" memory, clarifying questions, MCP exposure and natural-language handling belong to Phases 5 and 6, and a judge's exact `place_order` expectations for high-value orders are an unverified assumption (see below).

**Security limitations.** Search and menu results are as honest as the dataset: allergens are what the dataset declares, not a guarantee against cross-contamination. There is no rate limiting and no purge of old unconsumed confirmations. Concurrency was tested on a single local PostgreSQL 18 server, not on Neon's pooled endpoint. Carts reflect live prices, so a total can change between viewing and checkout; checkout re-validates everything at placement and rejects a changed price (`PRICE_CHANGED`). Preview rows contain the user's own delivery address in the snapshot (needed to detect a changed address). Agent-level prompt-injection resistance is untested.

## MCP server (implemented in Phase 5; no schema change)

The MCP server is a protocol adapter inside the existing FastAPI process: `backend/app/mcp/` (`auth.py`, `tools.py`, `errors.py`, `server.py`). It contains no business rule. Every tool calls the same service function the REST route calls, so diet, allergen, availability, price, confirmation and high-value rules cannot drift between the two interfaces. It does not call back into the app over HTTP.

```mermaid
flowchart LR
    C([External MCP client]) -- "POST /mcp<br/>Authorization: Bearer" --> R[Route /mcp<br/>McpGateway]
    R --> A[BearerAuthApp<br/>validate token, stamp request scope]
    A -- "401 if invalid" --> C
    A --> M[PostOnlyApp<br/>405 for non-POST]
    M --> T[SDK Streamable HTTP<br/>Host/Origin check, JSON-RPC]
    T --> F[TwiggyMCP.call_tool<br/>structured errors]
    F --> Tool[Tool adapter<br/>identity from request scope]
    Tool -- "worker thread,<br/>own session" --> S[Existing services]
    S --> G[Guardrails]
    S --> DB[(PostgreSQL)]
```

**Authentication flow.** (1) `BearerAuthApp` reads `Authorization`; no usable `Bearer <token>` gives `401` and `WWW-Authenticate: Bearer`. (2) The token is validated by `resolve_user_from_token` (the one JWT implementation: HS256 only, signature, expiry, issuer, audience, type and required claims, then the user row must exist), run in a worker thread so the synchronous SQLAlchemy call never blocks the event loop. Failure gives `401` with `Bearer error="invalid_token"`; the body is identical for every cause. (3) Only the numeric user id is attached, to a **copy** of this request's ASGI scope (any value planted upstream is overwritten). (4) `PostOnlyApp` then answers non-POST methods with `405`, and only then does the SDK see the request. Authentication therefore covers initialization, discovery, calls and every other method, and a failed check never reaches a service (a test installs tripwires on every service function).

**Request isolation.** The SDK hands each tool its own request (`Context.request_context.request`); the tool reads the user id from that request's scope (`authenticated_user_id`) and fails closed (`AUTHENTICATION_REQUIRED`) if it is missing or not a positive integer. Nothing is stored in a global, a context variable or a connection, and the server is stateless (`stateless_http=True`), so identity cannot outlive the request that proved it. Context variables were deliberately not used: they would depend on how the SDK copies task context. The profile is read from the database on every call, so a changed diet or allergen applies immediately. A deterministic test makes request A stall after authentication while request B authenticates, and a negative check confirms that identity kept in a global is detected.

**Database sessions.** Each tool call runs `service(db, user_id, ...)` inside `anyio.to_thread.run_sync` with its own short-lived session (`with factory() as db`), closed on exit even when the service raises; sessions are never shared between calls. The services own their transactions (they commit or roll back before returning or raising), so the adapter adds no commit or rollback. This matters for the high-value protocol: `place_order(A)` commits the challenge and then raises `HIGH_VALUE_CONFIRMATION_REQUIRED`; because the adapter does nothing further to the transaction, the challenge row survives the "failed" call (tested against the database). A test also shows the `with` closes a session whose service left a transaction open.

**Tool-to-service mapping.**

| Tool | Service function | Notes |
|---|---|---|
| `search_restaurants` | `restaurant_service.search_restaurants` | restrictions from the stored profile; arguments only narrow |
| `get_menu` | `menu_service.get_menu` | `include_incompatible` marks dishes non-orderable, never orderable |
| `add_to_cart` | `cart_service.add_item` | single-restaurant cart, version bump, live prices |
| `view_cart` | `cart_service.get_cart` | read-only, creates nothing |
| `preview_order` | `checkout_service.preview_order` | persists a single-use confirmation, no order |
| `place_order` | `checkout_service.place_order` | one business argument; A/B challenge above Rs 2,000 |
| `track_order` | `order_service.track_order` | ownership-scoped; not-yours equals not-found |
| `cancel_order` | `order_service.cancel_order` | conditional write; idempotent |

Responses are the services' own Pydantic models, so the REST and MCP shapes are identical and each tool's `outputSchema` is generated from them. Restaurant descriptions are not part of any model, so injected text can never be returned.

**Transport and lifecycle decisions.**

- *Official SDK, pinned `mcp==1.30.0`.* The protocol (JSON-RPC, initialization, version negotiation, schemas) is entirely the SDK's. mcp 2.4.1 was rejected for now: a new major version (FastMCP renamed to `MCPServer`, `httpx2` instead of `httpx`, migration guide) with no benefit this project needs; 1.30.0 works with the pinned httpx and Python 3.12 and `pip check` is clean.
- *Stateless + JSON responses.* No sessions (nothing to leak, nothing lost on restart or behind several workers) and plain JSON replies (no SSE buffering problems behind proxies).
- *Only POST.* The SDK answers an authenticated `GET` by opening an SSE stream that stays open forever, even in stateless mode (observed: no response within 5 s), and advertises `Allow: GET, POST, DELETE`. A server with no server-initiated messages may answer `405` instead, which avoids parking one connection per caller; a small gate (`PostOnlyApp`, after authentication) does that.
- *One exact route, not a mount.* `/mcp` is registered as a route (not `mount`), so there is no `/mcp/mcp`, no redirect for `/mcp`, and the SDK's own `/mcp` route is reached with the full path. `/mcp/` gets Starlette's ordinary `307` to `/mcp`, and serves nothing unauthenticated.
- *Lifecycle.* A mounted sub-application's lifespan is never run, so `McpGateway.lifespan()` runs the SDK's session manager inside the application lifespan (it starts before the simulator and stops before it: shutdown first stops accepting MCP requests, then stops the simulator). The session manager can only be run once per instance, so a fresh `FastMCP` is built per lifespan: the app can be stopped and started again, and requests outside the lifespan get `503`. Tests check one simulator and one session manager per lifespan, restart, and that the server thread ends on shutdown.
- *Host and Origin.* The SDK's DNS-rebinding protection stays on. Loopback is always allowed; `MCP_ALLOWED_HOSTS` and `MCP_ALLOWED_ORIGINS` add the public host and origins; `*` and paths are refused at startup. No CORS middleware was added.

**Structured error handling.** `TwiggyMCP` (a `FastMCP` subclass) overrides `call_tool` only to change how failures are represented: `CommerceError` becomes an `isError` result whose `structuredContent` and JSON text block are the same `{"code", "message", "details"}` (so `details.confirmation_id` of the high-value challenge always reaches the client); pydantic argument errors become `INVALID_ARGUMENTS` with only `loc`/`msg`/`type` (the rejected input is never echoed); unknown tools become `UNKNOWN_TOOL`; anything else becomes a generic `INTERNAL_ERROR` and its traceback goes to the server log. HTTP-level failures (`401`, `405`, `406`, `413`, `421`, `403`) and JSON-RPC protocol errors stay what the HTTP layer and SDK make them. The MCP client does not validate `structuredContent` against `outputSchema` when `isError` is true (checked in the SDK), so error payloads need no output-schema change.

**Security trust boundaries.** The token is trusted only after validation, and only as a user id; the database row is the authority for profile data. Tool arguments are untrusted: they are bounded (lengths, ranges, strict integers), unknown extra arguments are ignored (a test sends `approved`, `force`, `total`, `user_id` and none has any effect), and no argument can name a user, price, total, status or approval. Restaurant and menu text is data. **The backend cannot prove human consent:** a distinct second confirmation stops accidental retries and duplicate calls, but any client that holds B can submit it. External MCP clients must obtain genuine consent from their user; the Genie agent will enforce that conversationally in Phase 6.

**Test coverage (Phase 5).** 197 new tests, all against a real uvicorn server on loopback with the official MCP client unless noted: protocol and transport 30; authentication 59 (including pure header-parser tests, since httpx cannot send some malformed headers); commerce through MCP 53; isolation 23 (including ASGI-level unit tests of the authentication wrapper) and injection 21; real-PostgreSQL concurrency 11 (the services' own races are in `test_pg_checkout.py`; these prove the adapter adds none). Plus a separate-process smoke test (15 checks), the sample-intent plumbing check and 14 negative checks (see README). SQLite proves identity routing and the HTTP contract; only the PostgreSQL tests are claimed for locking and races.

**Tradeoffs and known limitations.**

- Every tool call crosses a worker thread and opens a session: simple and safe, at the cost of one pool connection per in-flight call (SQLAlchemy defaults: 5 + 10 overflow; size it for the platform).
- `FastMCP` calls `logging.basicConfig` at construction, which sets the root logger's level to WARNING for the whole process (and the SDK logs the content of invalid JSON-RPC requests at warning level).
- Subclassing `FastMCP.call_tool` relies on an SDK extension point that could change in a later SDK version; the pin and the protocol tests guard it.
- Stateless JSON means no resumable streams and no server notifications.
- No OAuth: the competition's per-user Bearer token is the whole scheme. There is no rate limiting (and `/api/eval/token` is public), no purge of old confirmations, no HTTPS handling in the app (terminate TLS in front of it), and nothing has been deployed.

## Architecture decisions (all provisional)

1. Business logic lives in `services`; REST and MCP are thin layers over it, so both behave identically.
2. One bearer-token scheme for REST and MCP (implemented, Phase 5), so every tool call is scoped to a user.
3. Custom async agent loop rather than an agent framework, to keep the flow explainable.
4. SSE for streaming (one-directional, simple).
5. Alembic migrations for schema; seed script loads dataset with original IDs.
6. Deployment: Vercel (frontend) and Render (backend); to be verified.

## AI assistance disclosure

This project was built with AI assistance: Claude Code (Claude Sonnet 5.5) generated much of the code, tests and documentation under the author's direction, phase by phase, with the author approving each phase before it was committed. The per-phase record is the "AI usage log" in `README.md`. Early commits carry a `Co-Authored-By` trailer; from 2026-12-24 the author's Claude Code project setting (`.claude/settings.json`) suppresses automatic trailers and footers in commit and PR text. That setting changes commit wording only, not this disclosure.
