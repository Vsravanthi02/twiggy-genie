"""Order preview and atomic checkout. Shared by REST now and by the MCP tools and the Genie agent later.

THE CONTRACT
  preview_order(user)  validates the user's cart and stores a single-use CONFIRMATION (a row in order_confirmations)
                       bound to the user, the cart, the exact cart version and a snapshot of what was shown.
                       It creates no order and does not touch the cart (no version bump).
  place_order(user, confirmation_id) turns that exact cart into an order, or fails and changes nothing.

WHAT THE BACKEND ENFORCES (independently of any LLM or client)
  * the confirmation exists, belongs to the caller (someone else's id looks exactly like an unknown one), has not
    expired (default 10 minutes), has not been used, and still matches the cart (id, version, restaurant);
  * diet, allergens, restaurant availability, delivery city/address and prices are RE-checked at placement from
    trusted database rows; nothing numeric or identifying is ever taken from the client;
  * for the material parts of the snapshot (restaurant, dishes, names, quantities, unit prices, total, delivery,
    profile restrictions) a difference rejects the order; the ETA estimate and timestamps may change freely;
  * orders strictly above the high-value threshold (Rs 2,000) need one more step (see below);
  * one transaction: order + items + confirmation consumed + cart emptied + cart version bumped, or nothing.

HIGH-VALUE CHALLENGE (no schema change; hardened in Phase 4.1)
  An order strictly above the threshold needs TWO DIFFERENT confirmations, so an identical retry can never satisfy it.
    preview_order  -> confirmation A (stage "initial").
    place_order(A) -> never places. In ONE transaction it creates a fresh random confirmation B (stage "challenge",
                      same user, cart, cart version, restaurant, total and material snapshot, expiring no later than A),
                      marks A "superseded" and records B's id in A's metadata, commits, and fails with
                      HIGH_VALUE_CONFIRMATION_REQUIRED carrying B's id.
    place_order(A) again (or concurrently) -> still never places and returns the SAME B (never a new one).
    place_order(B) -> placed, after all the usual validation. B is single-use and a cart or profile change kills it.
  The stage and the parent link are server-controlled metadata inside the JSON snapshot ("challenge"), outside the
  material fields that are compared, so the approved checkout data is never altered. No client flag or stage is read.
  TRUST BOUNDARY: holding B is not proof that a human approved. An external client can still submit B automatically.
  What the backend guarantees is a distinct second confirmation; Genie must wait for a genuine later user message
  before using B (Phase 6), and external MCP clients must show the challenge to their own users.

Lock order (same as everywhere): user row -> cart row -> confirmation row -> (new) order row.
Replay of a used confirmation is REJECTED (CONFIRMATION_ALREADY_USED, with the caller's own order id so a lost
response can be recovered) and never creates a second order.
"""
import copy
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import get_confirmation_ttl_minutes
from app.guardrails import check_dish
from app.models import Cart, CartItem, Dish, Order, OrderConfirmation, OrderItem, Restaurant, User
from app.schemas.cart import BudgetInfo
from app.schemas.checkout import (
    PlaceOrderResponse, PreviewItem, PreviewResponse, PreviewRestaurant, PreviewWarning,
)
from app.schemas.restaurant import Eta
from app.services import cart_service, eta_service, order_service, pricing_service
from app.services.errors import CommerceError, ErrorCode
from app.simulator.order_simulator import notify_order_placed

SNAPSHOT_VERSION = 1
CURRENCY = "INR"
PREVIEW_READY = "READY_TO_PLACE"
PREVIEW_NEEDS_APPROVAL = "HIGH_VALUE_APPROVAL_REQUIRED"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)  # SQLite returns naive UTC values


def _fail(code: str, message: str, **details) -> CommerceError:
    return CommerceError(code, message, details)


# ---------------------------------------------------------------------------------------------------------------
# the current, trusted state of the user's cart
# ---------------------------------------------------------------------------------------------------------------
@dataclass
class _Line:
    dish: Dish
    quantity: int
    unit_price: Decimal
    line_total: Decimal


@dataclass
class _State:
    user: User
    cart: Cart
    restaurant: Restaurant
    lines: list[_Line]
    total: Decimal
    eta: Eta
    budget: BudgetInfo
    high_value: bool


def _build_state(db: Session, user: User, cart: Cart | None, items: list[CartItem]) -> _State:
    """Validate the cart against CURRENT database facts and compute exact prices. Raises a structured error otherwise."""
    if cart is None or not items:
        raise _fail(ErrorCode.CART_EMPTY, "Your cart is empty. Add items before previewing an order.")
    restaurant = db.get(Restaurant, cart.restaurant_id) if cart.restaurant_id else None
    if restaurant is None:
        raise _fail(ErrorCode.RESTAURANT_NOT_FOUND, "The restaurant for this cart no longer exists.")
    dishes = {d.id: d for d in db.scalars(select(Dish).where(Dish.id.in_([i.dish_id for i in items])))}

    lines: list[_Line] = []
    for item in sorted(items, key=lambda i: i.dish_id):  # stable order
        dish = dishes.get(item.dish_id)
        if dish is None:
            raise _fail(ErrorCode.DISH_NOT_FOUND, "A dish in your cart no longer exists.", dish_id=item.dish_id)
        if dish.restaurant_id != restaurant.id:
            raise _fail(ErrorCode.DISH_NOT_IN_RESTAURANT, f"{dish.name} does not belong to {restaurant.name}.", dish_id=dish.id)
        cart_service.check_quantity(item.quantity)
        lines.append(_Line(dish, item.quantity, pricing_service.money(dish.price), pricing_service.line_total(dish.price, item.quantity)))

    if not restaurant.is_open:  # dataset is_open flag is authoritative; open_hours is informational only
        raise _fail(ErrorCode.RESTAURANT_CLOSED, f"{restaurant.name} is currently closed.", restaurant_id=restaurant.id)
    if not user.city or restaurant.city != user.city:
        raise _fail(
            ErrorCode.CITY_MISMATCH, f"{restaurant.name} is in {restaurant.city}, but your delivery city is {user.city}.",
            restaurant_id=restaurant.id, restaurant_city=restaurant.city, delivery_city=user.city,
        )
    if not user.is_eval and not (user.delivery_address or "").strip():
        # Evaluation users intentionally have no street address (city-only); regular users must have one.
        raise _fail(ErrorCode.DELIVERY_LOCATION_INVALID, "Add a delivery address to your profile before ordering.")

    for line in lines:  # the stored profile is authoritative; nothing from the request can relax it
        check = check_dish(user.diet, user.allergens, line.dish)
        if not check.ok:
            raise _fail(check.code, check.message, dish_id=line.dish.id, dish_name=line.dish.name,
                        conflicting_allergens=check.conflicting_allergens)

    total = pricing_service.cart_total(line.line_total for line in lines)
    eta = eta_service.eta_for(
        eta_service.resolve_user_location(db, user), restaurant, max(line.dish.prep_minutes for line in lines)
    )
    return _State(user, cart, restaurant, lines, total, eta, pricing_service.budget_info(user.default_budget, total),
                  pricing_service.is_high_value(total))


def _money(value: Decimal) -> str:
    return format(pricing_service.money(value), "f")  # exact decimal string, never a float


def _snapshot(state: _State, now: datetime) -> dict:
    """What the user was shown, as plain JSON. Money is a decimal STRING. No descriptions, tokens or hashes."""
    return {
        "version": SNAPSHOT_VERSION,
        "created_at": now.isoformat(),
        "restaurant": {"id": state.restaurant.id, "name": state.restaurant.name},
        "cart": {"id": state.cart.id, "version": state.cart.version},
        "items": [
            {"dish_id": l.dish.id, "name": l.dish.name, "unit_price": _money(l.unit_price), "quantity": l.quantity,
             "line_total": _money(l.line_total)}
            for l in state.lines
        ],
        "total": _money(state.total),
        "currency": CURRENCY,
        "delivery": {"city": state.user.city, "address": state.user.delivery_address},
        "profile": {"diet": state.user.diet, "allergens": sorted(state.user.allergens or [])},
        "eta": {"eta_minutes": state.eta.eta_minutes, "is_estimate": state.eta.is_estimate},  # informational only
        "high_value": {"required": state.high_value, "threshold": _money(pricing_service.high_value_threshold())},
        # Server-controlled protocol metadata. NOT part of the material comparison, and never read from a client.
        "challenge": {"stage": "initial" if state.high_value else "not_required", "state": None, "challenge_id": None,
                      "parent_id": None, "issued_at": None},
    }


def _material_difference(approved: dict, current: dict) -> CommerceError | None:
    """Compare ONLY what must not change between preview and placement. ETA, timestamps and approval state are excluded."""
    try:
        if approved["restaurant"]["id"] != current["restaurant"]["id"]:
            return _fail(ErrorCode.CONFIRMATION_STALE, "The restaurant changed since the preview. Preview your order again.")
        approved_items = [(i["dish_id"], i["name"], i["quantity"]) for i in approved["items"]]
        current_items = [(i["dish_id"], i["name"], i["quantity"]) for i in current["items"]]
        if approved_items != current_items:
            return _fail(ErrorCode.CONFIRMATION_STALE, "Your cart changed since the preview. Preview your order again.")
        if approved["delivery"] != current["delivery"] or approved["profile"] != current["profile"]:
            return _fail(ErrorCode.CONFIRMATION_STALE, "Your delivery details or dietary profile changed since the preview. Preview your order again.")
        approved_prices = {i["dish_id"]: i["unit_price"] for i in approved["items"]}
        changed = [i["dish_id"] for i in current["items"] if approved_prices[i["dish_id"]] != i["unit_price"]]
        if changed or approved["total"] != current["total"]:
            return _fail(ErrorCode.PRICE_CHANGED, "A price changed since the preview. Preview your order again to see the new total.",
                         dish_ids=changed, previewed_total=approved["total"], current_total=current["total"])
    except (KeyError, TypeError):  # a malformed stored snapshot can never authorise anything
        return _fail(ErrorCode.CONFIRMATION_STALE, "This confirmation can't be verified. Preview your order again.")
    return None


# ---------------------------------------------------------------------------------------------------------------
# preview
# ---------------------------------------------------------------------------------------------------------------
def preview_order(db: Session, user_id: int, *, now: datetime | None = None) -> PreviewResponse:
    now = now or utc_now()
    try:
        user, cart = cart_service.lock_user_and_cart(db, user_id)          # user row, then cart row
        state = _build_state(db, user, cart, cart_service._items(db, cart))
        confirmation = OrderConfirmation(
            id=uuid.uuid4(), user_id=user.id, cart_id=cart.id, cart_version=cart.version, restaurant_id=state.restaurant.id,
            preview_total=state.total, snapshot=_snapshot(state, now), requires_high_value_confirmation=state.high_value,
            created_at=now, expires_at=now + timedelta(minutes=get_confirmation_ttl_minutes()),
        )
        db.add(confirmation)
        db.flush()
        response = _preview_response(confirmation, state)
        db.commit()  # the cart itself is untouched: no version bump, no order
        return response
    except Exception:
        db.rollback()
        raise


def _preview_response(confirmation: OrderConfirmation, state: _State) -> PreviewResponse:
    warnings = []
    if state.budget.over_budget:
        warnings.append(PreviewWarning(code="OVER_BUDGET", message="The total is above your default budget (a preference only)."))
    if state.eta.is_estimate:
        warnings.append(PreviewWarning(code="ETA_ESTIMATE", message="Delivery time is estimated from your city; no exact location is stored."))
    if state.high_value:
        status = PREVIEW_NEEDS_APPROVAL
        next_action = (
            f"This order is above Rs {pricing_service.high_value_threshold()} and needs an additional confirmation. Calling place_order with "
            "this confirmation_id will NOT place it: it returns HIGH_VALUE_CONFIRMATION_REQUIRED with a NEW confirmation_id. Show the total to "
            "the user, obtain their explicit approval, and only then call place_order with the new confirmation_id (same expiry as this one)."
        )
    else:
        status = PREVIEW_READY
        next_action = "Show this preview to the user and, once they explicitly approve, call place_order with this confirmation_id."
    return PreviewResponse(
        confirmation_id=confirmation.id, expires_at=_utc(confirmation.expires_at), cart_id=confirmation.cart_id,
        cart_version=confirmation.cart_version,
        restaurant=PreviewRestaurant(restaurant_id=state.restaurant.id, name=state.restaurant.name, city=state.restaurant.city),
        items=[PreviewItem(dish_id=l.dish.id, name=l.dish.name, unit_price=l.unit_price, quantity=l.quantity, line_total=l.line_total)
               for l in state.lines],
        item_count=sum(l.quantity for l in state.lines), total=state.total, currency=CURRENCY, eta=state.eta,
        delivery_city=state.user.city, delivery_address=state.user.delivery_address, budget=state.budget,
        high_value_confirmation_required=state.high_value, high_value_threshold=pricing_service.high_value_threshold(),
        status=status, next_action=next_action, warnings=warnings,
    )


# ---------------------------------------------------------------------------------------------------------------
# placement
# ---------------------------------------------------------------------------------------------------------------
def parse_confirmation_id(value: object) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    if isinstance(value, str) and len(value) == 36:
        try:
            parsed = uuid.UUID(value)
        except ValueError:
            parsed = None
        if parsed is not None and str(parsed) == value.lower():  # canonical hyphenated form only
            return parsed
    raise _fail(ErrorCode.INVALID_CONFIRMATION, "The confirmation id is not valid. Use the confirmation_id returned by preview_order.")


def _issue_challenge(db: Session, user: User, original: OrderConfirmation, meta: dict, now: datetime) -> OrderConfirmation:
    """Return the ONE high-value challenge (confirmation B) for `original` (A), creating it on the first call only.

    Runs under the user, cart and A row locks, so concurrent calls serialise: the first creates B and marks A
    "superseded" in the same transaction; every later call finds that mark and returns the same B. B copies A's
    material snapshot, binds to the same user/cart/version/restaurant/total, and expires when A does (never later).
    A's consumed_at/order_id are not touched (they are a constrained pair that means "used for an order").
    """
    if meta.get("state") == "superseded" and meta.get("challenge_id"):
        try:
            existing = uuid.UUID(str(meta["challenge_id"]))
        except ValueError:
            existing = None
        child = None if existing is None else db.execute(
            select(OrderConfirmation).where(OrderConfirmation.id == existing, OrderConfirmation.user_id == user.id)
        ).scalar_one_or_none()
        if child is None or child.consumed_at is not None:   # never mint a second challenge for the same original
            raise _fail(ErrorCode.CONFIRMATION_STALE, "This confirmation can no longer be used. Preview your order again.")
        return child
    snapshot = copy.deepcopy(original.snapshot)
    snapshot["challenge"] = {"stage": "challenge", "state": None, "challenge_id": None, "parent_id": str(original.id),
                             "issued_at": now.isoformat()}
    child = OrderConfirmation(
        id=uuid.uuid4(), user_id=original.user_id, cart_id=original.cart_id, cart_version=original.cart_version,
        restaurant_id=original.restaurant_id, preview_total=original.preview_total, snapshot=snapshot,
        requires_high_value_confirmation=True, created_at=now, expires_at=original.expires_at,
    )
    db.add(child)
    db.flush()
    original.snapshot = {**original.snapshot, "challenge": {**meta, "stage": "initial", "state": "superseded",
                                                            "challenge_id": str(child.id), "issued_at": now.isoformat()}}
    db.flush()
    return child


def _challenge_details(challenge: OrderConfirmation, original: OrderConfirmation, state: _State) -> dict:
    return {
        "confirmation_id": str(challenge.id), "replaces_confirmation_id": str(original.id),
        "total": _money(state.total), "threshold": _money(pricing_service.high_value_threshold()),
        "expires_at": _utc(challenge.expires_at).isoformat(),
    }


def _verify_challenge_parent(db: Session, user: User, challenge: OrderConfirmation, meta: dict) -> None:
    """A second-stage confirmation is only valid if its original exists, is the caller's, points back at it, and still agrees."""
    parent = None
    try:
        parent_id = uuid.UUID(str(meta.get("parent_id")))
        parent = db.execute(
            select(OrderConfirmation).where(OrderConfirmation.id == parent_id, OrderConfirmation.user_id == user.id)
        ).scalar_one_or_none()
    except ValueError:
        pass
    parent_meta = ((parent.snapshot or {}).get("challenge") or {}) if parent is not None else {}
    consistent = (
        parent is not None and parent.consumed_at is None and parent_meta.get("state") == "superseded"
        and parent_meta.get("challenge_id") == str(challenge.id)
        and (parent.cart_id, parent.cart_version, parent.restaurant_id) == (challenge.cart_id, challenge.cart_version, challenge.restaurant_id)
        and pricing_service.money(parent.preview_total) == pricing_service.money(challenge.preview_total)
        and _utc(challenge.expires_at) <= _utc(parent.expires_at)          # the challenge can never outlive the original preview
        and _material_difference(parent.snapshot, challenge.snapshot) is None
    )
    if not consistent:
        raise _fail(ErrorCode.CONFIRMATION_STALE, "This confirmation can't be verified. Preview your order again.")


def place_order(db: Session, user_id: int, confirmation_id: object, *, now: datetime | None = None) -> PlaceOrderResponse:
    """Create the order from a valid confirmation in ONE transaction, or change nothing."""
    cid = parse_confirmation_id(confirmation_id)
    now = now or utc_now()
    try:
        user, cart = cart_service.lock_user_and_cart(db, user_id)          # 1. user row  2. cart row
        confirmation = db.execute(                                          # 3. confirmation row (owner-scoped: others look unknown)
            select(OrderConfirmation).where(OrderConfirmation.id == cid, OrderConfirmation.user_id == user.id)
            .with_for_update().execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if confirmation is None:
            raise _fail(ErrorCode.CONFIRMATION_NOT_FOUND, "No such confirmation. Preview your order to get one.")
        if confirmation.consumed_at is not None:
            raise _fail(ErrorCode.CONFIRMATION_ALREADY_USED, "This confirmation was already used. No new order was created.",
                        order_id=confirmation.order_id)
        if now >= _utc(confirmation.expires_at):
            raise _fail(ErrorCode.CONFIRMATION_EXPIRED, "This confirmation has expired. Preview your order again.",
                        expired_at=_utc(confirmation.expires_at).isoformat())
        if (cart is None or cart.id != confirmation.cart_id or cart.version != confirmation.cart_version
                or cart.restaurant_id != confirmation.restaurant_id):
            raise _fail(ErrorCode.CONFIRMATION_STALE, "Your cart or profile changed since the preview. Preview your order again.")

        state = _build_state(db, user, cart, cart_service._items(db, cart))   # re-validates diet, allergens, availability, delivery, prices
        current = _snapshot(state, now)
        difference = _material_difference(confirmation.snapshot, current)
        if difference is not None:
            raise difference
        if state.total != pricing_service.money(confirmation.preview_total):
            raise _fail(ErrorCode.PRICE_CHANGED, "The total changed since the preview. Preview your order again.")

        if state.high_value or confirmation.requires_high_value_confirmation:
            meta = dict((confirmation.snapshot or {}).get("challenge") or {})
            if meta.get("stage") == "challenge":
                _verify_challenge_parent(db, user, confirmation, meta)    # this IS the second confirmation: carry on to placement
            else:
                # An initial (or unrecognised) confirmation can never place a high-value order, however often it is used.
                # Issue (or re-return) the one challenge, commit it so it survives the refusal, and refuse.
                challenge = _issue_challenge(db, user, confirmation, meta, now)
                details = _challenge_details(challenge, confirmation, state)
                db.commit()
                raise _fail(
                    ErrorCode.HIGH_VALUE_CONFIRMATION_REQUIRED,
                    f"This order (Rs {state.total}) is above Rs {pricing_service.high_value_threshold()} and needs an additional "
                    "confirmation. Nothing was placed. Show the total to the user and, once they explicitly approve, call place_order "
                    "with the NEW confirmation_id in these details (this one can no longer place the order).",
                    **details,
                )

        order = Order(
            user_id=user.id, restaurant_id=state.restaurant.id, status="PLACED", total=state.total, eta_minutes=state.eta.eta_minutes,
            delivery_city=user.city, delivery_address=user.delivery_address, created_at=now, updated_at=now,
        )
        order.items = [
            OrderItem(dish_id=l.dish.id, name=l.dish.name, unit_price=l.unit_price, quantity=l.quantity) for l in state.lines
        ]
        db.add(order)
        db.flush()

        consumed = db.execute(   # atomic single use: only an unused, unexpired confirmation of this user can be consumed
            update(OrderConfirmation)
            .where(OrderConfirmation.id == confirmation.id, OrderConfirmation.user_id == user.id,
                   OrderConfirmation.consumed_at.is_(None), OrderConfirmation.expires_at > now)
            .values(consumed_at=now, order_id=order.id)
            .execution_options(synchronize_session=False)  # decided by the database alone, never by a Python-side evaluation
        ).rowcount
        if consumed != 1:
            raise _fail(ErrorCode.CONFIRMATION_ALREADY_USED, "This confirmation can no longer be used. No order was created.")

        for item in cart_service._items(db, cart):
            db.delete(item)
        cart.restaurant_id = None
        cart_service._bump(cart)  # exactly once: this also invalidates every other confirmation for this cart
        db.flush()

        response = PlaceOrderResponse(order=order_service._view(order, state.restaurant.name), confirmation_id=confirmation.id)
        db.commit()
        notify_order_placed()  # only after the commit; never raises. Wakes the idle order simulator (REST, MCP and Genie all pass here)
        return response
    except Exception:
        db.rollback()
        raise
