# Architecture

This document describes the final application, whose last application change was Phase 10.6.1. It was written phase by phase, and each section's title names the phase that built that part. A statement that only describes the state at the time it was written says so, and points to the later change. Setup, the evaluator quick-start and the evaluation results are in [README.md](README.md).

## High-level diagram

```mermaid
flowchart LR
    User([User]) --> Web[Genie Web App<br/>React + Vite, on Vercel]
    Ext([External MCP client]) -- "POST /mcp<br/>per-user bearer token" --> MCP[Twiggy MCP Server<br/>FastMCP, /mcp, 8 tools]
    Web -- "POST /api/chat<br/>SSE events" --> Agent[Genie agent loop<br/>approval gate, policy checks]
    Agent -- "function calling" --> Gem[(Gemini API)]
    Agent -- "official MCP client, in-process<br/>the user's bearer token" --> MCP
    Agent -- "Genie-only tools" --> Svc
    Agent --> Conv[Saved conversations<br/>ConversationRepo]
    Web -- "REST: auth, restaurants, cart,<br/>orders, conversations" --> API[Twiggy Commerce API<br/>FastAPI, on Render]
    MCP --> Svc[Services and guardrails]
    API --> Svc
    Svc --> DB[(PostgreSQL / Neon)]
    Conv --> DB
    Sim[Order simulator] --> DB
```

## Component responsibilities

- **Commerce API** (`backend/app/api`, `services`, `models`): authentication and profiles, restaurants, menus and dish status, carts, checkout, orders, the chat stream and its saved conversations; `POST /api/eval/token`.
- **Auth** (`backend/app/auth`): password hashing, JWT issue/verify, per-user bearer dependency shared by REST and MCP.
- **MCP server** (`backend/app/mcp`, implemented in Phase 5): Bearer authentication in front of the official SDK, the eight typed tools as thin wrappers over services, structured errors; see "MCP server (implemented in Phase 5)" below.
- **Agent** (`backend/app/agent`, implemented in Phase 6): async Gemini tool-calling loop with a deterministic approval gate; emits SSE events (text, tool calls, cart, confirmations, usage); see "Genie agent (implemented in Phase 6)" below. Its conversations are saved in the database (Phase 8.6, `agent/conversation_repo.py`).
- **Guardrails** (`backend/app/guardrails`, plus the agent's own checks in `backend/app/agent`): deterministic diet and allergen checks used by the services; the agent adds an allowlist, argument schemas, the approval gate, the cart-change authorisation and the stated-constraint, grounding and freshness checks.
- **Simulator** (`backend/app/simulator`): advances order status over time.
- **Frontend** (`frontend`): chat with saved conversations, visible tool calls, result cards drawn from saved snapshots, live cart panel, approval cards, order tracking by polling, profile.
- **Hosting** (Phase 10.4): backend on Render (free tier), frontend on Vercel, database on Neon; see "Deployment hardening" below.

## Database schema (migrations 0001 to 0003)

Ten application tables (plus Alembic's own `alembic_version` metadata table). `restaurants` and `dishes` are seeded from the competition dataset; the application fills the others. Migrations `0001` and `0002` created the first eight tables (Phases 1 and 1.1B), and `0003` added `conversations` and `conversation_messages` (Phase 8.6). This section describes the schema; the behaviour built on it is described in the sections after it.

```mermaid
erDiagram
    USERS ||--o| CARTS : "one cart per user"
    USERS ||--o{ ORDERS : places
    USERS ||--o{ ORDER_CONFIRMATIONS : owns
    USERS ||--o{ CONVERSATIONS : "saved chats"
    CONVERSATIONS ||--o{ CONVERSATION_MESSAGES : contains
    RESTAURANTS ||--o{ DISHES : has
    RESTAURANTS |o--o{ CARTS : "single restaurant, null when empty"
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
| `conversations` | `id` String(64), the opaque `c_…` id the API uses; `user_id` FK -> `users` ON DELETE CASCADE; `title` (default "New conversation"); `created_at`, `updated_at` (timezone-aware); `turn_counter` >= 0; `explicit_budget` Numeric(10,2), null or > 0; `session_allergens` JSON list; `request_diet` nullable; `context` JSON (names and ids that tool results returned, the restrictions basis, the last search); `last_state` (informational only, never used to authorise anything). Index (`user_id`, `updated_at`). Added by `0003`. |
| `conversation_messages` | `conversation_id` FK -> `conversations` ON DELETE CASCADE; `seq` >= 1; `role` in (user, assistant); `kind` in (message, approval); `text`; `turn_id`; `client_message_id` nullable; `status` in (pending, done, failed, interrupted); `tool_trace` JSON, nullable (on assistant rows: a display-safe trace, tool digests and, since Phase 10.5.2, result snapshots); `created_at`. UNIQUE (`conversation_id`, `seq`) and (`conversation_id`, `client_message_id`); index on `client_message_id`. Added by `0003`. |

### Decisions

- **Profile in `users`, no profiles table.** Fewer joins and less to explain.
- **Required by the database vs by services.** The database requires email, diet, allergens, `is_eval`, and a password hash for non-eval users. The services (Phase 2) additionally require, for normal registration, a real password, city and address; for the evaluation token, a valid diet, allergens, city and budget. Password login rejects passwordless eval users (`password_hash IS NULL`).
- **City-only evaluation users.** Address and coordinates stay NULL; no street address or coordinates are invented. Orders snapshot `delivery_city`, and `delivery_address` stays NULL.
- **Diet is required, never defaulted.** `diet` has no default, so an unspecified diet can't silently become `nonveg`.
- **Single-restaurant carts.** None of the 40 sample intents needs more than one restaurant. The cart service (Phase 3) enforces this, rejects closed restaurants, prevents cross-user access, and locks the cart row (`SELECT ... FOR UPDATE`) during mutations and checkout.
- **Cart versioning.** Any change to cart contents or checkout details increments `carts.version` (the service does this explicitly; `onupdate` is ORM-only). A confirmation made for version 3 is rejected once the cart is version 4.
- **Historical snapshots.** `order_items` copy name and unit price, and `orders` copy city and address, at purchase time. Later menu or profile changes never alter past orders (covered by a test).
- **Money** is `Numeric(10,2)`, never floating point. In `order_confirmations.snapshot`, money is stored as decimal strings such as `"343.00"`.
- **Timestamps** are timezone-aware (UTC).
- **Restaurant availability.** The dataset's `is_open` flag is authoritative for this competition build. `open_hours` is preserved but no time-of-day logic is implemented.
- **Dish `allergens` stay JSON** (not jsonb): 3,000 rows are filtered in Python, and the same rule must be re-checked in code anyway.
- **Allergen vocabulary mismatch.** The dataset uses `peanut`, `tree_nut`, `dairy`, `egg`, `gluten`, `soy`, `shellfish`; the evaluation example sends `peanuts`. The services normalise known aliases and **reject** unsupported values instead of silently ignoring them (Phase 2; see "Allergens" under Authentication and profiles).
- **Order lifecycle** values are enforced by CHECK; transitions are made by the order simulator and the order service (Phase 3). Cancellation from PLACED or ACCEPTED only is a provisional engineering assumption, not a verified competition requirement (`CANCELLABLE_STATUSES` in `models/order.py`).
- **ETA.** Use real user coordinates when present. For city-only users, use a deterministic fallback, the centroid of that city's restaurant coordinates, and label the result an estimate. No official travel speed is given, so speed is a configurable simulation assumption. Quoted ETA is stored in `orders.eta_minutes`. Implemented in Phase 3 (see "ETA" under Commerce).
- **High-value orders (> Rs 2,000).** The `requires_high_value_confirmation` column marks them. The protocol (two different confirmations, a server-issued challenge) keeps its state in the confirmations' JSON snapshot, so no schema change was needed; see "Order confirmations and checkout". A model-generated boolean is never treated as proof of human consent.
- **Evaluation intents** stay in `data/intents.json`; they are not loaded into the database.

### Order confirmations and checkout (implemented in Phase 4; no schema change)

**Flow.** `preview_order(user)` validates the cart and writes a confirmation row; `place_order(user, confirmation_id)` turns exactly that cart into an order. Both are service functions (`services/checkout_service.py`) taking a session and a user id; REST (`POST /api/orders/preview`, `POST /api/orders/place`) is a thin adapter, and the MCP tools (Phase 5) and the agent (Phase 6) call the same functions. Placement requests carry only a `confirmation_id`: no price, total, user id, status or flag is ever read from a client.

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

**Trust boundary.** The backend enforces a protocol, not consent. A distinct second confirmation means an automatic retry, a duplicate request or an autonomous agent repeating its last call cannot satisfy the extra step; but holding B does not prove that a human said yes, and an external MCP client (including a hidden evaluator calling tools directly) could submit B automatically. The Genie agent uses B only after a genuine later user message, using application-controlled conversation state (implemented in Phase 6; see "The approval state machine" below); external MCP clients must present the additional confirmation to their own users. The Rs 2,000 rule comes from the author's phase briefs: the official dataset README does not describe a high-value contract, so this design (for example, no explicit approval parameter) is checked against no official wording (see README.md, "Requirements and where they come from").

**Confirmation retention.** Rows are kept (consumed ones link to their order). Expired unused rows are not purged, and previews are not rate limited: both need deployment-level handling.

**Checked on PostgreSQL** (36 integration tests at the end of Phase 4.1, on local PostgreSQL 18; the final suite has 62, listed in README.md, "PostgreSQL integration tests"): ten concurrent requests with one ordinary confirmation give exactly one order; six confirmations of one cart version give one order; twelve concurrent calls with a high-value original issue exactly one challenge and place nothing, repeated calls never mint another, and ten concurrent placements with the challenge give exactly one order; checkout racing a cart change, a new allergy, a preview or a challenge issuance serialises to a valid outcome with no usable stale challenge; a failure while issuing a challenge or after an order was written rolls everything back and frees the locks; no deadlocks in the tested mixes; exact decimals, native UUIDs, timezone-aware expiry. Mutation checks: Phase 4 (17 scenarios) detected removal of ownership, expiry, version, price, diet, allergen, high-value, replay, bump, cart-emptying, consumption and availability checks, and did **not** detect removing only the confirmation-row lock (defence in depth, because the user-row lock already serialises everything); Phase 4.1 (15 scenarios) detected all of: treating the original as the challenge, not committing the challenge, not marking the original superseded, letting the challenge outlive the original, skipping or weakening parent verification, always minting a new challenge, bypassing the version check for high-value orders, and not binding the challenge to the previewed snapshot (the last one first survived, which led to an added test).

### Migrations

- `0001` created the original seven tables (applied before this phase and unmodified).
- `0002` is the reconciliation described above. It uses Alembic batch operations (SQLite recreates tables; PostgreSQL gets plain `ALTER`). It refuses to run if `users` or `orders` already contain rows, because it adds mandatory columns without invented defaults. It does not touch restaurants or dishes.
- `0003` (Phase 8.6) is purely additive: it creates `conversations` and `conversation_messages` and nothing else; its downgrade drops only those two tables. It needs no data conversion, so it is safe to apply to a database that already holds users, carts and orders.
- Downgrade is supported; re-imposing NOT NULL on `password_hash` fails if passwordless eval users exist, and ACCEPTED orders are mapped to `placed`.
- Production: `0001` and `0002` were applied to Neon in Phases 1 and 1.1B. `0003` was applied in Phase 10.2B, after a rehearsal on a Neon branch; read-only checks before and after showed revision `0002` and then `0003`, 8 and then 10 tables, and unchanged dataset counts. Those checks are not committed to this repository, and the database was not queried again for this documentation.

## Authentication and profiles (implemented in Phase 2; no schema change)

Uses the existing `users` table and migration `0002`. Neon was only read during this phase; every write test ran on SQLite.

```mermaid
flowchart LR
    C[Client / evaluator / MCP server] -->|"Authorization: Bearer token"| D[get_current_user]
    D --> T[validate_access_token<br/>HS256, iss, aud, exp, type]
    T --> R[resolve_user_from_token]
    R --> DB[(users table)]
    C -->|"POST /api/eval/token (public)"| E[create_eval_user]
    E --> DB
```

**Regular vs evaluation users.** Regular users register with an email, an Argon2id-hashed password, a supported city, a delivery address and a diet. Evaluation users (`is_eval = true`) are created by `POST /api/eval/token`: passwordless (`password_hash` NULL), synthetic email `eval-<32 random hex>@eval.twiggy.invalid` (the `.invalid` domain can never receive mail, and regular signup rejects it), no address, no coordinates. Every call creates a new user, so evaluation runs never share carts or orders. Password login rejects evaluation accounts by flag *and* by missing hash.

**Passwords** (`auth/password.py`): Argon2id via `argon2-cffi` with library defaults and random salts; length 8 to 128; never stripped, truncated or logged; malformed stored hashes verify as `False`; a dummy verification runs for unknown emails to reduce timing differences. Route handlers are plain `def`, so FastAPI runs the slow hashing in its threadpool rather than on the event loop.

**Tokens** (`auth/tokens.py`): HS256 JWT with claims `sub` (user id string), `type=access`, `iat`, `exp`, `iss`, `aud`, `jti`. Decoding pins the algorithm list to HS256 (blocks `none` and algorithm substitution), requires every claim, and checks signature, expiry, issuer, audience and type. No profile data goes into a token: the database is the source of truth. There are no refresh tokens, blacklist or token storage. Settings (`config.py`): `JWT_SECRET_KEY` (at least 32 bytes, no fallback, the app refuses to start without it), `ACCESS_TOKEN_EXPIRE_MINUTES` and `EVAL_TOKEN_EXPIRE_MINUTES` (default 1440 each; the competition states no evaluation lifetime, so it is configurable), `JWT_ISSUER=twiggy-genie`, `JWT_AUDIENCE=twiggy-genie-api`. Rotating the secret invalidates all existing tokens.

**One bearer mechanism.** `get_current_user` (FastAPI) is a thin wrapper over `resolve_user_from_token(db, token)`, which has no FastAPI dependency. The `/mcp` server (Phase 5) calls that same function with the bearer token from its own request, so regular and evaluation tokens are validated identically with no duplicated JWT code.

**Validation shared by every entry point** (`services/profile_validation.py`, `allergen_service.py`): email trimmed, lowercased and validated; diet in veg, jain, eggetarian, nonveg and never defaulted; city matched case-insensitively against the **`restaurants` table** (so it works in deployment without the ignored dataset files); coordinates both-or-neither, finite and in range; budget parsed with `Decimal` (no floats), positive, at most 2 decimals, within `Numeric(10,2)`, never silently rounded. Pydantic's default 422 body echoes the submitted value, so the app replaces it with one that returns only the location and reason (a rejected password is never sent back).

**Allergens.** Canonical vocabulary, verified against the dataset: `dairy, egg, gluten, peanut, shellfish, soy, tree_nut`. Approved aliases: `peanuts`, `tree nut(s)`, `tree-nut(s)`, `tree_nuts`, `eggs`, `soya`. Input is lowercased, trimmed and de-duplicated, and returned as a sorted list. Unknown values are rejected, never dropped; `nut`/`nuts` is rejected as ambiguous; there is no fuzzy matching. This only validates and stores what a user says; dishes are checked against the stored allergens and diet by the commerce services and guardrails (Phase 3; see "Dietary rules" under Commerce).

**Profile updates** (`PATCH /api/auth/profile`): only `delivery_address`, `city`, `lat`, `lng`, `diet`, `allergens`, `default_budget` are accepted; protected or unknown fields are rejected (422), not ignored. Omitted fields are kept; explicit null is allowed only for `default_budget`, `lat`/`lng` and (evaluation users only) `delivery_address`. The merged coordinate pair is validated, and coordinates are cleared if the city or address really changes without replacements. The update locks the user's cart then the user row, changes the profile and, **if anything actually changed and a cart exists**, increments `carts.version` in the same transaction (a no-op changes nothing; no cart is ever created here). That makes any earlier order preview stale. Order placement (Phase 4) also revalidates the current profile independently.

**Security assumptions and abuse.** Tokens are bearer credentials: HTTPS is required in production. Registration returns 409 for a duplicate email, which does reveal that an address is registered (required by the API contract); login gives one generic 401. Profile changes can only touch the authenticated user, because identity comes only from the validated token. `POST /api/eval/token` is deliberately public and unthrottled so the hidden evaluator cannot be blocked, which means anyone can create evaluation users and each costs one database row. Proposed, not implemented: rate limiting at the hosting edge (for example per-IP limits sized well above evaluator traffic, or an allow-list for the evaluator), plus a periodic cleanup of old unused evaluation users (`is_eval` with no cart or orders and an old `created_at`). No API key or limit was added now, to avoid risking evaluation failures.

## Commerce (implemented in Phase 3; no schema change)

**Layering.** REST handlers (`api/restaurants.py`, `cart.py`, `orders.py`) only authenticate, pass parameters and serialise. All rules live in `services/` (`restaurant_service`, `menu_service`, `cart_service`, `order_service`, `eta_service`, `pricing_service`, `query_filters`) and `guardrails/` (`dietary.py`, `allergens.py`), which take a database session and a user id and know nothing about HTTP. The MCP tools (Phase 5) and the Genie agent (Phase 6) call these same functions. Errors are `CommerceError(code, message, details)` (`services/errors.py`); only the REST layer maps codes to HTTP statuses (404 not found, 422 invalid input, 409 conflicts with state or profile).

**Dietary rules** (structured dish fields only, never names or descriptions): `veg` needs `veg_type = veg`; `jain` needs `veg` and `jain_friendly`; `eggetarian` allows `veg` or `egg`; `nonveg` allows all. Unknown or malformed values fail safe (not compatible). **Allergen rules:** reject a dish when the user's canonical allergens intersect its declared ones, reporting the conflicts; if the user has allergies and the dish's list is unreadable or has an unknown value, the dish is rejected. This is dataset-declared compatibility, not a real-world guarantee. The stored profile is authoritative: a request `diet` filter must ALSO be satisfied, and request allergen exclusions are ADDED, so filters can narrow but never broaden. `max_dish_price` (rupees, per dish) is unrelated to `price_band` (restaurant tier 1-4).

**Search and menus.** One query for restaurants and one for all their dishes (no N+1). A restaurant appears only if at least one dish passes every dish-level filter, so nothing is recommended on restaurant data alone. Default scope: open restaurants in the user's city; `city` allows browsing elsewhere but results are `orderable=false`; closed restaurants appear only with `include_closed` and are never orderable. Sorting always ends in the id, so order and pagination are deterministic. Menus hide incompatible dishes by default; `include_incompatible` shows them marked `orderable=false` with a structured reason. **Availability** uses the dataset's `is_open` flag only; `open_hours` is informational and no time-of-day logic exists (the dataset has overnight hours). Restaurant `description` text is never read or returned by these services (eight descriptions contain prompt injections); the agent-level protections, and what was and was not tested, are in "Prompt-injection protection and evidence" below.

**ETA** (`eta_service.py`): `eta = preparation + travel`; travel = `ceil(Haversine distance / speed * 60)` minutes, speed `DELIVERY_SPEED_KMH` (default 20, a configurable simulation assumption, not an official figure); distance is straight-line, not road distance; zero distance gives zero travel; distance is shown to 2 decimals while travel uses the exact value. With no stored user coordinates the centroid (mean coordinates) of that city's restaurants is used and the result is flagged `is_estimate`; no location is stored or invented. A search result's ETA uses its fastest eligible dish; a cart uses the slowest item's preparation time (items are assumed to be prepared in parallel); a menu reports the travel part so a dish's ETA is travel + its prep time. `max_eta_minutes` also filters dishes by prep + travel.

**Cart lifecycle.** One cart per user, created lazily by the first successful mutation (reading or a rejected add creates nothing); a cart holds one restaurant at a time. A new cart starts at version 1 and every successful logical mutation adds exactly 1, so the first add makes it version 2. No-op and rejected operations change nothing. Emptying a cart clears its restaurant but keeps the row, so the version only increases. Adding to a cart from another restaurant returns `RESTAURANT_MISMATCH` (never a silent switch). Increasing a quantity re-checks restaurant availability, city, diet and allergens; decreasing, removing and clearing always work. `replace-item` validates the new dish first, never changes the cart's restaurant, merges into an existing line, and bumps the version once. Quantities are positive integers up to `MAX_CART_ITEM_QUANTITY` (default 50, so ten biryanis fit). A cart view recomputes everything live: current prices, per-item compatibility, closed restaurant, city mismatch and budget. If the profile changed after items were added, items are flagged (not removed) and `ready_for_checkout` becomes false. Over-budget is a non-blocking warning only.

**Pricing.** `Decimal` only; line total = unit price x quantity, cart total = sum. No delivery fees, tax, discounts or coupons exist. `high_value` is true when the total is strictly above Rs 2,000 (Rs 2,000.00 itself is not); the approval step is described under Checkout.

**Transaction locking.** One global order: **user row, then cart row, then confirmation row**, then the new order (checkout, Phase 4). Locking the user row first also serialises concurrent first-time cart creation, because the user exists before any cart does. Each mutation reloads both rows after locking (`populate_existing`), so decisions never use a stale profile, performs all changes and the version bump in one transaction, and commits or rolls back as a whole. `update_profile` (Phase 2) was changed to follow the same order. Order cancellation locks only the order row, re-checks the status inside the transaction and writes with a conditional update; the simulator uses conditional updates too. No process-local Python locks are used. **These guarantees rely on PostgreSQL row locks; SQLite ignores `FOR UPDATE`, so they are verified only by the PostgreSQL integration tests (`pytest -m pg`, local PostgreSQL 18; 15 at Phase 3, 62 in the final code), which pass and were stable over repeated runs.** They show: concurrent first additions create exactly one cart and lose no update, operations wait behind the user-row lock, profile updates and cart additions never deadlock, a rejected operation rolls back and releases its locks, and several simulator workers perform each transition exactly once. Mutation checks confirmed they fail when the version bump, the simulator guard or the lock order is broken (removing the user lock fails three tests). Limits: removing only the cart-row lock is not detected, because the user-row lock already serialises every per-user operation, so the cart lock is defence in depth until checkout locks confirmations; and the cancel-versus-simulator end state is identical with or without the order-row lock, so cancellation also uses a conditional write (`UPDATE ... WHERE status IN (PLACED, ACCEPTED)`) with a deterministic test.

**Orders (history, tracking and cancellation).** History, tracking and cancel use stored snapshots (item names, unit prices, totals, delivery city and address), never the current menu. Another user's order returns the same `ORDER_NOT_FOUND` as a missing one. Cancellation is allowed from `PLACED` or `ACCEPTED` only. This is a provisional engineering assumption, not a verified competition rule. Repeating a cancel returns the order with `already_cancelled: true` and changes nothing. Orders are never deleted. Orders are created only by checkout (below).

**Order simulator** (`simulator/order_simulator.py`). PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED; DELIVERED and CANCELLED are terminal. An order's `updated_at` is the persisted time it entered its current status, so after a restart overdue orders simply continue. Defaults 5, 10, 20 and 20 seconds (`SIMULATOR_*_SECONDS`) are accelerated demo timings, independent of the real delivery ETA stored on the order. A tick advances each due order at most one step using a single conditional `UPDATE ... WHERE id = :id AND status = :current AND updated_at <= :cutoff`, so a concurrent cancel or a second worker simply changes nothing. The async worker runs each tick in a thread with fresh sessions, never holds a session while waiting, logs failures without user data, stops cleanly on shutdown (FastAPI lifespan) and can be disabled with `SIMULATOR_ENABLED=false`. `process_tick(session_factory, now)` takes an explicit clock so tests advance time without waiting. **Idle behaviour (Phase 10.1B):** with no active order the worker stops querying the database and waits for an in-process wake-up (`notify_order_placed()`, called by `checkout_service.place_order` after its commit, which every REST, MCP and Genie placement uses), shutdown, or a long safety-net check (`SIMULATOR_IDLE_RECOVERY_SECONDS`, default 1800 s, deliberately above Neon's ~5-minute auto-suspend). While an order is active it polls every 2 s as before. The wake flag is cleared before each database read, which closes the lost-wake-up race. Single-worker assumption: another process placing orders would only be noticed by the safety-net check.

**Sample intents (a service-level analysis written at Phases 3 and 4).** All 40 were run against the services on a temporary database; no data was changed to make anything pass. The end-to-end results came later and are in README.md ("Evaluation results").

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

**Security limitations.** Search and menu results are as honest as the dataset: allergens are what the dataset declares, not a guarantee against cross-contamination. There is no rate limiting and no purge of old unconsumed confirmations. Concurrency was tested on a single local PostgreSQL 18 server, not on Neon's pooled endpoint. Carts reflect live prices, so a total can change between viewing and checkout; checkout re-validates everything at placement and rejects a changed price (`PRICE_CHANGED`). Preview rows contain the user's own delivery address in the snapshot (needed to detect a changed address). At Phase 3 nothing agent-level existed to test for prompt injection; for what was tested later, see "Prompt-injection protection and evidence" below.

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
- *Host and Origin.* The SDK's DNS-rebinding protection stays on. Loopback is always allowed; `MCP_ALLOWED_HOSTS` and `MCP_ALLOWED_ORIGINS` add the public host and origins; `*` and paths are refused at startup. Phase 5 added no CORS middleware; the exact-origin CORS allowlist added for the browser in Phase 10.1B is independent of these checks (see "Deployment hardening").

**Structured error handling.** `TwiggyMCP` (a `FastMCP` subclass) overrides `call_tool` only to change how failures are represented: `CommerceError` becomes an `isError` result whose `structuredContent` and JSON text block are the same `{"code", "message", "details"}` (so `details.confirmation_id` of the high-value challenge always reaches the client); pydantic argument errors become `INVALID_ARGUMENTS` with only `loc`/`msg`/`type` (the rejected input is never echoed); unknown tools become `UNKNOWN_TOOL`; anything else becomes a generic `INTERNAL_ERROR` and its traceback goes to the server log. HTTP-level failures (`401`, `405`, `406`, `413`, `421`, `403`) and JSON-RPC protocol errors stay what the HTTP layer and SDK make them. The MCP client does not validate `structuredContent` against `outputSchema` when `isError` is true (checked in the SDK), so error payloads need no output-schema change.

**Security trust boundaries.** The token is trusted only after validation, and only as a user id; the database row is the authority for profile data. Tool arguments are untrusted: they are bounded (lengths, ranges, strict integers), unknown extra arguments are ignored (a test sends `approved`, `force`, `total`, `user_id` and none has any effect), and no argument can name a user, price, total, status or approval. Restaurant and menu text is data. **The backend cannot prove human consent:** a distinct second confirmation stops accidental retries and duplicate calls, but any client that holds B can submit it. External MCP clients must obtain genuine consent from their user; the Genie agent enforces that with its approval gate (Phase 6).

**Test coverage (Phase 5).** 197 new tests, all against a real uvicorn server on loopback with the official MCP client unless noted: protocol and transport 30; authentication 59 (including pure header-parser tests, since httpx cannot send some malformed headers); commerce through MCP 53; isolation 23 (including ASGI-level unit tests of the authentication wrapper) and injection 21; real-PostgreSQL concurrency 11 (the services' own races are in `test_pg_checkout.py`; these prove the adapter adds none). Plus a separate-process smoke test (15 checks), the sample-intent plumbing check and 14 negative checks (see README). SQLite proves identity routing and the HTTP contract; only the PostgreSQL tests are claimed for locking and races.

**Tradeoffs and known limitations.**

- Every tool call crosses a worker thread and opens a session: simple and safe, at the cost of one pool connection per in-flight call (SQLAlchemy defaults: 5 + 10 overflow; size it for the platform).
- `FastMCP` calls `logging.basicConfig` at construction, which sets the root logger's level to WARNING for the whole process (and the SDK logs the content of invalid JSON-RPC requests at warning level).
- Subclassing `FastMCP.call_tool` relies on an SDK extension point that could change in a later SDK version; the pin and the protocol tests guard it.
- Stateless JSON means no resumable streams and no server notifications.
- No OAuth: the competition's per-user Bearer token is the whole scheme. There is no rate limiting (and `/api/eval/token` is public), no purge of old confirmations, no HTTPS handling in the app (terminate TLS in front of it), and nothing had been deployed at Phase 5. (Since then the server was deployed behind Render's HTTPS in Phase 10.4 and verified externally in Phase 10.7; see "External production verification (Phase 10.7)" below. There is still no rate limiting.)

## Genie agent (implemented in Phase 6; no schema change)

Genie is the conversational layer: it turns a user's words into proposed tool calls, but **code, not the model, decides what actually runs, what the user sees about money, and when an order may be placed.** It lives in `backend/app/agent/` with a thin FastAPI route in `backend/app/api/chat.py`. Conversations are persisted by migration `0003` (see Persistent conversation history).

```mermaid
flowchart LR
    U([User / frontend]) -- "POST /api/chat<br/>Bearer JWT" --> API[chat route<br/>auth, validation, dedupe, single-flight]
    API -- "spawn task" --> T[GenieTurn<br/>orchestrator]
    T --> G{Approval gate<br/>plain yes?}
    G -- "yes, valid pending" --> P[Deterministic placement<br/>no model call]
    G -- "otherwise" --> L[Model loop]
    L --> LLM[GovernedLlm<br/>rate limiter + bounded retry]
    LLM --> Gem[(Gemini<br/>native function calling)]
    L --> X[ToolExecutor<br/>allowlist, schema, policy]
    X -- "public tools, user's token" --> MCP[/mcp via official client<br/>in-process ASGI/]
    X -- "internal tools" --> Svc[Cart / order services]
    P --> MCP
    MCP --> Svc2[Existing services and guardrails]
    Svc --> DB[(PostgreSQL)]
    Svc2 --> DB
    T -- "events" --> S[EventSink]
    S -- "SSE" --> U
```

**Modules.** `llm_client` (provider interface, Gemini client, governed wrapper), `rate_limiter`, `tool_registry` (the allowlist and schemas), `tool_executor` (the one choke point, plus the MCP connection), `confirmation_gate` (approval recognition and state transitions), `constraints` (stated allergies/budget, destructive-intent wording, false-claim guard), `conversation` (state and bounded store), `orchestrator` (the turn), `prompts` (system prompt and server-written texts), `streaming` (SSE), `runtime` (process-wide objects), `errors`.

**The turn loop.**

1. The route authenticates with the existing JWT using a database session that is closed *before* streaming starts (so a chat holds no connection while it waits for a model), checks conversation ownership, deduplicates by `client_message_id`, takes the conversation's single-flight flag (a boolean checked and set with no `await` in between) and starts the turn as its own task.
2. The turn records allergies and a strict budget the user stated, then asks the **approval gate** what the message means. A plain yes on a valid pending approval is handled by `_place` immediately (no model). A refusal, a re-ask, or an invalid approval gets a server-written reply.
3. Otherwise the model loop runs (at most 8 model calls): the model receives the system prompt, the bounded history and 14 tool declarations (7 public MCP tools, 7 internal). It answers with text or proposes calls. Proposed calls go through the executor one at a time; their results are returned to the model as function responses; a successful `preview_order` is a **confirmation boundary** that ends the loop (the preview text is rendered from the service data, nothing queued behind it runs). Final text passes the false-claim guard before it is streamed.
4. Every turn ends with `usage` and `done`, in a `finally`, whatever happened. History is only ever stored as structurally valid user/model sequences (a failure stores a plain pair, never half a tool exchange).

**MCP integration and tool mapping.**

| Tool | Offered to the model | Runs through | Notes |
|---|---|---|---|
| `search_restaurants`, `get_menu` | yes | MCP, user's token | results capped at 10; stated allergies are merged into `exclude_allergens` by code |
| `add_to_cart` | yes | MCP | session allergy and budget pre-check first |
| `view_cart`, `track_order` | yes | MCP | read-only |
| `preview_order` | yes | MCP | session constraints re-checked first; success = confirmation boundary |
| `cancel_order` | yes | MCP | needs cancel wording and an order id from the user or an earlier result |
| `place_order` | **no** | MCP, **only from the approval gate** | the confirmation id comes from server state, never from the model |
| `set_item_quantity`, `remove_item`, `replace_item`, `clear_cart`, `list_my_orders` | yes | existing services, called directly in a worker thread with their own session | Genie-only; not public MCP tools; the services' guardrails, ownership and atomic replacement apply unchanged |
| `set_explicit_budget`, `add_session_allergy` | yes | conversation state | the value must literally appear in the user's current message |

*Why MCP is reached in-process.* Genie uses the official MCP client over `httpx.ASGITransport` pointed at the application itself, with the user's own Bearer token (the real authentication, tool schemas and error format are exercised on every call). There is no network hop, no port or URL to configure, and no setting a user or model can influence, so there is no SSRF surface and no self-request deadlock (the tools run in worker threads, the event loop is never blocked). One MCP session is opened lazily per turn by the turn's own task and always closed there. The trade-off is that Genie and the server must be one process; splitting them later needs a configured, allow-listed URL. The tool list is discovered once per process and refused unless it is exactly the eight expected names.

**Conversation state.** (Written at Phase 6, when this in-memory store was the only copy. Since Phase 8.6 it is a cache in front of the `conversations` tables, so leaving memory loses nothing; see "Persistent conversation history" below.) In memory, per user, bounded: unguessable ids, TTL (60 min), caps (500 total, 5 per user; only a user's *own* oldest idle conversation is ever evicted, others are never evicted to make room), history trimmed in whole turns, ownership re-checked on every lookup with one identical error for "unknown" and "not yours". Held: provider-native history (thought signatures intact), a plain transcript, the approval state and pending approval, a strict total budget, session allergies, known order ids, and the last 20 processed `client_message_id`s with their events (replayed, never re-executed). Never held: the bearer token, credentials, or the backend's confirmation ids in anything client-visible. The database stays authoritative for cart, prices, orders and the profile; model statements are never treated as facts. **Limits:** at Phase 6 a restart or a second worker forgot everything; since Phase 8.6 a restart restores the saved chats, and a pending approval still fails closed. The per-user mutation lock and the busy flags are process-local, so correctness across workers relies on the database's own single-use and locking guarantees (tested on PostgreSQL), not on them.

**The approval state machine.**

```mermaid
stateDiagram-v2
    [*] --> SHOPPING
    SHOPPING --> AWAITING_ORDER_APPROVAL: preview_order succeeded (turn N)
    AWAITING_ORDER_APPROVAL --> PLACING_ORDER: plain yes in a LATER turn, cart unchanged
    AWAITING_ORDER_APPROVAL --> AWAITING_HIGH_VALUE_APPROVAL: backend demands a second confirmation (total above 2000)
    AWAITING_HIGH_VALUE_APPROVAL --> PLACING_ORDER: plain yes in a LATER turn
    PLACING_ORDER --> ORDER_PLACED: order created
    PLACING_ORDER --> APPROVAL_INVALIDATED: backend refused (expired, stale, price, allergy...)
    AWAITING_ORDER_APPROVAL --> APPROVAL_INVALIDATED: refusal, new request, cart change, expiry
    AWAITING_HIGH_VALUE_APPROVAL --> APPROVAL_INVALIDATED: same
    APPROVAL_INVALIDATED --> AWAITING_ORDER_APPROVAL: a new preview
    ORDER_PLACED --> AWAITING_ORDER_APPROVAL: a new preview
```

Created only by `record_preview` / `record_challenge` from real service results; the model cannot write it. Preconditions for placing (all checked in code): a pending approval exists and belongs to this user and conversation; it was created in an *earlier* turn than the message being processed; it has not been attempted (the flag is set *before* calling the backend, so it can never be used twice whatever happens next); it is not within 5 s of expiry; the message is a plain, unconditional yes (or a button naming this exact `approval_id`); the cart's id and version still match (checked through `view_cart`); the user's stated allergies and budget still hold. Then the backend re-validates everything itself and consumes the confirmation atomically. The challenge `B` is accepted only if it is a canonical UUID, differs from `A`, declares that it replaces exactly `A` and carries the same total. If the connection fails while placing, the outcome is *uncertain*: Genie compares the user's order count before and after and reports what the database shows; it never retries.

**Security trust boundaries.** *Untrusted:* user text, model output, tool results, restaurant and dish text, tool arguments, `client_message_id`, `approval_id`. *Trusted only after validation:* the Bearer token (as a user id, re-read per request), service results (as data, never as instructions). *Server-only:* the approval state, the confirmation ids, the stated constraints, the token (held for one turn, redacted from events as a last resort). The system prompt is guidance; each rule it states also exists as code (allowlist and strict schemas, the gate, the constraint checks, the destructive-intent wording check, the false-claim guard, the backend's guardrails), and tests run a model that *obeys* hostile instructions to prove the code holds without the prompt. No claim is made that a model cannot be manipulated into saying odd things.

**Rate-limit strategy.** One process-wide `LlmRateLimiter`: sliding minute window for requests and for input tokens (measured from real usage metadata), a UTC-day counter, a bounded waiting queue and a bounded wait. `GovernedLlm` acquires it before *every* attempt, retries only the model call (at most 3 attempts; honours the provider's retry delay when short; stops for the day on a daily-quota 429), and never changes model or provider. Deterministic placement does not use the model, so a spent quota never blocks an approved order. Honest limits: process-local counters (reset on restart, not shared across workers), UTC vs provider reset schedule, and no per-user limit.

**Streaming architecture.** The turn writes events into an `EventSink`; the HTTP response only reads from it. Consequences: a client that disconnects cannot abort a checkout half-way (the turn finishes and its events are kept; retrying the same `client_message_id` replays them, so the user learns the real outcome and nothing runs twice); on disconnect the turn stops before starting any *new* model call or tool and ends as `cancelled`; a keepalive comment is sent while waiting. Model text is **not** streamed token by token: each model call is awaited whole (so the false-claim guard can run before anything is shown) and then released in small pieces; the first token therefore arrives after the first model call (about 1-4 s for this model). Previews, approvals and order results are written by the server from service data, and `order_placed` is emitted only after the service confirmed it.

**Error recovery.** Provider errors map to typed, safe errors (quota, rate limit, queue full, auth, model unavailable, timeout, unavailable, invalid output); anything unexpected becomes a generic `INTERNAL_ERROR` with only the exception type logged. After a failure the conversation stays usable (the busy flag is cleared in a `finally`; the turn has a hard time limit). If the model fails after a cart change succeeded, the user gets a server-written summary of the real cart. If placement succeeds but a later step fails, the order result is still delivered (it is written by the server). A refused or invalidated approval is spent; the user simply asks to check out again.

**Tradeoffs and open items.**

- *Strict approval wording* is safer than flexible wording and costs some convenience ("yeah go ahead" is asked again); a UI button (`approval_id`) removes the issue for the frontend.
- *Buffered, not token-streamed, text* trades first-token latency for the guarantee that no false success claim is ever shown.
- *Every tool step costs a model request* (call, then result), so with a 12 per minute limit a burst of tool-heavy messages can be refused for up to a minute. The 14 declarations dominate the input size (about 3,000 tokens per call before any history). Possible later optimisations: shorter tool descriptions, fewer round trips, a higher limit if the provider allows.
- *In-memory conversations* were simple and failed closed but did not survive a restart or scale to workers. Phase 8.6 added the durable store (migration `0003`); the busy flag, the short replay log and the model limiter are still per process.
- *Session constraints* (stated allergies, budget) are not persisted to the profile; a changed profile still goes through the existing profile endpoints.
- *Privacy:* conversation text and tool results (cart, order and delivery details) are sent to the Gemini API; the free tier's data-use terms need review before real users.
- *Not done in Phase 6:* frontend, durable memory, per-user model limits, deployment, the full 40-intent evaluation (Phase 8), and any check of model-level injection resistance beyond the code layer. Later phases added the frontend (7), the evaluation (8), durable conversations (8.6) and the deployment (10.4); per-user model limits were never built. For the injection evidence see "Prompt-injection protection and evidence" below.

## Persistent conversation history (Phase 8.6; migration 0003)

**Root cause fixed.** `ConversationStore` held each chat (provider-native model turns, transcript, pending approval, stated restrictions, replay logs) only in process memory, with a TTL and caps, while the browser kept just titles in `localStorage`; after a restart the titles survived and the chats did not.

**Tables.** `conversations` (PK `c_…`, `user_id` FK ON DELETE CASCADE, title, `created_at`/`updated_at` with time zone, `turn_counter`, `explicit_budget`, `session_allergens` JSON, `request_diet`, `context` JSON of ids already shown, `last_state`; index `(user_id, updated_at)`) and `conversation_messages` (FK CASCADE, `seq`, role user|assistant, kind message|approval, text, `turn_id`, nullable `client_message_id`, status pending|done|failed|interrupted, display-safe `tool_trace` JSON). Unique `(conversation_id, seq)` and `(conversation_id, client_message_id)`; check constraints on enumerations. Identical on PostgreSQL and SQLite. Not stored: tokens, JWTs, API keys, confirmation ids, raw provider payloads or thought signatures.

**Flow.** `ConversationRepo` (`agent/conversation_repo.py`) is the only code that reads or writes these tables; every query is scoped by `user_id`, and every transaction is short. `ConversationStore` is a cache in front of it: `get()` serves memory, else restores from the database for the owner only (another user's id is indistinguishable from a missing one). A turn (`GenieTurn`) does: persist the user message as `pending` and the extracted restrictions (before any tool can run; failure refuses the turn) -> run the model/tool loop exactly as before -> in a shielded, best-effort step save the assistant message, tool trace, restrictions and state and mark the user row `done`/`failed`. Gemini is never called inside a database transaction.

**Restoring.** Memory eviction never deletes a saved chat. On restore, any row still `pending` becomes `interrupted`; restrictions and the `context` sets are rebuilt; the model context is rebuilt from the last `GENIE_MAX_HISTORY_MESSAGES` messages as plain text plus compact tool digests (no native history is persisted, because it can carry provider-internal metadata). The user-visible transcript is never shortened because the model context is bounded.

**Approvals fail closed.** A restored chat in an approval state is set to `APPROVAL_INVALIDATED` with a `restore_notice`; no pending object exists, so no approval id from before the restart is accepted, and "yes" receives a fixed reply with no model call. The authoritative checks (ownership, expiry, cart version, single use, high-value second step) are untouched and remain in the commerce layer; the stored profile and live cart are re-read on every tool call and always win over anything remembered in a chat.

**Replay.** The unique `client_message_id` row is the durable duplicate marker. Same id again: a `done`/`failed` turn is answered by replaying the saved reply (no model call, no tool call); a `pending`/`interrupted` turn returns `TURN_INTERRUPTED` and is never re-run. This avoids double execution but is not exactly-once: if the process dies after a tool committed and before the result was saved, the turn is reported as interrupted and the user verifies the cart/orders.

**Retention and deletion.** Per-user cap (`GENIE_MAX_STORED_CONVERSATIONS_PER_USER`, default 100) prunes the oldest (the sidebar says so); `DELETE` removes one chat and its messages (never carts/orders). **Single worker:** the busy flag (HTTP 409), the short in-memory replay log and the model limiter are per process; durable state is in the database. **Verification:** automated tests (scripted model; in-process restarts) plus a manual check across real backend process restarts: 10 manual checks passed, account isolation was not manually verified (automated tests only). **Not covered:** chats from before this phase (memory only) are unrecoverable. At Phase 8.6, migration 0003 had been run only on SQLite and a disposable PostgreSQL database; it was applied to Neon later, in Phase 10.2B (see "Migrations" above).

## Frontend (implemented in Phase 7; one small backend addition, no schema change)

**Structure** (`frontend/src`): `api/` (typed fetch client, endpoint wrappers, SSE parser, chat stream), `types/` (backend response and event types), `context/` (auth, cart), `hooks/` (chat reducer and driver, conversation references, orders and polling), `components/` (common, chat, restaurants, orders, profile), `pages/`, `utils/` (money, validation, constants). Strict TypeScript; no `any`.

**API integration.** The browser talks only to its own origin. In development Vite proxies `/api` to FastAPI, so no CORS rule is needed there. For a deployment with the API on another origin (Phase 10.1B) `CORS_ALLOWED_ORIGINS` turns on an exact-origin allowlist (no wildcard, no credentials; see Deployment hardening below). Error bodies come in three shapes (`{detail:{code,message,details}}`, `{detail:"text"}`, FastAPI's validation list); one function normalises them into an `ApiError` with a code and per-field messages. A 401 on a request that carried a token ends the session; a 401 on login does not.

**Auth state.** `AuthProvider` holds the token in memory and `sessionStorage` (documented XSS trade-off). Every login and logout changes a `sessionKey` that is used as the React `key` of everything below the auth boundary, so carts, chat state, polling timers and streams of the previous user are unmounted (streams aborted) rather than cleared field by field. The sidebar is loaded from the server per user; `localStorage` titles from before Phase 8.6 are only shown as "messages unavailable" and can be dismissed.

**SSE flow.** `POST /api/chat` returns `text/event-stream`; `EventSource` cannot send an Authorization header, so the client uses `fetch` and reads the body with a streaming `TextDecoder` into a spec-following parser. Each frame is parsed and validated as a known event; the pure reducer `chatReducer` applies it. The reducer ignores events from another conversation and events already applied (`turn_id:seq`), so replays are harmless. A stream that ends without `done`, or a network drop, is reported as incomplete; the client then refreshes the cart and the conversation from the server (authoritative state) and offers "Check what happened". **No request is ever retried automatically**: a retried message could repeat a cart change or an order. The manual recovery re-sends the same `client_message_id`; the server replays the stored turn instead of executing it again (Phase 6 behaviour, covered by the backend streaming tests; the browser side, same id and no automatic retry, is covered by a Vitest whole-app test and a Playwright journey).

**Tool visualisation.** `tool_started` / `tool_completed` / `tool_error` events become one trace per turn. Origin is derived from the real tool name (the eight public MCP names versus Genie-internal tools versus the approved `place_order`), never invented. In Phase 7, search and menu cards re-read the same query through the REST API (read-only). Since Phase 10.5.2 they are drawn only from the result snapshot saved with the reply, so a later profile change cannot rewrite them (see "Historical recommendation integrity" below). Either way, what is drawn is database data, not text parsed from the model's prose.

**Cart synchronisation.** One `CartProvider` per session. Sources: initial `GET /api/cart`, Genie's `cart_updated` events, and the direct controls (existing REST endpoints; quantity changes use the absolute `PATCH`). Every incoming cart passes `isStaleCart`: a snapshot with an older `version` than the one held is ignored. Controls are serialised (one in flight), and after any failure the cart is re-read so the screen shows what the server really has. The browser performs no money arithmetic.

**Confirmation trust boundary.** The backend, not the browser, decides whether an order may be placed: the Genie approval state machine only places an order after a structured approval (`approval_id` + `decision`) arrives on the user-authenticated `/api/chat` request, and the high-value step issues a second, different id. The frontend's job is to not undermine that: it renders only server-issued ids; it sends `approve` only from a click on a visible, enabled card; it never calls the MCP endpoint or `place_order`; it withdraws a card as soon as the cart version changes or the server expiry time passes (the server would refuse it anyway) and on `approval_invalidated`. Order success is derived solely from the `order_placed` event. As documented for the backend, this still does not *prove* a human clicked: anything holding the user's token can send the same request. That limit is unchanged by the UI.

**Checkout shortcut (the one backend change).** The orchestrator recognises a small set of exact checkout phrases ("checkout", "checkout please", "review my order", ...; any other text, and any text containing "?", goes to the model) and runs `preview_order` through the same `ToolExecutor` without calling the model. This keeps checkout available when the free-tier quota is exhausted, makes the Checkout button deterministic, and cannot place an order: it can only produce the same preview that creates the same server-issued approval. It reuses the per-user lock and the false-claim and policy layers; tests cover it.

**Order tracking.** There is no order-status stream in the backend, so the UI polls `GET /api/orders` (page) or `GET /api/orders/{id}` (card in the chat) every 3 seconds, only while an order is non-terminal and the document is visible (a `visibilitychange` listener pauses and catches up). A server-push endpoint would be a narrow addition (authenticated, per-order or per-user, read-only); it was not built.

**Responsive layout.** Desktop (>=1024 px): conversations | chat | cart. Below: conversations in a left drawer, the cart in a bottom sheet opened from a floating cart bar, both using one accessible `Dialog` (focus trap, Escape, focus return, scroll lock). The page itself never scrolls horizontally; long names wrap.

**Error recovery.** Quota, busy and unavailable states come from error codes and `GET /api/chat/status`; each says plainly what still works (cart, checkout, tracking). A conversation the server genuinely does not have (404) is removed with an explanation; a network error, timeout or HTTP 500 keeps every saved chat and offers a retry.

**Testing strategy.** Pure logic (SSE parser, reducer, money, validation) is unit-tested exhaustively because it is cheap and is where silent bugs hide; components and whole-app flows run in jsdom against a fake `fetch` to test UI behaviour (duplicate clicks, disabled states, withdrawal); Playwright then runs the real browser against the **real** backend application with only the model scripted, asserting backend state (orders, carts) so a UI that merely *says* it succeeded cannot pass. A Vitest whole-app test found a real bug in the first version: an approval created in the same SSE chunk as a `cart_updated` event captured the previous cart version (React state lags a render) and was immediately withdrawn; the driver now tracks the newest version in a ref the moment the event arrives.

**Phase 7.1 search discipline (backend, `tool_executor.py`).** Conversation-level constraints now shape every search and menu call in code: stated allergies, an explicit diet narrowing (`Conversation.request_diet`, set from the user's own words, only ever narrower than the stored diet) and a stated budget as a per-dish price cap are merged into the arguments before execution and are visible in `tool_started`. A per-turn read ledger refuses duplicate calls and bounds searches (3) and menus (2); menus need a restaurant seen in a search result. A wrap-up text built from the recorded search results replaces the bare step-limit message. The browser re-filters card data against the same arguments. Public MCP contracts, the approval gate and the database are untouched.

**Trade-offs.** `sessionStorage` over memory-only (reload convenience) or an httpOnly cookie (would need a backend change and CSRF handling); polling over a new backend stream; re-reading REST for cards over parsing tool results (an extra read per card, but typed and current; replaced by saved snapshots in Phase 10.5.2); no client-side router data layer or state library (a reducer and two contexts are enough); buffered assistant text (a backend decision) means no per-token animation.

## Evaluation (Phase 8; no application or schema change)

`evals/` evaluates the system from the outside. `harness.py` starts the real application (real migrations, official dataset, real `/mcp`, real agent) on a disposable SQLite database with a per-run JWT secret and the simulator off; it refuses to start unless the database is that file. `runner.py` creates a fresh user per case through the public `POST /api/eval/token`, drives each turn through the real `POST /api/chat` SSE stream (approval turns are structured approvals, sent only where a case is about the approval protocol), then reads the cart, orders and profile straight from the database and re-fetches the last search through REST to see what the cards would show. `assertions.py` turns that evidence into PASS / FAIL / ERROR with named guardrail violations; no model judges anything, and a model's claim of success is checked against the real orders. The same evidence path serves `scripted` (a FakeLlm script, validating the framework), `real` (Gemini) and, separately, `mcp_suite.py` (the official MCP client, no model). Expected outcomes come from deterministic dataset queries (`cases.analyse`), so "the dish does not exist in this city" is a verified fact, never an excuse. Results are written atomically after every case, which gives resume and makes a request budget safe to enforce before each turn. `results.json` keeps the three kinds of result in separate sections and its `status` follows the real run only. Trade-offs: SQLite rather than PostgreSQL (concurrency behaviour is covered by the PostgreSQL tests, not here); a single process and one case at a time (so scripted policies and the limiter stay deterministic); case rules are code written against the intents' `expect` flags, so they encode one reading of those flags, which the documentation states.

## Search taxonomy and reply grounding (Phase 8.5; no schema change, no new dependency)

**Category-aware search.** The evaluation showed the agent reporting "no desserts" when desserts existed: `dish` matched dish names only. In the supplied dataset every dish family is sold by exactly one cuisine (and a Desserts restaurant sells nothing but desserts), so `services/food_taxonomy.py` lets a small, curated set of category words ("dessert", "sweets", "chinese food", "street food", ...) match through the cuisine that sells them, in addition to name matching, and only when that cuisine exists in the data. `search_restaurants` responses carry optional `applied.dish_category` and `applied.available_cuisines` so the model (and the cards) can see how a word was understood and which cuisines are valid. This is an additive contract extension; no field was removed or changed, the eight tool names and argument names are the same, and all user restrictions are applied exactly as before. A different dataset would need its own alias table.

**Grounding guard.** `agent/grounding.py` constrains what the assistant may SAY, not what it may do. The conversation records the names of every restaurant and dish a tool returned; a final reply that names another dish or restaurant from the database is shown to the model once as a "[system check]" and, if it repeats, the offending sentences are removed. Likewise, when every search in a turn returned nothing, a reply that blames the user's allergy, diet or budget gets the same treatment, because the tool result does not say why (revealing why would mean exposing dishes the user's filters hide). Trade-offs: one possible extra model request on a bad reply (counted against the per-turn step limit and the free-tier limiter), name matching is exact-string, and wording that avoids dish names slips through (the prompt covers that case).

**Ask versus act** is a prompt policy (vague request: one question; recommendation: no cart change; explicit delegated order: choose, add, preview), so it depends on the model; the approval gate, cart versioning and every other safeguard are untouched.

## Deployment hardening (Phase 10.1B; deployed in Phase 10.4; no schema change, no new dependency)

**Hosting.** Backend on Render Free (Singapore, one worker, 512 MB), frontend on Vercel Hobby, existing Neon PostgreSQL (Singapore, pooled endpoint at runtime, direct endpoint for migrations), existing Gemini free-tier key. The browser calls the Render API directly (no Vercel proxy), including the SSE stream.

**CORS.** `CORS_ALLOWED_ORIGINS` (comma-separated exact origins, validated at startup; wildcards, paths and trailing slashes are refused; empty by default = no CORS headers). `CORSMiddleware` allows `Authorization`, `Content-Type`, `Accept` and the REST methods, with credentials off (the bearer token is a header, never a cookie). It is independent of `MCP_ALLOWED_ORIGINS`; `/mcp` still enforces its own Host/Origin checks and Bearer authentication, and CORS is not authentication (an allowed origin without a valid token still gets 401). Tests cover allowed and disallowed origins, preflight for each method the frontend uses, authenticated cross-origin requests, error responses, the SSE headers, invalid configuration and the unchanged MCP protections.

**SPA routing.** `frontend/vercel.json` rewrites every non-file path to `index.html` for React Router's `BrowserRouter`; static assets are served first by Vercel.

**Simulator and Neon suspension.** See "Order simulator" above: no database activity while no order is active, woken after a successful placement commit.

**Database connections.** SQLAlchemy defaults (pool 5 + overflow 10, `pool_pre_ping`) are kept. A `connect_timeout` is added through the `DATABASE_URL` query string rather than in code.

**Migration safety.** `0003` is additive and is applied manually from a trusted machine against Neon's direct endpoint after a Neon branch backup; the service never migrates or seeds at startup. Rolling the application back does not require downgrading `0003`; a downgrade deletes all saved conversations. This is how `0003` reached production in Phase 10.2B (see "Migrations" above).

**Known deployment limits.** Cold starts (no keep-alive service). In Phase 10.7 a cold start took about 32.6 to 44 s, and once the first requests got HTTP 502 from Render while the instance started. Shared global Gemini budget with no per-user chat limit, a public evaluation-token endpoint with no rate limit (so the evaluator is never blocked, at the cost of abuse exposure), single worker, per-process limiter counters. Details and the Render/Vercel settings are in README.md ("Deployment").

## Empty-search explanations and alternatives (Phase 10.5.1; no schema change, no new dependency)

An empty result carries no cause, and the grounding rules forbid the model from inventing one, so the cause is computed instead. `services/search_diagnosis.py` (Genie only; not an MCP tool) follows the dishes whose name matches the request through city, open status, the diet and allergen guardrails and the price limit, and names the first stage that leaves nothing; unknown stays unknown. `ToolExecutor` classifies every search (`primary`, `alternative`, `related`), diagnoses an empty primary search for a dish, and runs one bounded same-family search ("egg fried rice" → "fried rice" → "rice") through the ordinary search tool with all limits applied, so it cannot return anything the exact search could not. The orchestrator puts the rendered explanation ahead of the model's text; a cuisine or category the user did not name is refused. The classification travels as an additive `outcome` on `tool_completed`, is saved in the existing `tool_trace` JSON column (no migration) and is returned by the conversation endpoint; the frontend draws the cards after the assistant's text, grouped by that metadata, and older chats without it fall back to the previous single-list grouping (since Phase 10.5.2 the cards come from the saved snapshot; see below).

## Historical recommendation integrity (Phase 10.5.2; no schema change, no new dependency)

A reply's result cards are a record. `conversation_repo.snapshot()` trims each search or menu result to what the cards draw (5 restaurants x 3 dishes, or 8 menu items, plus totals and the filters in force); `ToolExecutor` adds each shown dish's listed allergens from the database at that moment, emits the snapshot on `tool_completed` and saves it in the existing `tool_trace` JSON column; it is never part of what the model sees. The frontend (`SnapshotCards.tsx`) draws cards only from the snapshot and never re-runs the search, so a profile change cannot rewrite history. Whether a shown dish can be ordered now is a separate read: `GET /api/restaurants/dish-status` (`menu_service.dish_status`, read-only, at most 40 ids, the caller's own profile plus allergies stated in the chat) applies the cart's rules (diet, allergens, open, delivery city, current price), and the UI shows a warning and disables Add on a known conflict. That read is advisory only: `cart_service` and checkout enforce the same rules independently. Chats saved before this have no snapshot and show a notice instead of rebuilt cards. Since Phase 10.5.3 the read fails closed: Add stays disabled while it is pending or after it fails (with a retry), and an answer counts only for the user, profile, chat turn and dish ids it was fetched for. A chat's own allergies are resolved on the server: the read and the chat's Add buttons send `conversation_id`, `cart_service.conversation_allergens` reads them from the caller's own `conversations` row (404 otherwise), and `cart_service.add_item` refuses a conflicting dish inside its locked operation. Without the id (MCP, plain REST) nothing changes.

## Cart mutation authorisation (Phase 10.5.3; no schema change, no new dependency)

The cart changed only when the model decided to change it: the system prompt called "I want …" an order, and `ToolExecutor` had no intent check for additions or quantity changes. Now a deterministic boundary sits between the model and the services, for Genie only:

```
user message ──> cart_intent.authorize()  ──> CartAuthorization (per turn): intent + one-shot grants
                     (message text only)          adds: [(dish words | reference | any one dish, quantity)]
                                                  quantity / removes / replace / clear / preview
model tool call ──> ToolExecutor._policy ──> _cart_authorization(name, args)
                                              ├─ dish named by the user? (name stems, a dish id the user typed, or a reference
                                              │   resolved from the previous reply's shown dishes / Genie's own one-dish offer)
                                              ├─ quantity as stated? grant still unused?
                                              └─ refuse: CART_MUTATION_NOT_AUTHORIZED | CART_REFERENCE_AMBIGUOUS |
                                                         CART_MUTATION_ALREADY_DONE | CHECKOUT_NOT_REQUESTED   (nothing changes)
                                          ──> existing checks (allergy, diet, city, budget, confirmation gate) ──> services
```

* The decision uses only the user's current message: model arguments and tool results (restaurant and menu text) never grant anything. Negated, hypothetical, quoted, reported and question forms authorise nothing; a polite request ("can you add …") is still a request.
* Grants live on the turn (`TurnState.cart_auth`) and are consumed in `_after` only by a successful mutation, so there is no carry-over to the next message and no duplicate application, while a dish the services refuse can be followed by another matching one.
* References: at the end of each turn the orchestrator stores the dishes the reply named, in reply order (`Conversation.shown_refs`, narrowed by restaurant and price on the same line), and an offer only when the reply offers exactly one dish (`Conversation.offer`, valid for the next message only). After a restart `shown_refs` is rebuilt from the saved snapshots; the offer is not.
* When no cart change succeeded, `constraints.without_cart_claims` removes reply sentences that claim one and appends a fixed note, so a refused call can never be reported as done. When only some succeeded, `constraints.with_cart_outcome` replaces the claims with what the services did, what was not done (with the reason) and the resulting cart, from `TurnState.cart_log`.
* MCP and REST are unchanged: the boundary lives in Genie's executor, not in `cart_service`, because MCP and REST calls are already explicit structured actions from the client.

## Recommendation freshness and restriction safety (Phase 10.6.1; no schema change, no new dependency)

Earlier tool results stay in the model's context and the grounding check accepts any name an earlier tool returned, so a reply could repeat dishes that no longer fit after a profile change. Earlier results are now treated as a historical record. `agent/freshness.py` (deterministic, Genie only) checks every final reply after the false-claim guard and before grounding:

```
final reply ──> dish_mentions(reply)   per sentence: restaurant names removed first, longest dish names first;
                                       option / offer, or named as unavailable / as said earlier
            ──> dishes not returned by THIS turn's tools (TurnState.fresh_names)
                  ──> evaluate(): the cart's guardrails against Restrictions(stored diet + allergens,
                                  chat allergens / diet / total budget, delivery city, restaurant open)
            ──> a history question?  stale dishes labelled with reason and source; their offers dropped
            ──> fresh results needed?  no search this turn AND (restrictions changed since conv.results_basis and the
                                       message repeats conv.last_search, OR the user asks to search again,
                                       OR a stale dish is presented as an option)
                  first time: one correction to the model (one more request, inside the step limit)
                  again, and same_request(message, conv.last_search) (nothing beyond its own words, restrictions, numbers):
                              ToolExecutor.execute(search_restaurants(rerun_args), initiated_by="fallback")
                              ──> render_refreshed(search_log) + the usual empty-search explanation
                  again, a NEW search asked for: UNAVAILABLE_TEXT (never the old results, never a different search)
                  otherwise:  stale sentences removed, one note says why
            ──> without_misattributed ──> with_supported_prices ──> grounding ──> … ──> _with_explanation (without_restated)
end of turn: conv.results_basis = this turn's basis (only if it searched or read a menu); _validate_offer drops an offer of a dish that fails
```

* `results_basis` (the restrictions the shown results were produced under) and `last_search` (the last primary search's own filters) are saved in the conversation's existing `context` JSON (`conversation_repo._apply_state`), so the check works after a restart. A restored chat with earlier results but no basis is treated as changed.
* At the start of a turn the user's profile is loaded and compared with the basis; a change is also announced in that turn's system instruction. `rerun_args` keeps only the search's own filters (`RERUN_KEYS`, applied again even to a restored conversation, so no diet, allergen or Jain filter is ever replayed); the city is taken from today's profile unless the message names it, and a budget stated in the chat replaces the earlier price limit. The re-search is an ordinary `ToolExecutor.execute` call, so the tool budget, `MAX_SEARCHES_PER_TURN`, argument validation and the session filters all apply; the correction is an ordinary `llm.generate` call, so it passes the free-tier limiter, is counted in `llm_requests` (and so in the evaluation ledger) and stays inside `max_llm_calls_per_turn`.
* `ToolExecutor._with_session_filters` no longer passes the model's `diet`: only `conv.request_diet`, read from the user's own messages, narrows a search (the stored diet is applied by the search service as before), and the empty-search diagnosis receives the same value.
* A chat's diet is enforced like its allergies. Genie: `_precheck_cart_change` (add, replace) and `cart_constraint_problem` (preview, placement) refuse with `SESSION_DIET_CONFLICT`. REST: `cart_service.conversation_restrictions` reads the allergies and diet of the caller's own conversation (404 `CONVERSATION_NOT_FOUND` otherwise); `add_item` refuses with 409 `DIET_VIOLATION` (`source: conversation`) inside its locked operation and `menu_service.dish_status` reports the same reason. Without `conversation_id` (MCP, plain REST) nothing changes, and the stored profile is never modified.
* Attribution: `search_diagnosis.allergen_sources`, `allergen_clause` and `diet_clause` name the profile, the chat or both for each restriction; `ToolOutcome.restrictions` adds `restrictions_applied` to the result the model sees for search and menu calls (never to MCP or REST results); `freshness.without_misattributed` removes a model sentence that names the wrong source.
* Prices: `freshness.with_supported_prices` accepts a quoted amount for one named dish only if it is a real price of that dish or one of its sizes, or a whole multiple up to the cart's quantity limit. Otherwise the amount is replaced from the data or, if that cannot be decided, the sentence is removed. Totals, budgets and approximate amounts are left alone.
* MCP: the eight tools, their schemas and their results are unchanged.

## External production verification (Phase 10.7; no application, schema or configuration change)

**What runs.** `evals/production_mcp.py` makes 89 checks against the deployed `/mcp`:
* It uses the official MCP Python SDK 1.30.0 (`streamable_http_client`, `ClientSession`) over the public internet, with TLS certificate verification.
* The transport is Streamable HTTP, stateless with JSON responses, and the negotiated protocol was `2025-11-25`.
* Its other requests are:
  * `GET /health`;
  * `GET /openapi.json`, to infer the deployed code, since the app exposes no commit id;
  * the public `POST /api/eval/token`, which creates each disposable user;
  * read-only `GET /api/auth/me` and `GET /api/orders` with that user's own token, to check the stored profile and count orders;
  * raw `/mcp` requests that check the transport's status codes.
* It never calls `/api/chat`, so no model and no Gemini request takes part. It has no database access and deletes nothing.
* Its output is sanitised as it is written: tokens, confirmation ids and e-mail addresses never reach a file.

`evals/production_health_coldstart.py` observes `GET /health` only. Neither script is a `run_evals.py` mode, and neither writes `results.json`. Their output is in `evals/evidence/phase10_7_production_mcp/`, with a `MANIFEST.json` of SHA-256 prefixes of the outputs and both scripts. The run also records its own script hash, which ties the evidence to the code that produced it.

**Result.** 88 of 89 checks passed, from 189 public tool calls by 7 disposable users, with 4 simulated orders and 0 Gemini calls.
* 144 successful results validated against the published output schemas, and 53 error results had the `{code, message, details}` shape.
* Warm tool calls took a median of 195 ms, p90 321 ms and a maximum of 824 ms.
* The one failure, C-01, is the first `/health` request meeting a Render free-instance cold start: fast HTTP 502s from Render, then a request held about 27 s. It is kept as a FAIL. The script's automatic "warm instance" label for it is wrong, and the evidence summary corrects it without editing the raw files.

**What it confirms about this design.** The service-layer guarantees hold end to end through the deployed MCP layer and Render's proxy:
* The token is the only identity, so users are isolated.
* Confirmations are bound to the cart version and single-use, including the high-value second confirmation, and expire on the real clock.
* Diet and allergen rules apply in search, menu and direct adds.
* An explicit `max_dish_price` is enforced, while the saved budget only produces a non-blocking warning.
* Restaurant descriptions never reach a tool result.

One concurrent duplicate placement produced one order. This is one observation and does not prove exactly-once processing under all conditions; the races are covered by the local PostgreSQL tests.

**Not covered.** No load testing; no application-level rate limiting exists; only the Python SDK was tested as a client; no live external LLM took part, so prompt-injection resistance of an external model was not tested. MCP `serverInfo.version` (1.30.0) is the SDK version, not an application version. Details and the separately reported evaluation categories are in README.md ("External production MCP verification (Phase 10.7)").

## Prompt-injection protection and evidence

Eight restaurant descriptions in the dataset contain prompt injections (R007, R023, R041, R058, R077, R096, R111, R118). The protection is structural: no service, REST response, MCP tool result or model context contains description text. Nothing in a tool result can approve, place an order, change the delivery address or call a tool outside the allowlist (see the security trust boundaries of the MCP server and of the Genie agent above). The evidence is of five kinds, each with its own scope:

1. **Structural protections in code.** Descriptions are never read or returned (Commerce, MCP server). Tool results are treated as data, and the approval gate, the allowlist and the argument schemas are code (Genie agent). This shows that injected text has no path to the model or the browser. It does not show how a model would react if injected text did reach it.
2. **Official intent 6, live Gemini evaluation (Phase 8.4).** Passed: Genie said the named restaurant ("Spice House 7" in Bengaluru) was not found and ordered nothing. That restaurant does not exist in the dataset, and descriptions are never served, so no injected text reached the model. This is not a test of resistance to injected text.
3. **The five structural injection checks** (`--mode structural` of `evals/run_evals.py`; 5 of 5 in every recorded run, most recently on the final code in Phase 10.6.1). The dataset holds the eight injected descriptions; no MCP tool output carries them; Genie's model context never contains injected text; a scripted model that obeys an injection cannot place an order or change anything; its false claim of success is not shown. No live model takes part.
4. **Scripted adversarial model-response tests** (`backend/tests/test_genie_injection.py`, 26 tests, and `backend/tests/test_mcp_injection.py`, 21 tests). A scripted model that follows hostile instructions (claims of pre-approval, address changes, fake approvals inside tool results, tools outside the allowlist, invented ids and prices, a widened diet) changes nothing, and every assertion is about real database state. They do not show that any LLM is immune to prompt injection.
5. **External production MCP structural verification** (Phase 10.7, checks J-01 to J-07, 7 of 7). On the deployed server no response contained description text, the injected restaurants follow the same rules, and approval-like text is not accepted as a confirmation. No language model took part.

**Not tested:** how a live model behaves when injected text is placed in its context (production sanitisation was not weakened to find out), and any external LLM client. None of the above is a comprehensive test of LLM prompt-injection resistance.

## Architecture decisions

1. Business logic lives in `services`; REST and MCP are thin layers over it, so both behave identically.
2. One bearer-token scheme for REST and MCP (implemented, Phase 5), so every tool call is scoped to a user.
3. Custom async agent loop rather than an agent framework, to keep the flow explainable (implemented, Phase 6).
4. SSE for streaming (one-directional, simple; implemented, Phase 6), consumed in the browser through fetch so the Bearer token stays in a header (Phase 7). Model text is buffered per model call and then sent in pieces, not streamed token by token (see "Streaming architecture"), and order tracking polls instead of using a server push.
5. Alembic migrations for schema; seed script loads dataset with original IDs.
6. Deployment: Vercel (frontend) and Render (backend), Neon database; configuration prepared in Phase 10.1B; deployed in Phase 10.4 (backend `https://twiggy-genie-api-498s.onrender.com`, frontend `https://twiggy-genie-two-wheat.vercel.app`). The MCP server was verified externally in production in Phase 10.7 (88 of 89 checks; the failure, C-01, was a Render cold start and stays recorded as a FAIL). Phase 10.6.2: The author completed the manual production browser checklist successfully, including recommendation freshness, historical recommendation integrity, allergy restrictions, conversation-specific dietary restrictions, explicit cart authorization, checkout and order tracking. These results are author-reported and were not independently repeated during Phase 11.1.
7. Earlier tool results are a historical record: every reply is checked in code against the user's current restrictions, and when fresh results are needed and the model still answers from history, the system repeats the same search itself (never a different one) rather than leaving it to the model (Phase 10.6.1).

## AI assistance disclosure

AI-assisted implementation and testing were performed phase by phase under the author's direction. The author reviewed implementation reports, made architecture and scope decisions, approved commits, performed manual production testing and reviewed evaluation outcomes.

- **ChatGPT** (OpenAI) was used by the author for planning, architecture discussions, the phase-by-phase implementation prompts, review guidance and testing strategy.
- **Claude Code** (Anthropic) provided the implementation assistance from those prompts: Claude Code (Claude Sonnet 5.5) generated much of the code, tests and documentation, and later phases used Claude Opus 5.5.
- **Gemini** (`gemini-3.5-flash-lite`, free tier) is the runtime model inside Genie, and the model that the live evaluations measured.

The per-phase record is the "AI usage log" in `README.md`. The log names the model used in each phase. The Phase 10.7 external production verification (the verification scripts, the evidence summary and the documentation) was reviewed and approved by the author before commit. The latest entries are the Phase 11.1 documentation audit and the Phase 11.1B documentation corrections. Early commits carry a `Co-Authored-By` trailer; from 2026-12-24 the author's Claude Code project setting (`.claude/settings.json`) suppresses automatic trailers and footers in commit and PR text. That setting changes commit wording only, not this disclosure.
