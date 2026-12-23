"""Order history, tracking and cancellation (shared by REST, the future MCP tools and the agent).

Everything shown comes from stored snapshots (item names, unit prices, total, delivery city/address), never from
the current menu. Another user's order is indistinguishable from a nonexistent one (ORDER_NOT_FOUND).
Creating orders is NOT done here: secure checkout (preview, confirmation, placement) arrives in Phase 4.

Cancellation (provisional MVP policy, an engineering assumption): allowed from PLACED or ACCEPTED only.
Cancelling an already CANCELLED order is idempotent: it returns the order with already_cancelled=true and
changes nothing. The order row is locked (FOR UPDATE) and the status is re-checked inside the transaction, so
cancellation cannot interleave with a simulator transition. Orders are never deleted.
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, selectinload

from app.models import CANCELLABLE_STATUSES, Order, Restaurant
from app.schemas.order import CancelOrderResponse, OrderItemView, OrderListResponse, OrderRestaurant, OrderView
from app.services import pricing_service
from app.services.errors import CommerceError, ErrorCode
from app.services.query_filters import parse_pagination


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)  # SQLite returns naive UTC values


def _view(order: Order, restaurant_name: str) -> OrderView:
    created = _utc(order.created_at)
    return OrderView(
        order_id=order.id, status=order.status,
        restaurant=OrderRestaurant(restaurant_id=order.restaurant_id, name=restaurant_name),
        items=[
            OrderItemView(dish_id=i.dish_id, name=i.name, unit_price=i.unit_price, quantity=i.quantity,
                          line_total=pricing_service.money(i.unit_price * i.quantity))
            for i in sorted(order.items, key=lambda i: i.id)
        ],
        total=order.total, delivery_city=order.delivery_city, delivery_address=order.delivery_address,
        eta_minutes=order.eta_minutes, estimated_delivery_at=created + timedelta(minutes=order.eta_minutes),
        created_at=created, updated_at=_utc(order.updated_at), cancellable=order.status in CANCELLABLE_STATUSES,
    )


def _not_found(order_id: object) -> CommerceError:
    return CommerceError(ErrorCode.ORDER_NOT_FOUND, "Order not found.", {"order_id": str(order_id)[:20]})


def _restaurant_names(db: Session, orders: list[Order]) -> dict[str, str]:
    ids = {o.restaurant_id for o in orders}
    return dict(db.execute(select(Restaurant.id, Restaurant.name).where(Restaurant.id.in_(ids))).all()) if ids else {}


def list_orders(db: Session, user_id: int, limit: int | None = None, offset: int | None = None) -> OrderListResponse:
    limit, offset = parse_pagination(limit, offset)
    total = db.scalar(select(func.count()).select_from(Order).where(Order.user_id == user_id))
    orders = list(db.scalars(
        select(Order).where(Order.user_id == user_id).options(selectinload(Order.items))
        .order_by(Order.created_at.desc(), Order.id.desc()).limit(limit).offset(offset)
    ))
    names = _restaurant_names(db, orders)
    response = OrderListResponse(orders=[_view(o, names[o.restaurant_id]) for o in orders], total=total, limit=limit, offset=offset)
    db.rollback()
    return response


def _fetch_own(db: Session, user_id: int, order_id: object, *, lock: bool = False) -> Order:
    if isinstance(order_id, bool) or not isinstance(order_id, int) or not 0 < order_id < 2**31:
        raise _not_found(order_id)
    stmt = select(Order).where(Order.id == order_id, Order.user_id == user_id).options(selectinload(Order.items))
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    order = db.scalars(stmt).one_or_none()
    if order is None:
        raise _not_found(order_id)
    return order


def track_order(db: Session, user_id: int, order_id: int) -> OrderView:
    order = _fetch_own(db, user_id, order_id)
    view = _view(order, db.scalar(select(Restaurant.name).where(Restaurant.id == order.restaurant_id)))
    db.rollback()
    return view


def cancel_order(db: Session, user_id: int, order_id: int) -> CancelOrderResponse:
    try:
        order = _fetch_own(db, user_id, order_id, lock=True)
        name = db.scalar(select(Restaurant.name).where(Restaurant.id == order.restaurant_id))
        response = None
        if order.status in CANCELLABLE_STATUSES:
            # The write itself is conditional, so a cancel can never overwrite a status that moved on (for example
            # to PREPARING) between our read and our write, even if the row lock above were somehow bypassed.
            changed = db.execute(
                update(Order).where(Order.id == order.id, Order.status.in_(CANCELLABLE_STATUSES)).values(status="CANCELLED")
            ).rowcount
            db.refresh(order)  # the true current state, including the new updated_at
            if changed == 1:
                response = CancelOrderResponse(order=_view(order, name), already_cancelled=False)
        if response is None:
            if order.status != "CANCELLED":
                raise CommerceError(
                    ErrorCode.ORDER_NOT_CANCELLABLE,
                    f"This order is {order.status.replace('_', ' ').lower()} and can no longer be cancelled.",
                    {"order_id": order.id, "status": order.status, "cancellable_statuses": list(CANCELLABLE_STATUSES)},
                )
            response = CancelOrderResponse(order=_view(order, name), already_cancelled=True)
        db.commit()
        return response
    except Exception:
        db.rollback()
        raise