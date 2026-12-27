"""Cart operations (shared by REST, the future MCP tools and the agent). No HTTP types in here.

Lifecycle
  * One cart per user, created lazily by the first mutation (reading never creates one). A new cart starts at
    version 1; every successful logical mutation adds 1, so the first successful add makes it version 2.
  * A nonempty cart holds dishes from exactly one restaurant. Emptying a cart clears its restaurant but keeps
    the cart row, so the version only ever goes up (it is never reset by delete-and-recreate).
  * Rejected and no-op operations change nothing and do not bump the version.
  * Prices are always the CURRENT menu prices from the database, never client-supplied. Money is Decimal.

Locking (the one global order, also used by update_profile): user row -> cart row -> (later: confirmation) -> order.
The user row exists before any cart, so locking it serialises concurrent first-time cart creation too.
Both locks reload fresh data (populate_existing) so decisions never use a stale profile.
Every mutation is one transaction: commit on success, rollback on any error.
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_max_cart_item_quantity
from app.guardrails import check_allergens, check_dish
from app.guardrails.dietary import check_diet
from app.models import Cart, CartItem, Conversation, Dish, Restaurant, User
from app.schemas.cart import BudgetInfo, CartIssue, CartLine, CartRestaurant, CartView
from app.services import eta_service, pricing_service
from app.services.errors import CommerceError, ErrorCode


# ---- locking and loading ------------------------------------------------------------------------------
def lock_user_and_cart(db: Session, user_id: int) -> tuple[User, Cart | None]:
    """Lock the user row, then the cart row (if any), reloading both from the database."""
    user = db.execute(
        select(User).where(User.id == user_id).with_for_update().execution_options(populate_existing=True)
    ).scalar_one()
    cart = db.execute(
        select(Cart).where(Cart.user_id == user_id).with_for_update().execution_options(populate_existing=True)
    ).scalar_one_or_none()
    return user, cart


def _items(db: Session, cart: Cart | None) -> list[CartItem]:
    if cart is None:
        return []
    return list(db.scalars(
        select(CartItem).where(CartItem.cart_id == cart.id).order_by(CartItem.id).execution_options(populate_existing=True)
    ))


def _ensure_cart(db: Session, user: User, cart: Cart | None) -> Cart:
    if cart is None:
        cart = Cart(user_id=user.id)
        db.add(cart)
        db.flush()
        db.refresh(cart)  # picks up the server defaults (version = 1)
    return cart


def _bump(cart: Cart) -> None:
    cart.version = cart.version + 1  # safe: the row is locked by this transaction


# ---- validation ---------------------------------------------------------------------------------------
def check_quantity(quantity: object) -> int:
    limit = get_max_cart_item_quantity()
    if isinstance(quantity, bool) or not isinstance(quantity, int) or not 1 <= quantity <= limit:
        raise CommerceError(
            ErrorCode.INVALID_QUANTITY, f"Quantity must be a whole number from 1 to {limit}.", {"max_quantity": limit}
        )
    return quantity


def _load_dish(db: Session, dish_id: object) -> tuple[Dish, Restaurant]:
    dish = db.get(Dish, dish_id) if isinstance(dish_id, str) and dish_id else None
    if dish is None:
        raise CommerceError(ErrorCode.DISH_NOT_FOUND, "Dish not found.", {"dish_id": str(dish_id)[:32]})
    return dish, db.get(Restaurant, dish.restaurant_id)


def _require_orderable(user: User, dish: Dish, restaurant: Restaurant) -> None:
    """Closed restaurant, wrong city, then diet/allergens. Used whenever something is ADDED or INCREASED."""
    if not restaurant.is_open:
        raise CommerceError(ErrorCode.RESTAURANT_CLOSED, f"{restaurant.name} is currently closed.", {"restaurant_id": restaurant.id})
    if restaurant.city != user.city:
        raise CommerceError(
            ErrorCode.CITY_MISMATCH,
            f"{restaurant.name} is in {restaurant.city}, but your delivery city is {user.city}.",
            {"restaurant_id": restaurant.id, "restaurant_city": restaurant.city, "delivery_city": user.city},
        )
    check = check_dish(user.diet, user.allergens, dish)
    if not check.ok:
        raise CommerceError(
            check.code, check.message,
            {"dish_id": dish.id, "dish_name": dish.name, "conflicting_allergens": check.conflicting_allergens},
        )


def _require_same_restaurant(db: Session, cart: Cart | None, items: list[CartItem], restaurant: Restaurant) -> None:
    if cart is not None and items and cart.restaurant_id and cart.restaurant_id != restaurant.id:
        current = db.get(Restaurant, cart.restaurant_id)
        raise CommerceError(
            ErrorCode.RESTAURANT_MISMATCH,
            f"Your cart has items from {current.name}. A cart can only hold one restaurant; clear it or replace it first.",
            {"cart_restaurant_id": cart.restaurant_id, "cart_restaurant_name": current.name,
             "requested_restaurant_id": restaurant.id, "requested_restaurant_name": restaurant.name},
        )


def _find_item(items: list[CartItem], dish_id: str) -> CartItem:
    for item in items:
        if item.dish_id == dish_id:
            return item
    raise CommerceError(ErrorCode.CART_ITEM_NOT_FOUND, "That dish is not in your cart.", {"dish_id": str(dish_id)[:32]})


# ---- view ---------------------------------------------------------------------------------------------
def build_cart_view(db: Session, user: User, cart: Cart | None, items: list[CartItem] | None = None) -> CartView:
    items = _items(db, cart) if items is None else items
    budget_none = BudgetInfo(default_budget=None, remaining=None, over_budget=None)
    if cart is None or not items:
        total = pricing_service.money(0)
        return CartView(
            cart_id=cart.id if cart else None, version=cart.version if cart else None, restaurant=None, items=[], item_count=0,
            total=total, budget=pricing_service.budget_info(user.default_budget, total) if user.default_budget is not None else budget_none,
            high_value=False, high_value_threshold=pricing_service.high_value_threshold(), eta=None, issues=[], ready_for_checkout=False,
        )
    dishes = {d.id: d for d in db.scalars(select(Dish).where(Dish.id.in_([i.dish_id for i in items])))}
    restaurant = db.get(Restaurant, cart.restaurant_id)
    issues: list[CartIssue] = []
    lines: list[CartLine] = []
    for item in items:
        dish = dishes.get(item.dish_id)
        if dish is None:  # unreachable with the foreign key, but handled rather than crashing
            issues.append(CartIssue(code=ErrorCode.DISH_NOT_FOUND, message="A dish in your cart no longer exists.", dish_id=item.dish_id))
            continue
        check = check_dish(user.diet, user.allergens, dish)
        issue = None
        if not check.ok:
            issue = CartIssue(code=check.code, message=check.message, dish_id=dish.id, conflicting_allergens=check.conflicting_allergens)
            issues.append(issue)
        lines.append(CartLine(
            dish_id=dish.id, name=dish.name, veg_type=dish.veg_type, unit_price=dish.price, quantity=item.quantity,
            line_total=pricing_service.line_total(dish.price, item.quantity), compatible=check.ok, issue=issue,
        ))
    if restaurant is not None and not restaurant.is_open:
        issues.append(CartIssue(code=ErrorCode.RESTAURANT_CLOSED, message=f"{restaurant.name} is currently closed."))
    if restaurant is not None and restaurant.city != user.city:
        issues.append(CartIssue(code=ErrorCode.CITY_MISMATCH, message=f"{restaurant.name} is in {restaurant.city}, not your delivery city."))
    total = pricing_service.cart_total(line.line_total for line in lines)
    budget = pricing_service.budget_info(user.default_budget, total)
    if budget.over_budget:
        issues.append(CartIssue(code="OVER_BUDGET", message="The cart total is above your default budget.", blocking=False))
    eta = None
    if restaurant is not None and lines:
        prep = max(dishes[line.dish_id].prep_minutes for line in lines)  # parallel preparation: the slowest dish
        eta = eta_service.eta_for(eta_service.resolve_user_location(db, user), restaurant, prep)
    return CartView(
        cart_id=cart.id, version=cart.version,
        restaurant=CartRestaurant(restaurant_id=restaurant.id, name=restaurant.name, city=restaurant.city, is_open=bool(restaurant.is_open)) if restaurant else None,
        items=lines, item_count=sum(line.quantity for line in lines), total=total, budget=budget,
        high_value=pricing_service.is_high_value(total), high_value_threshold=pricing_service.high_value_threshold(),
        eta=eta, issues=issues, ready_for_checkout=bool(lines) and not any(i.blocking for i in issues),
    )


def get_cart(db: Session, user_id: int) -> CartView:
    """Read-only. Never creates a cart and never removes an item that has become incompatible."""
    user = db.execute(select(User).where(User.id == user_id).execution_options(populate_existing=True)).scalar_one()
    cart = db.execute(select(Cart).where(Cart.user_id == user_id).execution_options(populate_existing=True)).scalar_one_or_none()
    view = build_cart_view(db, user, cart)
    db.rollback()  # end the read transaction
    return view


# ---- mutations ----------------------------------------------------------------------------------------
def _mutate(db: Session, user_id: int, operation) -> CartView:
    try:
        user, cart = lock_user_and_cart(db, user_id)
        view = operation(user, cart)
        db.commit()
        return view
    except Exception:
        db.rollback()
        raise


def conversation_restrictions(db: Session, user_id: int, conversation_id: str) -> tuple[list[str], str | None]:
    """Phase 10.5.3 / 10.6.1: the allergies the user stated in ONE of their own Genie conversations, and the diet they asked for there ("Jain only"),
    read on the server (never taken from the client). An unknown conversation and another user's are the same error, so ids cannot be probed."""
    row = db.get(Conversation, conversation_id) if isinstance(conversation_id, str) and conversation_id else None
    if row is None or row.user_id != user_id:
        raise CommerceError(ErrorCode.CONVERSATION_NOT_FOUND, "That conversation was not found.")
    return sorted({str(a) for a in (row.session_allergens or []) if a}), (row.request_diet or None)


def conversation_allergens(db: Session, user_id: int, conversation_id: str) -> list[str]:
    return conversation_restrictions(db, user_id, conversation_id)[0]


CHAT_DIET_WORDS = {"veg": "vegetarian", "jain": "Jain", "eggetarian": "eggetarian"}


def chat_diet_reason(diet: str | None, dish) -> str | None:
    """None when the dish fits the diet asked for in the chat (or none was asked for); otherwise the user-facing reason (fail safe on unreadable data)."""
    if diet is None or check_diet(diet, dish.veg_type, dish.jain_friendly).ok:
        return None
    return f"{dish.name} does not fit the {CHAT_DIET_WORDS.get(diet, diet)} diet you asked for in this chat."


def add_item(db: Session, user_id: int, dish_id: str, quantity: int, *, conversation_id: str | None = None) -> CartView:
    """`conversation_id` (optional; the chat's Add buttons send it): also refuse a dish that conflicts with an allergy the user stated in that chat.
    Without it the behaviour is exactly as before (MCP and plain REST)."""
    def operation(user: User, cart: Cart | None) -> CartView:
        qty = check_quantity(quantity)
        dish, restaurant = _load_dish(db, dish_id)
        _require_orderable(user, dish, restaurant)
        if conversation_id is not None:
            stated, diet = conversation_restrictions(db, user.id, conversation_id)
            check = check_allergens(stated, dish.allergens) if stated else None
            if check is not None and not check.ok:
                conflicts = list(check.conflicts) or ["unknown"]
                raise CommerceError(ErrorCode.ALLERGEN_VIOLATION, f"{dish.name} contains {', '.join(conflicts)}, which you said to avoid in this chat.",
                                    {"dish_id": dish.id, "dish_name": dish.name, "conflicting_allergens": conflicts, "source": "conversation"})
            reason = chat_diet_reason(diet, dish)  # Phase 10.6.1: "Jain only" in the chat binds the chat's Add buttons too
            if reason is not None:
                raise CommerceError(ErrorCode.DIET_VIOLATION, reason, {"dish_id": dish.id, "dish_name": dish.name, "diet": diet, "source": "conversation"})
        items = _items(db, cart)
        _require_same_restaurant(db, cart, items, restaurant)
        cart = _ensure_cart(db, user, cart)
        existing = next((i for i in items if i.dish_id == dish.id), None)
        if existing is None:
            item = CartItem(cart_id=cart.id, dish_id=dish.id, quantity=qty)
            db.add(item)
            items.append(item)
        else:
            existing.quantity = check_quantity(existing.quantity + qty)
        cart.restaurant_id = restaurant.id
        db.flush()
        view_items = items
        _bump(cart)
        db.flush()
        return build_cart_view(db, user, cart, view_items)  # raises if the total is unsupported -> rollback

    return _mutate(db, user_id, operation)


def update_quantity(db: Session, user_id: int, dish_id: str, quantity: int) -> CartView:
    """Set the ABSOLUTE quantity (1 or more). Use remove_item to delete; zero is rejected, not interpreted."""

    def operation(user: User, cart: Cart | None) -> CartView:
        qty = check_quantity(quantity)
        items = _items(db, cart)
        item = _find_item(items, dish_id)
        if qty == item.quantity:
            return build_cart_view(db, user, cart, items)  # no-op: no version bump
        if qty > item.quantity:  # increases re-check everything; decreases are always allowed
            dish, restaurant = _load_dish(db, item.dish_id)
            _require_orderable(user, dish, restaurant)
        item.quantity = qty
        _bump(cart)
        db.flush()
        return build_cart_view(db, user, cart, items)

    return _mutate(db, user_id, operation)


def remove_item(db: Session, user_id: int, dish_id: str) -> CartView:
    """Always allowed, even if the item became incompatible or its restaurant closed."""

    def operation(user: User, cart: Cart | None) -> CartView:
        items = _items(db, cart)
        item = _find_item(items, dish_id)
        db.delete(item)
        items.remove(item)
        if not items:
            cart.restaurant_id = None
        _bump(cart)
        db.flush()
        return build_cart_view(db, user, cart, items)

    return _mutate(db, user_id, operation)


def clear_cart(db: Session, user_id: int) -> CartView:
    def operation(user: User, cart: Cart | None) -> CartView:
        items = _items(db, cart)
        if not items:
            return build_cart_view(db, user, cart, items)  # already empty: no-op
        for item in items:
            db.delete(item)
        cart.restaurant_id = None
        _bump(cart)
        db.flush()
        return build_cart_view(db, user, cart, [])

    return _mutate(db, user_id, operation)


def replace_item(db: Session, user_id: int, old_dish_id: str, new_dish_id: str, quantity: int | None = None) -> CartView:
    """Swap one cart line for another dish of the SAME restaurant, atomically, as one version bump.

    The new dish is fully validated before anything changes. It can never move the cart to another restaurant.
    If the new dish is already in the cart its quantity is increased by `quantity`. `quantity` defaults to the
    old line's quantity. Replacing a dish with itself just sets its quantity.
    """

    def operation(user: User, cart: Cart | None) -> CartView:
        items = _items(db, cart)
        old = _find_item(items, old_dish_id)
        qty = check_quantity(old.quantity if quantity is None else quantity)
        new_dish, restaurant = _load_dish(db, new_dish_id)
        _require_orderable(user, new_dish, restaurant)
        _require_same_restaurant(db, cart, items, restaurant)

        if new_dish.id == old.dish_id:
            if qty == old.quantity:
                return build_cart_view(db, user, cart, items)  # nothing to change
            old.quantity = qty
        else:
            target = next((i for i in items if i.dish_id == new_dish.id), None)
            db.delete(old)
            items.remove(old)
            if target is None:
                db.flush()  # the delete must hit the database before the insert (unique cart+dish)
                target = CartItem(cart_id=cart.id, dish_id=new_dish.id, quantity=qty)
                db.add(target)
                items.append(target)
            else:
                target.quantity = check_quantity(target.quantity + qty)
        _bump(cart)
        db.flush()
        return build_cart_view(db, user, cart, items)

    return _mutate(db, user_id, operation)
